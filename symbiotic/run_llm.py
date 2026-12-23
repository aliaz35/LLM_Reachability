"""Reuse the DeepSeek client with single-turn Symbiotic diagnostic notes."""

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
import getpass
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import random


SYMBIOTIC_SYSTEM_OLD = """You are analyzing a C program under SV-COMP ILP32 unreach-call semantics.
Starting at main, decide whether there exists a feasible execution that calls reach_error.
Treat verifier nondeterministic functions as returning arbitrary values of their declared type.
If Symbiotic notes are supplied, use them as fallible evidence and check whether their abstract paths are feasible.
Return a JSON object with exactly "answer" and "reason". Answer "YES" for reachable, "NO" for unreachable,
or "UNKNOWN" if you cannot decide. Give one short sentence identifying the relevant code or condition.
Example JSON format: {"answer":"UNKNOWN","reason":"The loop invariant could not be established."}"""

SYMBIOTIC_SYSTEM_NEW = """You are analyzing a C program under SV-COMP ILP32 unreach-call semantics.
Starting at main, decide whether there exists a feasible execution that calls reach_error.
Treat verifier nondeterministic functions as returning arbitrary values of their declared type.
If Symbiotic diagnostic notes are supplied, treat concrete verdicts and violation witness waypoints from Symbiotic as high-precision symbolic execution results, and analyze the source carefully when Symbiotic is inconclusive.
Return a JSON object with exactly "answer" and "reason". Answer "YES" for reachable, "NO" for unreachable,
or "UNKNOWN" if you cannot decide. Give one short sentence identifying the relevant code or condition.
Example JSON format: {"answer":"UNKNOWN","reason":"The loop invariant could not be established."}"""

SYMBIOTIC_SYSTEM = SYMBIOTIC_SYSTEM_NEW
PROMPT_VARIANTS = {
    "old": SYMBIOTIC_SYSTEM_OLD,
    "new": SYMBIOTIC_SYSTEM_NEW,
}


def load_client(project):
    spec = importlib.util.spec_from_file_location("course_deepseek", project / "llm/run.py")
    client = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    return client


def _load_cases_with_root(project, source_root, client, dataset):
    tasks_mod = client._load_tasks_module(project)
    rows = tasks_mod.load_dataset(Path(project), dataset, verify_hash=False)
    cases = []
    for row in rows:
        src = Path(source_root) / row["input_file"]
        if not src.is_file():
            raise FileNotFoundError(f"Input source not found: {src}")
        raw_bytes = src.read_bytes()
        digest = hashlib.sha256(raw_bytes).hexdigest()
        if row.get("input_sha256") and digest != row["input_sha256"]:
            raise ValueError(f"Input hash mismatch for {row['task']}: {src}")
        code = client.sanitize_source(raw_bytes.decode("utf-8"))
        cases.append((row["id"], code, None))
    return cases


def prepare(project, prompts, client, dataset="sample100.set", concurrency=8, *, prompt_variant="new", source_root=None):
    notes = {}
    for line in prompts.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if set(row) != {"id", "symbiotic_notes"} or row["id"] in notes:
            raise ValueError("Invalid Symbiotic prompt file")
        notes[row["id"]] = row["symbiotic_notes"]
    root_for_src = Path(source_root) if source_root is not None else Path(project)
    cases = _load_cases_with_root(project, root_for_src, client, dataset)
    if len(notes) != len(cases) or set(notes) != {case[0] for case in cases}:
        raise ValueError("Expected exactly one note per task")
    new_cases = [(task, code, notes[task]) for task, code, _ in cases]
    variants = ("old", "new") if prompt_variant == "interleaved" else (prompt_variant,)
    metadata = {
        "api": client.API,
        "model": client.MODEL,
        "model_release": "DeepSeek-V4.1-Flash-1017",
        "dataset": dataset,
        "thinking": "disabled",
        "temperature": 0,
        "max_tokens": 384,
        "concurrency": concurrency,
        "ordering_seed": client.SEED,
        "prompt_variant": prompt_variant,
        "system_prompt": PROMPT_VARIANTS[prompt_variant] if prompt_variant in PROMPT_VARIANTS else None,
        "system_prompts": {v: PROMPT_VARIANTS[v] for v in variants},
        "diagnostic_heading": "Symbiotic diagnostic notes",
        "cases": {
            task: {
                "code_sha256": hashlib.sha256(code.encode()).hexdigest(),
                "symbiotic_notes_sha256": hashlib.sha256(notes[task].encode()).hexdigest(),
            }
            for task, code, _ in cases
        },
    }
    return new_cases, metadata


async def run(client, key, cases, config, output, existing):
    variants = ("old", "new") if config["prompt_variant"] == "interleaved" else (config["prompt_variant"],)
    shuffled_cases = list(cases)
    random.Random(config["ordering_seed"]).shuffle(shuffled_cases)
    work_items = []
    for idx, case in enumerate(shuffled_cases):
        order = variants if (len(variants) == 1 or idx % 2 == 0) else tuple(reversed(variants))
        for v in order:
            if (case[0], v) not in existing:
                work_items.append((case, v))
    if not work_items:
        return
    total = len(cases) * len(variants)
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=config["concurrency"]))
    queue = asyncio.Queue()
    for item in work_items:
        queue.put_nowait(item)
    count = len(existing)
    with (output / "responses.jsonl").open("a", encoding="utf-8") as stream:
        async def send(item):
            nonlocal count
            case, variant = item
            arm_name = "symbiotic_llm" if config["prompt_variant"] != "interleaved" else f"symbiotic_llm_{variant}"
            sys_prompt = config["system_prompts"][variant]
            result = await asyncio.to_thread(
                client.predict, key, case, arm_name,
                system_prompt=sys_prompt, heading=config["diagnostic_heading"],
            )
            result["prompt_variant"] = variant
            result["code_sha256"] = config["cases"][case[0]]["code_sha256"]
            result["symbiotic_notes_sha256"] = config["cases"][case[0]]["symbiotic_notes_sha256"]
            stream.write(json.dumps(result, ensure_ascii=False) + "\n")
            stream.flush()
            count += 1
            print(f"{count}/{total} {result['id']} [{variant}] {result['answer']}", flush=True)
            return result

        if not existing:
            first = await send(queue.get_nowait())
            if first["answer"] is None:
                raise client.ServiceError(f"Preflight failed ({', '.join(first['failures'])})")

        async def worker():
            while not queue.empty():
                await send(queue.get_nowait())

        await asyncio.gather(*(worker() for _ in range(min(config["concurrency"], queue.qsize()))))


def main():
    base = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=base.parent)
    parser.add_argument("--source-root", type=Path, default=None, help="Root containing sv-benchmarks/ (defaults to --project)")
    parser.add_argument("--dataset", type=str, default="sample100.set")
    parser.add_argument("--prompts", type=Path, default=base / "prompts.jsonl")
    parser.add_argument("--output", type=Path, default=base / "llm")
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument(
        "--prompt-variant",
        choices=("new", "old", "interleaved"),
        default="new",
        help="System prompt variant: 'new' (high-precision), 'old' (fallible), or 'interleaved' (P1-B both in same batch)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Verify prompts/hashes and print plan without calling API")
    args = parser.parse_args()
    client = load_client(args.project)
    client._load_client_module(args.project).load_dotenv(args.project, args.source_root)
    cases, metadata = prepare(
        args.project,
        args.prompts,
        client,
        args.dataset,
        args.concurrency,
        prompt_variant=args.prompt_variant,
        source_root=args.source_root,
    )
    if args.dry_run:
        old_lines = SYMBIOTIC_SYSTEM_OLD.splitlines()
        new_lines = SYMBIOTIC_SYSTEM_NEW.splitlines()
        diffs = [(i + 1, a, b) for i, (a, b) in enumerate(zip(old_lines, new_lines)) if a != b]
        print(f"DRY RUN OK: dataset={args.dataset}, cases={len(cases)}, variant={args.prompt_variant}, line_diffs={len(diffs)}")
        for ln, a, b in diffs:
            print(f"  line {ln} OLD: {a}")
            print(f"  line {ln} NEW: {b}")
        return
    args.output.mkdir(parents=True, exist_ok=True)
    config = args.output / "run.json"
    if config.exists() and json.loads(config.read_text(encoding="utf-8")) != metadata:
        raise ValueError("The existing run has different inputs or settings")
    config.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    log = args.output / "responses.jsonl"
    existing = set()
    if log.exists():
        for line in log.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if r.get("answer") is not None:
                v = r.get("prompt_variant") or ("new" if args.prompt_variant == "new" else args.prompt_variant)
                existing.add((r["id"], v))
    variants = ("old", "new") if args.prompt_variant == "interleaved" else (args.prompt_variant,)
    if len(existing) == len(cases) * len(variants):
        print(f"All {len(existing)} predictions are already present.")
        return
    key = os.environ.get("DEEPSEEK_API_KEY") or getpass.getpass("DeepSeek API key: ")
    try:
        asyncio.run(run(client, key.strip(), cases, metadata, args.output, existing))
    except client.ServiceError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
