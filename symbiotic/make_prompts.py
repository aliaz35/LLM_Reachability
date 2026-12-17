"""Extract compact, path-free Symbiotic notes for the assisted model."""

import argparse
import csv
import json
from pathlib import Path
import re

import yaml


RESULT = re.compile(r"^\\result\s*==\s*([-+]?(?:0[xX][0-9a-fA-F]+|[0-9]+))$")
KLEE_PATHS = re.compile(r"^KLEE: done: ((?:partially )?completed paths) = ([0-9]+)$", re.M)


def witness_notes(raw):
    paths = sorted((raw / "artifacts").rglob("witness.yml"))
    if not paths:
        return []
    witness = yaml.safe_load(paths[0].read_text())
    points = []
    targets = []
    for item in witness:
        if item.get("entry_type") != "violation_sequence":
            continue
        for segment in item.get("content", []):
            for node in segment.get("segment", []):
                waypoint = node["waypoint"]
                line = waypoint.get("location", {}).get("line")
                if type(line) is not int or line < 1:
                    continue
                if waypoint.get("type") == "target":
                    targets.append(f"Target at source line {line}.")
                elif waypoint.get("type") == "function_return":
                    value = RESULT.fullmatch((waypoint.get("constraint") or {}).get("value", ""))
                    if value:
                        points.append(f"Function return at source line {line}: {value[1]}.")
    combined = points[:10] + targets[:2]
    return combined if len(points) <= 10 else combined + [f"{len(points) - 10} additional return waypoints omitted."]


def notes_for(row, directory):
    raw = directory / "raw" / row["id"]
    text = (raw / "console.log").read_text(errors="replace")
    status = {
        "YES": "reported a reachable call to reach_error.",
        "NO": "reported reach_error unreachable.",
        "UNKNOWN": "did not determine reachability.",
        "TIMEOUT": "did not determine reachability within 60 seconds.",
        "ERROR": "ended with a tool error and no reachability verdict.",
    }[row["answer"]]
    lines = [f"Symbiotic {status}"]
    if row["answer"] in ("UNKNOWN", "TIMEOUT", "ERROR"):
        lines.append(f"Last reported stage: {row['phase']}.")
    if "No reachable slicing criteria: '' 'reach_error'" in text:
        lines.append("The static slicer reported no reachable slicing criterion for reach_error in its representation.")
    paths = dict(KLEE_PATHS.findall(text))
    if paths:
        lines.append("KLEE progress: " + ", ".join(f"{value} {name}" for name, value in paths.items()) + ".")
    if row["answer"] == "YES":
        trace = witness_notes(raw)
        if trace:
            lines.append("The tool emitted a violation witness. Check these waypoints against the source.")
            lines.extend(f"- {point}" for point in trace)
        else:
            lines.append("No source-level witness waypoints were retained.")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("static_dir", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with (args.static_dir / "results.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    if not rows or len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Expected a non-empty Symbiotic result set with unique task IDs")
    with args.output.open("w") as stream:
        for row in rows:
            item = {"id": row["id"], "symbiotic_notes": notes_for(row, args.static_dir)}
            stream.write(json.dumps(item, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
