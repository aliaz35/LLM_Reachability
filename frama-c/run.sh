#!/usr/bin/env bash
set -euo pipefail
if [[ $# != 1 ]]; then
    printf 'Usage: %s path/to/frama-c-sv.zip\n' "$0" >&2
    exit 2
fi
archive="$(cd "$(dirname "$1")" && pwd -P)/$(basename "$1")"
cd "$(dirname "$0")"
if [[ "$(uname -s)-$(uname -m)" != Linux-x86_64 ]]; then
    printf 'Run on x86_64 Linux with BenchExec cgroups and namespaces available.\n' >&2
    exit 2
fi
if [[ "$(benchexec --version)" != "benchexec 3.34" ]]; then
    printf 'Install BenchExec 3.34 before running.\n' >&2
    exit 2
fi
python3 -c 'import pandas, pycparser.plyparser, yaml'
printf '205c0cda77f0fb348a4e303c7e0818fb  %s\n' "$archive" | md5sum --check
python3 prepare.py
tool_dir="$(mktemp -d "$PWD/.frama-c-sv.XXXXXXXX")"
trap 'rm -rf -- "$tool_dir"' EXIT
unzip -q "$archive" -d "$tool_dir"

result_dir="$(mktemp -d "$PWD/results/run.XXXXXXXX")"
# Use the same pinned release and one simultaneous job for every profile.
# BenchExec's default container creates private wrapper output/ and /tmp per task.
benchexec --tool-directory "$tool_dir/frama-c-sv" --numOfThreads 1 --results-per-rundefinition \
    --outputpath "$result_dir/" benchmark.xml
python3 score.py "$result_dir"/*.xml.bz2 --output "$result_dir"
