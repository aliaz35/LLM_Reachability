"""Score the pure DeepSeek predictions and render a standalone LaTeX table."""

import argparse
from collections import Counter
import csv
import importlib.util
import json
from pathlib import Path


METHODS = {
    "llm": "DeepSeek (1-turn)",
}


def _load_tasks_module(project):
    spec = importlib.util.spec_from_file_location("project_tasks", Path(project) / "tasks.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def get_outcomes(project, output, dataset="sample100.set"):
    tasks_mod = _load_tasks_module(project)
    tasks = tasks_mod.load_dataset(project, dataset)
    responses = {}
    for line in (output / "responses.jsonl").read_text().splitlines():
        if not line.strip():
            continue
        result = json.loads(line)
        if result.get("arm", "llm") != "llm":
            continue
        task_id = result["id"]
        if task_id in responses and responses[task_id]["answer"] is not None:
            raise ValueError(f"More than one submitted answer for {task_id}")
        responses[task_id] = result
    expected_ids = {row["id"] for row in tasks}
    if set(responses) != expected_ids:
        raise ValueError(f"Expected {len(expected_ids)} responses or recorded API failures; found {len(responses)}")
    pairs = []
    for row in tasks:
        task_id = row["id"]
        pairs.append({
            "id": task_id,
            "task": row["task"],
            "expected": row["expected"],
            "llm": responses[task_id]["answer"] or "API_FAILURE",
        })
    return pairs


def score(pairs, method):
    counts = Counter((row["expected"], row[method]) for row in pairs)
    tp, fp = counts["YES", "YES"], counts["NO", "YES"]
    fn, tn = counts["YES", "NO"], counts["NO", "NO"]
    positives = sum(row["expected"] == "YES" for row in pairs)
    missed = positives - tp
    denominator = 2 * tp + fp + missed
    covered = tp + fp + fn + tn
    return {
        "tp": tp, "fp": fp, "tn": tn, "fn": fn, "missed_positives": missed,
        "unknown": sum(row[method] == "UNKNOWN" for row in pairs),
        "api_failures": sum(row[method] == "API_FAILURE" for row in pairs),
        "correct": tp + tn,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / positives if positives else None,
        "f1": 2 * tp / denominator if denominator else None,
        "coverage": covered / len(pairs),
    }


def percent(number):
    return "--" if number is None else rf"{100 * number:.1f}\%"


def render_tex(metrics, n, positives):
    head = r"""\documentclass{article}
\usepackage{booktabs}
\begin{document}
\begin{table}[ht]
\centering
\begin{tabular}{lrrrrrrr}
\toprule
Method & TP & FP & Missed & Precision & Recall & F1 & Coverage \\
\midrule
"""
    rows = []
    for name, stats in metrics.items():
        values = [str(stats[k]) for k in ("tp", "fp", "missed_positives")]
        values.extend(percent(stats[k]) for k in ("precision", "recall", "f1", "coverage"))
        rows.append(" & ".join([METHODS[name], *values]) + r" \\")
    footer = rf"""
\bottomrule
\end{{tabular}}
\caption{{Array reachability on {n} SV-COMP tasks ({positives} reachable).
The positive class is a feasible call to \texttt{{reach\_error}}.
Precision uses positive predictions. Recall and F1 count all undetected reachable cases as missed,
including abstentions. Coverage counts determinate answers.}}
\end{{table}}

The pure LLM baseline uses DeepSeek-V4.1-Flash-1017 on sanitized program text.
\end{{document}}
"""
    return head + "\n".join(rows) + footer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--dataset", type=str, default="sample100.set")
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parent / "results")
    args = parser.parse_args()
    pairs = get_outcomes(args.project, args.output, args.dataset)
    scores = {method: score(pairs, method) for method in METHODS}
    with (args.output / "paired.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=pairs[0])
        writer.writeheader()
        writer.writerows(pairs)
    report = {
        "dataset": args.dataset,
        "n": len(pairs),
        "reachable": sum(row["expected"] == "YES" for row in pairs),
        "methods": scores,
    }
    encoded = json.dumps(report, indent=2) + "\n"
    (args.output / "metrics.json").write_text(encoded)
    (args.output.parent / "results.tex").write_text(render_tex(scores, report["n"], report["reachable"]))
    print(encoded, end="")


if __name__ == "__main__":
    main()
