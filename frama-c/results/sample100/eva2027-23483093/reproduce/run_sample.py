"""Run the pinned Frama-C 2027 submission and retain its per-task outputs."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time


RESULT = re.compile(r"^INFO\tRESULT\t[^\t]*\t(.+)$", re.M)
TOOL_FILES = (
    "interpreter.py", "harness.c", "template.graphml", "config",
    "bin", "lib", "share",
)


def load_sample(project):
    base = project / "frama-c"
    with (base / "tasks.csv").open(newline="") as stream:
        manifest = {row["task"]: row for row in csv.DictReader(stream)}
    with (base / "results/sample100/run.ebQ3ISwY/results.csv").open(newline="") as stream:
        old = {row["task"]: row for row in csv.DictReader(stream)}
    lines = (project / "sample100.set").read_text().splitlines()
    if len(lines) != 100 or len(set(lines)) != 100:
        raise ValueError("sample100.set must contain 100 distinct tasks")
    tasks = []
    for index, line in enumerate(lines, 1):
        if not line.startswith("sv-benchmarks/c/") or not line.endswith(".yml"):
            raise ValueError(f"Unexpected task path: {line}")
        task = line
        row = manifest[task].copy()
        input_path = project / row["input_file"]
        if hashlib.sha256(input_path.read_bytes()).hexdigest() != row["input_sha256"]:
            raise ValueError(f"Input differs from manifest: {input_path}")
        if (row["input_file"], row["expected"]) != (old[task]["input_file"], old[task]["expected"]):
            raise ValueError(f"Input or label differs from baseline: {task}")
        row.update(id=f"s{index:03}", old_status=old[task]["status"], published_status=old[task]["published_status"])
        tasks.append(row)
    return tasks


def verify(row, project, bundle, output, wall_limit):
    raw = output / "raw" / row["id"]
    raw.mkdir()
    with tempfile.TemporaryDirectory(prefix=f"eva-{row['id']}-") as directory:
        private = Path(directory)
        for name in TOOL_FILES:
            (private / name).symlink_to(bundle / name)
        # A real entry file makes the wrapper resolve resource() against private,
        # while its installation files can be shared read-only.
        entry = private / "frama-c.py"
        shutil.copy2(bundle / entry.name, entry)
        command = [
            str(entry), "--program", str(project / row["input_file"]),
            "--property", str(project / "sv-benchmarks/c/properties/unreach-call.prp"),
            "--datamodel", row["data_model"],
        ]
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "HOME": directory, "TMPDIR": directory}
        timed_out = False
        with (raw / "console.log").open("w") as log:
            log.write(f"# Command: {command!r}\n")
            log.flush()
            started = time.monotonic()
            with subprocess.Popen(command, cwd=private, env=env, stdout=log, stderr=subprocess.STDOUT,
                                  start_new_session=True) as process:
                try:
                    process.wait(wall_limit)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait()
                elapsed = time.monotonic() - started
                returncode = process.returncode
        run_dirs = list((private / "output").glob("output_*"))
        if len(run_dirs) == 1:
            for name in ("eval.json", "witness.graphml", "program.c", "frama-c.log"):
                source = run_dirs[0] / name
                if source.is_file():
                    shutil.copyfile(source, raw / name)
    text = (raw / "console.log").read_text(errors="replace")
    verdicts = RESULT.findall(text)
    if timed_out:
        verdict = "TIMEOUT"
    elif not returncode and verdicts:
        verdict = verdicts[-1].strip()
    else:
        verdict = "error (no wrapper verdict)"
    return {
        "id": row["id"], "task": row["task"], "input_file": row["input_file"],
        "expected": row["expected"], "status": verdict, "old_status": row["old_status"],
        "published_status": row["published_status"], "wall_seconds": round(elapsed, 3),
        "return_code": returncode, "has_eval_json": (raw / "eval.json").is_file(),
        "eva_levels_started": ",".join(re.findall(r"Executing Frama-C with command .*?-eva-precision (\d+)", text)),
    }


def status_class(status):
    status = status.lower()
    if status in ("true", "false", "false(unreach-call)"):
        return status.split("(", 1)[0]
    return status.split("(", 1)[0].split()[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--wall-seconds", type=int, default=60)
    parser.add_argument("--task-id")
    args = parser.parse_args()
    tasks = load_sample(args.project.resolve())
    if args.task_id is not None:
        tasks = [task for task in tasks if task["id"] == args.task_id]
    if not tasks or args.jobs < 1 or args.wall_seconds < 1:
        parser.error("need at least one task, job, and second")
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "raw").mkdir()
    started = time.monotonic()
    completed = []
    with (args.output / "progress.csv").open("x", newline="") as stream:
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            futures = [pool.submit(verify, row, args.project.resolve(), args.bundle.resolve(),
                                   args.output, args.wall_seconds) for row in tasks]
            writer = None
            for future in as_completed(futures):
                result = future.result()
                completed.append(result)
                if writer is None:
                    writer = csv.DictWriter(stream, fieldnames=result)
                    writer.writeheader()
                writer.writerow(result)
                stream.flush()
                print(f"{len(completed)}/{len(tasks)} {result['id']} {result['status']} {result['wall_seconds']}s",
                      flush=True)
    with (args.output / "results.csv").open("x", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=completed[0])
        writer.writeheader()
        writer.writerows(sorted(completed, key=lambda row: row["id"]))
    stats = Counter(status_class(row["status"]) for row in completed)
    definite = stats["true"] + stats["false"]
    correct = sum(status_class(row["status"]) == row["expected"] for row in completed)
    report = {
        "archive_record": 23483093, "archive_md5": "47d99095b4617fc2ea7de7b896d7b01a",
        "jobs": args.jobs, "wall_limit_seconds": args.wall_seconds, "n": len(completed),
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "expected": dict(Counter(row["expected"] for row in completed)),
        "status": dict(stats), "correct_determinate": correct,
        "incorrect_determinate": definite - correct,
        "eval_json_files": sum(row["has_eval_json"] for row in completed),
    }
    (args.output / "summary.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2), flush=True)


if __name__ == "__main__":
    main()
