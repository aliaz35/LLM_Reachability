#!/usr/bin/env bash
set -euo pipefail

main() {
    if [[ $# != 1 ]]; then
        printf 'Usage: %s path/to/extracted/frama-c-sv\n' "$0" >&2
        return 2
    fi
    local verifier_dir project output
    verifier_dir="$(cd "$1" && pwd -P)"
    project="$(cd "$(dirname "$0")/.." && pwd -P)"
    mkdir -p "$project/frama-c/results/sample100"
    output="$(mktemp -d "$project/frama-c/results/sample100/run.XXXXXXXX")"
    printf 'Results: %s\n' "$output"

    docker run --rm --platform linux/amd64 --network none \
        --volume "$project:/project:ro" --volume "$verifier_dir:/verifier:ro" \
        --volume "$output:/run-data" --entrypoint python3 \
        registry.gitlab.com/sosy-lab/benchmarking/fm-tools/10.5281/zenodo.18520391@sha256:0ce433866ce1c7a50fdb571e1b6c3e4eebdddcc7c9f531ce8029c274af0c8277 \
        /project/frama-c/quick_run.py /verifier /run-data --jobs 6 --wall-seconds 60 \
        | tee "$output/console.log"
}

main "$@"
