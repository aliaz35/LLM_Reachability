# CS224 项目交接文档（Handoff）

## 1. 当前进度
- Phase 0 已完成：删除全部 Frama-C/Eva 代码，解耦出根目录 `tasks.csv` 与 `tasks.py`，并完成独立提交。
- Phase 1 已完成：实现 Symbiotic-in-the-Loop 多轮 CEGIS 闭环（`symbiotic/probe.py` + `symbiotic/run_multiturn.py`）。
- Phase 2 已完成：实现纯 LLM 三轮 Debate 对照组（`llm/run_multiturn.py`）与 5 组统一评估脚本（`evaluate.py`）。
- 安全加固已完成：`.env` 与 `*.zip` 加入 `.gitignore`，新增 `.env.example`，全仓 git 历史确认无密钥泄漏。
- 全量实验已完成：5 组方法在 `sample100.set`（100 题）和 `valid_sample.set`（427 题）上均已跑完并输出 LaTeX 表格。

## 2. 核心发现
- CEGIS 在 100 题和 427 题全量上均取得最高准确率、最高 YES F1 和最高 Balanced Accuracy。
- 旧单轮结合组掉点是因为提示词把 Symbiotic 写成 fallible abstract paths，导致模型否决了 17/19 个正确 YES。
- 仅修正单轮提示词后，427 题上单轮结合组准确率从 67.7% 提升到 85.2%，YES F1 从 44.4% 升至 75.0%。
- 多轮对抗挑刺（Round 2 Falsifier）打破了纯 LLM 默认猜 NO 的偏置，将纯 LLM 的 YES Recall 从 48.7% 提到 89.4%。
- Symbiotic 60s 静态结果精度为 100%（138/138），Step 0 直接采信可省去 32.3% 题目的全部 LLM 开销。
- 探针将大数组符号输入收缩为具体序列，在 2.6s–8.3s 内实锤了 21 道原 60s 超时的真 YES 题。
- CEGIS 比纯 LLM 多轮少用 35.7% 轮次（1.93 vs 3.00）和 12.7% Token，且 YES Recall 高出 5.3 个百分点。
- 探针能证伪 LLM 编造的假反例（如 `s270` 与 100 题 `s002`），阻止纯 LLM 多轮产生假阳性。
- 全量 427 题仅有的 3 例探针误报（`s286`–`s288`）均为同一族程序的 ILP32 有符号整数溢出 UB，揭示了 C 语义与标签边界。

## 3. 支撑数据与结果文件
- 427 题总表（`results/full427/comparison/metrics.json`、`paired.csv`、`comparison.tex`）：
- `Symbiotic 11`：Acc 32.3%（138/427），YES P/R/F1 100.0%/69.9%/82.3%，BalAcc 44.4%，Cov 32.3%，0 Tokens。
- `DeepSeek (1-turn)`：Acc 67.7%（289/427），YES P/R/F1 40.7%/48.7%/44.4%，BalAcc 61.6%，Cov 100.0%，272,403 Tokens。
- `Symbiotic + DeepSeek (1-turn)`：Acc 85.2%（364/427），YES P/R/F1 68.9%/82.3%/75.0%，BalAcc 84.3%，Cov 99.8%，304,296 Tokens。
- `DeepSeek (Multi-turn)`：Acc 96.3%（411/427），YES P/R/F1 96.2%/89.4%/92.7%，BalAcc 94.1%，Cov 99.8%，3.00 轮，1,789,508 Tokens。
- `Symbiotic + DeepSeek (CEGIS)`：Acc 97.0%（414/427），YES P/R/F1 94.7%/94.7%/94.7%，BalAcc 96.2%，Cov 99.8%，1.93 轮，1,562,757 Tokens。
- 100 题总表（`results/sample100_comparison/metrics.json`、`paired.csv`、`comparison.tex`）：
- 100 题上 `CEGIS` 达到 Acc 98.0%（98/100），YES F1 96.3%，BalAcc 97.5%，Cov 100.0%，1.92 轮，361,950 Tokens。
- 427 题早停分布（`results/full427/symbiotic_multiturn/responses.jsonl`）：Step 0 静态 138 题，R1 探针 15 题，R2 挑刺探针 9 题，R3 裁决 264 题，API 失败 1 题。
- 427 题探针统计：共调用 63 次，累计 261.3s（均 4.1s/次），坐实 21 个真 YES 与 3 个 ILP32 溢出 UB 样本。
- 427 题配对对比（CEGIS vs Debate）：CEGIS 胜 12 题（6 题静态 YES 兜底 + 5 题探针实锤 + 1 题探针排假），Debate 胜 9 题。
- 典型 Case Study 样本：`s269`/`s020`（R1 探针秒杀超时），`s010`/`s012`/`s066`（R2 挑刺翻盘），`s270`/`s002`（探针排假），`s286`–`s288`（ILP32 溢出 UB）。

## 4. 核心函数调用链
- 数据集加载链：`tasks.load_dataset()` -> `tasks.parse_set()` -> `tasks.load_manifest()` -> `tasks._load_from_yaml()`（可选回退）。
- 静态基准链：`symbiotic/run_static.py:main()` -> `load_tasks()` -> `run_one()` -> `task_guard.py:main()` -> `symbiotic --sv-comp --32` -> `get_verdict()`。
- 单轮纯 LLM 链：`llm/run.py:main()` -> `client.load_dotenv()` -> `load_cases()` -> `sanitize_source()` -> `run()` -> `predict()`。
- 单轮结合链：`symbiotic/make_prompts.py:main()` -> `notes_for()` -> `symbiotic/run_llm.py:main()` -> `prepare()` -> `run()` -> `llm/run.py:predict()`。
- 纯 LLM 多轮链：`llm/run_multiturn.py:main()` -> `run_batch()` -> `solve_task()` -> `_build_round1()`/`_build_round2()`/`_build_round3()` -> `llm/client.py:chat_json()`。
- CEGIS 主方法链：`symbiotic/run_multiturn.py:main()` -> `run_batch()` -> `solve_task()`：
- CEGIS Step 0：检查 `static_row["answer"]`，为 `YES`/`NO` 时直接返回（0 轮早停）。
- CEGIS Round 1：`_build_round1_user()` -> `client.chat_json()` -> 若 `YES` 则调 `SymbioticProbeRunner.run_probe()` -> 命中 `YES` 即早停。
- CEGIS Round 2：Branch A 调 `_build_round2_branch_a()`，Branch B 调 `_build_round2_branch_b()` -> `client.chat_json()` -> 若有新反例则调 `run_probe()` -> 命中 `YES` 即早停。
- CEGIS Round 3：`_build_round3_judge()` -> `client.chat_json()` -> 输出最终 `YES`/`NO`/`UNKNOWN`。
- 探针内部链：`SymbioticProbeRunner.run_probe()` -> `ensure_started()` -> `_start_docker_container()` -> `instrument_source()` -> `docker exec task_guard.py symbiotic --no-replay-error` -> `parse_symbiotic_output()`。
- 5 组评估链：`evaluate.py:main()` -> `_load_static_csv()` + `_load_jsonl_responses()` -> `compute_method_metrics()` -> `render_latex()` + `print_console_table()`。

## 5. 常用复现命令
- 评估 100 题：`python3 evaluate.py --dataset sample100.set --output results/sample100_comparison`。
- 评估 427 题：`python3 evaluate.py --dataset valid_sample.set --symbiotic-static results/full427/symbiotic_static/results.csv --llm-1turn results/full427/llm_1turn/responses.jsonl --llm-multiturn results/full427/llm_multiturn/responses.jsonl --symbiotic-1turn results/full427/symbiotic_1turn/responses.jsonl --symbiotic-multiturn results/full427/symbiotic_multiturn/responses.jsonl --output results/full427/comparison`。
- 续跑或新跑 CEGIS：`python3 symbiotic/run_multiturn.py --dataset valid_sample.set --static-results results/full427/symbiotic_static/results.csv --symbiotic-archive symbiotic.zip --output results/full427/symbiotic_multiturn`。
