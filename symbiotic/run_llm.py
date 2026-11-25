"""Reuse the paired DeepSeek client with Symbiotic evidence on the same input."""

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


def load_client(project):
    spec = importlib.util.spec_from_file_location("course_deepseek", project / "llm/run.py")
    client = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    return client


def prepare(project, prompts, client):
    previous = json.loads((project / "llm/results/run.json").read_text())
    notes = {}
    for line in prompts.read_text().splitlines():
        row = json.loads(line)
        if set(row) != {"id", "symbiotic_notes"} or row["id"] in notes:
            raise ValueError("Invalid Symbiotic prompt file")
        notes[row["id"]] = row["symbiotic_notes"]
    cases = client.load_cases(project)
    if len(notes) != 100 or set(notes) != {case[0] for case in cases}:
        raise ValueError("Expected exactly one note per task")
    if client.MODEL != previous["model"]:
        raise ValueError("Model differs from the pure LLM baseline")
    for task, code, _ in cases:
        if hashlib.sha256(code.encode()).hexdigest() != previous["cases"][task]["code_sha256"]:
            raise ValueError(f"Program text differs from the pure LLM baseline: {task}")
    new_cases = [(task, code, notes[task]) for task, code, _ in cases]
    metadata = {k: v for k, v in previous.items() if k != "cases"}
    metadata["system_prompt"] = client.SYSTEM.replace("If Eva notes", "If Symbiotic notes")
    metadata["diagnostic_heading"] = "Symbiotic diagnostic notes"
    metadata["cases"] = {task: {
        "code_sha256": previous["cases"][task]["code_sha256"],
        "symbiotic_notes_sha256": hashlib.sha256(notes[task].encode()).hexdigest(),
    } for task, _, _ in cases}
    return new_cases, metadata


async def run(client, key, cases, config, output, existing):
    remaining = [case for case in cases if case[0] not in existing]
    random.Random(config["ordering_seed"]).shuffle(remaining)
    if not remaining:
        return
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
            print(f"{count}/100 {result['id']} {result['answer']}", flush=True)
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
    parser.add_argument("--prompts", type=Path, default=base / "prompts.jsonl")
    parser.add_argument("--output", type=Path, default=base / "llm")
    args = parser.parse_args()
    client = load_client(args.project)
    cases, metadata = prepare(args.project, args.prompts, client)
    args.output.mkdir(parents=True, exist_ok=True)
    config = args.output / "run.json"
    if config.exists() and json.loads(config.read_text()) != metadata:
        raise ValueError("The existing run has different inputs or settings")
    config.write_text(json.dumps(metadata, indent=2) + "\n")
    log = args.output / "responses.jsonl"
    existing = set()
    if log.exists():
        existing = {r["id"] for r in map(json.loads, log.read_text().splitlines()) if r["answer"] is not None}
    if len(existing) == 100:
        print("All 100 predictions are already present.")
        return
    key = os.environ.get("DEEPSEEK_API_KEY") or getpass.getpass("DeepSeek API key: ")
    try:
        asyncio.run(run(client, key.strip(), cases, metadata, args.output, existing))
    except client.ServiceError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
