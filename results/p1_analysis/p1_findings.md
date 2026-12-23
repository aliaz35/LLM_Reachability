# CS224 P1 独立归因对照实验报告（P1-A + P1-B）

> **复现命令**：
> ```bash
> # P1-B（同批交错运行旧/新提示词，sample100.set）
> python3 symbiotic/run_llm.py --source-root /Users/aliaz35/CS224/project --dataset sample100.set --prompts symbiotic/prompts.jsonl --prompt-variant interleaved --concurrency 8 --output results/p1b_prompt_wording
>
> # P1-A（289 道静态未决题共享 R1 + 双分支反馈消融）
> python3 symbiotic/run_multiturn.py --source-root /Users/aliaz35/CS224/project --dataset valid_sample.set --static-results results/full427/symbiotic_static/results.csv --symbiotic-archive /Users/aliaz35/CS224/project/symbiotic.zip --ablation-mode probe_feedback --concurrency 6 --output results/p1a_probe_feedback
>
> # 统一复算
> python3 analyze_p1.py --p1a-responses results/p1a_probe_feedback/responses.jsonl --p1b-responses results/p1b_prompt_wording/responses.jsonl --output results/p1_analysis
> ```
> 机器可读结果见 [p1_metrics.json](p1_metrics.json)。

---

## 1. P1-B：工具可信度措辞的独立因果效应（`sample100.set`，同批交错对照）`[实跑]`

- **实验控制**：固定 `sample100.set`（100 题，源码 SHA-256 全校验通过）、固定 `symbiotic/prompts.jsonl`、固定 `model=deepseek-flash`、`temperature=0`、`max_tokens=384`。旧版（`fallible abstract paths`）与新版（`high-precision symbolic execution results`）仅第 4 行工具使用说明不同，在**同一批次内交错发送**，两组实际指纹完全一致（`system_fingerprint=73542ed2c8053d571c85d712aa4ac397`，各 100/100，**0 失败**，总耗时 23s）。

| 指标 / 分组 | 旧版提示词 (`old`) | 新版提示词 (`new`) | 变化 (`old` -> `new`) |
|---|---:|---:|---|
| 全量 100 题准确率 | **74.0%** (74/100) | **84.0%** (84/100) | **+10.0 pp** (+10 题) |
| 全量 YES 精确率 / 召回率 / F1 | 68.8% / 40.7% / 51.2% | 74.2% / 85.2% / 79.3% | YES Recall **+44.4 pp**，F1 **+28.1 pp** |
| **19 个静态 `YES` 采信率** | **26.3%** (5/19，否决 14) | **94.7%** (18/19，否决 1) | **纠正 13 题，0 退步** |
| **15 个静态 `NO` 采信率** | **100.0%** (15/15) | **100.0%** (15/15) | 0 变化 |
| **66 道静态未决题正确数** | **54/66** (81.8%) | **51/66** (77.3%) | **净变化 -3**（纠正 3，退步 6） |

- **结论**：在严格控制后端指纹与输入一致后，**工具可信度措辞本身确实是导致模型大量否决正确静态 `YES` 的独立因果因素**（采信率 26.3% -> 94.7%）。同时，模型的怀疑具有显著**不对称性**：对静态 `NO` 两组均 100% 采信，仅对与模型保守偏置相冲突的静态 `YES` 产生大规模否决；新版提示词的净收益完全来自静态 `YES` 采信提升，在 66 道未决题上并未带来提升（54 -> 51）。

---

## 2. P1-A：探针反馈的独立作用（427 题中 289 道静态未决题，共享 R1 双分支消融）`[实跑]` + `[离线早停恢复]`

- **实验控制**：在全部 289 道静态未决题（真 `YES`=34、真 `NO`=255）上，每题先执行 1 次共享 R1（及共享 R1 探针），再分叉为 `ablation_feedback`（展示探针反馈）与 `ablation_no_feedback`（中性复查提示，不展示探针结果）。两组共享 R1、静态信息、反例格式、模型参数与 3 轮预算，均运行至 R3（禁用探针 `YES` 覆盖最终答案），且两组均执行并记录探针。实际运行 **289/289 全部成功（0 API 失败）**，两组指纹完全一致（`73542ed2c8053d571c85d712aa4ac397`，各 867 轮）。

| 组别 | 正确数 / 289 | Acc | YES Prec | YES Rec | YES F1 | NO Prec | NO Rec | BalAcc | API 失败 | 探针调用 | 总 Tokens |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `no_feedback`（R3，无覆盖）`[实跑]` | 277 | 95.85% | 78.9% (30/38) | **88.2%** (30/34) | 83.3% | 98.4% | 96.9% | **92.5%** | 0 | 47 | 1,689,294 |
| `feedback`（R3，无覆盖）`[实跑]` | **279** | **96.54%** | **96.3%** (26/27) | 76.5% (26/34) | **85.2%** | 96.9% | **99.2%** | 87.8% | 0 | 51 | 1,710,872 |
| `no_feedback` + 离线恢复早停 `[离线]` | 277 | 95.85% | 78.9% | 88.2% | 83.3% | 98.4% | 96.9% | 92.5% | 0 | — | 1,614,513 (-4.4%, 833 轮) |
| `feedback` + 离线恢复早停 `[离线]` | **279** | **96.54%** | **96.3%** | 76.5% | **85.2%** | 96.9% | **99.2%** | 87.8% | 0 | — | 1,626,355 (-4.9%, 832 轮) |

- **逐题变化拆解（`no_feedback` -> `feedback`：纠正 8 题，退步 6 题，净增 +2 题）**：
  - **真实 `NO`（255 题）**：**纠正 7 题**（`s243`, `s252`, `s259`, `s270`, `s278`, `s287`, `s330`），仅**退步 1 题**（`s286`，探针因 32 位有符号溢出 UB 报 `YES`）。探针反馈将假阳性从 8 个压降至 1 个，**YES 精确率从 78.9% 大幅提升 +17.4 个百分点至 96.3%**。
  - **真实 `YES`（34 题）**：仅**纠正 1 题**（`s266`：R1 探针 `NO` 后在 R2 精炼反例并获探针 `YES` 命中），却**退步 5 题**（`s105`, `s106`, `s121`, `s122`, `s273`）。**YES 召回率从 88.2% 下降 -11.7 个百分点至 76.5%**，导致 Balanced Accuracy 反而低于无反馈组（87.8% vs 92.5%）。
- **离线恢复早停的效果**：恢复探针 `YES` 早停对两组的准确率与 F1 **完全无影响**（279 vs 279、277 vs 277），说明只要探针报 `YES`，模型在 R3 本身就会一致判 `YES`；早停在 289 题上额外节省了约 **4.0% 轮次（35 轮）和 4.9% Token（84.5k）**。
- **核心因果结论**：探针反馈的独立作用并非“全面提分”，而是显著的 **Precision–Recall 权衡**：它极擅长**抑制 LLM 编造假反例**（假阳性 8 -> 1，YES 精确率 +17.4 pp），但当模型初版反例未能触发边界/索引条件时，探针 `NO` 负反馈会**诱导模型错误放弃原本正确的 `YES` 判断**（真 `YES` 漏报 +4 题）。结合 Step 0 静态分流（138/138）后，`Static Route + P1-A feedback` 在全量 427 题上可达 **417/427（97.7%）**。
