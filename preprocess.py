#!/usr/bin/env python3
"""
Report and export the non-void, labeled SV-COMP array tasks.

Output file: valid_sample.set
Line format: ".c/.i" + " " + ".yml"
"""

import shlex
import sys
from pathlib import Path

import yaml


def set_entries(path):
    for line in path.read_text(encoding="utf-8").splitlines():
        entry = line.partition("#")[0].strip()
        if entry:
            yield entry


def labeled_inputs(task):
    with task.open(encoding="utf-8") as stream:
        definition = yaml.safe_load(stream) or {}

    if not any(
        Path(prop["property_file"]).name == "unreach-call.prp"
        and "expected_verdict" in prop
        for prop in definition.get("properties", [])
    ):
        return None

    entries = definition.get("input_files")
    if isinstance(entries, str):
        entries = [entries]
    if not isinstance(entries, list) or not all(
        isinstance(entry, str) and entry.strip() for entry in entries
    ):
        return []

    inputs = [(task.parent / entry).resolve() for entry in entries]
    return inputs if all(path.is_file() for path in inputs) else []


def preprocess(benchmarks, output):
    benchmarks = benchmarks.resolve()
    c_dir = benchmarks / "c"
    void_tasks = set(set_entries(benchmarks / "Invalid-TaskDefs.set"))
    groups = {}
    for pattern in set_entries(c_dir / "Arrays.set"):
        folder = Path(pattern).parent.as_posix()
        groups.setdefault(folder, set()).update(c_dir.glob(pattern))

    lines = []
    total_tasks = total_labeled = total_void = 0
    print(f"{'Folder':<25} {'YAML':>5} {'Labeled':>8} {'Void':>6} {'Valid':>6}")
    for folder, matches in groups.items():
        tasks = sorted(
            path for path in matches if path.suffix == ".yml" and path.is_file()
        )
        labeled = void = 0
        valid_lines = []
        for task in tasks:
            inputs = labeled_inputs(task)
            if inputs is None:
                continue
            labeled += 1
            if task.relative_to(benchmarks).as_posix() in void_tasks:
                void += 1
            elif inputs:
                paths = [
                    path.relative_to(benchmarks.parent).as_posix()
                    for path in [*inputs, task]
                ]
                valid_lines.append(shlex.join(paths))  # "{*.i/*.c}"+" "+"{*.yml}"

        print(
            f"{folder:<25} {len(tasks):>5} {labeled:>8} {void:>6} {len(valid_lines):>6}"
        )
        total_tasks += len(tasks)
        total_labeled += labeled
        total_void += void
        lines.extend(valid_lines)

    print(
        f"{'TOTAL':<25} {total_tasks:>5} {total_labeled:>8} {total_void:>6} {len(lines):>6}",
        flush=True,
    )
    output.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    print(f"Wrote {output}")


if __name__ == "__main__":
    project = Path(__file__).resolve().parent
    try:
        preprocess(project / "sv-benchmarks", project / "valid_sample.set")
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as error:
        sys.exit(f"preprocess: {error}")
