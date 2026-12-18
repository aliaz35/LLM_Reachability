"""Pure DeepSeek Multi-turn Debate control runner (Phase 2, no Symbiotic feedback).

Protocol (3 rounds, no external verifier):
  Round 1 (Prover / Initial Analyst): initial stance + invariant/proof or concrete trace.
  Round 2 (Falsifier / Critic): adversarially challenge Round 1's conclusion.
  Round 3 (Judge): synthesize R1 and R2 into final {"answer": "YES"|"NO"|"UNKNOWN", "reason": "..."}.
"""

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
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
Always respond with a single valid JSON object following the exact schema requested for the current round."""


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _build_round1(code: str) -> str:
    return (
        "C program (sanitized, ILP32):\n"
        f"{code}\n\n"
        "=== ROUND 1 (Prover / Initial Analyst) ===\n"
        "Carefully analyze the program's control flow, array operations, loop invariants, and edge cases.\n"
        "Return a JSON object with EXACTLY these keys:\n"
        "{\n"
        '  "stance": "YES" | "NO" | "UNKNOWN",\n'
        '  "reason": "concise technical explanation",\n'
        '  "invariant_or_proof": "if stance is NO, state the loop invariant / safety proof; else empty string",\n'
        '  "counterexample_trace": "if stance is YES, give concrete nondet input values and trace to reach_error; else empty string"\n'
        "}"
    )


def _build_round2(r1_stance: str) -> str:
    if r1_stance == "YES":
        focus = (
            "Round 1 claimed YES (reachable). Switch into an adversarial SKEPTIC role: verify step by step "
            "whether Round 1's counterexample actually satisfies every assume_abort_if_not(...) condition, "
            "follows the exact loop/array semantics under ILP32, and truly triggers reach_error(). "
            "If Round 1's trace is infeasible, explain why and give a safety invariant."
        )
    else:
        focus = (
            "Round 1 claimed NO/UNKNOWN. Switch into an adversarial FALSIFIER role: scrutinize the code "
            "line by line for ANY concrete execution that violates the assertion and reaches reach_error() — "
            "check special-case branches, off-by-one bounds, wrong array copied/overwritten, mirror-index "
            "mismatches, small/edge sizes (N=0, 1, 2), uninitialized elements, and ILP32 integer overflow."
        )
    return (
        "=== ROUND 2 (Falsifier / Adversarial Critic) ===\n"
        f"{focus}\n\n"
        "Return a JSON object with EXACTLY these keys:\n"
        "{\n"
        '  "found_flaw": true | false,\n'
        '  "critique": "specific flaw in Round 1\'s reasoning, or why Round 1\'s analysis holds",\n'
        '  "alternative_stance": "YES" | "NO" | "UNKNOWN",\n'
        '  "evidence": "concrete counterexample trace if YES, or invariant/refutation if NO"\n'
        "}"
    )


def _build_round3() -> str:
    return (
        "=== ROUND 3 (Final Judge) ===\n"
        "Weigh Round 1's initial analysis against Round 2's adversarial critique objectively.\n"
        "Decide whether a feasible execution calling reach_error() exists.\n"
        "Return a JSON object with EXACTLY these keys:\n"
        '{"answer": "YES" | "NO" | "UNKNOWN", "reason": "one or two concise sentences justifying the final verdict"}'
    )


def _normalize_stance(value) -> str:
    s = str(value or "").strip().upper()
    return s if s in ("YES", "NO", "UNKNOWN") else "UNKNOWN"


def solve_task(task: dict, sanitized_code: str, key: str, client_mod, *, max_tokens: int = 2048) -> dict:
    started = time.monotonic()
    task_id = task["id"]
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": _build_round1(sanitized_code)},
    ]
    trace: list[dict] = []

    # Round 1
    r1 = client_mod.chat_json(key, messages, max_tokens=max_tokens)
    trace.append({"round": 1, "role": "prover", **r1})
    if not r1["ok"]:
        return {
            "id": task_id,
            "task": task["task"],
            "arm": "llm_multiturn",
            "answer": None,
            "reason": f"Round 1 API failure: {', '.join(r1['failures'])}",
            "rounds": 1,
            "usage": client_mod.sum_usage(trace),
            "seconds": round(time.monotonic() - started, 3),
            "trace": trace,
        }
    messages.append({"role": "assistant", "content": r1["raw"]})
    r1_stance = _normalize_stance(r1["parsed"].get("stance") or r1["parsed"].get("answer"))

    # Round 2
    messages.append({"role": "user", "content": _build_round2(r1_stance)})
    r2 = client_mod.chat_json(key, messages, max_tokens=max_tokens)
    trace.append({"round": 2, "role": "falsifier", **r2})
    if not r2["ok"]:
        return {
            "id": task_id,
            "task": task["task"],
            "arm": "llm_multiturn",
            "answer": None,
            "reason": f"Round 2 API failure: {', '.join(r2['failures'])}",
            "rounds": 2,
            "usage": client_mod.sum_usage(trace),
            "seconds": round(time.monotonic() - started, 3),
            "trace": trace,
        }
    messages.append({"role": "assistant", "content": r2["raw"]})

    # Round 3
    messages.append({"role": "user", "content": _build_round3()})
    r3 = client_mod.chat_json(key, messages, max_tokens=max_tokens)
    trace.append({"round": 3, "role": "judge", **r3})
    if not r3["ok"]:
        return {
            "id": task_id,
            "task": task["task"],
            "arm": "llm_multiturn",
            "answer": None,
            "reason": f"Round 3 API failure: {', '.join(r3['failures'])}",
            "rounds": 3,
            "usage": client_mod.sum_usage(trace),
            "seconds": round(time.monotonic() - started, 3),
            "trace": trace,
        }

    final_ans = _normalize_stance(r3["parsed"].get("answer") or r3["parsed"].get("stance"))
    final_reason = str(r3["parsed"].get("reason") or "").replace(key, "[redacted]")
    return {
        "id": task_id,
        "task": task["task"],
        "arm": "llm_multiturn",
        "answer": final_ans,
        "reason": final_reason,
        "rounds": 3,
        "usage": client_mod.sum_usage(trace),
        "seconds": round(time.monotonic() - started, 3),
        "trace": trace,
    }


async def run_batch(args, key, items, done, client_mod):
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
            task, sanitized_code = item
            result = await asyncio.to_thread(
                solve_task, task, sanitized_code, key, client_mod, max_tokens=args.max_tokens
            )
            stream.write(json.dumps(result, ensure_ascii=False) + "\n")
            stream.flush()
            count += 1
            print(
                f"{count}/{total} {result['id']} ans={result['answer']} "
                f"(exp={task['expected']}) rounds={result['rounds']} {result['seconds']}s",
                flush=True,
            )
            return result

        async def worker():
            while not queue.empty():
                await handle(queue.get_nowait())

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
    parser.add_argument("--output", type=Path, default=base / "multiturn")
    parser.add_argument("--ids", nargs="+", default=None, help="Optional subset of task IDs to run")
    parser.add_argument("--concurrency", type=int, default=6)
    parser.add_argument("--max-tokens", type=int, default=2048)
    args = parser.parse_args()

    if args.concurrency < 1:
        parser.error("--concurrency must be positive")

    source_root = args.source_root or args.project
    tasks_mod = _load_module("project_tasks", args.project / "tasks.py")
    client_mod = _load_module("llm_client", base / "client.py")
    client_mod.load_dotenv(args.project, source_root)

    dataset_tasks = tasks_mod.load_dataset(args.project, args.dataset, verify_hash=False)
    if args.ids is not None:
        wanted = set(args.ids)
        dataset_tasks = [t for t in dataset_tasks if t["id"] in wanted]
        if not dataset_tasks:
            parser.error("No matching task IDs found in dataset")

    items = []
    for task in dataset_tasks:
        source_path = source_root / task["input_file"]
        if not source_path.is_file():
            raise FileNotFoundError(f"Source file not found: {source_path} (use --source-root if needed)")
        sanitized = client_mod.sanitize_source(source_path.read_text(encoding="utf-8"))
        items.append((task, sanitized))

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
        "arm": "llm_multiturn",
        "api": client_mod.get_api_url(),
        "model": client_mod.get_model(),
        "model_release": client_mod.MODEL_RELEASE,
        "dataset": args.dataset,
        "ids": args.ids,
        "thinking": "disabled",
        "temperature": 0,
        "max_tokens": args.max_tokens,
        "concurrency": args.concurrency,
        "ordering_seed": client_mod.SEED,
        "n_tasks": len(items),
    }
    (args.output / "run.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")

    remaining = [item for item in items if item[0]["id"] not in done]
    if not remaining:
        print(f"All {len(items)} tasks are already present in {log_path}.")
        return

    key = (os.environ.get("DEEPSEEK_API_KEY") or getpass.getpass("DeepSeek API key: ")).strip()
    try:
        asyncio.run(run_batch(args, key, items, done, client_mod))
    except client_mod.ServiceError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
