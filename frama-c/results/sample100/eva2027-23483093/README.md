# Frama-C 2027 提交包在 100 题上的结果

使用此前对照的 2027 候选归档 [Zenodo 23483093](https://zenodo.org/records/23483093)，其中包含 Frama-C 34.0~beta Selenium 和原版 `frama-c.py`。抽样清单现位于项目根目录的 `sample100.set`。实验按任务 YAML 使用原始输入及 ILP32，并在运行前核对了 100 个输入文件的 SHA-256。

每题用原版 wrapper 对 `unreach-call.prp` 运行。它的默认配置按 0、3、6 依次尝试，获得确定判定时提前结束。实验在 Ubuntu 26.04 amd64 容器中进行，网络关闭，6 路并行，每题墙钟上限 60 秒。旧版 100 题快跑使用相同的样本、并行数和墙钟上限，两个发行包的运行系统和 wrapper 有差异。

本次实跑约 72 秒，得到 3 个正确的 `true`（不可达）、97 个 `unknown`、0 个超时。97 个 `unknown` 中，89 个有 Eva JSON 且仍包含抽象可达的 `reach_error`，8 个题的多维变量长度数组在前端被拒绝。三个确定判定是 `s016`、`s067`、`s068`。旧版快跑在这三题上均超时。

## 给 LLM 的输入

- [prompts.jsonl](prompts.jsonl) 每行只有 `id` 和 `eva_notes`。将 `eva_notes` 作为静态分析提示，`id` 用来连接对应代码。提示包含该工具自己的判定、抽象可达性和经过整理的告警。评测真值和源文件路径留在 [results.csv](results.csv)，组装提示时只读取需要的字段。
- `instrumented line` 指 wrapper 生成的 `program.c` 中的行号。提示词保留有疑问的告警，每题最多列出 12 条，完整信息在原始输出中。
- [raw/](raw/) 按 `id` 保存 100 份 `console.log`，以及 wrapper 生成的 `frama-c.log`、插桩源码 `program.c`、`witness.graphml` 和 92 份可用的 `eval.json`。文件中可能有原始路径和程序名，用于审计。

复现脚本在 [reproduce/](reproduce/)。将项目、解压后的候选归档和运行脚本只读挂载到 Docker 镜像，在容器内调用 `python3 run_sample.py <project> <bundle> <output> --jobs 6 --wall-seconds 60`。输出目录需要可写。完成后运行 `python3 make_prompts.py <output>` 生成同格式的提示。归档 MD5 和本次统计见 [summary.json](summary.json)。
