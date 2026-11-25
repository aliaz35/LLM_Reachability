"""Run the official Frama-C-SV wrapper on sample100.set with a short wall limit."""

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

from score import status_class


HERE = Path(__file__).resolve().parent
PROPERTY = Path("sv-benchmarks/c/properties/unreach-call.prp")
WRAPPER_OPTIONS = ["--reach-as-overflow", "--allow-unsafe"]
RESULT = re.compile(r"^INFO\tRESULT\t[^\t]*\t(.+)$", re.M)


def load_sample():
    with (HERE / "tasks.csv").open(newline="") as stream:
        manifest = {row["task"]: row for row in csv.DictReader(stream)}
    with (HERE / "results/official/svcomp2026-published.csv").open(newline="") as stream:
        official = {row["task"]: row["status"] for row in csv.DictReader(stream)}
    rows = []
    for task in (HERE.parent / "sample100.set").read_text().splitlines():
        row = manifest[task].copy()
        source = HERE.parent / row["input_file"]
        if hashlib.sha256(source.read_bytes()).hexdigest() != row["input_sha256"]:
            raise ValueError(f"Input differs from the validated SV-COMP release: {source}")
        row["published_status"] = official[task]
        rows.append(row)
    if len(rows) != 100 or len({row["task"] for row in rows}) != 100:
        raise ValueError("sample100.set must contain 100 distinct task definitions")
    return rows


def verify(row, tool, output, timeout):
    task = row["task"]
    stem = str(Path(task).relative_to("sv-benchmarks/c").with_suffix(""))
    log_path = output / "logs" / f"{stem}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    source = HERE.parent / row["input_file"]
    with tempfile.TemporaryDirectory(prefix="frama-sv-") as directory:
        private = Path(directory)
        # Wrapper 0.4.0 uses output/ relative to its own entry point.
        for name in ("config", "framac", "harness.c", "interpreter.py", "template.graphml", "util.py"):
            (private / name).symlink_to(tool / name)
        entry = private / "frama-c-sv.py"
        shutil.copy2(tool / entry.name, entry)
        command = [
            str(entry), "--program", str(source), "--property", str(HERE.parent / PROPERTY),
            "--datamodel", row["data_model"], *WRAPPER_OPTIONS,
        ]
        env = {**os.environ, "HOME": directory, "TMPDIR": directory, "PYTHONDONTWRITEBYTECODE": "1"}
        started = time.monotonic()
        with log_path.open("w") as log:
            log.write(f"# {command!r}\n")
            log.flush()
            with subprocess.Popen(command, cwd=private, env=env, stdout=log, stderr=subprocess.STDOUT,
                                  start_new_session=True) as process:
                timed_out = False
                try:
                    process.wait(timeout)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait()
                elapsed = time.monotonic() - started
                returncode = process.returncode
        report = private / "output/report.csv"
        if report.is_file():
            report_path = output / "reports" / f"{stem}.tsv"
            report_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(report, report_path)
    text = log_path.read_text(errors="replace")
    verdicts = RESULT.findall(text)
    status = "TIMEOUT" if timed_out else verdicts[-1] if not returncode and verdicts else "error"
    return {
        "task": task, "input_file": row["input_file"], "expected": row["expected"],
        "status": status, "published_status": row["published_status"],
        "wall_seconds": round(elapsed, 3), "return_code": returncode,
        "eva_levels_started": ",".join(re.findall(r"Executing Frama-C with command .*?-eva-precision (\d+)", text)),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tool", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--wall-seconds", type=int, default=60)
    args = parser.parse_args()
    if args.jobs < 1 or args.wall_seconds < 1:
        parser.error("--jobs and --wall-seconds must be positive")
    tool = args.tool.resolve(strict=True)
    rows = load_sample()
    fixed_path = Path("/tmp/framac")
    bundled = tool / "framac"
    if not fixed_path.is_symlink():
        fixed_path.symlink_to(bundled, target_is_directory=True)
    if fixed_path.resolve() != bundled:
        raise ValueError(f"{fixed_path} must point to {bundled}")
    completed = []
    with ThreadPoolExecutor(max_workers=args.jobs) as pool, (args.output / "progress.csv").open("x", newline="") as stream:
        futures = [pool.submit(verify, row, tool, args.output, args.wall_seconds) for row in rows]
        writer = None
        for future in as_completed(futures):
            result = future.result()
            completed.append(result)
            if writer is None:
                writer = csv.DictWriter(stream, fieldnames=result.keys())
                writer.writeheader()
            writer.writerow(result)
            stream.flush()
            print(f"{len(completed)}/{len(rows)} {result['task']} {result['status']} {result['wall_seconds']}s", flush=True)
    with (args.output / "results.csv").open("x", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=completed[0].keys())
        writer.writeheader()
        writer.writerows(sorted(completed, key=lambda row: row["task"]))
    summary = {
        "jobs": args.jobs,
        "wall_limit_seconds": args.wall_seconds,
        "wrapper_options": WRAPPER_OPTIONS,
        "n": len(completed),
        "expected": dict(Counter(row["expected"] for row in completed)),
        "local_status": dict(Counter(status_class(row["status"]) for row in completed)),
        "published_status": dict(Counter(status_class(row["published_status"]) for row in completed)),
        "correct_determinate": sum(
            status_class(row["status"]) == row["expected"] for row in completed
        ),
        "incorrect_determinate": sum(
            status_class(row["status"]) in ("true", "false")
            and status_class(row["status"]) != row["expected"] for row in completed
        ),
    }
    rendered = json.dumps(summary, indent=2) + "\n"
    (args.output / "summary.json").write_text(rendered)
    print(rendered, end="")


if __name__ == "__main__":
    main()
