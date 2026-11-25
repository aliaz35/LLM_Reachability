"""Execute the SV-COMP Symbiotic entry point on the fixed course sample."""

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
import subprocess
import sys
import tempfile
import time


ARCHIVE = 17698724
ARCHIVE_MD5 = "d1bea40cb82da92b42a97437a8a0b966"
VERSION = "11.0.0-98667541"
GUARD = Path(__file__).resolve().with_name("task_guard.py")
PROPERTY = "sv-benchmarks/c/properties/unreach-call.prp"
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


def read_csv(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream))


def load_tasks(project):
    selected = (project / "sample100.set").read_text().splitlines()
    if len(selected) != 100 or len(set(selected)) != 100:
        raise ValueError("Expected 100 unique task definitions")
    baseline = read_csv(project / "llm/results/paired.csv")
    if selected != [row["task"] for row in baseline]:
        raise ValueError("Task list differs from the pure LLM baseline")
    manifest = {row["task"]: row for row in read_csv(project / "frama-c/tasks.csv")}
    records = []
    for row in baseline:
        task = manifest[row["task"]]
        source = project / task["input_file"]
        if hashlib.sha256(source.read_bytes()).hexdigest() != task["input_sha256"]:
            raise ValueError(f"Input hash mismatch: {source}")
        if task["data_model"] != "ILP32" or row["expected"] != ("YES" if task["expected"] == "false" else "NO"):
            raise ValueError(f"Label or data model mismatch for {row['id']}")
        records.append({"id": row["id"], "task": row["task"],
                        "input_file": task["input_file"], "expected": row["expected"]})
    return records


def get_verdict(text, timeout):
    phase = "before-instr"
    for line in text.splitlines():
        for prefix, name in PHASES.items():
            if line.startswith(prefix):
                phase = name
    # Symbiotic's BenchExec adapter recognizes this final RESULT line.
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


def run_one(task, root, executable, output, wall_limit):
    raw = output / "raw" / task["id"]
    raw.mkdir()
    command = [str(executable), "--sv-comp", f"--prp={root / PROPERTY}",
               "--32", str(root / task["input_file"])]
    with tempfile.TemporaryDirectory(prefix=f"symbiotic-{task['id']}-") as where:
        work = Path(where)
        env = {**os.environ, "TMPDIR": where, "PYTHONDONTWRITEBYTECODE": "1"}
        metadata = work / "guard.json"
        with (raw / "console.log").open("w") as stream:
            stream.write(f"# Command: {command!r}\n")
            stream.flush()
            subprocess.run([sys.executable, str(GUARD), str(metadata), str(wall_limit), *command],
                           cwd=work, env=env, stdout=stream, stderr=subprocess.STDOUT, check=True)
        measured = json.loads(metadata.read_text())
        timeout = measured["timeout"]
        seconds = measured["elapsed"]
        return_code = measured["return_code"]
        artifacts = 0
        for path in work.rglob("*"):
            if path.is_file() and (path.suffix in (".graphml", ".xml") or path.name in ("witness.yml", "witness.yaml")):
                target = raw / "artifacts" / path.relative_to(work)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
                artifacts += 1
    text = (raw / "console.log").read_text(errors="replace")
    answer, phase, value = get_verdict(text, timeout)
    return {**task, "answer": answer, "tool_status": value, "phase": phase,
            "return_code": return_code, "wall_seconds": seconds, "artifacts": artifacts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("executable", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--wall-sec", type=int, default=60)
    parser.add_argument("--ids", nargs="+")
    args = parser.parse_args()
    tasks = load_tasks(args.project)
    if args.ids is not None:
        tasks = [t for t in tasks if t["id"] in args.ids]
    if not tasks or args.jobs < 1 or args.wall_sec < 1:
        parser.error("need at least one task, worker and second")
    version = subprocess.check_output([args.executable, "--version-short"], text=True).strip()
    if version != VERSION:
        raise ValueError(f"Expected {VERSION}, got {version}")
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "raw").mkdir()
    records = []
    start = time.monotonic()
    with (args.output / "progress.csv").open("x", newline="") as progress:
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            pending = [pool.submit(run_one, task, args.project, args.executable, args.output, args.wall_sec)
                       for task in tasks]
            writer = None
            for future in as_completed(pending):
                row = future.result()
                if writer is None:
                    writer = csv.DictWriter(progress, fieldnames=row)
                    writer.writeheader()
                writer.writerow(row)
                progress.flush()
                records.append(row)
                print(f"{len(records)}/{len(tasks)} {row['id']} {row['answer']} {row['wall_seconds']}s", flush=True)
    with (args.output / "results.csv").open("x", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=records[0])
        writer.writeheader()
        writer.writerows(sorted(records, key=lambda row: row["id"]))
    report = {"archive_record": ARCHIVE, "archive_md5": ARCHIVE_MD5, "version": version,
              "jobs": args.jobs, "wall_limit_seconds": args.wall_sec,
              "elapsed_seconds": round(time.monotonic() - start, 3), "n": len(records),
              "answers": dict(Counter(row["answer"] for row in records)),
              "cases_with_artifacts": sum(row["artifacts"] > 0 for row in records)}
    rendered = json.dumps(report, indent=2) + "\n"
    (args.output / "summary.json").write_text(rendered)
    print(rendered, end="")


if __name__ == "__main__":
    main()
