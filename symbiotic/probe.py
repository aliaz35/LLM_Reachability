"""Under-approximating counterexample instrumentation and fast Symbiotic probe runner.

Under-approximation semantics and assumptions:
  Each __VERIFIER_nondet_<T>() call site is redirected to a deterministic
  wrapper __cegis_nondet_<T>() that returns concrete values of type T from
  the LLM-supplied sequence, then falls back either to a concrete default
  value of type T or to the original symbolic __VERIFIER_nondet_<T>().

  When (1) instrumentation preserves program semantics, (2) the executed path
  has well-defined C behavior (no undefined behavior such as signed integer
  overflow), and (3) the underlying Symbiotic/KLEE verdict is sound, the
  instrumented executions form a subset of the original program's executions:
    - Symbiotic(instrumented) == YES  ==>  Tool-reported reachable path under
                                           the constrained inputs. Note that
                                           run_probe() passes --no-replay-error,
                                           so un-replayed hits are tool reports
                                           rather than independently replayed
                                           witnesses.
    - Symbiotic(instrumented) == NO   ==>  Only the imposed input constraints
                                           did not trigger reach_error(); does
                                           NOT prove the original program safe.
    - TIMEOUT / ERROR                 ==>  Inconclusive; gives no reachability
                                           or safety verdict.
"""

from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid


NONDET_C_TYPES = {
    "int": ("int", ""),
    "uint": ("unsigned int", "U"),
    "short": ("short", ""),
    "ushort": ("unsigned short", "U"),
    "long": ("long", "L"),
    "ulong": ("unsigned long", "UL"),
    "longlong": ("long long", "LL"),
    "ulonglong": ("unsigned long long", "ULL"),
    "char": ("char", ""),
    "schar": ("signed char", ""),
    "uchar": ("unsigned char", "U"),
    "bool": ("_Bool", ""),
    "size_t": ("unsigned int", "U"),
}

# ILP32 value ranges so generated C literals never trigger overflow/syntax issues.
ILP32_BOUNDS = {
    "int": (-(2**31), 2**31 - 1),
    "uint": (0, 2**32 - 1),
    "short": (-(2**15), 2**15 - 1),
    "ushort": (0, 2**16 - 1),
    "long": (-(2**31), 2**31 - 1),
    "ulong": (0, 2**32 - 1),
    "longlong": (-(2**63), 2**63 - 1),
    "ulonglong": (0, 2**64 - 1),
    "char": (-128, 127),
    "schar": (-128, 127),
    "uchar": (0, 255),
    "bool": (0, 1),
    "size_t": (0, 2**32 - 1),
}

C_TOKEN_RE = re.compile(
    r'''"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|/\*.*?\*/|//(?:[^\n\\]|\\[^\n]|\\\n)*''',
    re.S,
)
NONDET_DECL_RE = re.compile(
    r"(?P<prefix>^|[;{}])(?P<ws>\s*)"
    r"(?:extern\s+)?"
    r"(?:(?:signed|unsigned|short|long|int|char|bool|_Bool|size_t)\s+)+"
    r"__VERIFIER_nondet_(?P<kind>\w+)\s*\([^)]*\)\s*;",
    re.M,
)

PHASES = {
    "INFO: Starting instrumentation": "instrumentation",
    "INFO: Instrumentation time": "instr-finished",
    "INFO: Starting slicing": "slicing",
    "INFO: Total slicing time": "slicing-finished",
    "INFO: Starting verification": "verification",
    "INFO: Verification time": "verification-finished",
    "INFO: Replaying error path": "cex-confirmation",
    "INFO: Replaying error path time": "cex-confirmation-finished",
}


def _normalize_kind(name: str) -> str | None:
    key = name.strip()
    if key.startswith("__VERIFIER_nondet_"):
        key = key.removeprefix("__VERIFIER_nondet_")
    key = key.lower()
    return key if key in NONDET_C_TYPES else None


def _coerce_int(value) -> int | None:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        s = value.strip()
        try:
            return int(s, 0)
        except ValueError:
            return None
    return None


def _format_literal(kind: str, value: int) -> str:
    c_type, suffix = NONDET_C_TYPES[kind]
    lo, hi = ILP32_BOUNDS[kind]
    clamped = max(lo, min(hi, value))
    if kind in ("int", "long") and clamped == -(2**31):
        return f"(({c_type})(-2147483647{suffix} - 1))"
    if kind == "longlong" and clamped == -(2**63):
        return "((long long)(-9223372036854775807LL - 1))"
    return f"(({c_type})({clamped}{suffix}))"


def normalize_counterexample(raw_cex) -> dict | None:
    """Normalize an LLM counterexample spec into canonical form, or None if empty/invalid."""
    if not isinstance(raw_cex, dict):
        return None
    raw_seqs = raw_cex.get("nondet_sequences")
    if not isinstance(raw_seqs, dict):
        raw_seqs = {}
    sequences: dict[str, list[int]] = {}
    for key, vals in raw_seqs.items():
        kind = _normalize_kind(str(key))
        if kind is None or not isinstance(vals, list):
            continue
        parsed: list[int] = []
        for item in vals[:256]:  # cap sequence length to keep generated C compact
            num = _coerce_int(item)
            if num is not None:
                parsed.append(num)
        if parsed:
            sequences[kind] = parsed

    raw_defaults = raw_cex.get("default_values")
    if not isinstance(raw_defaults, dict):
        raw_defaults = {}
    defaults: dict[str, int] = {}
    for key, val in raw_defaults.items():
        kind = _normalize_kind(str(key))
        num = _coerce_int(val)
        if kind is not None and num is not None:
            defaults[kind] = num

    fallback = str(raw_cex.get("fallback") or "default").strip().lower()
    if fallback not in ("default", "symbolic"):
        fallback = "default"

    if not sequences and not defaults:
        return None
    return {
        "nondet_sequences": sequences,
        "default_values": defaults,
        "fallback": fallback,
    }


def detect_nondet_kinds(source: str) -> list[str]:
    """Return sorted list of __VERIFIER_nondet_<kind> suffixes present in C source."""
    stripped = C_TOKEN_RE.sub(
        lambda m: " " if m[0].startswith(("//", "/*")) else m[0],
        source,
    )
    found = set(re.findall(r"\b__VERIFIER_nondet_(\w+)\b", stripped))
    return sorted(k for k in found if k in NONDET_C_TYPES)


def instrument_source(source: str, counterexample: dict) -> tuple[str, dict]:
    """Instrument C source by redirecting __VERIFIER_nondet_<T>() calls to concrete wrappers.

    Returns (instrumented_c_source, applied_spec).
    """
    spec = normalize_counterexample(counterexample)
    if spec is None:
        raise ValueError("Empty or invalid counterexample specification")

    present_kinds = detect_nondet_kinds(source)
    if not present_kinds:
        raise ValueError("Program contains no recognized __VERIFIER_nondet_* calls")

    # Determine which kinds to intercept:
    # - Any kind with an explicit sequence or default value
    # - When fallback == "default", also intercept any remaining present kinds with default 0
    #   so large arrays/loops don't explode symbolically on unmentioned nondet types.
    target_kinds: list[str] = []
    for kind in present_kinds:
        if (
            kind in spec["nondet_sequences"]
            or kind in spec["default_values"]
            or spec["fallback"] == "default"
        ):
            target_kinds.append(kind)

    if not target_kinds:
        raise ValueError("Counterexample does not match any __VERIFIER_nondet_* type in program")

    # Strip comments only to safely locate declarations vs call sites without corrupting strings.
    # Actually, preserve original code outside comments by tokenizing!
    decls_spans: list[tuple[int, int]] = []
    # Find declaration spans on comment-masked copy (same length as source!)
    def _mask_comments(match):
        val = match[0]
        if val.startswith(("//", "/*")):
            return re.sub(r"[^\n]", " ", val)
        return val

    masked = C_TOKEN_RE.sub(_mask_comments, source)
    for m in NONDET_DECL_RE.finditer(masked):
        decls_spans.append((m.start(), m.end()))

    def _in_decl(pos: int) -> bool:
        return any(s <= pos < e for s, e in decls_spans)

    target_set = set(target_kinds)
    call_re = re.compile(r"\b__VERIFIER_nondet_(" + "|".join(re.escape(k) for k in target_kinds) + r")\s*\(\s*\)")

    # Replace call sites that are NOT inside declarations and NOT inside comments/strings.
    # Build protected spans (comments + strings + declarations).
    protected: list[tuple[int, int]] = list(decls_spans)
    for m in C_TOKEN_RE.finditer(source):
        protected.append((m.start(), m.end()))
    protected.sort()

    def _is_protected(pos: int) -> bool:
        for s, e in protected:
            if s > pos:
                break
            if s <= pos < e:
                return True
        return False

    replaced_calls = 0
    out_chunks: list[str] = []
    last = 0
    for m in call_re.finditer(source):
        if _is_protected(m.start()):
            continue
        kind = m.group(1)
        if kind not in target_set:
            continue
        out_chunks.append(source[last:m.start()])
        out_chunks.append(f"__cegis_nondet_{kind}()")
        last = m.end()
        replaced_calls += 1
    out_chunks.append(source[last:])
    rewritten_body = "".join(out_chunks)

    if replaced_calls == 0:
        raise ValueError("No __VERIFIER_nondet_* call sites were rewritten")

    # Build helper declarations + definitions at the top of the file.
    helper_lines = [
        "/* === CEGIS Symbiotic Probe Instrumentation (sound under-approximation) === */",
    ]
    for kind in target_kinds:
        c_type, _ = NONDET_C_TYPES[kind]
        seq = spec["nondet_sequences"].get(kind, [])
        default_val = spec["default_values"].get(kind, 0)
        use_symbolic = spec["fallback"] == "symbolic" and kind not in spec["default_values"]
        if use_symbolic:
            helper_lines.append(f"extern {c_type} __VERIFIER_nondet_{kind}(void);")
        helper_lines.append(f"static unsigned int __cegis_idx_{kind} = 0;")
        if seq:
            literals = ", ".join(_format_literal(kind, v) for v in seq)
            helper_lines.append(f"static const {c_type} __cegis_seq_{kind}[{len(seq)}] = {{ {literals} }};")
        helper_lines.append(f"static {c_type} __cegis_nondet_{kind}(void) {{")
        if seq:
            helper_lines.append(f"    if (__cegis_idx_{kind} < {len(seq)}U) {{")
            helper_lines.append(f"        return __cegis_seq_{kind}[__cegis_idx_{kind}++];")
            helper_lines.append("    }")
        if use_symbolic:
            helper_lines.append(f"    return __VERIFIER_nondet_{kind}();")
        else:
            helper_lines.append(f"    return {_format_literal(kind, default_val)};")
        helper_lines.append("}")
    helper_lines.append("/* === End CEGIS Instrumentation === */\n")

    instrumented = "\n".join(helper_lines) + rewritten_body
    applied = {
        "target_kinds": target_kinds,
        "replaced_calls": replaced_calls,
        "nondet_sequences": {k: spec["nondet_sequences"].get(k, []) for k in target_kinds},
        "default_values": {k: spec["default_values"].get(k, 0) for k in target_kinds},
        "fallback": spec["fallback"],
    }
    return instrumented, applied


def parse_symbiotic_output(text: str, timeout: bool) -> tuple[str, str, str]:
    phase = "before-instr"
    for line in text.splitlines():
        for prefix, name in PHASES.items():
            if line.startswith(prefix):
                phase = name
    results = re.findall(r"^RESULT:\s*([^\r\n]+)\s*$", text, re.M | re.I)
    value = results[-1].strip().lower() if results else ""
    if timeout:
        return "TIMEOUT", phase, value
    if value == "true":
        return "NO", phase, value
    if value in ("false", "false(unreach-call)"):
        return "YES", phase, value
    if value == "unknown":
        return "UNKNOWN", phase, value
    return "ERROR", phase, value


class SymbioticProbeRunner:
    """Runs fast Symbiotic probes via a persistent Docker container or local binary."""

    def __init__(
        self,
        project: Path,
        *,
        docker_image: str = "codex-symbiotic26:sample100",
        symbiotic_archive: Path | None = None,
        symbiotic_exec: Path | None = None,
        property_rel: str = "sv-benchmarks/c/properties/unreach-call.prp",
        wall_sec: int = 10,
    ):
        self.project = Path(project).resolve()
        self.docker_image = docker_image
        self.symbiotic_archive = Path(symbiotic_archive).resolve() if symbiotic_archive else None
        self.symbiotic_exec = Path(symbiotic_exec).resolve() if symbiotic_exec else None
        self.property_rel = property_rel
        self.wall_sec = wall_sec
        self.guard_path = Path(__file__).resolve().with_name("task_guard.py")
        self.extract_path = Path(__file__).resolve().with_name("extract_bundle.py")
        self._container: str | None = None
        self._scratch_dir: Path | None = None
        self._lock = threading.Lock()
        self._started = False

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def start(self):
        self.ensure_started()

    def _start_docker_container(self):
        container_name = f"cs224-symbiotic-probe-{uuid.uuid4().hex[:10]}"
        cmd = [
            "docker", "run", "-d", "--rm", "--init",
            "--name", container_name,
            "--platform", "linux/amd64",
            "--network", "none",
            "--user", f"{os.getuid()}:{os.getgid()}",
            "--mount", f"type=bind,src={self.project},dst=/project,readonly",
            "--mount", f"type=bind,src={self.symbiotic_archive},dst=/archive.zip,readonly",
            "--mount", f"type=bind,src={self._scratch_dir},dst=/probes",
            "--mount", f"type=bind,src={self.guard_path.parent},dst=/symbiotic_scripts,readonly",
            self.docker_image,
            "sleep", "infinity",
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        # Extract Symbiotic bundle once inside the container's /tmp/bundle
        extract_cmd = [
            "docker", "exec", container_name,
            "python3", "/symbiotic_scripts/extract_bundle.py", "/archive.zip", "/tmp/bundle",
        ]
        subprocess.run(extract_cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self._container = container_name

    def ensure_started(self):
        with self._lock:
            if self._started:
                return
            self._scratch_dir = Path(tempfile.mkdtemp(prefix="symbiotic-probes-"))
            if self.symbiotic_exec is None:
                if self.symbiotic_archive is None or not self.symbiotic_archive.is_file():
                    raise FileNotFoundError(
                        "Symbiotic archive zip is required when --symbiotic-exec is not set. "
                        "Pass --symbiotic-archive /path/to/symbiotic.zip."
                    )
                self._start_docker_container()
            self._started = True

    def close(self):
        with self._lock:
            if self._container:
                subprocess.run(
                    ["docker", "rm", "-f", self._container],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                self._container = None
            if self._scratch_dir and self._scratch_dir.exists():
                shutil.rmtree(self._scratch_dir, ignore_errors=True)
                self._scratch_dir = None
            self._started = False

    def run_probe(
        self,
        task_id: str,
        source_path: Path,
        counterexample: dict,
        *,
        wall_sec: int | None = None,
    ) -> dict:
        """Instrument source_path with counterexample and run Symbiotic fast probe."""
        self.ensure_started()
        limit = wall_sec or self.wall_sec
        started = time.monotonic()

        raw_source = source_path.read_text(encoding="utf-8", errors="replace")
        try:
            instrumented, applied = instrument_source(raw_source, counterexample)
        except ValueError as err:
            return {
                "ran": False,
                "verdict": "INVALID_CEX",
                "phase": "instrumentation",
                "tool_status": "",
                "wall_seconds": round(time.monotonic() - started, 3),
                "detail": str(err),
                "applied": None,
            }

        probe_id = f"{task_id}-{uuid.uuid4().hex[:8]}"
        probe_dir = self._scratch_dir / probe_id
        probe_dir.mkdir(parents=True, exist_ok=True)
        suffix = source_path.suffix if source_path.suffix in (".c", ".i") else ".c"
        prog_file = probe_dir / f"probe{suffix}"
        prog_file.write_text(instrumented, encoding="utf-8")
        meta_file = probe_dir / "guard.json"
        log_file = probe_dir / "console.log"

        try:
            if self.symbiotic_exec is not None:
                work_dir = probe_dir / "work"
                work_dir.mkdir(exist_ok=True)
                cmd = [
                    sys.executable, str(self.guard_path),
                    str(meta_file), str(limit),
                    str(self.symbiotic_exec),
                    "--sv-comp",
                    "--no-replay-error",
                    f"--prp={self.project / self.property_rel}",
                    "--32",
                    str(prog_file),
                ]
                env = {**os.environ, "TMPDIR": str(work_dir), "PYTHONDONTWRITEBYTECODE": "1"}
                with log_file.open("w", encoding="utf-8") as stream:
                    subprocess.run(cmd, cwd=work_dir, env=env, stdout=stream, stderr=subprocess.STDOUT, check=True)
            else:
                container_probe = f"/probes/{probe_id}"
                container_work = f"/tmp/work-{probe_id}"
                shell_cmd = (
                    f"mkdir -p {container_work} && "
                    f"cd {container_work} && "
                    f"TMPDIR={container_work} PYTHONDONTWRITEBYTECODE=1 "
                    f"python3 /symbiotic_scripts/task_guard.py "
                    f"{container_probe}/guard.json {limit} "
                    f"/tmp/bundle/symbiotic/bin/symbiotic "
                    f"--sv-comp --no-replay-error --prp=/project/{self.property_rel} --32 "
                    f"{container_probe}/probe{suffix}; "
                    f"rc=$?; rm -rf {container_work}; exit $rc"
                )
                with log_file.open("w", encoding="utf-8") as stream:
                    subprocess.run(
                        ["docker", "exec", self._container, "sh", "-c", shell_cmd],
                        stdout=stream,
                        stderr=subprocess.STDOUT,
                        check=False,
                    )

            text = log_file.read_text(encoding="utf-8", errors="replace") if log_file.exists() else ""
            if meta_file.exists():
                measured = json.loads(meta_file.read_text(encoding="utf-8"))
                timeout = bool(measured.get("timeout"))
                elapsed = float(measured.get("elapsed", round(time.monotonic() - started, 3)))
                return_code = measured.get("return_code")
            else:
                timeout = False
                elapsed = round(time.monotonic() - started, 3)
                return_code = -1

            verdict, phase, tool_status = parse_symbiotic_output(text, timeout)
            # Extract concise diagnostic tail for LLM feedback
            tail_lines = [
                line.strip()
                for line in text.splitlines()
                if any(
                    tok in line
                    for tok in ("RESULT:", "KLEE: done:", "ERROR:", "error:", "ASSERTION", "abort", "No reachable slicing")
                )
            ][-6:]
            return {
                "ran": True,
                "verdict": verdict,
                "phase": phase,
                "tool_status": tool_status,
                "return_code": return_code,
                "wall_seconds": elapsed,
                "applied": applied,
                "detail": " | ".join(tail_lines) if tail_lines else f"Symbiotic ended with {verdict} in phase {phase}.",
            }
        finally:
            shutil.rmtree(probe_dir, ignore_errors=True)
