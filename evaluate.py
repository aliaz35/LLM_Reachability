"""Unified 5-way evaluation and LaTeX report generator for CS224 Array Reachability.

Methods:
  1. symbiotic            : Symbiotic 11 (static/symbolic verifier)
  2. llm_1turn            : DeepSeek (1-turn)
  3. llm_multiturn        : DeepSeek (Multi-turn Debate, no verifier)
  4. symbiotic_1turn      : Symbiotic + DeepSeek (1-turn notes)
  5. symbiotic_multiturn  : Symbiotic + DeepSeek (Multi-turn CEGIS)
"""

import argparse
from collections import Counter
import csv
import importlib.util
import json
from pathlib import Path


METHOD_ORDER = (
    "symbiotic",
    "llm_1turn",
    "llm_multiturn",
    "symbiotic_1turn",
    "symbiotic_multiturn",
)
OFFLINE_ROUTING_ORDER = (
    "route_llm_1turn",
    "route_symbiotic_1turn",
    "route_llm_multiturn",
)
OFFLINE_ROUTING_FALLBACKS = {
    "route_llm_1turn": "llm_1turn",
    "route_symbiotic_1turn": "symbiotic_1turn",
    "route_llm_multiturn": "llm_multiturn",
}
METHOD_LABELS = {
    "symbiotic": "Symbiotic 11",
    "llm_1turn": "DeepSeek (1-turn)",
    "llm_multiturn": "DeepSeek (Multi-turn)",
    "symbiotic_1turn": "Symbiotic + DeepSeek (1-turn)",
    "symbiotic_multiturn": "Symbiotic + DeepSeek (CEGIS)",
    "route_llm_1turn": "Static Route + DeepSeek (1-turn)*",
    "route_symbiotic_1turn": "Static Route + Symbiotic 1-turn*",
    "route_llm_multiturn": "Static Route + Debate*",
}
CLASSES = {"reachable": "YES", "unreachable": "NO"}


def _load_tasks_module(project: Path):
    spec = importlib.util.spec_from_file_location("project_tasks", project / "tasks.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_static_csv(path: Path) -> dict[str, dict]:
    records = {}
    with path.open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            records[row["id"]] = {
                "answer": row["answer"],
                "rounds": 0,
                "seconds": float(row.get("wall_seconds") or 0.0),
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "probe_calls": 0,
                "probe_confirmed": False,
                "early_stop": "symbiotic_static",
            }
    return records


def _load_jsonl_responses(path: Path, *, default_rounds: int = 1, arm_filter: str | None = None) -> dict[str, dict]:
    records = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if arm_filter is not None and row.get("arm", arm_filter) != arm_filter:
            continue
        usage = row.get("usage") or {}
        records[row["id"]] = {
            "answer": row.get("answer") or "API_FAILURE",
            "rounds": int(row["rounds"]) if "rounds" in row else default_rounds,
            "seconds": float(row.get("seconds") or 0.0),
            "prompt_tokens": int(usage.get("prompt_tokens") or 0),
            "completion_tokens": int(usage.get("completion_tokens") or 0),
            "total_tokens": int(usage.get("total_tokens") or 0),
            "probe_calls": int(row.get("probe_calls") or 0),
            "probe_confirmed": bool(row.get("probe_confirmed", False)),
            "early_stop": row.get("early_stop") or "",
        }
    return records


def combine_static_routing(
    static_preds: dict[str, dict],
    fallback_preds: dict[str, dict],
) -> dict[str, dict]:
    """Offline routing: adopt determinate Symbiotic YES/NO; else fall back to LLM.

    Routing reads only static tool verdicts (ground truth is never consulted).
    Tasks handled directly by the static tool have 0 LLM rounds and 0 LLM tokens;
    static analysis time is tracked separately in ``static_seconds``.
    """
    combined: dict[str, dict] = {}
    for task_id, static_rec in static_preds.items():
        if task_id not in fallback_preds:
            continue
        if static_rec["answer"] in ("YES", "NO"):
            combined[task_id] = {
                "answer": static_rec["answer"],
                "rounds": 0,
                "seconds": 0.0,
                "static_seconds": float(static_rec.get("seconds") or 0.0),
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "probe_calls": 0,
                "probe_confirmed": False,
                "early_stop": "symbiotic_static",
            }
        else:
            fb = dict(fallback_preds[task_id])
            fb["static_seconds"] = float(static_rec.get("seconds") or 0.0)
            combined[task_id] = fb
    return combined


def compute_method_metrics(tasks: list[dict], preds: dict[str, dict]) -> dict:
    n = len(tasks)
    rows = []
    for t in tasks:
        rec = preds.get(t["id"])
        if rec is None:
            raise ValueError(f"Missing prediction for task {t['id']}")
        rows.append((t["expected"], rec))

    counts = Counter(rec["answer"] for _, rec in rows)
    confusion = Counter((exp, rec["answer"]) for exp, rec in rows)

    per_class = {}
    for label, ans in CLASSES.items():
        actual = sum(exp == ans for exp, _ in rows)
        correct = confusion[ans, ans]
        predicted = counts[ans]
        per_class[label] = {
            "actual": actual,
            "correct": correct,
            "predicted": predicted,
            "precision": correct / predicted if predicted else None,
            "recall": correct / actual if actual else None,
            "f1": (2 * correct / (actual + predicted)) if (actual + predicted) else None,
        }

    recalls = [per_class[c]["recall"] for c in CLASSES if per_class[c]["recall"] is not None]
    bal_acc = sum(recalls) / len(recalls) if recalls else None
    total_correct = sum(per_class[c]["correct"] for c in CLASSES)
    coverage = (counts["YES"] + counts["NO"]) / n if n else 0.0

    total_rounds = sum(rec["rounds"] for _, rec in rows)
    total_seconds = round(sum(rec["seconds"] for _, rec in rows), 3)
    static_seconds = round(sum(float(rec.get("static_seconds") or 0.0) for _, rec in rows), 3)
    prompt_tokens = sum(rec["prompt_tokens"] for _, rec in rows)
    completion_tokens = sum(rec["completion_tokens"] for _, rec in rows)
    total_tokens = sum(rec["total_tokens"] for _, rec in rows)
    probe_calls = sum(rec["probe_calls"] for _, rec in rows)
    probe_confirmed = sum(1 for _, rec in rows if rec["probe_confirmed"])
    early_stops = dict(Counter(rec["early_stop"] for _, rec in rows if rec["early_stop"]))

    return {
        **per_class,
        "correct": total_correct,
        "accuracy": total_correct / n if n else None,
        "balanced_accuracy": bal_acc,
        "coverage": coverage,
        "unknown": counts["UNKNOWN"],
        "timeout": counts["TIMEOUT"],
        "error": counts["ERROR"],
        "api_failure": counts["API_FAILURE"],
        "avg_rounds": round(total_rounds / n, 3) if n else 0.0,
        "total_rounds": total_rounds,
        "total_seconds": total_seconds,
        "static_seconds": static_seconds,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "probe_calls": probe_calls,
        "probe_confirmed": probe_confirmed,
        "early_stops": early_stops,
    }


def _fmt_pct(val) -> str:
    return "--" if val is None else rf"{100 * val:.1f}\%"


def _fmt_pct_plain(val) -> str:
    return "--" if val is None else f"{100 * val:.1f}%"


def _ordered_methods(methods: dict) -> list[str]:
    ordered = [m for m in (*METHOD_ORDER, *OFFLINE_ROUTING_ORDER) if m in methods]
    for m in methods:
        if m not in ordered:
            ordered.append(m)
    return ordered


def render_latex(report: dict) -> str:
    methods = report["methods"]
    active = _ordered_methods(methods)
    n = report["n"]
    pos = report["reachable"]
    neg = n - pos

    lines = [
        r"\documentclass{article}",
        r"\usepackage{booktabs}",
        r"\usepackage[margin=0.8in]{geometry}",
        r"\begin{document}",
        r"\begin{table}[ht]",
        r"\centering",
        r"\small",
        r"\begin{tabular}{@{}lrrrrrrrrrr@{}}",
        r"\toprule",
        r"Method & \multicolumn{3}{c}{Reachable (\texttt{YES}, $n=" + str(pos) + r"$)} & "
        r"\multicolumn{3}{c}{Unreachable (\texttt{NO}, $n=" + str(neg) + r"$)} & "
        r"Bal. Acc. & Cov. & Avg Rnd & Tokens \\",
        r"\cmidrule(lr){2-4} \cmidrule(lr){5-7}",
        r" & Prec & Rec & F1 & Prec & Rec & F1 & & & & \\",
        r"\midrule",
    ]
    for name in active:
        st = methods[name]
        r_cls = st["reachable"]
        u_cls = st["unreachable"]
        row_cells = [
            METHOD_LABELS[name],
            _fmt_pct(r_cls["precision"]),
            _fmt_pct(r_cls["recall"]),
            _fmt_pct(r_cls["f1"]),
            _fmt_pct(u_cls["precision"]),
            _fmt_pct(u_cls["recall"]),
            _fmt_pct(u_cls["f1"]),
            _fmt_pct(st["balanced_accuracy"]),
            _fmt_pct(st["coverage"]),
            f"{st['avg_rounds']:.2f}",
            f"{st['total_tokens']:,}",
        ]
        lines.append(" & ".join(row_cells) + r" \\")
    lines += [
        r"\bottomrule",
        r"\end{tabular}",
        rf"\caption{{Comparison of five verification configurations on \texttt{{{report['dataset']}}} "
        rf"($n={n}$, {pos} reachable, {neg} unreachable) under SV-COMP ILP32 \texttt{{unreach-call}} semantics. "
        r"Timeouts, errors, and abstentions count as misses for their true class. "
        r"Tokens report total LLM prompt+completion tokens across all tasks.}",
        r"\end{table}",
        r"\end{document}",
        "",
    ]
    return "\n".join(lines)


def print_console_table(report: dict):
    methods = report["methods"]
    active = _ordered_methods(methods)
    header = (
        f"{'Method':<32} {'Acc':>6} {'Y-P':>6} {'Y-R':>6} {'Y-F1':>6} "
        f"{'N-P':>6} {'N-R':>6} {'BalAcc':>7} {'Cov':>6} {'Rnd':>5} {'Time(s)':>8} {'Tokens':>9}"
    )
    print(header)
    print("-" * len(header))
    for m in active:
        st = methods[m]
        y = st["reachable"]
        no = st["unreachable"]
        print(
            f"{METHOD_LABELS[m]:<32} "
            f"{_fmt_pct_plain(st['accuracy']):>6} "
            f"{_fmt_pct_plain(y['precision']):>6} "
            f"{_fmt_pct_plain(y['recall']):>6} "
            f"{_fmt_pct_plain(y['f1']):>6} "
            f"{_fmt_pct_plain(no['precision']):>6} "
            f"{_fmt_pct_plain(no['recall']):>6} "
            f"{_fmt_pct_plain(st['balanced_accuracy']):>7} "
            f"{_fmt_pct_plain(st['coverage']):>6} "
            f"{st['avg_rounds']:>5.2f} "
            f"{st['total_seconds']:>8.1f} "
            f"{st['total_tokens']:>9,}"
        )


def main():
    default_project = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=default_project)
    parser.add_argument("--dataset", type=str, default="sample100.set")
    parser.add_argument("--ids", nargs="+", default=None)
    parser.add_argument("--output", type=Path, default=default_project / "results/comparison")
    parser.add_argument("--symbiotic-static", type=Path, default=default_project / "symbiotic/static/results.csv")
    parser.add_argument("--llm-1turn", type=Path, default=default_project / "llm/results/responses.jsonl")
    parser.add_argument("--llm-multiturn", type=Path, default=default_project / "llm/multiturn/responses.jsonl")
    parser.add_argument("--symbiotic-1turn", type=Path, default=default_project / "symbiotic/llm/responses.jsonl")
    parser.add_argument("--symbiotic-multiturn", type=Path, default=default_project / "symbiotic/multiturn/responses.jsonl")
    parser.add_argument("--allow-missing", action="store_true", help="Skip methods whose output file does not exist yet")
    parser.add_argument("--include-offline-routing", action="store_true", help="Include offline static-routing hybrid baselines")
    parser.add_argument("--verify-hash", action="store_true", help="Verify input C source SHA-256 hashes against tasks.csv")
    args = parser.parse_args()

    tasks_mod = _load_tasks_module(args.project)
    tasks = tasks_mod.load_dataset(args.project, args.dataset, verify_hash=args.verify_hash)
    if args.ids is not None:
        wanted = set(args.ids)
        tasks = [t for t in tasks if t["id"] in wanted]
        if not tasks:
            parser.error("No matching task IDs found in dataset")

    sources = {
        "symbiotic": (args.symbiotic_static, lambda p: _load_static_csv(p)),
        "llm_1turn": (args.llm_1turn, lambda p: _load_jsonl_responses(p, default_rounds=1, arm_filter="llm")),
        "llm_multiturn": (args.llm_multiturn, lambda p: _load_jsonl_responses(p, default_rounds=3)),
        "symbiotic_1turn": (args.symbiotic_1turn, lambda p: _load_jsonl_responses(p, default_rounds=1)),
        "symbiotic_multiturn": (args.symbiotic_multiturn, lambda p: _load_jsonl_responses(p, default_rounds=3)),
    }

    loaded: dict[str, dict[str, dict]] = {}
    for name in METHOD_ORDER:
        path, loader = sources[name]
        if not path.is_file():
            if args.allow_missing:
                continue
            raise FileNotFoundError(f"Missing result file for {name}: {path} (use --allow-missing to skip)")
        loaded[name] = loader(path)

    if not loaded:
        parser.error("No result files were found to evaluate")

    if args.include_offline_routing and "symbiotic" in loaded:
        for route_name, fb_name in OFFLINE_ROUTING_FALLBACKS.items():
            if fb_name in loaded:
                loaded[route_name] = combine_static_routing(loaded["symbiotic"], loaded[fb_name])

    methods_report = {
        name: compute_method_metrics(tasks, preds)
        for name, preds in loaded.items()
    }
    report = {
        "dataset": args.dataset,
        "n": len(tasks),
        "reachable": sum(t["expected"] == "YES" for t in tasks),
        "unreachable": sum(t["expected"] == "NO" for t in tasks),
        "methods": methods_report,
    }

    args.output.mkdir(parents=True, exist_ok=True)
    # Write aligned paired CSV
    paired_rows = []
    for t in tasks:
        row = {"id": t["id"], "task": t["task"], "expected": t["expected"]}
        for name in loaded:
            row[name] = loaded[name][t["id"]]["answer"]
        paired_rows.append(row)
    with (args.output / "paired.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(paired_rows[0].keys()))
        writer.writeheader()
        writer.writerows(paired_rows)

    (args.output / "metrics.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.output / "comparison.tex").write_text(render_latex(report), encoding="utf-8")
    print_console_table(report)


if __name__ == "__main__":
    main()
