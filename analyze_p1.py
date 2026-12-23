"""Reproducible analysis script for P1 controlled ablation experiments.

Supports:
  - P1-A: Probe feedback independent ablation on 289 statically undecided tasks
          (feedback vs no_feedback, plus offline early-stop restoration).
  - P1-B: Tool-trust prompt wording controlled experiment on sample100.set
          (interleaved old vs new system prompt in the same batch).
"""

import argparse
from collections import Counter
import csv
import importlib.util
import json
from pathlib import Path


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_arm_records(path: Path, arm: str) -> tuple[dict[str, dict], dict]:
    records: dict[str, dict] = {}
    fingerprints: Counter = Counter()
    models: Counter = Counter()
    failures = 0
    raw_count = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("arm") != arm:
            continue
        raw_count += 1
        if row.get("answer") in (None, "", "API_FAILURE"):
            failures += 1
        if row.get("system_fingerprint"):
            fingerprints[row["system_fingerprint"]] += 1
        if row.get("model"):
            models[row["model"]] += 1
        for tr in row.get("trace") or []:
            if tr.get("system_fingerprint"):
                fingerprints[tr["system_fingerprint"]] += 1
            if tr.get("model"):
                models[tr["model"]] += 1
        records[row["id"]] = row
    meta = {
        "raw_rows": raw_count,
        "unique_ids": len(records),
        "failure_rows": failures,
        "models": dict(models),
        "system_fingerprints": dict(fingerprints),
    }
    return records, meta


def _to_eval_preds(records: dict[str, dict], *, default_rounds: int = 3) -> dict[str, dict]:
    out = {}
    for tid, row in records.items():
        usage = row.get("usage") or {}
        out[tid] = {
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
    return out


def _restore_early_stop(records: dict[str, dict]) -> dict[str, dict]:
    """Offline restoration: if any probe in R1 or R2 returned YES, override to YES and truncate cost."""
    out = {}
    for tid, row in records.items():
        probes = row.get("probes") or []
        hit_round = None
        for p in sorted(probes, key=lambda x: x.get("round", 99)):
            if p.get("verdict") == "YES":
                hit_round = int(p.get("round", 1))
                break
        if hit_round is None:
            usage = row.get("usage") or {}
            out[tid] = {
                "answer": row.get("answer") or "API_FAILURE",
                "rounds": int(row.get("rounds") or 3),
                "seconds": float(row.get("seconds") or 0.0),
                "prompt_tokens": int(usage.get("prompt_tokens") or 0),
                "completion_tokens": int(usage.get("completion_tokens") or 0),
                "total_tokens": int(usage.get("total_tokens") or 0),
                "probe_calls": len(probes),
                "probe_confirmed": False,
                "early_stop": row.get("early_stop") or "round3_judge",
            }
        else:
            kept_trace = [tr for tr in (row.get("trace") or []) if int(tr.get("round", 99)) <= hit_round]
            kept_probes = [p for p in probes if int(p.get("round", 99)) <= hit_round]
            p_tok = sum(int((tr.get("usage") or {}).get("prompt_tokens") or 0) for tr in kept_trace)
            c_tok = sum(int((tr.get("usage") or {}).get("completion_tokens") or 0) for tr in kept_trace)
            t_tok = sum(int((tr.get("usage") or {}).get("total_tokens") or 0) for tr in kept_trace)
            sec = sum(float(tr.get("seconds") or 0.0) for tr in kept_trace) + sum(
                float(p.get("wall_seconds") or 0.0) for p in kept_probes
            )
            out[tid] = {
                "answer": "YES",
                "rounds": hit_round,
                "seconds": round(sec, 3),
                "prompt_tokens": p_tok,
                "completion_tokens": c_tok,
                "total_tokens": t_tok,
                "probe_calls": len(kept_probes),
                "probe_confirmed": True,
                "early_stop": f"offline_round{hit_round}_probe_confirmed",
            }
    return out


def _transition(tasks: list[dict], base_preds: dict[str, dict], treat_preds: dict[str, dict]) -> dict:
    fixed_ids, regressed_ids = [], []
    counts = Counter()
    by_exp = {"YES": Counter(), "NO": Counter()}
    for t in tasks:
        tid = t["id"]
        exp = t["expected"]
        ok_a = base_preds[tid]["answer"] == exp
        ok_b = treat_preds[tid]["answer"] == exp
        if ok_a and ok_b:
            tag = "both_correct"
        elif (not ok_a) and ok_b:
            tag = "fixed"
            fixed_ids.append(tid)
        elif ok_a and (not ok_b):
            tag = "regressed"
            regressed_ids.append(tid)
        else:
            tag = "both_wrong"
        counts[tag] += 1
        by_exp[exp][tag] += 1
    return {
        "overall": dict(counts),
        "expected_YES": dict(by_exp["YES"]),
        "expected_NO": dict(by_exp["NO"]),
        "fixed_ids": fixed_ids,
        "regressed_ids": regressed_ids,
    }


def analyze_p1a(project: Path, responses_path: Path, static_csv: Path, eval_mod, tasks_mod) -> dict:
    all_tasks = tasks_mod.load_dataset(project, "valid_sample.set", verify_hash=False)
    with static_csv.open(newline="", encoding="utf-8") as stream:
        static_by_task = {r["task"]: r["answer"] for r in csv.DictReader(stream)}
    undecided = [t for t in all_tasks if static_by_task[t["task"]] not in ("YES", "NO")]

    fb_raw, fb_meta = _load_arm_records(responses_path, "ablation_feedback")
    nf_raw, nf_meta = _load_arm_records(responses_path, "ablation_no_feedback")

    fb_preds = _to_eval_preds(fb_raw, default_rounds=3)
    nf_preds = _to_eval_preds(nf_raw, default_rounds=3)
    fb_early = _restore_early_stop(fb_raw)
    nf_early = _restore_early_stop(nf_raw)

    return {
        "n_undecided": len(undecided),
        "expected_YES": sum(t["expected"] == "YES" for t in undecided),
        "expected_NO": sum(t["expected"] == "NO" for t in undecided),
        "audit": {"feedback": fb_meta, "no_feedback": nf_meta},
        "r3_no_override": {
            "feedback": eval_mod.compute_method_metrics(undecided, fb_preds),
            "no_feedback": eval_mod.compute_method_metrics(undecided, nf_preds),
            "transition_nf_to_fb": _transition(undecided, nf_preds, fb_preds),
        },
        "offline_early_stop_restored": {
            "feedback": eval_mod.compute_method_metrics(undecided, fb_early),
            "no_feedback": eval_mod.compute_method_metrics(undecided, nf_early),
            "transition_nf_to_fb": _transition(undecided, nf_early, fb_early),
        },
    }


def analyze_p1b(project: Path, responses_path: Path, static_csv: Path, eval_mod, tasks_mod) -> dict:
    tasks_100 = tasks_mod.load_dataset(project, "sample100.set", verify_hash=False)
    with static_csv.open(newline="", encoding="utf-8") as stream:
        static_by_id = {r["id"]: r["answer"] for r in csv.DictReader(stream)}

    old_raw, old_meta = _load_arm_records(responses_path, "symbiotic_llm_old")
    new_raw, new_meta = _load_arm_records(responses_path, "symbiotic_llm_new")
    old_preds = _to_eval_preds(old_raw, default_rounds=1)
    new_preds = _to_eval_preds(new_raw, default_rounds=1)

    groups = {"YES": [], "NO": [], "INCONCLUSIVE": []}
    for t in tasks_100:
        sv = static_by_id[t["id"]]
        groups[sv if sv in ("YES", "NO") else "INCONCLUSIVE"].append(t)

    def _adoption(ts: list[dict], target: str, preds: dict[str, dict]) -> dict:
        adopted = sum(1 for t in ts if preds[t["id"]]["answer"] == target)
        return {"adopted": adopted, "total": len(ts), "rate": adopted / len(ts) if ts else None}

    return {
        "n": len(tasks_100),
        "audit": {"old": old_meta, "new": new_meta},
        "overall": {
            "old": eval_mod.compute_method_metrics(tasks_100, old_preds),
            "new": eval_mod.compute_method_metrics(tasks_100, new_preds),
            "transition_old_to_new": _transition(tasks_100, old_preds, new_preds),
        },
        "static_yes_19": {
            "old_adoption": _adoption(groups["YES"], "YES", old_preds),
            "new_adoption": _adoption(groups["YES"], "YES", new_preds),
            "transition_old_to_new": _transition(groups["YES"], old_preds, new_preds),
        },
        "static_no_15": {
            "old_adoption": _adoption(groups["NO"], "NO", old_preds),
            "new_adoption": _adoption(groups["NO"], "NO", new_preds),
            "transition_old_to_new": _transition(groups["NO"], old_preds, new_preds),
        },
        "static_inconclusive_66": {
            "old_metrics": eval_mod.compute_method_metrics(groups["INCONCLUSIVE"], old_preds),
            "new_metrics": eval_mod.compute_method_metrics(groups["INCONCLUSIVE"], new_preds),
            "transition_old_to_new": _transition(groups["INCONCLUSIVE"], old_preds, new_preds),
        },
    }


def main():
    default_project = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=default_project)
    parser.add_argument("--p1a-responses", type=Path, default=None)
    parser.add_argument("--p1b-responses", type=Path, default=None)
    parser.add_argument("--output", type=Path, default=default_project / "results/p1_analysis")
    args = parser.parse_args()

    project = args.project.resolve()
    tasks_mod = _load_module("project_tasks", project / "tasks.py")
    eval_mod = _load_module("project_evaluate", project / "evaluate.py")

    out = {}
    if args.p1a_responses and args.p1a_responses.is_file():
        out["p1a_probe_feedback"] = analyze_p1a(
            project,
            args.p1a_responses,
            project / "results/full427/symbiotic_static/results.csv",
            eval_mod,
            tasks_mod,
        )
    if args.p1b_responses and args.p1b_responses.is_file():
        out["p1b_prompt_wording"] = analyze_p1b(
            project,
            args.p1b_responses,
            project / "symbiotic/static/results.csv",
            eval_mod,
            tasks_mod,
        )
    if not out:
        parser.error("Provide at least one existing --p1a-responses or --p1b-responses file.")

    args.output.mkdir(parents=True, exist_ok=True)
    out_path = args.output / "p1_metrics.json"
    out_path.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Saved P1 analysis to {out_path}")


if __name__ == "__main__":
    main()
