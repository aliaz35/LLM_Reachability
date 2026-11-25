"""Run paired DeepSeek predictions for the fixed SV-COMP sample."""

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
import csv
import getpass
import hashlib
import json
import os
from pathlib import Path
import random
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


API = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-flash"
ARMS = ("llm", "frama_c_llm")
SEED = 224
SYSTEM = """You are analyzing a C program under SV-COMP ILP32 unreach-call semantics.
Starting at main, decide whether there exists a feasible execution that calls reach_error.
Treat verifier nondeterministic functions as returning arbitrary values of their declared type.
If Eva notes are supplied, use them as fallible evidence and check whether their abstract paths are feasible.
Return a JSON object with exactly "answer" and "reason". Answer "YES" for reachable, "NO" for unreachable,
or "UNKNOWN" if you cannot decide. Give one short sentence identifying the relevant code or condition.
Example JSON format: {"answer":"UNKNOWN","reason":"The loop invariant could not be established."}"""
C_TOKEN = re.compile(r'''"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|/\*.*?\*/|//(?:[^\n\\]|\\[^\n]|\\\n)*''', re.S)
LINE_MARKER = re.compile(r'^(\s*#\s*(?:line\s+)?\d+\s+)"[^"\n]*"', re.M)
ASSERT_FILENAME = re.compile(r'(__assert_fail\s*\(\s*"(?:[^"\\]|\\.)*"\s*,\s*)"[^"\n]*"')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ServiceError(Exception):
    pass


def sanitize_source(source):
    def strip_comment(match):
        value = match[0]
        return " " + "\n" * value.count("\n") if value.startswith(("//", "/*")) else value

    source = C_TOKEN.sub(strip_comment, source)
    source = LINE_MARKER.sub(r'\1"source.c"', source)
    return ASSERT_FILENAME.sub(r'\1"source.c"', source)


def load_cases(root):
    base = root / "frama-c/results/sample100/eva2027-23483093"
    sample = root / "sample100.set"
    if not sample.exists():
        sample = root / "frama-c/sample100.set"
    tasks = [line.removeprefix("../") for line in sample.read_text().splitlines()]
    with (base / "results.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    with (root / "frama-c/tasks.csv").open(newline="") as stream:
        manifest = {row["task"]: row for row in csv.DictReader(stream)}
    notes = {row["id"]: row["eva_notes"] for row in map(json.loads, (base / "prompts.jsonl").read_text().splitlines())}
    if len(set(tasks)) != 100 or [row["task"] for row in rows] != tasks or set(notes) != {row["id"] for row in rows}:
        raise ValueError("The sample, Frama-C results, and notes must agree on all 100 tasks")
    cases = []
    for row in rows:
        entry = manifest[row["task"]]
        path = root / row["input_file"]
        data = path.read_bytes()
        if entry["data_model"] != "ILP32" or row["input_file"] != entry["input_file"]:
            raise ValueError(f"Input or data model mismatch for {row['id']}")
        if hashlib.sha256(data).hexdigest() != entry["input_sha256"]:
            raise ValueError(f"Input hash mismatch for {row['id']}")
        cases.append((row["id"], sanitize_source(data.decode("utf-8")), notes[row["id"]]))
    return cases


def user_prompt(code, note, heading="Frama-C/Eva diagnostic notes"):
    message = "C program:\n" + code
    if note is not None:
        message += f"\n\n{heading}:\n" + note
    return message


def predict(key, case, arm, *, system_prompt=SYSTEM, heading="Frama-C/Eva diagnostic notes"):
    sample_id, code, notes = case
    prompt = user_prompt(code, notes if arm != "llm" else None, heading)
    payload = {
        "model": MODEL, "thinking": {"type": "disabled"}, "temperature": 0,
        "max_tokens": 384, "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": prompt}],
    }
    request = Request(API, data=json.dumps(payload).encode(), headers={
        "Content-Type": "application/json", "Authorization": f"Bearer {key}",
    })
    opener = build_opener(ProxyHandler({}), NoRedirect())
    started = time.monotonic()
    failures = []
    for attempt in range(1, 4):
        try:
            with opener.open(request, timeout=90) as response:
                result = json.load(response)
            choice = result["choices"][0]
            answer_text = choice["message"].get("content") or ""
            record = json.loads(answer_text)
            answer = record["answer"]
            if answer not in ("YES", "NO", "UNKNOWN") or not isinstance(record["reason"], str):
                raise ValueError("Unexpected response schema")
            return {
                "id": sample_id, "arm": arm, "answer": answer, "reason": record["reason"].replace(key, "[redacted]"),
                "raw": answer_text.replace(key, "[redacted]"), "model": result.get("model"),
                "system_fingerprint": result.get("system_fingerprint"), "response_id": result.get("id"),
                "finish_reason": choice.get("finish_reason"), "usage": result.get("usage"),
                "attempts": attempt, "failures": failures, "seconds": round(time.monotonic() - started, 3),
            }
        except HTTPError as error:
            if error.code not in (408, 429) and error.code < 500:
                raise ServiceError(f"DeepSeek returned HTTP {error.code}") from None
            failures.append(f"HTTP {error.code}")
        except (URLError, TimeoutError) as error:
            failures.append(type(error).__name__)
        except (ValueError, IndexError, KeyError, TypeError):
            failures.append("invalid JSON response")
        if attempt < 3:
            time.sleep(2 ** attempt)
    return {"id": sample_id, "arm": arm, "answer": None, "attempts": 3, "failures": failures,
            "seconds": round(time.monotonic() - started, 3)}


async def run(args, key, cases, done):
    lookup = {case[0]: case for case in cases}
    jobs = [(case[0], arm) for case in cases for arm in ARMS if (case[0], arm) not in done]
    random.Random(SEED).shuffle(jobs)
    if not jobs:
        return
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=args.concurrency))
    queue = asyncio.Queue()
    for task in jobs:
        queue.put_nowait(task)

    with (args.output / "responses.jsonl").open("a") as stream:
        count = len(done)

        def save(result):
            nonlocal count
            stream.write(json.dumps(result, ensure_ascii=False) + "\n")
            stream.flush()
            count += 1
            print(f"{count}/200 {result['id']} {result['arm']} {result['answer']}", flush=True)

        # Authenticate and check the response schema on one real request before fanning out.
        if not done:
            sample_id, arm = queue.get_nowait()
            first = await asyncio.to_thread(predict, key, lookup[sample_id], arm)
            if first["answer"] is None:
                raise ServiceError(f"Preflight did not get a valid response ({', '.join(first['failures'])})")
            save(first)

        async def worker():
            while not queue.empty():
                sample_id, arm = queue.get_nowait()
                outcome = await asyncio.to_thread(predict, key, lookup[sample_id], arm)
                save(outcome)

        await asyncio.gather(*(worker() for _ in range(min(args.concurrency, queue.qsize()))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parent / "results")
    parser.add_argument("--concurrency", type=int, default=8)
    args = parser.parse_args()
    if args.concurrency < 1:
        parser.error("--concurrency must be positive")
    cases = load_cases(args.project)
    args.output.mkdir(parents=True, exist_ok=True)
    done = set()
    log = args.output / "responses.jsonl"
    if log.exists():
        done = {(row["id"], row["arm"]) for row in map(json.loads, log.read_text().splitlines())
                if row["answer"] is not None}
    definition = {
        "api": API, "model": MODEL, "model_release": "DeepSeek-V4.1-Flash-1017",
        "thinking": "disabled", "temperature": 0, "max_tokens": 384,
        "concurrency": args.concurrency, "ordering_seed": SEED, "system_prompt": SYSTEM,
        "cases": {sample: {
            "code_sha256": hashlib.sha256(code.encode()).hexdigest(),
            "eva_notes_sha256": hashlib.sha256(notes.encode()).hexdigest(),
        } for sample, code, notes in cases},
    }
    metadata = args.output / "run.json"
    if metadata.exists() and json.loads(metadata.read_text()) != definition:
        raise ValueError("Existing run uses different inputs or settings; choose another output directory")
    metadata.write_text(json.dumps(definition, indent=2) + "\n")
    if len(done) == 200:
        print("All 200 predictions are already present.")
        return
    key = os.environ.get("DEEPSEEK_API_KEY") or getpass.getpass("DeepSeek API key: ")
    try:
        asyncio.run(run(args, key.strip(), cases, done))
    except ServiceError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
