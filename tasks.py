"""Shared SV-COMP task manifest and dataset loader.

Supports both single-column .set files (e.g. sample100.set with YAML paths)
and two-column .set files (e.g. valid_sample.set with "<input> <yaml>").
"""

import csv
import hashlib
from pathlib import Path
import shlex


def resolve_dataset_path(project: Path, dataset: Path | str) -> Path:
    path = Path(dataset)
    if not path.is_absolute():
        path = project / path
    return path


def parse_set(dataset_path: Path) -> list[str]:
    tasks: list[str] = []
    for raw_line in dataset_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.partition("#")[0].strip()
        if not line:
            continue
        parts = shlex.split(line)
        yml = parts[-1].removeprefix("../")
        if not yml.endswith(".yml"):
            raise ValueError(f"Expected a .yml task path in {dataset_path}: {raw_line!r}")
        tasks.append(yml)
    if not tasks:
        raise ValueError(f"No tasks found in {dataset_path}")
    if len(set(tasks)) != len(tasks):
        raise ValueError(f"Duplicate task entries found in {dataset_path}")
    return tasks


def load_manifest(project: Path) -> dict[str, dict[str, str]]:
    manifest_path = project / "tasks.csv"
    if not manifest_path.is_file():
        return {}
    with manifest_path.open(newline="", encoding="utf-8") as stream:
        return {row["task"]: row for row in csv.DictReader(stream)}


def _load_from_yaml(project: Path, task_rel: str) -> dict[str, str]:
    import yaml

    yml_path = project / task_rel
    if not yml_path.is_file():
        raise FileNotFoundError(f"Task YAML not found: {yml_path}")
    definition = yaml.safe_load(yml_path.read_text(encoding="utf-8")) or {}
    expected_val = None
    for prop in definition.get("properties", []):
        if Path(prop.get("property_file", "")).name == "unreach-call.prp" and "expected_verdict" in prop:
            expected_val = "true" if prop["expected_verdict"] else "false"
            break
    if expected_val is None:
        raise ValueError(f"No unreach-call expected_verdict in {task_rel}")
    inputs = definition.get("input_files")
    if isinstance(inputs, list):
        if len(inputs) != 1:
            raise ValueError(f"Expected single input_file in {task_rel}")
        inputs = inputs[0]
    if not isinstance(inputs, str) or not inputs.strip():
        raise ValueError(f"Invalid input_files in {task_rel}")
    input_path = (yml_path.parent / inputs).resolve()
    input_rel = input_path.relative_to(project.resolve()).as_posix()
    data_model = (definition.get("options") or {}).get("data_model", "ILP32")
    input_sha256 = hashlib.sha256(input_path.read_bytes()).hexdigest() if input_path.is_file() else ""
    return {
        "task": task_rel,
        "input_file": input_rel,
        "expected": expected_val,
        "data_model": data_model,
        "input_sha256": input_sha256,
    }


def load_dataset(
    project: Path,
    dataset: Path | str = "sample100.set",
    *,
    verify_hash: bool = False,
) -> list[dict[str, str]]:
    dataset_path = resolve_dataset_path(project, dataset)
    task_paths = parse_set(dataset_path)
    manifest = load_manifest(project)
    width = max(3, len(str(len(task_paths))))
    records: list[dict[str, str]] = []
    for index, task_rel in enumerate(task_paths, start=1):
        entry = manifest.get(task_rel) or _load_from_yaml(project, task_rel)
        data_model = entry["data_model"]
        if data_model != "ILP32":
            raise ValueError(f"Unsupported data_model {data_model!r} for {task_rel}")
        expected_raw = entry["expected"].strip().lower()
        if expected_raw not in ("true", "false"):
            raise ValueError(f"Unexpected verdict {expected_raw!r} for {task_rel}")
        if verify_hash:
            source = project / entry["input_file"]
            if not source.is_file():
                raise FileNotFoundError(f"Input source not found: {source}")
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            if entry.get("input_sha256") and digest != entry["input_sha256"]:
                raise ValueError(f"Input hash mismatch for {task_rel}: {source}")
        records.append({
            "id": f"s{index:0{width}d}",
            "task": task_rel,
            "input_file": entry["input_file"],
            "expected": "NO" if expected_raw == "true" else "YES",
            "expected_raw": expected_raw,
            "data_model": data_model,
            "input_sha256": entry.get("input_sha256", ""),
        })
    return records
