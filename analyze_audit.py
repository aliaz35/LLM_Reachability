"""Reproducible P0 offline audit analysis script for CS224 Array Reachability.

Computes all P0 verification metrics directly from raw result files without
hardcoding numbers, writing derived JSON/CSV/Markdown artifacts to an
independent output directory (default: results/audit_analysis).
"""

import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import importlib.util
import json
from pathlib import Path
import statistics


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _read_jsonl_stats(path: Path, *, arm_filter: str | None = None) -> dict:
    raw_lines = 0
    filtered_rows = 0
    seen_ids: Counter = Counter()
    failures = 0
    non_empty_failures_field = 0
    fingerprints: Counter = Counter()
    models: Counter = Counter()
    last_by_id: dict[str, dict] = {}

    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        raw_lines += 1
        row = json.loads(line)
        if arm_filter is not None and row.get("arm", arm_filter) != arm_filter:
            continue
        filtered_rows += 1
        tid = row["id"]
        seen_ids[tid] += 1
        if row.get("answer") in (None, "", "API_FAILURE"):
            failures += 1
        if row.get("failures"):
            non_empty_failures_field += 1
        if row.get("system_fingerprint"):
            fingerprints[row["system_fingerprint"]] += 1
        if row.get("model"):
            models[row["model"]] += 1
        for tr in row.get("trace") or []:
            if tr.get("system_fingerprint"):
                fingerprints[tr["system_fingerprint"]] += 1
            if tr.get("model"):
                models[tr["model"]] += 1
            if tr.get("failures"):
                non_empty_failures_field += 1
        last_by_id[tid] = row

    dup_ids = {k: v for k, v in seen_ids.items() if v > 1}
    return {
        "path": str(path),
        "raw_lines": raw_lines,
        "filtered_rows": filtered_rows,
        "unique_ids": len(last_by_id),
        "duplicate_extra_rows": filtered_rows - len(last_by_id),
        "duplicate_ids": dup_ids,
        "failure_rows": failures,
        "rows_or_turns_with_failures_field": non_empty_failures_field,
        "models": dict(models),
        "system_fingerprints": dict(fingerprints),
        "records": last_by_id,
    }


def _read_paired_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def _verify_hashes(tasks: list[dict], source_root: Path) -> dict:
    verified = 0
    missing = []
    mismatched = []
    for t in tasks:
        src = source_root / t["input_file"]
        if not src.is_file():
            missing.append(t["input_file"])
            continue
        digest = hashlib.sha256(src.read_bytes()).hexdigest()
        if t.get("input_sha256") and digest != t["input_sha256"]:
            mismatched.append(t["task"])
        else:
            verified += 1
    return {
        "source_root": str(source_root),
        "total": len(tasks),
        "verified": verified,
        "missing_count": len(missing),
        "mismatched_count": len(mismatched),
        "mismatched": mismatched[:10],
    }


def _transition_stats(tasks: list[dict], pred_a: dict[str, str], pred_b: dict[str, str]) -> dict:
    def _empty():
        return {
            "n": 0,
            "a_correct": 0,
            "b_correct": 0,
            "net_delta": 0,
            "both_correct": 0,
            "fixed": 0,
            "regressed": 0,
            "both_wrong": 0,
        }

    out = {"all": _empty(), "expected_YES": _empty(), "expected_NO": _empty()}
    for t in tasks:
        tid = t["id"]
        exp = t["expected"]
        ok_a = pred_a[tid] == exp
        ok_b = pred_b[tid] == exp
        for bucket_name in ("all", f"expected_{exp}"):
            b = out[bucket_name]
            b["n"] += 1
            b["a_correct"] += int(ok_a)
            b["b_correct"] += int(ok_b)
            if ok_a and ok_b:
                b["both_correct"] += 1
            elif (not ok_a) and ok_b:
                b["fixed"] += 1
            elif ok_a and (not ok_b):
                b["regressed"] += 1
            else:
                b["both_wrong"] += 1
            b["net_delta"] = b["b_correct"] - b["a_correct"]
    return out


def _normalize_verdict(val) -> str:
    s = str(val or "").strip().upper()
    return s if s in ("YES", "NO", "UNKNOWN") else "UNKNOWN"


def main():
    default_project = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=default_project)
    parser.add_argument(
        "--source-root",
        type=Path,
        default=None,
        help="Optional root containing sv-benchmarks/ for SHA-256 verification (defaults to --project)",
    )
    parser.add_argument("--verify-hash", action="store_true", help="Require SHA-256 verification of all task sources")
    parser.add_argument("--output", type=Path, default=default_project / "results/audit_analysis")
    args = parser.parse_args()

    project = args.project.resolve()
    source_root = (args.source_root or project).resolve()
    tasks_mod = _load_module("project_tasks", project / "tasks.py")
    eval_mod = _load_module("project_evaluate", project / "evaluate.py")

    # 1. Load datasets and check alignment / subset relationship
    if args.verify_hash and source_root == project:
        tasks_427 = tasks_mod.load_dataset(project, "valid_sample.set", verify_hash=True)
        tasks_100 = tasks_mod.load_dataset(project, "sample100.set", verify_hash=True)
        hash_check_427 = {"source_root": str(source_root), "total": len(tasks_427), "verified": len(tasks_427), "missing_count": 0, "mismatched_count": 0}
        hash_check_100 = {"source_root": str(source_root), "total": len(tasks_100), "verified": len(tasks_100), "missing_count": 0, "mismatched_count": 0}
    else:
        tasks_427 = tasks_mod.load_dataset(project, "valid_sample.set", verify_hash=False)
        tasks_100 = tasks_mod.load_dataset(project, "sample100.set", verify_hash=False)
        hash_check_427 = _verify_hashes(tasks_427, source_root)
        hash_check_100 = _verify_hashes(tasks_100, source_root)
        if args.verify_hash and (hash_check_427["missing_count"] or hash_check_427["mismatched_count"]):
            raise RuntimeError(f"Hash verification failed: {hash_check_427}")

    task_427_by_id = {t["id"]: t for t in tasks_427}
    task_427_by_path = {t["task"]: t for t in tasks_427}
    task_100_paths = {t["task"] for t in tasks_100}
    subset_100_in_427 = task_100_paths.issubset(set(task_427_by_path))

    # Load raw responses & audit duplicates/failures
    raw_427_paths = {
        "llm_1turn": (project / "results/full427/llm_1turn/responses.jsonl", "llm"),
        "llm_multiturn": (project / "results/full427/llm_multiturn/responses.jsonl", None),
        "symbiotic_1turn": (project / "results/full427/symbiotic_1turn/responses.jsonl", None),
        "symbiotic_multiturn": (project / "results/full427/symbiotic_multiturn/responses.jsonl", None),
    }
    raw_100_paths = {
        "llm_1turn": (project / "llm/results/responses.jsonl", "llm"),
        "llm_multiturn": (project / "llm/multiturn/responses.jsonl", None),
        "symbiotic_1turn": (project / "symbiotic/llm/responses.jsonl", None),
        "symbiotic_multiturn": (project / "symbiotic/multiturn/responses.jsonl", None),
    }

    jsonl_audit_427 = {k: _read_jsonl_stats(p, arm_filter=arm) for k, (p, arm) in raw_427_paths.items()}
    jsonl_audit_100 = {k: _read_jsonl_stats(p, arm_filter=arm) for k, (p, arm) in raw_100_paths.items()}

    # Load standardized predictions via evaluate.py loaders
    loaded_427 = {
        "symbiotic": eval_mod._load_static_csv(project / "results/full427/symbiotic_static/results.csv"),
        "llm_1turn": eval_mod._load_jsonl_responses(project / "results/full427/llm_1turn/responses.jsonl", default_rounds=1, arm_filter="llm"),
        "llm_multiturn": eval_mod._load_jsonl_responses(project / "results/full427/llm_multiturn/responses.jsonl", default_rounds=3),
        "symbiotic_1turn": eval_mod._load_jsonl_responses(project / "results/full427/symbiotic_1turn/responses.jsonl", default_rounds=1),
        "symbiotic_multiturn": eval_mod._load_jsonl_responses(project / "results/full427/symbiotic_multiturn/responses.jsonl", default_rounds=3),
    }
    loaded_100 = {
        "symbiotic": eval_mod._load_static_csv(project / "symbiotic/static/results.csv"),
        "llm_1turn": eval_mod._load_jsonl_responses(project / "llm/results/responses.jsonl", default_rounds=1, arm_filter="llm"),
        "llm_multiturn": eval_mod._load_jsonl_responses(project / "llm/multiturn/responses.jsonl", default_rounds=3),
        "symbiotic_1turn": eval_mod._load_jsonl_responses(project / "symbiotic/llm/responses.jsonl", default_rounds=1),
        "symbiotic_multiturn": eval_mod._load_jsonl_responses(project / "symbiotic/multiturn/responses.jsonl", default_rounds=3),
    }

    for rname, fb in eval_mod.OFFLINE_ROUTING_FALLBACKS.items():
        loaded_427[rname] = eval_mod.combine_static_routing(loaded_427["symbiotic"], loaded_427[fb])
        loaded_100[rname] = eval_mod.combine_static_routing(loaded_100["symbiotic"], loaded_100[fb])

    # Verify paired.csv exact match
    paired_427_csv = _read_paired_csv(project / "results/full427/comparison/paired.csv")
    paired_100_csv = _read_paired_csv(project / "results/sample100_comparison/paired.csv")

    paired_427_mismatches = []
    for row in paired_427_csv:
        tid = row["id"]
        t = task_427_by_id[tid]
        if row["task"] != t["task"] or row["expected"] != t["expected"]:
            paired_427_mismatches.append((tid, "metadata"))
        for m in eval_mod.METHOD_ORDER:
            if row[m] != loaded_427[m][tid]["answer"]:
                paired_427_mismatches.append((tid, m))

    paired_100_mismatches = []
    task_100_by_id = {t["id"]: t for t in tasks_100}
    for row in paired_100_csv:
        tid = row["id"]
        t = task_100_by_id[tid]
        if row["task"] != t["task"] or row["expected"] != t["expected"]:
            paired_100_mismatches.append((tid, "metadata"))
        for m in eval_mod.METHOD_ORDER:
            if row[m] != loaded_100[m][tid]["answer"]:
                paired_100_mismatches.append((tid, m))

    # Check task field consistency inside raw JSONL files (where present)
    task_alignment_mismatches = []
    for name, info in jsonl_audit_427.items():
        for tid, rec in info["records"].items():
            if "task" in rec and rec["task"] != task_427_by_id[tid]["task"]:
                task_alignment_mismatches.append((name, tid, rec["task"], task_427_by_id[tid]["task"]))

    metrics_427 = {m: eval_mod.compute_method_metrics(tasks_427, preds) for m, preds in loaded_427.items()}
    metrics_100 = {m: eval_mod.compute_method_metrics(tasks_100, preds) for m, preds in loaded_100.items()}

    section1 = {
        "full427_n": len(tasks_427),
        "full427_yes": sum(t["expected"] == "YES" for t in tasks_427),
        "full427_no": sum(t["expected"] == "NO" for t in tasks_427),
        "sample100_n": len(tasks_100),
        "sample100_yes": sum(t["expected"] == "YES" for t in tasks_100),
        "sample100_no": sum(t["expected"] == "NO" for t in tasks_100),
        "sample100_subset_of_full427": subset_100_in_427,
        "hash_verification_427": hash_check_427,
        "hash_verification_100": hash_check_100,
        "paired_427_mismatches": paired_427_mismatches,
        "paired_100_mismatches": paired_100_mismatches,
        "task_alignment_mismatches": task_alignment_mismatches,
        "jsonl_audit_427": {k: {fk: fv for fk, fv in v.items() if fk != "records"} for k, v in jsonl_audit_427.items()},
        "jsonl_audit_100": {k: {fk: fv for fk, fv in v.items() if fk != "records"} for k, v in jsonl_audit_100.items()},
        "main_metrics_427": metrics_427,
        "main_metrics_100": metrics_100,
    }

    # 2. Evidence guidance breakdown: llm_1turn vs symbiotic_1turn grouped by symbiotic verdict
    pred_llm1 = {tid: rec["answer"] for tid, rec in loaded_427["llm_1turn"].items()}
    pred_sym1 = {tid: rec["answer"] for tid, rec in loaded_427["symbiotic_1turn"].items()}
    groups_by_sym = {"YES": [], "NO": [], "INCONCLUSIVE": []}
    for t in tasks_427:
        sv = loaded_427["symbiotic"][t["id"]]["answer"]
        key = sv if sv in ("YES", "NO") else "INCONCLUSIVE"
        groups_by_sym[key].append(t)

    section2 = {
        "overall": _transition_stats(tasks_427, pred_llm1, pred_sym1),
        "by_symbiotic_verdict": {
            g: _transition_stats(ts, pred_llm1, pred_sym1)
            for g, ts in groups_by_sym.items()
        },
        "sample100_static_yes_veto_check": {
            "static_yes_total": sum(1 for t in tasks_100 if loaded_100["symbiotic"][t["id"]]["answer"] == "YES"),
            "symbiotic_1turn_agreed_yes": sum(
                1 for t in tasks_100
                if loaded_100["symbiotic"][t["id"]]["answer"] == "YES"
                and loaded_100["symbiotic_1turn"][t["id"]]["answer"] == "YES"
            ),
            "symbiotic_1turn_vetoed": sum(
                1 for t in tasks_100
                if loaded_100["symbiotic"][t["id"]]["answer"] == "YES"
                and loaded_100["symbiotic_1turn"][t["id"]]["answer"] != "YES"
            ),
            "sample100_symbiotic_1turn_fingerprints": jsonl_audit_100["symbiotic_1turn"]["system_fingerprints"],
            "full427_symbiotic_1turn_fingerprints": jsonl_audit_427["symbiotic_1turn"]["system_fingerprints"],
        },
    }

    # 3. Direct tool adoption (offline routing) & 289 undecided slice
    undecided_tasks = groups_by_sym["INCONCLUSIVE"]
    section3 = {
        "full427_offline_routing_correct": {
            m: metrics_427[m]["correct"]
            for m in ("route_llm_1turn", "route_symbiotic_1turn", "route_llm_multiturn", "llm_multiturn", "symbiotic_multiturn")
        },
        "sample100_offline_routing_correct": {
            m: metrics_100[m]["correct"]
            for m in ("route_llm_1turn", "route_symbiotic_1turn", "route_llm_multiturn", "llm_multiturn", "symbiotic_multiturn")
        },
        "full427_undecided_289": {
            "n": len(undecided_tasks),
            "expected_YES": sum(t["expected"] == "YES" for t in undecided_tasks),
            "expected_NO": sum(t["expected"] == "NO" for t in undecided_tasks),
            "methods": {
                m: eval_mod.compute_method_metrics(undecided_tasks, loaded_427[m])
                for m in ("llm_1turn", "symbiotic_1turn", "llm_multiturn", "symbiotic_multiturn")
            },
        },
    }

    # 4. Multi-turn Debate per-round trajectory (llm_multiturn)
    debate_raw = jsonl_audit_427["llm_multiturn"]["records"]
    round_preds = {1: {}, 2: {}, 3: {}}
    round_tokens = {1: 0, 2: 0, 3: 0}
    for t in tasks_427:
        tid = t["id"]
        rec = debate_raw[tid]
        trace_by_r = {tr["round"]: tr for tr in rec.get("trace") or []}
        for r in (1, 2, 3):
            tr = trace_by_r.get(r)
            if tr and tr.get("usage"):
                round_tokens[r] += int(tr["usage"].get("total_tokens") or 0)
            if not tr or not tr.get("ok") or not isinstance(tr.get("parsed"), dict):
                ans = "API_FAILURE"
            else:
                parsed = tr["parsed"]
                if r == 1:
                    ans = _normalize_verdict(parsed.get("stance"))
                elif r == 2:
                    ans = _normalize_verdict(parsed.get("alternative_stance"))
                else:
                    ans = _normalize_verdict(parsed.get("answer"))
            round_preds[r][tid] = {
                "answer": ans,
                "rounds": r,
                "seconds": float((tr or {}).get("seconds") or 0.0),
                "prompt_tokens": int(((tr or {}).get("usage") or {}).get("prompt_tokens") or 0),
                "completion_tokens": int(((tr or {}).get("usage") or {}).get("completion_tokens") or 0),
                "total_tokens": int(((tr or {}).get("usage") or {}).get("total_tokens") or 0),
                "probe_calls": 0,
                "probe_confirmed": False,
                "early_stop": "",
            }

    r1_ans = {tid: r["answer"] for tid, r in round_preds[1].items()}
    r2_ans = {tid: r["answer"] for tid, r in round_preds[2].items()}
    r3_ans = {tid: r["answer"] for tid, r in round_preds[3].items()}
    section4 = {
        "round_metrics": {
            f"R{r}": eval_mod.compute_method_metrics(tasks_427, round_preds[r])
            for r in (1, 2, 3)
        },
        "round_tokens": round_tokens,
        "transitions": {
            "R1_to_R2": _transition_stats(tasks_427, r1_ans, r2_ans),
            "R2_to_R3": _transition_stats(tasks_427, r2_ans, r3_ans),
            "R1_to_R3": _transition_stats(tasks_427, r1_ans, r3_ans),
        },
    }

    # 5. Probe analysis (symbiotic_multiturn)
    cegis_raw = jsonl_audit_427["symbiotic_multiturn"]["records"]
    tasks_with_probe = []
    probe_early_stop_tasks = []
    probe_verdicts = Counter()
    probe_wall_all = []
    probe_yes_tasks = []
    probe_yes_tp = []
    probe_yes_fp = []
    r1_yes_probe_no_tasks = []

    for t in tasks_427:
        tid = t["id"]
        rec = cegis_raw[tid]
        probes = rec.get("probes") or []
        if probes:
            tasks_with_probe.append(tid)
        if str(rec.get("early_stop") or "").startswith("probe_confirmed"):
            probe_early_stop_tasks.append((tid, rec["early_stop"]))
        for p in probes:
            v = p.get("verdict") or "UNKNOWN"
            probe_verdicts[v] += 1
            ws = float(p.get("wall_seconds") or 0.0)
            probe_wall_all.append(ws)
            if v == "YES":
                entry = {
                    "id": tid,
                    "task": t["task"],
                    "expected": t["expected"],
                    "round": p.get("round"),
                    "wall_seconds": ws,
                    "debate_answer": loaded_427["llm_multiturn"][tid]["answer"],
                }
                probe_yes_tasks.append(entry)
                if t["expected"] == "YES":
                    probe_yes_tp.append(entry)
                else:
                    probe_yes_fp.append(entry)

        # R1 stance == YES and R1 probe == NO
        trace_by_r = {tr["round"]: tr for tr in rec.get("trace") or []}
        r1_tr = trace_by_r.get(1)
        r1_stance = _normalize_verdict((r1_tr.get("parsed") or {}).get("stance")) if (r1_tr and r1_tr.get("ok")) else None
        r1_probes = [p for p in probes if p.get("round") == 1]
        if r1_stance == "YES" and r1_probes and r1_probes[0].get("verdict") == "NO":
            final_ans = rec.get("answer")
            exp = t["expected"]
            if exp == "NO" and final_ans == "NO":
                outcome = "fixed_to_right"
            elif exp == "YES" and final_ans != "YES":
                outcome = "flipped_to_wrong"
            elif exp == "YES" and final_ans == "YES":
                outcome = "stayed_right"
            else:
                outcome = "stayed_wrong"
            r1_yes_probe_no_tasks.append({
                "id": tid,
                "task": t["task"],
                "expected": exp,
                "final_answer": final_ans,
                "outcome": outcome,
                "probe_count": len(probes),
            })

    undecided_true_yes_count = sum(1 for t in undecided_tasks if t["expected"] == "YES")
    tp_times = [e["wall_seconds"] for e in probe_yes_tp]
    tp_debate_already_yes = [e for e in probe_yes_tp if e["debate_answer"] == "YES"]
    tp_newly_detected_vs_debate = [e for e in probe_yes_tp if e["debate_answer"] != "YES"]
    r1_no_outcomes = Counter(e["outcome"] for e in r1_yes_probe_no_tasks)

    section5 = {
        "tasks_invoked": len(tasks_with_probe),
        "total_calls": sum(probe_verdicts.values()),
        "verdict_counts": dict(probe_verdicts),
        "total_wall_seconds": round(sum(probe_wall_all), 3),
        "mean_wall_seconds": round(statistics.mean(probe_wall_all), 3) if probe_wall_all else 0.0,
        "early_stop_by_probe_count": len(probe_early_stop_tasks),
        "early_stop_by_probe_breakdown": dict(Counter(es for _, es in probe_early_stop_tasks)),
        "probe_yes_total": len(probe_yes_tasks),
        "probe_yes_match_label": len(probe_yes_tp),
        "probe_yes_conflict_label": len(probe_yes_fp),
        "probe_yes_label_precision": len(probe_yes_tp) / len(probe_yes_tasks) if probe_yes_tasks else None,
        "probe_yes_tp_wall_seconds": {
            "min": min(tp_times) if tp_times else None,
            "max": max(tp_times) if tp_times else None,
            "mean": round(statistics.mean(tp_times), 3) if tp_times else None,
        },
        "probe_yes_fp_ids": [e["id"] for e in probe_yes_fp],
        "undecided_true_yes_total": undecided_true_yes_count,
        "probe_recall_on_undecided_yes": len(probe_yes_tp) / undecided_true_yes_count if undecided_true_yes_count else None,
        "probe_tp_already_right_in_debate": len(tp_debate_already_yes),
        "probe_tp_newly_detected_vs_debate": len(tp_newly_detected_vs_debate),
        "probe_tp_newly_detected_ids": [e["id"] for e in tp_newly_detected_vs_debate],
        "r1_yes_probe_no_total": len(r1_yes_probe_no_tasks),
        "r1_yes_probe_no_outcomes": dict(r1_no_outcomes),
        "r1_yes_probe_no_tasks": r1_yes_probe_no_tasks,
    }

    # 6. Cost savings breakdown
    early_stop_groups: dict[str, dict] = defaultdict(lambda: {"tasks": 0, "rounds_used": 0, "rounds_saved_vs_3": 0, "tokens": 0, "seconds": 0.0, "probe_seconds": 0.0})
    for t in tasks_427:
        tid = t["id"]
        rec = cegis_raw[tid]
        es = rec.get("early_stop") or ("api_failure" if rec.get("answer") in (None, "API_FAILURE") else "full_3_rounds")
        g = early_stop_groups[es]
        rounds_used = int(rec.get("rounds") or 0)
        usage = rec.get("usage") or {}
        g["tasks"] += 1
        g["rounds_used"] += rounds_used
        g["rounds_saved_vs_3"] += (3 - rounds_used)
        g["tokens"] += int(usage.get("total_tokens") or 0)
        g["seconds"] = round(g["seconds"] + float(rec.get("seconds") or 0.0), 3)
        g["probe_seconds"] = round(g["probe_seconds"] + float(rec.get("probe_seconds") or 0.0), 3)

    static_summary = json.loads((project / "results/full427/symbiotic_static/summary.json").read_text(encoding="utf-8"))
    debate_rounds = metrics_427["llm_multiturn"]["total_rounds"]
    cegis_rounds = metrics_427["symbiotic_multiturn"]["total_rounds"]
    debate_tokens = metrics_427["llm_multiturn"]["total_tokens"]
    route_debate_tokens = metrics_427["route_llm_multiturn"]["total_tokens"]
    cegis_tokens = metrics_427["symbiotic_multiturn"]["total_tokens"]

    section6 = {
        "debate_total_rounds": debate_rounds,
        "cegis_total_rounds": cegis_rounds,
        "rounds_reduction_total": debate_rounds - cegis_rounds,
        "rounds_reduction_pct": (debate_rounds - cegis_rounds) / debate_rounds if debate_rounds else None,
        "by_early_stop": dict(early_stop_groups),
        "tokens": {
            "llm_multiturn": debate_tokens,
            "route_llm_multiturn": route_debate_tokens,
            "symbiotic_multiturn": cegis_tokens,
            "route_debate_savings_vs_debate_pct": (debate_tokens - route_debate_tokens) / debate_tokens,
            "cegis_savings_vs_debate_pct": (debate_tokens - cegis_tokens) / debate_tokens,
        },
        "static_batch_summary": {
            "jobs": static_summary.get("jobs"),
            "wall_limit_seconds": static_summary.get("wall_limit_seconds"),
            "elapsed_seconds": static_summary.get("elapsed_seconds"),
        },
        "probe_cumulative_seconds": section5["total_wall_seconds"],
    }

    # 7. Program family concentration & non-overlapping 327 subset
    by_dir: dict[str, list[dict]] = defaultdict(list)
    for t in tasks_427:
        parts = Path(t["task"]).parts
        family = parts[2] if len(parts) >= 3 else parts[0]
        by_dir[family].append(t)

    family_table = {}
    for fam in sorted(by_dir):
        ts = by_dir[fam]
        family_table[fam] = {
            "n": len(ts),
            "expected_YES": sum(t["expected"] == "YES" for t in ts),
            "expected_NO": sum(t["expected"] == "NO" for t in ts),
            "correct": {
                m: eval_mod.compute_method_metrics(ts, loaded_427[m])["correct"]
                for m in ("symbiotic", "llm_1turn", "symbiotic_1turn", "llm_multiturn", "route_llm_multiturn", "symbiotic_multiturn")
            },
        }

    non_fpi_tasks = [t for t in tasks_427 if Path(t["task"]).parts[2] != "array-fpi"]
    remaining_327_tasks = [t for t in tasks_427 if t["task"] not in task_100_paths]

    cegis_only_right = []
    debate_only_right = []
    for t in tasks_427:
        tid = t["id"]
        exp = t["expected"]
        c_ok = loaded_427["symbiotic_multiturn"][tid]["answer"] == exp
        d_ok = loaded_427["llm_multiturn"][tid]["answer"] == exp
        if c_ok and not d_ok:
            cegis_only_right.append({
                "id": tid,
                "task": t["task"],
                "expected": exp,
                "early_stop": cegis_raw[tid].get("early_stop"),
                "debate_answer": loaded_427["llm_multiturn"][tid]["answer"],
            })
        elif d_ok and not c_ok:
            debate_only_right.append({
                "id": tid,
                "task": t["task"],
                "expected": exp,
                "early_stop": cegis_raw[tid].get("early_stop"),
                "cegis_answer": loaded_427["symbiotic_multiturn"][tid]["answer"],
            })

    section7 = {
        "by_directory": family_table,
        "array_fpi_vs_others": {
            "array_fpi": {
                "n": len(by_dir["array-fpi"]),
                "debate_correct": eval_mod.compute_method_metrics(by_dir["array-fpi"], loaded_427["llm_multiturn"])["correct"],
                "route_debate_correct": eval_mod.compute_method_metrics(by_dir["array-fpi"], loaded_427["route_llm_multiturn"])["correct"],
                "cegis_correct": eval_mod.compute_method_metrics(by_dir["array-fpi"], loaded_427["symbiotic_multiturn"])["correct"],
            },
            "other_directories": {
                "n": len(non_fpi_tasks),
                "debate_correct": eval_mod.compute_method_metrics(non_fpi_tasks, loaded_427["llm_multiturn"])["correct"],
                "route_debate_correct": eval_mod.compute_method_metrics(non_fpi_tasks, loaded_427["route_llm_multiturn"])["correct"],
                "cegis_correct": eval_mod.compute_method_metrics(non_fpi_tasks, loaded_427["symbiotic_multiturn"])["correct"],
            },
        },
        "remaining_327_excluding_sample100": {
            "n": len(remaining_327_tasks),
            "expected_YES": sum(t["expected"] == "YES" for t in remaining_327_tasks),
            "expected_NO": sum(t["expected"] == "NO" for t in remaining_327_tasks),
            "correct": {
                m: eval_mod.compute_method_metrics(remaining_327_tasks, loaded_427[m])["correct"]
                for m in ("symbiotic", "llm_1turn", "symbiotic_1turn", "llm_multiturn", "route_llm_multiturn", "symbiotic_multiturn")
            },
        },
        "paired_cegis_vs_debate": {
            "cegis_only_right_count": len(cegis_only_right),
            "debate_only_right_count": len(debate_only_right),
            "cegis_only_right": cegis_only_right,
            "debate_only_right": debate_only_right,
        },
    }

    # 8. Case study evidence extraction
    case_ids_427 = ["s333", "s319", "s010", "s270", "s275", "s165", "s286", "s287", "s288"]
    prompts_427 = {}
    for line in (project / "results/full427/symbiotic_prompts.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            prompts_427[row["id"]] = row["symbiotic_notes"]

    cases_report = {}
    for cid in case_ids_427:
        t = task_427_by_id[cid]
        c_rec = cegis_raw[cid]
        d_rec = debate_raw[cid]
        cases_report[cid] = {
            "task": t["task"],
            "input_file": t["input_file"],
            "expected": t["expected"],
            "answers": {m: loaded_427[m][cid]["answer"] for m in eval_mod.METHOD_ORDER},
            "symbiotic_notes": prompts_427.get(cid, ""),
            "llm_1turn_reason": jsonl_audit_427["llm_1turn"]["records"][cid].get("reason"),
            "symbiotic_1turn_reason": jsonl_audit_427["symbiotic_1turn"]["records"][cid].get("reason"),
            "debate_reason": d_rec.get("reason"),
            "cegis_early_stop": c_rec.get("early_stop"),
            "cegis_reason": c_rec.get("reason"),
            "cegis_rounds": c_rec.get("rounds"),
            "cegis_probes": c_rec.get("probes"),
            "cegis_trace_parsed": [
                {"round": tr.get("round"), "role": tr.get("role"), "parsed": tr.get("parsed")}
                for tr in (c_rec.get("trace") or [])
            ],
        }

    # Cross-batch check: sample100 s002
    s002_100 = task_100_by_id["s002"]
    s002_cegis_100 = jsonl_audit_100["symbiotic_multiturn"]["records"]["s002"]
    s002_full427_match = task_427_by_path[s002_100["task"]]["id"]
    cases_report["sample100_s002"] = {
        "sample100_id": "s002",
        "full427_id": s002_full427_match,
        "task": s002_100["task"],
        "expected": s002_100["expected"],
        "sample100_answers": {m: loaded_100[m]["s002"]["answer"] for m in eval_mod.METHOD_ORDER},
        "sample100_cegis_probe_calls": s002_cegis_100.get("probe_calls"),
        "sample100_cegis_early_stop": s002_cegis_100.get("early_stop"),
        "sample100_cegis_reason": s002_cegis_100.get("reason"),
    }

    report = {
        "section1_data_and_scoring": section1,
        "section2_evidence_guidance": section2,
        "section3_direct_routing": section3,
        "section4_multiturn_rounds": section4,
        "section5_probe_analysis": section5,
        "section6_cost_savings": section6,
        "section7_family_concentration": section7,
        "section8_case_studies": cases_report,
    }

    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "audit_metrics.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # Write family breakdown CSV
    with (args.output / "family_breakdown.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["directory", "n", "expected_YES", "expected_NO", "symbiotic", "llm_1turn", "symbiotic_1turn", "llm_multiturn", "route_llm_multiturn", "symbiotic_multiturn"])
        for fam, info in family_table.items():
            c = info["correct"]
            writer.writerow([fam, info["n"], info["expected_YES"], info["expected_NO"], c["symbiotic"], c["llm_1turn"], c["symbiotic_1turn"], c["llm_multiturn"], c["route_llm_multiturn"], c["symbiotic_multiturn"]])

    # Write concise stdout summary
    print("=== P0 Audit Analysis Summary ===")
    print(f"Full427: n={section1['full427_n']} (YES={section1['full427_yes']}, NO={section1['full427_no']}), sample100 subset={section1['sample100_subset_of_full427']}")
    print(f"Paired CSV mismatches: full427={len(paired_427_mismatches)}, sample100={len(paired_100_mismatches)}, task_align={len(task_alignment_mismatches)}")
    print(f"Hash verification (427): {hash_check_427['verified']}/{hash_check_427['total']} (missing={hash_check_427['missing_count']}, mismatched={hash_check_427['mismatched_count']})")
    print("\n[Section 2] llm_1turn -> symbiotic_1turn by static verdict:")
    for g in ("YES", "NO", "INCONCLUSIVE"):
        s = section2["by_symbiotic_verdict"][g]["all"]
        print(f"  {g:<12} n={s['n']:>3}: {s['a_correct']} -> {s['b_correct']} (net {s['net_delta']:+d}, fixed={s['fixed']}, regressed={s['regressed']})")
    inc = section2["by_symbiotic_verdict"]["INCONCLUSIVE"]
    print(f"  INCONCLUSIVE split: NO {inc['expected_NO']['a_correct']}->{inc['expected_NO']['b_correct']}, YES {inc['expected_YES']['a_correct']}->{inc['expected_YES']['b_correct']}")
    print("\n[Section 3] Offline routing (427):", section3["full427_offline_routing_correct"])
    print("  Sample100 routing:", section3["sample100_offline_routing_correct"])
    u289 = section3["full427_undecided_289"]["methods"]
    print(f"  Undecided 289: Debate={u289['llm_multiturn']['correct']} (YES {u289['llm_multiturn']['reachable']['correct']}/34), CEGIS={u289['symbiotic_multiturn']['correct']} (YES {u289['symbiotic_multiturn']['reachable']['correct']}/34)")
    print("\n[Section 4] Debate per-round:")
    for r in ("R1", "R2", "R3"):
        m = section4["round_metrics"][r]
        print(f"  {r}: correct={m['correct']}/427, YES_Recall={100*m['reachable']['recall']:.1f}%")
    print("\n[Section 5] Probes:")
    print(f"  tasks={section5['tasks_invoked']}, calls={section5['total_calls']}, verdicts={section5['verdict_counts']}, wall={section5['total_wall_seconds']}s")
    print(f"  probe YES: {section5['probe_yes_match_label']}/{section5['probe_yes_total']} ({100*section5['probe_yes_label_precision']:.1f}%), TP wall={section5['probe_yes_tp_wall_seconds']}")
    print(f"  undecided YES covered: {section5['probe_yes_match_label']}/{section5['undecided_true_yes_total']} ({100*section5['probe_recall_on_undecided_yes']:.1f}%), Debate already right={section5['probe_tp_already_right_in_debate']}, newly detected={section5['probe_tp_newly_detected_vs_debate']}")
    print(f"  R1 YES -> probe NO ({section5['r1_yes_probe_no_total']}): {section5['r1_yes_probe_no_outcomes']}")
    print("\n[Section 6] Cost:")
    print(f"  rounds: {debate_rounds} -> {cegis_rounds} (-{debate_rounds - cegis_rounds}, -{100*section6['rounds_reduction_pct']:.1f}%)")
    for k, v in section6["by_early_stop"].items():
        print(f"    {k}: tasks={v['tasks']}, used={v['rounds_used']}, saved={v['rounds_saved_vs_3']}, tokens={v['tokens']:,}")
    print(f"  tokens: Debate={debate_tokens:,}, Route+Debate={route_debate_tokens:,} (-{100*section6['tokens']['route_debate_savings_vs_debate_pct']:.1f}%), CEGIS={cegis_tokens:,} (-{100*section6['tokens']['cegis_savings_vs_debate_pct']:.1f}%)")
    print("\n[Section 7] Family & 327:")
    print("  array-fpi vs others:", section7["array_fpi_vs_others"])
    print("  remaining 327:", section7["remaining_327_excluding_sample100"]["correct"])
    print(f"  paired CEGIS vs Debate: CEGIS-only={section7['paired_cegis_vs_debate']['cegis_only_right_count']}, Debate-only={section7['paired_cegis_vs_debate']['debate_only_right_count']}")
    print(f"\nSaved full JSON to {args.output / 'audit_metrics.json'}")


if __name__ == "__main__":
    main()
