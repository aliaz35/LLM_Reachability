# CS224 项目交接文档（Handoff · 审查修订版）

> 本文档已依据 `audit.md` 完成 P0 离线复算、源码核对与正反案例补齐。所有派生统计均由可复现脚本 [analyze_audit.py](analyze_audit.py) 和 [evaluate.py](evaluate.py) 从原始记录计算生成，输出位于 `results/audit_analysis/`，原始 `run.json`、JSONL 与主表均完整保留。
> 详细分析表格与 8 组正反案例推导见 [results/audit_analysis/findings.md](results/audit_analysis/findings.md)。

## 1. 当前进度
- Phase 0 已完成：删除全部 Frama-C/Eva 代码，解耦出根目录 `tasks.csv` 与 `tasks.py`。
- Phase 1 已完成：实现 Symbiotic-in-the-Loop 多轮闭环（代码组名保留为 `CEGIS`，具体流程为：静态分流 -> 模型提出反例 -> Symbiotic 探针检验 -> 模型修正；实现见 `symbiotic/probe.py` + `symbiotic/run_multiturn.py`）。
- Phase 2 已完成：实现纯 LLM 三轮 Debate 对照组（`llm/run_multiturn.py`）与 5 组统一评估脚本（`evaluate.py`）。
- 全量实验已完成：5 组实跑方法在 `sample100.set`（100 题）和 `valid_sample.set`（427 题）上均已跑完。
- **P0 审查与离线分析已完成**：
  - `evaluate.py` 新增 `--include-offline-routing` 与 `--verify-hash` 选项，支持离线静态分流组合评估（仅读工具结论，不读真实标签）。
  - 新增 `analyze_audit.py`，完成全部 7 项 P0 离线统计与 427/427 源码 SHA-256 校验（0 缺失、0 不一致）。
  - 修订了 `symbiotic/probe.py` 与 `symbiotic/run_multiturn.py` 中的欠近似前提、`--no-replay-error` 及探针 `NO`/`TIMEOUT`/`ERROR` 语义说明（仅适用于后续新跑实验，不追溯应用于旧批次结果）。
- **P1 独立归因补跑待决定**（见第 6 节）：当前未运行新的在线 API 实验，对应归因限制已明确保留。

## 2. 修订后的核心发现（均标明比较对象、样本范围与证据类型）

### 2.1 数据口径与重叠关系（实跑核对）
- `valid_sample.set` 共 427 题（`expected_verdict=false` 映射为 `YES` 共 113 题，`NO` 共 314 题）；`sample100.set` 共 100 题（27 `YES`、73 `NO`），且 **100 题全部包含在 427 题内**，两批不能视为独立验证集。
- 评估沿用 `evaluate.py` 的“同组同 ID 最后一条记录”规则，未决与失败保留在真实类别召回率分母中并另报覆盖率；原始 JSONL 中的重复续跑与失败记录已单独审计（427 题 `symbiotic_1turn` 多 1 条重复/1 次失败，`symbiotic_multiturn` 多 1 条重复/2 次失败且 `s251` 最终仍 `API_FAILURE`；100 题 `symbiotic_multiturn` 多 5 条重复/5 次失败均已续跑恢复）。

### 2.2 协作方式一：单轮证据引导（427 题实跑对比 `llm_1turn` vs `symbiotic_1turn`）
- 67.7%（289/427）与 85.2%（364/427）对比的是 **纯单轮基线** 与 **带 Symbiotic 诊断的新单轮组**，不能表述为“仅修正提示词”的单独效果。
- 净增的 +75 题拆解如下：
  - 工具报 `YES`（79 题）：31 -> 70（+39，纠正 40、退步 1，如 `s319` 被错误否决）。
  - 工具报 `NO`（59 题）：47 -> 59（+12，纠正 12、退步 0）。
  - 工具未决（289 题）：211 -> 235（+24，纠正 30、退步 6）；其中正确 `NO` 从 187 升至 212，正确 `YES` 从 24 降至 23。
  - 结论：净增 75 题中有 **51 题来自工具已有确定结论的题目，24 题来自未决组**。“超时信息使模型更保守”仅列为待验证假设，不能据此认定模型理解了工具诊断。
- 关于旧 100 题批次：旧单轮结合组确实否决了 17/19 个静态 `YES`，但旧 100 题单轮（`system_fingerprint=bc19ba97...`）与新 427 题单轮（`system_fingerprint=73542ed2...`）的后端指纹不同，工具措辞的独立效应需由 P1-B 同批对照确认。

### 2.3 协作方式二：直接采信工具结论（离线组合 vs 实跑）
- Symbiotic 60s 静态分析在 427 题上给出 138 个确定结论（79 `YES` + 59 `NO`），本批确定结论与真实标签一致率为 **138/138（100.0%）**，但静态覆盖率仅为 **138/427（32.3%）**。
- 在 `evaluate.py` 中构造离线静态分流（静态返回 `YES`/`NO` 时直接采信，LLM 轮次与 Token 记 0，静态耗时另计；否则回退至指定 LLM）：
  - 427 题正确数：`Static Route + llm_1turn` = **349/427**，`Static Route + symbiotic_1turn` = **373/427**，`Static Route + Debate` = **417/427**；高于实跑纯 Debate（411/427）与完整 CEGIS（414/427）。
  - 100 题复核：`Static Route + Debate` = **99/100**，完整 CEGIS = **98/100**。
  - 在 289 道静态未决题上，纯 Debate 与 CEGIS 分别答对 **279/289** 与 **276/289**，且均检出 **28/34** 个 `YES`。控制静态分流后的 3 题差距属于两套完整协议间的观察差异，不能单独归因于探针。

### 2.4 多轮推理的改善轮次（427 题 `llm_multiturn` 逐轮轨迹）
- Debate 三轮准确率与 `YES` 召回率：R1 = 312/427（23.9%）-> R2 = 407/427（86.7%）-> R3 = 411/427（89.4%）。
- 主要跃升发生在 **R2**（R1->R2 纠正 101、退步 6，净增 +95；R2->R3 仅净增 +4）。除对抗角色外，额外推理预算与重复审查同样可能是原因，需在相同预算下以中性复查替换 R2 提示词才能单独归因。

### 2.5 协作方式三：探针检验反例的收益、误导与语义边界（427 题 `symbiotic_multiturn`）
- 探针共在 **53 题** 上调用 **63 次**（累计 261.3s，均 4.15s/次）：返回 24 `YES`、34 `NO`、4 `TIMEOUT`、1 `ERROR`。
- 24 次探针 `YES` 中，**21 个符合真实标签**（耗时 **2.328–9.584s，均值 5.11s**，且此前均 60s 静态超时），**3 个冲突**（`s286`–`s288`，同一 `array-cav19` 族的 32 位有符号整数溢出 UB），按标签计算的精确率为 **87.5%（21/24）**。
- 34 道静态未决真 `YES` 中，探针报告了 **21/34（61.8%）**；但其中 16 题 Debate 本身已答对，**仅 5 题（`s010`、`s012`、`s066`、`s071`、`s269`）是相对 Debate 新检出的 `YES`**。
- R1 判 `YES` 且 R1 探针返回 `NO` 的 **22 题** 最终结局：15 题改对、3 题改错（如 `s275`）、2 题保持正确（如 `s165`）、2 题仍错。这些变化发生在反馈与后续多轮推理之后，反馈的独立效应需由 P1-A 对照确认。
- **程序分析边界**：
  - 探针使用 `--no-replay-error`，未经独立 witness 重放的命中只能称为工具报告。
  - 欠近似推论依赖插桩保持语义、路径无 C 未定义行为（UB）以及工具判定可靠；`s286`–`s288` 触发了有符号溢出 UB，且 R2 存在 `found_flaw=false` 与非空反例并存但代码仍执行探针并早停接受 `YES` 的行为。
  - R3 输出的自然语言不变量未经机器验证，最终 `NO` 不能视作形式化安全性证明。
  - 原交接文档将 100 题 `s002` 归因为“探针排假”属误判：跨批映射确认其对应 427 题 `s287`，且在 100 题批次中探针调用次数为 **0**，该归因已删除。

### 2.6 成本拆解与程序族集中度（427 题）
- **轮次节省**：总轮次从 Debate 的 1,281 降至 CEGIS 的 826（减少 455 轮，**-35.5%**），其中 **Step 0 静态分流省 414 轮**、**探针早停省 39 轮**（R1 省 30、R2 省 9），另有 **2 轮因 `s251` API 失败未执行**，不计作方法收益。
- **Token 节省**：Debate 1,789,508；离线静态分流 + Debate 1,257,677（**-29.7%**，离线估算）；完整 CEGIS 1,562,757（**-12.7%**）。失败重试消耗的 Token 可能未计入日志。
- **耗时口径**：静态批次 427 题在 `jobs=6` 下端到端耗时 3,114.11s（见 `results/full427/symbiotic_static/summary.json`）；探针累计 261.3s 已包含在交互任务耗时中。不同并发度下的逐题耗时总和不能当作端到端运行时间。
- **程序族集中度与非重叠子集**：
  - `array-fpi`（124 题）：Debate 118/124，离线分流+Debate 124/124，CEGIS 124/124。
  - 其余全部目录（303 题）：Debate 293/303，离线分流+Debate 293/303，CEGIS 290/303。CEGIS 相对 Debate 的净优势集中在 `array-fpi` 一个程序族。
  - 排除原 100 题后的 327 题：Debate 313/327，离线分流+Debate 318/327，CEGIS 316/327。
  - 427 题配对中 CEGIS 独对 12 题、Debate 独对 9 题，仅作为观察差异报告，不宣称统计显著优越。

## 3. 支撑数据与派生文件
- 原始实跑结果（未修改）：
  - 427 题主表：`results/full427/comparison/{metrics.json,paired.csv,comparison.tex}`
  - 100 题主表：`results/sample100_comparison/{metrics.json,paired.csv,comparison.tex}`
- 审查派生结果（独立输出目录 `results/audit_analysis/`）：
  - 完整复算数据：[results/audit_analysis/audit_metrics.json](results/audit_analysis/audit_metrics.json)
  - 程序族分目录表：[results/audit_analysis/family_breakdown.csv](results/audit_analysis/family_breakdown.csv)
  - 离线分流扩展评估表：`results/audit_analysis/eval_full427/`、`results/audit_analysis/eval_sample100/`
  - 完整分析与正反案例报告：[results/audit_analysis/findings.md](results/audit_analysis/findings.md)

## 4. 核心函数调用链
- 数据集加载链：`tasks.load_dataset(verify_hash=...)` -> `tasks.parse_set()` -> `tasks.load_manifest()` -> `tasks._load_from_yaml()`。
- 静态基准链：`symbiotic/run_static.py:main()` -> `run_one()` -> `task_guard.py` -> `symbiotic --sv-comp --32`。
- 单轮与多轮 LLM 链：`llm/run.py`、`symbiotic/run_llm.py`、`llm/run_multiturn.py`、`symbiotic/run_multiturn.py`（探针调用 `symbiotic/probe.py:SymbioticProbeRunner.run_probe()`）。
- 统一评估与离线分流链：`evaluate.py:main()` -> `combine_static_routing()` -> `compute_method_metrics()` -> `render_latex()`。
- 审查复算链：`analyze_audit.py:main()` -> 读取原始 CSV/JSONL 与 `paired.csv` -> 输出 `results/audit_analysis/`。

## 5. 复现命令
- 复现全部 P0 离线统计（含源码 SHA-256 校验）：
  `python3 analyze_audit.py --source-root /Users/aliaz35/CS224/project --verify-hash --output results/audit_analysis`
- 复现 427 题含离线静态分流的评估表：
  `python3 evaluate.py --dataset valid_sample.set --symbiotic-static results/full427/symbiotic_static/results.csv --llm-1turn results/full427/llm_1turn/responses.jsonl --llm-multiturn results/full427/llm_multiturn/responses.jsonl --symbiotic-1turn results/full427/symbiotic_1turn/responses.jsonl --symbiotic-multiturn results/full427/symbiotic_multiturn/responses.jsonl --include-offline-routing --output results/audit_analysis/eval_full427`
- 复现 100 题含离线静态分流的评估表：
  `python3 evaluate.py --dataset sample100.set --include-offline-routing --output results/audit_analysis/eval_sample100`

## 6. P1 独立归因对照实验（已完成，见 `results/p1_analysis/p1_findings.md`）
- **P1-B（工具可信度措辞，`sample100.set` 同批交错，0 失败，指纹同为 `73542ed2...`）**：仅改提示词第 4 行，19 个静态 `YES` 采信率从 **26.3%（5/19）升至 94.7%（18/19）**（+13 题、0 退步），15 个静态 `NO` 均为 **100%（15/15）**，66 道未决题为 54 -> 51；总准确率 74% -> 84%，实锤提示词措辞是模型不对称否决静态 `YES` 的独立因果因素。
- **P1-A（探针反馈独立作用，289 道未决题共享 R1，0 失败，指纹同为 `73542ed2...`）**：`feedback` vs `no_feedback` 总准确率 **279/289（96.5%）vs 277/289（95.8%）**（+8 纠正 / -6 退步），呈现清晰的 Precision–Recall 权衡——探针反馈将 **YES 精确率从 78.9% 提升至 96.3%**（假阳性 8 -> 1），但使 **YES 召回率从 88.2% 降至 76.5%**（负反馈诱导 5 例真 `YES` 漏报，仅 1 例 `s266` 经精炼翻盘）；离线恢复早停不改变准确率，可额外省 35 轮（-4.0%）与 4.9% Token。
