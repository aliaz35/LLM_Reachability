"""Symbiotic-in-the-Loop Multi-turn CEGIS runner (Phase 1).

Protocol (up to 3 LLM rounds with Early Stopping):
  Step 0: Authoritative routing — accept determinate Symbiotic static verdicts
          (YES / NO) directly with 0 LLM rounds.
  Round 1: Initial hypothesis + structured artifact (loop invariant if NO,
           concrete __VERIFIER_nondet_* counterexample if YES) -> Symbiotic fast probe.
  Round 2:
    - Branch A (R1 YES, probe unconfirmed): feed back exact Symbiotic probe
      result; ask LLM to refine counterexample (re-probed) or revise to NO.
    - Branch B (R1 NO/UNKNOWN): force Falsifier role to attack R1's invariant
      and construct a concrete counterexample -> Symbiotic fast probe.
  Round 3: Convergence Judge combining R1, R2, and all probe feedback into
           final {"answer": "YES"|"NO"|"UNKNOWN", "reason": "..."}.
"""

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
import csv
import getpass
import importlib.util
import json
import os
from pathlib import Path
import random
import time


SYSTEM_PROMPT = """You are an expert formal verification analyst working on SV-COMP ILP32 C array reachability tasks (unreach-call).
Starting at main, determine whether there exists a feasible execution that calls reach_error().
Treat every __VERIFIER_nondet_*() call as returning an arbitrary value of its declared ILP32 C type.
Assume_abort_if_not(cond) aborts silently when cond is false (those executions do NOT reach reach_error).

Important context on Symbiotic:
- Symbiotic is a high-precision symbolic execution / KLEE-based verifier.
- For this task, Symbiotic's full 60-second run was inconclusive (TIMEOUT or ERROR) due to state-space explosion or large arrays; that does NOT imply YES or NO.
- Whenever you propose a concrete counterexample (values for __VERIFIER_nondet_* calls), we can run a fast Symbiotic verification probe (sound under-approximation) on your concrete inputs.
- If the fast Symbiotic probe returns YES, reach_error() is 100% confirmed reachable.
- If the fast Symbiotic probe returns NO or TIMEOUT, that ONLY means your specific concrete inputs did not trigger reach_error() (e.g., an assume aborted or the assertion held on those inputs); it does NOT prove the original program is safe.

Always respond with a single valid JSON object following the exact schema requested for the current round."""


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _format_nondet_hint(nondet_kinds: list[str]) -> str:
    if not nondet_kinds:
        return "None detected."
    return ", ".join(f"__VERIFIER_nondet_{k}()" for k in nondet_kinds)


def _build_round1_user(code: str, static_row: dict, nondet_kinds: list[str]) -> str:
    return (
        "C program (sanitized, ILP32):\n"
        f"{code}\n\n"
        "Symbiotic 60s static run status:\n"
        f"- Verdict: {static_row['answer']}\n"
        f"- Last phase: {static_row.get('phase', 'unknown')}\n"
        f"- Tool status: {static_row.get('tool_status') or 'none'}\n"
        f"- Detected nondeterministic inputs: {_format_nondet_hint(nondet_kinds)}\n\n"
        "=== ROUND 1: Initial Analysis & Structured Hypothesis ===\n"
        "Carefully trace the program logic, array bounds, loop invariants, and any edge cases or bugs.\n"
        "Return a JSON object with EXACTLY these keys:\n"
        "{\n"
        '  "stance": "YES" | "NO" | "UNKNOWN",\n'
        '  "reason": "concise technical explanation",\n'
        '  "invariant_or_proof": "if stance is NO, state the loop invariant / safety proof; else empty string",\n'
        '  "counterexample": {\n'
        '    "nondet_sequences": {"__VERIFIER_nondet_<type>": [<int>, ...]},\n'
        '    "default_values": {"__VERIFIER_nondet_<type>": <int>},\n'
        '    "fallback": "default" | "symbolic"\n'
        "  }\n"
        "}\n"
        "Rules for counterexample:\n"
        "- Required if stance is YES (set to {} if stance is NO/UNKNOWN).\n"
        "- List the exact sequence of integer values returned by each __VERIFIER_nondet_<type>() in call order (keep each list SHORT, at most 16 integers!).\n"
        "- For large fixed-size arrays (e.g. size 100000), specify ONLY the first few differing values in nondet_sequences and set fallback to \"default\" (with default_values, e.g. 0) so Symbiotic checks the concrete trace quickly.\n"
        "- Make sure every value satisfies all assume_abort_if_not(...) conditions!"
    )


def _format_probe_feedback(probe_res: dict | None) -> str:
    if probe_res is None:
        return "No Symbiotic fast probe was executed (no valid concrete counterexample was provided)."
    if not probe_res.get("ran"):
        return f"Symbiotic fast probe could not run ({probe_res.get('verdict')}): {probe_res.get('detail')}"
    return (
        f"Symbiotic fast probe result on your concrete inputs:\n"
        f"- Verdict: {probe_res['verdict']} (tool_status={probe_res.get('tool_status') or 'none'}, "
        f"phase={probe_res.get('phase')}, time={probe_res.get('wall_seconds')}s)\n"
        f"- Applied inputs: {json.dumps(probe_res.get('applied'))}\n"
        f"- Details: {probe_res.get('detail')}"
    )


def _build_round2_branch_a(probe_res: dict | None, nondet_kinds: list[str]) -> str:
    return (
        "=== ROUND 2 (Branch A: Counterexample Refinement) ===\n"
        f"{_format_probe_feedback(probe_res)}\n\n"
        "Your Round 1 counterexample did NOT produce a confirmed reach_error() call in Symbiotic.\n"
        "Check carefully:\n"
        "1. Did an assume_abort_if_not(...) abort early on your inputs?\n"
        "2. Did you miss the exact call order of " + _format_nondet_hint(nondet_kinds) + "?\n"
        "3. Or is the program actually safe (NO)?\n\n"
        "Return a JSON object with EXACTLY these keys:\n"
        "{\n"
        '  "stance": "YES" | "NO" | "UNKNOWN",\n'
        '  "reason": "what went wrong in Round 1 and your revised conclusion",\n'
        '  "invariant_or_proof": "if revising to NO, state the safety proof / invariant; else empty string",\n'
        '  "counterexample": {\n'
        '    "nondet_sequences": {"__VERIFIER_nondet_<type>": [<int>, ...]},\n'
        '    "default_values": {"__VERIFIER_nondet_<type>": <int>},\n'
        '    "fallback": "default" | "symbolic"\n'
        "  }\n"
        "}"
    )


def _build_round2_branch_b(nondet_kinds: list[str]) -> str:
    return (
        "=== ROUND 2 (Branch B: Falsifier / Adversarial Audit) ===\n"
        "Switch strictly into an adversarial FALSIFIER role. Do NOT blindly trust Round 1's invariant or safety claim.\n"
        "Scrutinize the code line by line for ANY concrete execution that reaches reach_error():\n"
        "- Special-case branches or magic constants (e.g. index == 42, boundary indices)\n"
        "- Off-by-one errors, wrong array copied/overwritten, or mirror-index mismatch (N-1-i vs N-i)\n"
        "- Small/edge sizes (N=0, N=1, N=2, negative values) or uninitialized array entries\n"
        "- ILP32 32-bit signed integer overflow / wraparound\n"
        "- Nondeterministic loop termination or branch choices (" + _format_nondet_hint(nondet_kinds) + ")\n\n"
        "If you find ANY plausible way to violate the assertion, construct a concrete counterexample so we can test it with Symbiotic.\n"
        "Return a JSON object with EXACTLY these keys:\n"
        "{\n"
        '  "found_flaw": true | false,\n'
        '  "critique": "specific bug/flaw you found, or why Round 1\'s invariant survives adversarial testing",\n'
        '  "counterexample": {\n'
        '    "nondet_sequences": {"__VERIFIER_nondet_<type>": [<int>, ...]},\n'
        '    "default_values": {"__VERIFIER_nondet_<type>": <int>},\n'
        '    "fallback": "default" | "symbolic"\n'
        "  }\n"
        "}\n"
        "Set counterexample to {} only if you truly cannot find any flaw."
    )


def _build_round3_judge(probe_res_r2: dict | None) -> str:
    probe_note = (
        f"Round 2 Symbiotic fast probe feedback:\n{_format_probe_feedback(probe_res_r2)}\n\n"
        if probe_res_r2 is not None
        else "No Round 2 counterexample was confirmed by Symbiotic.\n\n"
    )
    return (
        "=== ROUND 3 (Final Convergence Judge) ===\n"
        f"{probe_note}"
        "Review Round 1, Round 2, and all Symbiotic probe feedback above.\n"
        "Note: A failed probe on specific inputs does not alone prove NO, but if no valid counterexample "
        "could be triggered and the safety invariant holds, answer NO. If a real bug clearly exists even "
        "though the probe timed out or needed a larger/different input, you may still answer YES. "
        "Answer UNKNOWN only if genuinely undecidable.\n"
        "Return a JSON object with EXACTLY these keys:\n"
        '{"answer": "YES" | "NO" | "UNKNOWN", "reason": "one or two concise sentences justifying the final verdict"}'
    )


def _normalize_stance(value) -> str:
    s = str(value or "").strip().upper()
    return s if s in ("YES", "NO", "UNKNOWN") else "UNKNOWN"


def solve_task(
    task: dict,
    static_row: dict,
    source_path: Path,
    sanitized_code: str,
    key: str,
    client_mod,
    probe_mod,
    probe_runner,
    *,
    max_tokens: int = 2048,
    probe_timeout: int = 10,
) -> dict:
    started = time.monotonic()
    task_id = task["id"]

    # Step 0: Authoritative routing for determinate Symbiotic static verdicts
    static_ans = static_row["answer"]
    if static_ans in ("YES", "NO"):
        return {
            "id": task_id,
            "task": task["task"],
            "arm": "symbiotic_multiturn",
            "answer": static_ans,
            "reason": f"Authoritative Symbiotic 60s static verdict ({static_row.get('tool_status') or static_ans}).",
            "rounds": 0,
            "early_stop": "symbiotic_static",
            "probe_calls": 0,
            "probe_seconds": 0.0,
            "probe_confirmed": False,
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            "seconds": round(time.monotonic() - started, 3),
            "trace": [],
            "probes": [],
        }

    raw_source = source_path.read_text(encoding="utf-8", errors="replace")
    nondet_kinds = probe_mod.detect_nondet_kinds(raw_source)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": _build_round1_user(sanitized_code, static_row, nondet_kinds)},
    ]
    trace: list[dict] = []
    probes: list[dict] = []
    probe_seconds = 0.0

    # --- Round 1 ---
    r1 = client_mod.chat_json(key, messages, max_tokens=max_tokens)
    trace.append({"round": 1, "role": "analyst", **r1})
    if not r1["ok"]:
        return {
            "id": task_id,
            "task": task["task"],
            "arm": "symbiotic_multiturn",
            "answer": None,
            "reason": f"Round 1 API failure: {', '.join(r1['failures'])}",
            "rounds": 1,
            "early_stop": "api_failure",
            "probe_calls": 0,
            "probe_seconds": 0.0,
            "probe_confirmed": False,
            "usage": client_mod.sum_usage(trace),
            "seconds": round(time.monotonic() - started, 3),
            "trace": trace,
            "probes": probes,
        }

    messages.append({"role": "assistant", "content": r1["raw"]})
    r1_parsed = r1["parsed"]
    r1_stance = _normalize_stance(r1_parsed.get("stance") or r1_parsed.get("answer"))
    r1_cex = probe_mod.normalize_counterexample(r1_parsed.get("counterexample"))

    probe_r1 = None
    if r1_stance == "YES" and r1_cex is not None:
        probe_r1 = probe_runner.run_probe(task_id, source_path, r1_cex, wall_sec=probe_timeout)
        probe_r1["round"] = 1
        probes.append(probe_r1)
        probe_seconds += float(probe_r1.get("wall_seconds") or 0.0)
        if probe_r1["verdict"] == "YES":
            return {
                "id": task_id,
                "task": task["task"],
                "arm": "symbiotic_multiturn",
                "answer": "YES",
                "reason": f"Round 1 counterexample confirmed reachable by Symbiotic fast probe ({probe_r1['wall_seconds']}s): {r1_parsed.get('reason', '')}",
                "rounds": 1,
                "early_stop": "round1_probe_confirmed",
                "probe_calls": len(probes),
                "probe_seconds": round(probe_seconds, 3),
                "probe_confirmed": True,
                "usage": client_mod.sum_usage(trace),
                "seconds": round(time.monotonic() - started, 3),
                "trace": trace,
                "probes": probes,
            }

    # --- Round 2 ---
    if r1_stance == "YES":
        branch = "branch_a_refine"
        r2_prompt = _build_round2_branch_a(probe_r1, nondet_kinds)
    else:
        branch = "branch_b_falsify"
        r2_prompt = _build_round2_branch_b(nondet_kinds)

    messages.append({"role": "user", "content": r2_prompt})
    r2 = client_mod.chat_json(key, messages, max_tokens=max_tokens)
    trace.append({"round": 2, "role": branch, **r2})
    if not r2["ok"]:
        return {
            "id": task_id,
            "task": task["task"],
            "arm": "symbiotic_multiturn",
            "answer": None,
            "reason": f"Round 2 API failure: {', '.join(r2['failures'])}",
            "rounds": 2,
            "early_stop": "api_failure",
            "probe_calls": len(probes),
            "probe_seconds": round(probe_seconds, 3),
            "probe_confirmed": False,
            "usage": client_mod.sum_usage(trace),
            "seconds": round(time.monotonic() - started, 3),
            "trace": trace,
            "probes": probes,
        }

    messages.append({"role": "assistant", "content": r2["raw"]})
    r2_parsed = r2["parsed"]
    r2_cex = probe_mod.normalize_counterexample(r2_parsed.get("counterexample"))

    probe_r2 = None
    if r2_cex is not None:
        # Avoid re-running the exact same counterexample as Round 1
        if probe_r1 is None or r2_cex != r1_cex:
            probe_r2 = probe_runner.run_probe(task_id, source_path, r2_cex, wall_sec=probe_timeout)
            probe_r2["round"] = 2
            probes.append(probe_r2)
            probe_seconds += float(probe_r2.get("wall_seconds") or 0.0)
            if probe_r2["verdict"] == "YES":
                stop_tag = "round2_probe_confirmed" if branch == "branch_a_refine" else "round2_falsifier_confirmed"
                detail = r2_parsed.get("reason") or r2_parsed.get("critique") or ""
                return {
                    "id": task_id,
                    "task": task["task"],
                    "arm": "symbiotic_multiturn",
                    "answer": "YES",
                    "reason": f"Round 2 ({branch}) counterexample confirmed reachable by Symbiotic fast probe ({probe_r2['wall_seconds']}s): {detail}",
                    "rounds": 2,
                    "early_stop": stop_tag,
                    "probe_calls": len(probes),
                    "probe_seconds": round(probe_seconds, 3),
                    "probe_confirmed": True,
                    "usage": client_mod.sum_usage(trace),
                    "seconds": round(time.monotonic() - started, 3),
                    "trace": trace,
                    "probes": probes,
                }

    # --- Round 3 (Convergence Judge) ---
    messages.append({"role": "user", "content": _build_round3_judge(probe_r2)})
    r3 = client_mod.chat_json(key, messages, max_tokens=max_tokens)
    trace.append({"round": 3, "role": "judge", **r3})
    if not r3["ok"]:
        return {
            "id": task_id,
            "task": task["task"],
            "arm": "symbiotic_multiturn",
            "answer": None,
            "reason": f"Round 3 API failure: {', '.join(r3['failures'])}",
            "rounds": 3,
            "early_stop": "api_failure",
            "probe_calls": len(probes),
            "probe_seconds": round(probe_seconds, 3),
            "probe_confirmed": False,
            "usage": client_mod.sum_usage(trace),
            "seconds": round(time.monotonic() - started, 3),
            "trace": trace,
            "probes": probes,
        }

    r3_parsed = r3["parsed"]
    final_ans = _normalize_stance(r3_parsed.get("answer") or r3_parsed.get("stance"))
    final_reason = str(r3_parsed.get("reason") or "").replace(key, "[redacted]")
    return {
        "id": task_id,
        "task": task["task"],
        "arm": "symbiotic_multiturn",
        "answer": final_ans,
        "reason": final_reason,
        "rounds": 3,
        "early_stop": "round3_judge",
        "probe_calls": len(probes),
        "probe_seconds": round(probe_seconds, 3),
        "probe_confirmed": False,
        "usage": client_mod.sum_usage(trace),
        "seconds": round(time.monotonic() - started, 3),
        "trace": trace,
        "probes": probes,
    }


def load_static_results(path: Path) -> dict[str, dict]:
    with path.open(newline="", encoding="utf-8") as stream:
        return {row["task"]: row for row in csv.DictReader(stream)}


async def run_batch(args, key, items, done, client_mod, probe_mod, probe_runner):
    remaining = [item for item in items if item[0]["id"] not in done]
    random.Random(client_mod.SEED).shuffle(remaining)
    if not remaining:
        return
    total = len(items)
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=args.concurrency))
    queue: asyncio.Queue = asyncio.Queue()
    for item in remaining:
        queue.put_nowait(item)

    count = len(done)
    log_path = args.output / "responses.jsonl"
    with log_path.open("a", encoding="utf-8") as stream:
        async def handle(item):
            nonlocal count
            task, static_row, source_path, sanitized_code = item
            result = await asyncio.to_thread(
                solve_task,
                task, static_row, source_path, sanitized_code,
                key, client_mod, probe_mod, probe_runner,
                max_tokens=args.max_tokens,
                probe_timeout=args.probe_timeout,
            )
            stream.write(json.dumps(result, ensure_ascii=False) + "\n")
            stream.flush()
            count += 1
            print(
                f"{count}/{total} {result['id']} ans={result['answer']} "
                f"(exp={task['expected']}) rounds={result['rounds']} "
                f"stop={result['early_stop']} probes={result['probe_calls']} "
                f"{result['seconds']}s",
                flush=True,
            )
            return result

        async def worker():
            while not queue.empty():
                item = queue.get_nowait()
                await handle(item)

        await asyncio.gather(*(worker() for _ in range(min(args.concurrency, queue.qsize()))))


def main():
    base = Path(__file__).resolve().parent
    default_project = base.parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=default_project)
    parser.add_argument(
        "--source-root", type=Path, default=None,
        help="Directory containing sv-benchmarks/ (defaults to --project)",
    )
    parser.add_argument("--dataset", type=str, default="sample100.set")
    parser.add_argument("--static-results", type=Path, default=base / "static/results.csv")
    parser.add_argument("--output", type=Path, default=base / "multiturn")
    parser.add_argument("--ids", nargs="+", default=None, help="Optional subset of task IDs to run")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--max-tokens", type=int, default=2048)
    parser.add_argument("--probe-timeout", type=int, default=10)
    parser.add_argument("--docker-image", type=str, default="codex-symbiotic26:sample100")
    parser.add_argument("--symbiotic-archive", type=Path, default=None)
    parser.add_argument("--symbiotic-exec", type=Path, default=None)
    args = parser.parse_args()

    if args.concurrency < 1 or args.probe_timeout < 1:
        parser.error("--concurrency and --probe-timeout must be positive")

    source_root = args.source_root or args.project
    tasks_mod = _load_module("project_tasks", args.project / "tasks.py")
    client_mod = _load_module("llm_client", args.project / "llm/client.py")
    probe_mod = _load_module("symbiotic_probe", base / "probe.py")
    client_mod.load_dotenv(args.project, source_root)

    dataset_tasks = tasks_mod.load_dataset(args.project, args.dataset, verify_hash=False)
    if args.ids is not None:
        wanted = set(args.ids)
        dataset_tasks = [t for t in dataset_tasks if t["id"] in wanted]
        if not dataset_tasks:
            parser.error("No matching task IDs found in dataset")

    static_map = load_static_results(args.static_results)
    items = []
    for task in dataset_tasks:
        static_row = static_map.get(task["task"])
        if static_row is None:
            raise ValueError(f"Missing Symbiotic static result for {task['id']} ({task['task']})")
        source_path = source_root / task["input_file"]
        if not source_path.is_file():
            raise FileNotFoundError(f"Source file not found: {source_path} (use --source-root if needed)")
        sanitized = client_mod.sanitize_source(source_path.read_text(encoding="utf-8"))
        items.append((task, static_row, source_path, sanitized))

    args.output.mkdir(parents=True, exist_ok=True)
    log_path = args.output / "responses.jsonl"
    done = set()
    if log_path.exists():
        for line in log_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("answer") is not None:
                done.add(row["id"])

    metadata = {
        "arm": "symbiotic_multiturn",
        "api": client_mod.get_api_url(),
        "model": client_mod.get_model(),
        "model_release": client_mod.MODEL_RELEASE,
        "dataset": args.dataset,
        "ids": args.ids,
        "thinking": "disabled",
        "temperature": 0,
        "max_tokens": args.max_tokens,
        "probe_timeout": args.probe_timeout,
        "concurrency": args.concurrency,
        "ordering_seed": client_mod.SEED,
        "n_tasks": len(items),
    }
    (args.output / "run.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")

    remaining = [item for item in items if item[0]["id"] not in done]
    if not remaining:
        print(f"All {len(items)} tasks are already present in {log_path}.")
        return

    needs_llm = any(item[1]["answer"] not in ("YES", "NO") for item in remaining)
    key = ""
    if needs_llm:
        key = (os.environ.get("DEEPSEEK_API_KEY") or getpass.getpass("DeepSeek API key: ")).strip()

    probe_runner = probe_mod.SymbioticProbeRunner(
        source_root,
        docker_image=args.docker_image,
        symbiotic_archive=args.symbiotic_archive,
        symbiotic_exec=args.symbiotic_exec,
        wall_sec=args.probe_timeout,
    )
    try:
        asyncio.run(run_batch(args, key, items, done, client_mod, probe_mod, probe_runner))
    except client_mod.ServiceError as error:
        parser.exit(1, f"{error}\n")
    finally:
        probe_runner.close()


if __name__ == "__main__":
    main()
