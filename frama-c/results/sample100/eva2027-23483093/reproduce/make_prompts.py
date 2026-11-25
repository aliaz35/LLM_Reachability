"""Turn captured Eva evidence into path-free notes for the LLM experiment."""

import argparse
import csv
import json
from pathlib import Path
import re


MAX_DIAGNOSTICS = 12
STRING_LITERAL = re.compile(r'"(?:[^"\\]|\\.)*"')
SOURCE_FILE = re.compile(r"(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.(?:c|i|yml|graphml)\b")
PROGRAM_LINE = re.compile(r"(?:^|/)program\.c:(\d+)$")


def clean_expression(expression):
    clean = STRING_LITERAL.sub('"[literal]"', expression)
    return " ".join(SOURCE_FILE.sub("[file]", clean).split())[:500]


def diagnostics(snapshot):
    found = {}
    for alarm in snapshot.get("alarms", []):
        for item in alarm.get("properties", []):
            status = item.get("status", alarm.get("alarm_status", "unknown"))
            if status.lower() == "valid":
                continue
            expression = clean_expression(item.get("property", ""))
            location = PROGRAM_LINE.search(item.get("location") or "")
            line = int(location[1]) if location else 0
            # Function identifiers are relevant to the program. Never add filenames.
            name = item.get("function") or ""
            function = name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) else ""
            found[(line, function, alarm["alarm"], status, expression)] = None
    return sorted(found)


def generate(verdict, raw):
    timeout = verdict == "TIMEOUT"
    if verdict == "true":
        status = "proved reach_error unreachable"
    elif verdict in ("false", "false(unreach-call)"):
        status = "reported reach_error reachable"
    elif timeout:
        status = "timed out before a final verdict (60-second wall-clock limit)"
    elif verdict.startswith("unknown"):
        status = "unknown for reach_error reachability"
    else:
        status = "tool error; no verdict"
    lines = [f"Frama-C/Eva wrapper result: {status}."]
    console = (raw / "console.log").read_text(errors="replace")
    if verdict.startswith("unknown("):
        failure = verdict.partition("(")[2].removesuffix(")")
        # Published wrapper reasons are short phrases. Reject paths and arbitrary text.
        if re.fullmatch(r"(?:retcode: \d+, )?[A-Za-z0-9 _-]{1,75}", failure):
            lines.append(f"Wrapper diagnostic: {failure}.")
    if (
        "VLAs may only have their first dimension as variable" in console
        or "For multi-dimensional arrays, variable length is only supported on the first dimension" in console
    ):
        lines.append("The front end rejected a variable-length dimension after the first dimension.")
    try:
        snapshot = json.loads((raw / "eval.json").read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        lines.append("No complete Eva JSON snapshot is available.")
        return "\n".join(lines)

    if timeout:
        lines.append("The following evidence is from the last available intermediate snapshot.")
    functions = snapshot.get("reached_functions")
    if isinstance(functions, dict):
        if "reach_error" in functions:
            lines.append("Eva included reach_error in the abstract reached-functions set; the set may include infeasible executions.")
        else:
            lines.append("reach_error is absent from the Eva snapshot's abstract reached-functions set.")
    alarms = diagnostics(snapshot)
    if alarms:
        lines.append("Eva alarms below identify possible issues; evaluate their relevance to reach_error.")
        for line, function, kind, alarm_status, expression in alarms[:MAX_DIAGNOSTICS]:
            coordinates = [function] if function else []
            if line:
                coordinates.append(f"instrumented line {line}")
            place = f" in {', '.join(coordinates)}" if coordinates else ""
            lines.append(f"- {kind} ({alarm_status}){place}: {expression}")
        if len(alarms) > MAX_DIAGNOSTICS:
            lines.append(f"{len(alarms) - MAX_DIAGNOSTICS} additional diagnostics are in the raw output.")
    else:
        lines.append("The Eva snapshot contains no unresolved alarm properties.")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    with (args.run / "results.csv").open(newline="") as stream:
        results = list(csv.DictReader(stream))
    if len(results) != 100 or len({row["id"] for row in results}) != 100:
        raise ValueError("Expected 100 unique sample results")
    notes = [
        {"id": row["id"], "eva_notes": generate(row["status"], args.run / "raw" / row["id"])}
        for row in results
    ]
    with (args.run / "prompts.jsonl").open("w") as stream:
        for note in notes:
            stream.write(json.dumps(note, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
