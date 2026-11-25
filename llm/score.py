"""Score the paired predictions and render a standalone LaTeX table."""

import argparse
from collections import Counter
import csv
import json
from pathlib import Path


METHODS = {
    "frama_c": "Frama-C",
    "llm": "LLM",
    "frama_c_llm": "Frama-C + LLM",
}


def get_outcomes(project, output):
    sample = project / "sample100.set"
    if not sample.exists():
        sample = project / "frama-c/sample100.set"
    files = [line.removeprefix("../") for line in sample.read_text().splitlines()]
    baseline_path = project / "frama-c/results/sample100/eva2027-23483093/results.csv"
    with baseline_path.open(newline="") as stream:
        baseline = list(csv.DictReader(stream))
    if len(files) != 100 or len(set(files)) != 100 or files != [row["task"] for row in baseline]:
        raise ValueError("Baseline and sample100.set disagree")
    responses = {}
    for line in (output / "responses.jsonl").read_text().splitlines():
        result = json.loads(line)
        key = result["id"], result["arm"]
        if key in responses and responses[key]["answer"] is not None:
            raise ValueError(f"More than one submitted answer for {key}")
        responses[key] = result
    expected_responses = {(row["id"], arm) for row in baseline for arm in ("llm", "frama_c_llm")}
    if set(responses) != expected_responses:
        raise ValueError(f"Expected all 200 responses or recorded API failures; found {len(responses)}")
    pairs = []
    for row in baseline:
        task_id = row["id"]
        verdict = row["status"]
        frama = "NO" if verdict == "true" else "YES" if verdict in ("false", "false(unreach-call)") else "UNKNOWN"
        pairs.append({
            "id": task_id, "task": row["task"],
            "expected": {"true": "NO", "false": "YES"}[row["expected"]], "frama_c": frama,
            "frama_c_raw": verdict,
            **{arm: responses[task_id, arm]["answer"] or "API_FAILURE" for arm in ("llm", "frama_c_llm")},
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


def render_tex(metrics, transitions, n, positives):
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
\caption{{Array reachability on the same {n} SV-COMP tasks ({positives} reachable).
The positive class is a feasible call to \texttt{{reach\_error}}.
Precision uses positive predictions. Recall and F1 count all undetected reachable cases as missed,
including abstentions. Coverage counts determinate answers.
A dash denotes undefined precision when no positive answer was emitted.}}
\end{{table}}

Both LLM settings use DeepSeek-V4.1-Flash-1017 and the same program text.
The assisted setting additionally receives the matching Frama-C/Eva diagnostics.
Adding those diagnostics changed {transitions["not_correct_to_correct"]} cases to correct and
{transitions["correct_to_not_correct"]} cases away from correct.
\end{{document}}
"""
    return head + "\n".join(rows) + footer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parent / "results")
    args = parser.parse_args()
    pairs = get_outcomes(args.project, args.output)
    scores = {method: score(pairs, method) for method in METHODS}
    changes = Counter((row["llm"] == row["expected"], row["frama_c_llm"] == row["expected"]) for row in pairs)
    changes = {
        "not_correct_to_correct": changes[False, True], "correct_to_not_correct": changes[True, False],
        "both_correct": changes[True, True], "neither_correct": changes[False, False],
    }
    with (args.output / "paired.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=pairs[0])
        writer.writeheader()
        writer.writerows(pairs)
    report = {"n": len(pairs), "reachable": sum(row["expected"] == "YES" for row in pairs),
              "methods": scores, "llm_paired_changes": changes}
    encoded = json.dumps(report, indent=2) + "\n"
    (args.output / "metrics.json").write_text(encoded)
    (args.output.parent / "results.tex").write_text(render_tex(scores, changes, report["n"], report["reachable"]))
    print(encoded, end="")


if __name__ == "__main__":
    main()
