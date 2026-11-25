"""Select 100 SV-COMP tasks with proportional directory and label quotas."""

from collections import defaultdict
from hashlib import sha256
from pathlib import Path

from prepare import HERE, load_tasks


SIZE = 100
SEED = 224


def allocate(sizes, total):
    """Apportion an integer total by largest remainder with stable tie-breaking."""
    population = sum(sizes.values())
    quotas, remainders = {}, {}
    for key, number in sizes.items():
        quotas[key], remainders[key] = divmod(total * number, population)
    order = sorted(sizes, key=lambda key: (-remainders[key], key))
    for key in order[:total - sum(quotas.values())]:
        quotas[key] += 1
    return quotas


def main():
    tasks = load_tasks(HERE.parent)
    if len(tasks) < SIZE:
        raise ValueError(f"Expected at least {SIZE} valid tasks, found {len(tasks)}")
    strata = defaultdict(lambda: defaultdict(list))
    for task, (_, label, _, _) in tasks.items():
        strata[task.parent][label].append(task)
    quotas = allocate(
        {directory: sum(map(len, labels.values())) for directory, labels in strata.items()},
        SIZE,
    )
    selected = []
    print("directory,available,sampled,unreachable,reachable")
    for directory, labels in sorted(strata.items()):
        label_quotas = allocate({label: len(items) for label, items in labels.items()}, quotas[directory])
        for label, items in labels.items():
            # A seeded hash gives each path a stable rank independent of manifest order.
            ranked = sorted(items, key=lambda path: (sha256(f"{SEED}:{path}".encode()).digest(), path))
            selected.extend(ranked[:label_quotas[label]])
        print(
            f"{directory.name},{sum(map(len, labels.values()))},{quotas[directory]},"
            f"{label_quotas.get('true', 0)},{label_quotas.get('false', 0)}"
        )
    (HERE.parent / "sample100.set").write_text("".join(f"{task}\n" for task in sorted(selected)))
    print(f"Selected {len(selected)} of {len(tasks)} tasks with seed {SEED}.")


if __name__ == "__main__":
    main()
