"""Score the static verifier and paired DeepSeek answers on 100 tasks."""

import argparse
from collections import Counter
import csv
import json
from pathlib import Path


METHODS = ("symbiotic", "llm", "symbiotic_llm")
CLASSES = {"reachable": "YES", "unreachable": "NO"}
OUTCOMES = ("YES", "NO", "UNKNOWN", "TIMEOUT", "ERROR", "API_FAILURE")


def align(project, output):
    with (project / "llm/results/paired.csv").open(newline="") as stream:
        original = list(csv.DictReader(stream))
    with (output / "static/results.csv").open(newline="") as stream:
        static = list(csv.DictReader(stream))
    if not original or len(original) != len(static):
        raise ValueError(f"Mismatched task counts: llm={len(original)}, static={len(static)}")
    replies = {}
    for line in (output / "llm/responses.jsonl").read_text().splitlines():
        reply = json.loads(line)
        if reply["id"] in replies and replies[reply["id"]]["answer"] is not None:
            raise ValueError(f"Duplicate model response: {reply['id']}")
        replies[reply["id"]] = reply
    if set(replies) != {row["id"] for row in original}:
        raise ValueError("Missing or extra requests in the assisted arm")
    pairs = []
    for old, new in zip(original, static):
        if any(old[k] != new[k] for k in ("id", "task", "expected")):
            raise ValueError("Mismatched task identity or ground truth")
        models = replies[new["id"]]
        row = {
            "id": new["id"], "task": new["task"], "expected": new["expected"],
            "symbiotic": new["answer"], "llm": old["llm"],
            "symbiotic_llm": models["answer"] or "API_FAILURE",
            "tool_status": new["tool_status"], "phase": new["phase"],
            "return_code": new["return_code"], "wall_seconds": new["wall_seconds"],
            "artifacts": new["artifacts"],
        }
        if any(row[k] not in OUTCOMES for k in METHODS):
            raise ValueError(f"Unknown outcome for {row['id']}")
        pairs.append(row)
    return pairs


def score(rows, method):
    counts = Counter(row[method] for row in rows)
    confusion = Counter((row["expected"], row[method]) for row in rows)
    per_class = {}
    for label, answer in CLASSES.items():
        actual = sum(row["expected"] == answer for row in rows)
        correct = confusion[answer, answer]
        predicted = counts[answer]
        per_class[label] = {
            "actual": actual, "correct": correct, "predicted": predicted,
            "precision": correct / predicted if predicted else None, "recall": correct / actual,
            "f1": 2 * correct / (actual + predicted),
            "unknown": confusion[answer, "UNKNOWN"],
            "timeout": confusion[answer, "TIMEOUT"],
            "error": confusion[answer, "ERROR"],
            "api_failure": confusion[answer, "API_FAILURE"],
        }
    coverage = (counts["YES"] + counts["NO"]) / len(rows)
    return {
        **per_class, "balanced_accuracy": sum(r["recall"] for r in per_class.values()) / 2,
        "correct": sum(r["correct"] for r in per_class.values()), "coverage": coverage,
        "unknown": counts["UNKNOWN"], "timeout": counts["TIMEOUT"],
        "error": counts["ERROR"], "api_failure": counts["API_FAILURE"],
    }


def paired_changes(rows):
    changes = Counter((r["llm"] == r["expected"], r["symbiotic_llm"] == r["expected"]) for r in rows)
    return {"n": len(rows), "became_correct": changes[False, True], "became_incorrect": changes[True, False],
            "both_correct": changes[True, True], "neither_correct": changes[False, False]}


def render_tex(stats):
    method_names = ("Symbiotic", "DeepSeek", "Symbiotic + DeepSeek")
    methods = stats["methods"]
    end = r" \\"
    lines = [
        r"\documentclass{article}", r"\usepackage{booktabs}", r"\begin{document}",
        r"\begin{table}[ht]", r"\centering", r"\small",
        r"\begin{tabular}{@{}lrrr@{}}", r"\toprule",
        "Metric & " + " & ".join(method_names) + end, r"\midrule",
    ]
    for label in CLASSES:
        n = methods["symbiotic"][label]["actual"]
        lines.append(rf"\multicolumn{{4}}{{@{{}}l}}{{\textit{{{label.capitalize()} ($n={n}$)}}}}" + end)
        for metric in ("precision", "recall", "f1"):
            values = [methods[name][label][metric] for name in METHODS]
            lines.append(metric.capitalize() + " & " + " & ".join(format_percent(v) for v in values) + end)
        lines.append(r"\midrule")
    for metric in ("balanced_accuracy", "coverage", "unknown", "timeout", "error", "api_failure"):
        values = [methods[name][metric] for name in METHODS]
        text = [format_percent(v) if metric in ("balanced_accuracy", "coverage") else str(v) for v in values]
        label = metric.replace("_", " ").capitalize().replace("Api", "API")
        lines.append(label + " & " + " & ".join(text) + end)
    lines += [
        r"\bottomrule", r"\end{tabular}",
        rf"\caption{{Array reachability on {stats['n']} paired tasks. Each class recall uses",
        r"all tasks of that class. Abstentions, timeouts, and errors count as",
        r"misses for their true class. Balanced accuracy is the mean class recall.}",
        r"\end{table}", "",
        "We used the SV-COMP 2026 Symbiotic submission (11.0.0) with a 60-second wall-clock",
        "limit per task and six concurrent tasks. Both model results use DeepSeek-V4.1-Flash-1017.",
        "The pure model predictions come from the prior experiment on the identical program text.",
        r"\end{document}", "",
    ]
    return "\n".join(lines)


def format_percent(value):
    return "--" if value is None else rf"{100 * value:.1f}\%"


def main():
    base = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=base.parent)
    parser.add_argument("--output", type=Path, default=base)
    args = parser.parse_args()
    rows = align(args.project, args.output)
    undecided = [r for r in rows if r["symbiotic"] not in ("YES", "NO")]
    summary = {
        "n": len(rows), "methods": {method: score(rows, method) for method in METHODS},
        "paired_changes": paired_changes(rows),
        "paired_changes_on_symbiotic_undecided": paired_changes(undecided),
        "static_crashes": sum(r["symbiotic"] == "ERROR" and int(r["return_code"]) < 0 for r in rows),
    }
    with (args.output / "paired.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    report = json.dumps(summary, indent=2) + "\n"
    (args.output / "metrics.json").write_text(report)
    (args.output / "results.tex").write_text(render_tex(summary))
    print(report, end="")


if __name__ == "__main__":
    main()
