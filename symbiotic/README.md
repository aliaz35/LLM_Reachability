# Symbiotic on the 100-task Arrays sample

The sample is the existing project-root `sample100.set` with 27 reachable and 73 unreachable tasks. The verifier receives the original `.c` or `.i` selected by the task definition, `unreach-call.prp`, and ILP32. The runner checks each file against the SHA-256 manifest and uses the same task IDs as the earlier pure DeepSeek run.

The verifier is [SV-COMP 2026 Symbiotic 11.0.0-98667541](https://zenodo.org/records/17698724), archive MD5 `d1bea40cb82da92b42a97437a8a0b966`. The command uses `--sv-comp --prp=<property> --32`, following the [competition definition](https://gitlab.com/sosy-lab/sv-comp/bench-defs/-/raw/svcomp26/benchmark-defs/symbiotic.xml) and [BenchExec tool adapter](https://raw.githubusercontent.com/sosy-lab/benchexec/3.34/benchexec/tools/symbiotic4.py). The local run uses a Linux amd64 container, six parallel jobs, and a 60-second wall-clock limit per task. Each task has a private directory and a subreaper that terminates and reaps descendant solver processes. The competition XML in this directory retains the official resource settings for a BenchExec run on the same sample.

The final verifier run took 722.452 seconds. It classified 19 reachable and 15 unreachable tasks correctly, timed out on 65 tasks, and exited with an inconclusive tool error on one task. The 34 correct task IDs match the correct records in the official 100-task subset. An initial batch was stopped after nested solver processes survived external timeouts. All 100 reported runs were repeated from scratch with descendant cleanup.

`static/raw/` holds per-task console logs and any emitted GraphML or YAML witness. The plain Symbiotic arm uses the wrapper verdict and measures agreement with the benchmark labels. Witnesses are retained for inspection. The assisted model receives path-free diagnostic notes with the tool verdict, recorded phase, and source-level witness waypoints when available. The LLM code is identical to the earlier pure DeepSeek run after the same filename masking and comment removal. The two LLM arms use DeepSeek-V4.1-Flash-1017, thinking disabled, temperature 0, 384 output tokens, eight concurrent requests, and the same response schema. The assisted run is a new API batch and the pure model responses are reused.

All 100 assisted requests succeeded. The model agreed with all 15 correct unreachable verifier reports and 2 of its 19 correct reachable reports. Over all tasks, adding the notes led to 4 newly correct and 10 newly incorrect or abstaining predictions. On the 66 cases without a determinate Symbiotic report, 3 became correct and 9 ceased to be correct.

- `static/results.csv` is the 100-row verifier record with raw statuses and limits.
- `prompts.jsonl` holds the notes passed to DeepSeek, keyed by sample ID.
- `llm/responses.jsonl` holds the assisted responses.
- `paired.csv`, `metrics.json`, and `results.tex` report the matched comparison. Class recall denominators include all tasks of the corresponding class. Timeouts, errors, and abstentions count as misses for their true class.

## Reproducible run

From the project root with Docker and the existing Python environment:

```bash
project="$PWD"
archive="/absolute/path/to/symbiotic.zip"
docker build --platform linux/amd64 -t codex-symbiotic26:sample100 symbiotic
docker run --rm --init --platform linux/amd64 --network none \
  --user "$(id -u):$(id -g)" \
  --mount "type=bind,src=$project,dst=/project,readonly" \
  --mount "type=bind,src=$archive,dst=/archive.zip,readonly" \
  --mount "type=bind,src=$project/symbiotic,dst=/out" \
  codex-symbiotic26:sample100 sh -ec '
    python3 /out/extract_bundle.py /archive.zip /tmp/bundle
    python3 /out/run_static.py /project /tmp/bundle/symbiotic/bin/symbiotic \
      /out/static --jobs 6 --wall-sec 60
  '
.venv/bin/python symbiotic/make_prompts.py symbiotic/static symbiotic/prompts.jsonl
.venv/bin/python symbiotic/run_llm.py
.venv/bin/python symbiotic/score.py
```

Use a fresh output directory for an independent run. `run_llm.py` accepts the existing `DEEPSEEK_API_KEY` environment variable or reads a key without echoing it. It resumes from its recorded successful requests.
