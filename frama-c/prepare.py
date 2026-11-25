"""Build BenchExec inputs and translate XML presets to the SV wrapper's YAML."""

import argparse
import csv
import hashlib
from pathlib import Path
import xml.etree.ElementTree as ET

import yaml


HERE = Path(__file__).resolve().parent
PROPERTY = Path("sv-benchmarks/c/properties/unreach-call.prp")


def load_tasks(project):
    prop = (project / PROPERTY).resolve(strict=True)
    tasks = {}
    for line in (project / "valid_sample.set").read_text().splitlines():
        if not line.strip():
            continue
        input_file, task_file = map(Path, line.split())
        if (
            task_file.suffix != ".yml"
            or input_file.suffix not in (".c", ".i")
            or not all(
                p.parts[:2] == ("sv-benchmarks", "c") and ".." not in p.parts
                for p in (input_file, task_file)
            )
            or task_file in tasks
        ):
            raise ValueError(f"Invalid or duplicate entry: {line}")
        path = project / task_file
        data = yaml.safe_load(path.read_text())
        inputs = data["input_files"]
        if isinstance(inputs, str):
            inputs = [inputs]
        source = (project / input_file).resolve(strict=True)
        if len(inputs) != 1 or (path.parent / inputs[0]).resolve() != source:
            raise ValueError(f"YAML input_files disagrees with the manifest: {task_file}")
        (expected,) = (
            item["expected_verdict"]
            for item in data["properties"]
            if (path.parent / item["property_file"]).resolve() == prop
        )
        data_model = data["options"]["data_model"]
        if type(expected) is not bool or data_model not in ("ILP32", "LP64"):
            raise ValueError(f"Invalid verdict or data model in {task_file}")
        tasks[task_file] = (
            input_file, str(expected).lower(), data_model,
            hashlib.sha256(source.read_bytes()).hexdigest(),
        )
    if not tasks:
        raise ValueError("valid_sample.set is empty")
    return tasks


def build_xml():
    tree = ET.parse(HERE / "profiles.xml")
    configs = HERE / "generated"
    configs.mkdir(exist_ok=True)
    for run in tree.getroot().findall("rundefinition"):
        eva = run.find("eva")
        if eva is None:
            continue
        config = yaml.safe_load((HERE / "official/default.yml").read_text())
        (overflow,) = (item["no-overflow"] for item in config if "no-overflow" in item)
        next(x for x in overflow if "restart-eva" in x)["restart-eva"] = [
            int(x) for x in eva.get("restart").split(",")
        ]
        flags = next(x for x in overflow if "frama-c-options" in x)["frama-c-options"]
        for option in eva.findall("option"):
            flags.append(option.attrib["name"])
            if option.text and option.text.strip():
                flags.append(option.text.strip())
        profile = run.attrib["name"] + ".yml"
        (configs / profile).write_text(yaml.safe_dump(config, sort_keys=False))
        run.remove(eva)
        ET.SubElement(run, "option", name="--config").text = (
            "${benchmark_path_abs}/generated/" + profile
        )
    ET.indent(tree, space="  ")
    (HERE / "benchmark.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE benchmark PUBLIC "+//IDN sosy-lab.org//DTD BenchExec benchmark 2.3//EN" '
        '"https://www.sosy-lab.org/benchexec/benchmark-2.3.dtd">\n'
        + ET.tostring(tree.getroot(), encoding="unicode") + "\n"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, default=HERE.parent)
    args = parser.parse_args()
    tasks = load_tasks(args.project_root)
    build_xml()
    (HERE / "arrays.set").write_text("".join(f"../{task}\n" for task in tasks))
    with (HERE / "tasks.csv").open("w", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(("task", "input_file", "expected", "data_model", "input_sha256"))
        writer.writerows((task, *data) for task, data in tasks.items())
    print(f"Prepared {len(tasks)} tasks and {HERE / 'benchmark.xml'}")


if __name__ == "__main__":
    main()
