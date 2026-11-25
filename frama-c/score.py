"""Summarize paired BenchExec results against the task manifest."""

import argparse
import bz2
from collections import Counter
import csv
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlparse
import xml.etree.ElementTree as ET


HERE = Path(__file__).resolve().parent
FIELDS = ("task", "expected", "status", "cpu_seconds", "wall_seconds")


def task_path(name):
    return "sv-benchmarks/" + name.split("sv-benchmarks/", 1)[1]


def read_benchexec(path):
    opener = bz2.open if path.suffix == ".bz2" else open
    with opener(path, "rb") as stream:
        root = ET.parse(stream).getroot()
    rows = {}
    for run in root.findall("run"):
        task = task_path(run.attrib["name"])
        if task in rows:
            raise ValueError(f"Duplicate task in {path}: {task}")
        columns = {x.attrib["title"]: x.get("value", "") for x in run.findall("column")}
        rows[task] = (
            columns.get("status", "missing"),
            columns.get("cputime", "").removesuffix("s"),
            columns.get("walltime", "").removesuffix("s"),
        )
    return root.attrib["name"], rows


def read_published(path, manifest):
    html = path.read_text()
    start = html.index('"rows": [') + len('"rows": ')
    table, _ = json.JSONDecoder().raw_decode(html, start)
    rows = {}
    excluded = 0
    for row in table:
        name, label = row["id"]
        task = f"sv-benchmarks/c/{name}"
        # The verifier is the first result; the remaining columns are validators.
        result = row["results"][0]
        if result["category"] == "missing" and result["values"][0]["raw"] == "invalid task (unknown)":
            if task in manifest:
                raise ValueError(f"Void task in local selection: {task}")
            excluded += 1
            continue
        if task in rows or task not in manifest or manifest[task]["expected"] != label:
            raise ValueError(f"Task or label disagrees with official table: {task}")
        values = result["values"]
        link = re.search(r"href='([^']+)'", values[3].get("html", ""))
        query = parse_qs(urlparse(link[1]).query) if link else {}
        if (
            query.get("programName") != [manifest[task]["input_file"]]
            or query.get("programSHA256") != [manifest[task]["input_sha256"]]
        ):
            raise ValueError(f"Local input path or SHA-256 disagrees with official table: {task}")
        rows[task] = tuple(values[index].get("raw") or "" for index in (0, 4, 5))
    print(f"Published table: {len(table)} rows, {excluded} official void rows")
    return "svcomp2026-published", rows


def status_class(status):
    status = status.lower()
    if status == "true":
        return "true"
    if status in ("false", "false(unreach-call)"):
        return "false"
    if status.startswith("timeout"):
        return "timeout"
    if status.startswith("unknown"):
        return "unknown"
    return "error"


def ratio(numerator, denominator):
    return round(numerator / denominator, 6) if denominator else None


def summarize(name, expected, rows, output):
    if expected.keys() != rows.keys():
        missing = sorted(expected.keys() - rows.keys())
        extra = sorted(rows.keys() - expected.keys())
        raise ValueError(f"{name}: {len(missing)} missing {missing[:3]}, {len(extra)} extra {extra[:3]}")
    with (output / f"{name}.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(FIELDS)
        writer.writerows((task, label, *rows[task]) for task, label in expected.items())
    counts = Counter((label, status_class(rows[task][0])) for task, label in expected.items())
    tp, fp = counts["false", "false"], counts["true", "false"]
    tn, fn = counts["true", "true"], counts["false", "true"]
    positive = sum(label == "false" for label in expected.values())
    return {
        "tasks": len(expected),
        "expected_unreachable": len(expected) - positive,
        "expected_reachable": positive,
        "correct_unreachable": tn,
        "correct_reachable": tp,
        "incorrect_unreachable": fn,
        "incorrect_reachable": fp,
        "unknown": sum(n for (_, kind), n in counts.items() if kind == "unknown"),
        "timeout": sum(n for (_, kind), n in counts.items() if kind == "timeout"),
        "error": sum(n for (_, kind), n in counts.items() if kind == "error"),
        "verdict_coverage": ratio(tp + tn + fp + fn, len(expected)),
        "correct_verdict_rate": ratio(tp + tn, len(expected)),
        "reachable_precision": ratio(tp, tp + fp),
        "reachable_recall": ratio(tp, positive),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path, nargs="*")
    parser.add_argument("--published-table", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not (args.results or args.published_table):
        parser.error("provide result XML files or --published-table")
    with (HERE / "tasks.csv").open(newline="") as stream:
        manifest = {row["task"]: row for row in csv.DictReader(stream)}
    expected = {task: row["expected"] for task, row in manifest.items()}
    groups = [read_benchexec(path) for path in args.results]
    if args.published_table:
        groups.append(read_published(args.published_table, manifest))
    names = [name for name, _ in groups]
    if len(set(names)) != len(names):
        raise ValueError(f"Repeated profile names: {names}")
    args.output.mkdir(parents=True, exist_ok=True)
    summary = {name: summarize(name, expected, rows, args.output) for name, rows in groups}
    if len(groups) > 1:
        with (args.output / "paired.csv").open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(("task", "expected", *names))
            writer.writerows(
                (task, label, *(rows[task][0] for _, rows in groups))
                for task, label in expected.items()
            )
    report = json.dumps(summary, indent=2) + "\n"
    (args.output / "summary.json").write_text(report)
    print(report, end="")


if __name__ == "__main__":
    main()
