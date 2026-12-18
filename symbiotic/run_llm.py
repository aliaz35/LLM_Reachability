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


SYMBIOTIC_SYSTEM = """You are analyzing a C program under SV-COMP ILP32 unreach-call semantics.
Starting at main, decide whether there exists a feasible execution that calls reach_error.
Treat verifier nondeterministic functions as returning arbitrary values of their declared type.
If Symbiotic diagnostic notes are supplied, treat concrete verdicts and violation witness waypoints from Symbiotic as high-precision symbolic execution results, and analyze the source carefully when Symbiotic is inconclusive.
Return a JSON object with exactly "answer" and "reason". Answer "YES" for reachable, "NO" for unreachable,
or "UNKNOWN" if you cannot decide. Give one short sentence identifying the relevant code or condition.
Example JSON format: {"answer":"UNKNOWN","reason":"The loop invariant could not be established."}"""


def load_client(project):
    spec = importlib.util.spec_from_file_location("course_deepseek", project / "llm/run.py")
    client = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    return client


def prepare(project, prompts, client, dataset="sample100.set", concurrency=8):
    notes = {}
    for line in prompts.read_text().splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if set(row) != {"id", "symbiotic_notes"} or row["id"] in notes:
            raise ValueError("Invalid Symbiotic prompt file")
        notes[row["id"]] = row["symbiotic_notes"]
    cases = client.load_cases(project, dataset)
    if len(notes) != len(cases) or set(notes) != {case[0] for case in cases}:
        raise ValueError("Expected exactly one note per task")
    new_cases = [(task, code, notes[task]) for task, code, _ in cases]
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
        "system_prompt": SYMBIOTIC_SYSTEM,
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
    remaining = [case for case in cases if case[0] not in existing]
    random.Random(config["ordering_seed"]).shuffle(remaining)
    if not remaining:
        return
    total = len(cases)
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=config["concurrency"]))
    queue = asyncio.Queue()
    for case in remaining:
        queue.put_nowait(case)
    count = len(existing)
    with (output / "responses.jsonl").open("a") as stream:
        async def send(case):
            nonlocal count
            result = await asyncio.to_thread(
                client.predict, key, case, "symbiotic_llm",
                system_prompt=config["system_prompt"], heading=config["diagnostic_heading"],
            )
            stream.write(json.dumps(result, ensure_ascii=False) + "\n")
            stream.flush()
            count += 1
            print(f"{count}/{total} {result['id']} {result['answer']}", flush=True)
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
    parser.add_argument("--dataset", type=str, default="sample100.set")
    parser.add_argument("--prompts", type=Path, default=base / "prompts.jsonl")
    parser.add_argument("--output", type=Path, default=base / "llm")
    parser.add_argument("--concurrency", type=int, default=8)
    args = parser.parse_args()
    client = load_client(args.project)
    client._load_client_module(args.project).load_dotenv(args.project)
    cases, metadata = prepare(args.project, args.prompts, client, args.dataset, args.concurrency)
    args.output.mkdir(parents=True, exist_ok=True)
    config = args.output / "run.json"
    if config.exists() and json.loads(config.read_text()) != metadata:
        raise ValueError("The existing run has different inputs or settings")
    config.write_text(json.dumps(metadata, indent=2) + "\n")
    log = args.output / "responses.jsonl"
    existing = set()
    if log.exists():
        existing = {r["id"] for r in map(json.loads, log.read_text().splitlines()) if r["answer"] is not None}
    if len(existing) == len(cases):
        print(f"All {len(cases)} predictions are already present.")
        return
    key = os.environ.get("DEEPSEEK_API_KEY") or getpass.getpass("DeepSeek API key: ")
    try:
        asyncio.run(run(client, key.strip(), cases, metadata, args.output, existing))
    except client.ServiceError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
