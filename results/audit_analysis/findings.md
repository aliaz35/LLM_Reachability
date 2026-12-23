# CS224 实验审查复算报告与正反案例分析（P0）

> **证据类型标记说明**：
> - `[实跑]`：直接来自已归档的原始实验输出（`results/full427/`、`results/sample100_comparison/`、`llm/`、`symbiotic/`）。
> - `[离线组合]`：由 `evaluate.py --include-offline-routing` 基于实跑预测离线构造，路由仅读取 Symbiotic 静态结论，不读取真实标签。
> - `[人工推导]`：结合 SV-COMP 原始 C 代码与工具日志的手工语义推导。
> - `[待验证假设]`：现有离线数据无法独立归因的解释，需 P1 对照实验验证。
>
> **复现命令**：
> ```bash
> python3 analyze_audit.py --source-root /Users/aliaz35/CS224/project --verify-hash --output results/audit_analysis
> python3 evaluate.py --dataset valid_sample.set --symbiotic-static results/full427/symbiotic_static/results.csv --llm-1turn results/full427/llm_1turn/responses.jsonl --llm-multiturn results/full427/llm_multiturn/responses.jsonl --symbiotic-1turn results/full427/symbiotic_1turn/responses.jsonl --symbiotic-multiturn results/full427/symbiotic_multiturn/responses.jsonl --include-offline-routing --output results/audit_analysis/eval_full427
> python3 evaluate.py --dataset sample100.set --include-offline-routing --output results/audit_analysis/eval_sample100
> ```
> 机器可读原始复算结果见 [audit_metrics.json](audit_metrics.json) 与 [family_breakdown.csv](family_breakdown.csv)。

---

## 1. 数据口径、对齐校验与重复/失败审计 `[实跑]`

- **数据集与标签口径**：
  - `valid_sample.set`：427 题，其中 `YES`（`expected_verdict=false`，`reach_error()` 可达）113 题，`NO`（`expected_verdict=true`，不可达）314 题。
  - `sample100.set`：100 题，其中 `YES` 27 题，`NO` 73 题。经 YAML 路径 `task` 关联确认，**100 题全部包含在 427 题内**（非独立验证集）。
  - 源码 SHA-256 校验（`verify_hash=True`）：**427/427 全部通过**（0 缺失、0 不一致）。
  - 对齐校验：`results/full427/comparison/paired.csv`、`results/sample100_comparison/paired.csv` 与原始 CSV/JSONL 重算结果 **0 差异**；原始 JSONL 中的 `task` 字段与清单 **0 冲突**。
- **计分口径**：沿用 `evaluate.py` 的“同组同 ID 取最后一条记录”规则；`UNKNOWN`/`TIMEOUT`/`ERROR`/`API_FAILURE` 均保留在真实类别的召回率分母中，另报覆盖率（Coverage）。
- **原始 JSONL 重复记录、失败与模型指纹审计**：

| 批次 | 实验组 | 原始行数 | 唯一 ID | 重复多出条数 | 失败记录数 | 含 `failures` 字段的记录/轮次 | `system_fingerprint` |
|---|---|---:|---:|---:|---:|---:|---|
| full427 | `llm_1turn` | 427 | 427 | 0 | 0 | 0 | `73542ed2...` (427) |
| full427 | `llm_multiturn` | 427 | 427 | 0 | 0 | 24 | `73542ed2...` (1281) |
| full427 | `symbiotic_1turn` | 428 | 427 | 1 | 1 | 4 | `73542ed2...` (427) |
| full427 | `symbiotic_multiturn` | 428 | 427 | 1 | 2（终态 1：`s251`） | 19 | `73542ed2...` (825) |
| sample100 | `llm_1turn` | 100 | 100 | 0 | 0 | 0 | `bc19ba97...` (100) |
| sample100 | `symbiotic_1turn` | 100 | 100 | 0 | 0 | 0 | `bc19ba97...` (100) |
| sample100 | `llm_multiturn` | 100 | 100 | 0 | 0 | 1 | `73542ed2...` (300) |
| sample100 | `symbiotic_multiturn` | 105 | 100 | 5 | 5（均已续跑恢复） | 9 | `73542ed2...` (194) |

---

## 2. 协作方式一：单轮证据引导究竟改善了哪些判断？ `[实跑]`

按 `symbiotic` 静态结论将 427 题分为 `YES`（79）、`NO`（59）、未决（289：287 `TIMEOUT` + 2 `ERROR`），逐题比较 `llm_1turn` 与 `symbiotic_1turn`：

| 静态分组 | 题数 | `llm_1turn` 正确 | `symbiotic_1turn` 正确 | 净变化 | 两边都对 | 由错转对 | 由对转错 | 两边都未答对 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 静态 `YES` | 79 | 31 | 70 | +39 | 30 | 40 | 1 | 8 |
| 静态 `NO` | 59 | 47 | 59 | +12 | 47 | 12 | 0 | 0 |
| 静态未决（合计） | 289 | 211 | 235 | +24 | 205 | 30 | 6 | 48 |
| 　├ 未决 · 真实 `NO` | 255 | 187 | 212 | +25 | 184 | 28 | 3 | 40 |
| 　└ 未决 · 真实 `YES` | 34 | 24 | 23 | -1 | 21 | 2 | 3 | 8 |
| **全量合计** | **427** | **289** | **364** | **+75** | **282** | **82** | **7** | **56** |

- **关键结论**：净增的 +75 题中，**51 题（68.0%）来自工具已有确定结论的题目**（+39 来自 `YES`、+12 来自 `NO`），仅 **24 题来自未决组**；且未决组的改善完全来自真实 `NO`（187 -> 212），真实 `YES` 反而从 24 略降至 23。
- `[待验证假设]` 未决组中 `NO` 正确率上升、`YES` 略降，可能反映“静态超时信息使模型趋于保守（偏向判 `NO`）”，但尚不能据此认定模型真正理解了工具诊断信息。
- **跨批提示词对比核对**：原 100 题批次中 `symbiotic_1turn` 确实否决了 17/19 个静态 `YES`，但如第 1 节表所示，100 题单轮与 427 题单轮的 `system_fingerprint` 不同（`bc19ba97...` vs `73542ed2...`），且 67.7% vs 85.2% 对比的是 427 题上的纯单轮与带诊断单轮，不能写作“仅改提示词”的独立收益。

---

## 3. 协作方式二：直接采信工具有多少贡献？ `[离线组合]` + `[实跑]`

在 `evaluate.py` 中构造离线静态分流基线（静态 `YES`/`NO` 直接采信，LLM 轮次与 Token 记 0，静态耗时另计；静态未决时回退到对应 LLM 原始预测）：

| 方法 | 类型 | 427 题正确 | 427 题 Acc | 427 题 YES F1 | 427 题 BalAcc | 427 题 Tokens | 100 题正确 |
|---|---|---:|---:|---:|---:|---:|---:|
| `Symbiotic 11` | `[实跑]` | 138/427 | 32.3% | 82.3% | 44.4% | 0 | 34/100 |
| `DeepSeek (1-turn)` | `[实跑]` | 289/427 | 67.7% | 44.4% | 61.6% | 272,403 | 73/100 |
| `Symbiotic + DeepSeek (1-turn)` | `[实跑]` | 364/427 | 85.2% | 75.0% | 84.3% | 304,296 | 67/100 |
| `Static Route + DeepSeek (1-turn)` | `[离线组合]` | **349/427** | 81.7% | 72.5% | 84.7% | 191,254 | 90/100 |
| `Static Route + Symbiotic 1-turn` | `[离线组合]` | **373/427** | 87.4% | 79.4% | 88.3% | 209,973 | 84/100 |
| `DeepSeek (Multi-turn Debate)` | `[实跑]` | 411/427 | 96.3% | 92.7% | 94.1% | 1,789,508 | 96/100 |
| `Static Route + Debate` | `[离线组合]` | **417/427** | **97.7%** | **95.5%** | **96.7%** | **1,257,677** | **99/100** |
| `Symbiotic + DeepSeek (CEGIS)` | `[实跑]` | 414/427 | 97.0% | 94.7% | 96.2% | 1,562,757 | 98/100 |

- **289 道静态未决题专项对比 `[实跑]`**（真实 `YES`=34，真实 `NO`=255）：
  - `DeepSeek (Multi-turn Debate)`：答对 **279/289**（96.5%），检出 **28/34** 个 `YES`，答对 251/255 个 `NO`。
  - `Symbiotic + DeepSeek (CEGIS)`：答对 **276/289**（95.5%），检出 **28/34** 个 `YES`，答对 248/255 个 `NO`（含 1 例 API 失败 `s251`）。
- **归因说明**：一旦控制了 Step 0 静态分流，`Static Route + Debate` 在 427 题（417 vs 414）与 100 题（99 vs 98）上均不低于完整 CEGIS。289 道未决题上 279 vs 276 的 3 题差距应归结为两套完整协议（提示词、反例格式、探针反馈、早停规则）的整体观察差异，不能单独归因于探针。

---

## 4. 多轮推理在哪一轮发生改善？ `[实跑]`

提取 `results/full427/llm_multiturn/responses.jsonl` 中各轮 `trace[].parsed`（R1 取 `stance`，R2 取 `alternative_stance`，R3 取 `answer`）：

| 轮次 | 正确数/427 | Acc | YES Recall | NO Recall | 该轮消耗 Tokens | 相对上一轮变化（纠正 / 退步 / 净增） |
|---|---:|---:|---:|---:|---:|---|
| R1 (`prover`) | 312 | 73.1% | 23.9% (27/113) | 90.8% (285/314) | 356,374 | — |
| R2 (`falsifier`) | 407 | 95.3% | 86.7% (98/113) | 98.4% (309/314) | 711,558 | +101 / -6 / **+95**（YES +73/-2，NO +28/-4） |
| R3 (`judge`) | 411 | 96.3% | 89.4% (101/113) | 98.7% (310/314) | 721,576 | +5 / -1 / **+4**（YES +4/-1，NO +1/0） |

- **解释边界**：核心跃升发生在 R2；但相较单轮，R2 同时增加了输出预算与二次审查机会，不能仅凭此表将全部增益归因于“对抗挑刺角色”。若要单独归因，需在相同 Token 预算下用普通中性复查提示替换 R2 对抗提示词。

---

## 5. 协作方式三：探针确认了哪些反例，又在哪些情况下误导了模型？ `[实跑]`

- **总体调用统计**（`results/full427/symbiotic_multiturn/responses.jsonl`）：
  - 涉及 **53 题**，共调用 **63 次**，累计探针耗时 **261.29s**（均值 4.15s/次）。
  - 返回分布：**24 `YES`**、**34 `NO`**、**4 `TIMEOUT`**、**1 `ERROR`**。
  - 探针触发早停共 **24 题**：R1 早停 15 题，R2 早停 9 题。
- **探针 `YES` 的标签一致性与净增检出**：
  - 24 次探针 `YES` 中，**21 个与真实标签一致**，**3 个冲突**（`s286`、`s287`、`s288`，均属 32 位有符号溢出 UB），按标签计算的精确率为 **87.5%（21/24）**。
  - 21 个标签一致探针的耗时范围为 **2.328–9.584s，均值 5.11s**（这 21 题在 60s 全量静态分析中均已超时）。
  - 在 34 道静态未决真 `YES` 题中，探针覆盖了 **21/34（61.8%）**；但其中 **16 题 Debate 本身已答对**，仅 **5 题（`s010`、`s012`、`s066`、`s071`、`s269`）是相对 Debate 新检出的 `YES`**。
- **探针 `NO` 负反馈队列**（R1 判 `YES` 且 R1 探针返回 `NO`，共 **22 题**）：
  - **改对（15 题）**：原为真 `NO`，最终改判 `NO`（含 `s270`）。
  - **改错（3 题）**：原为真 `YES`，最终改判 `NO`（含 `s275`）。
  - **保持正确（2 题）**：原为真 `YES`，最终仍判 `YES`（含 `s165`）。
  - **仍错（2 题）**：原为真 `NO`，最终仍判 `YES`。
  - `[待验证假设]` 上述变化发生在探针反馈与后续 R2/R3 推理共同作用之后，探针反馈本身的独立效应需由 P1-A 对照实验确认。

---

## 6. 成本节省来自哪里？ `[实跑]` + `[离线组合]`

- **LLM 轮次拆解（427 题，相对 Debate 基准 1,281 轮）**：

| `early_stop` 分组 | 题数 | 实跑轮次 | 相对 3 轮减少 | 归属 | 记录 Tokens |
|---|---:|---:|---:|---|---:|
| `symbiotic_static`（Step 0 分流） | 138 | 0 | 414 | 静态分流收益 | 0 |
| `round1_probe_confirmed` | 15 | 15 | 30 | 探针早停收益 | 22,773 |
| `round2_falsifier_confirmed` | 9 | 18 | 9 | 探针早停收益 | 32,743 |
| `round3_judge` | 264 | 792 | 0 | 完整 3 轮 | 1,507,241 |
| `api_failure`（`s251`） | 1 | 1 | 2 | **失败未执行（不计收益）** | 0 |
| **合计** | **427** | **826** | **455（-35.5%）** | **分流 414 + 探针 39 + 失败 2** | **1,562,757** |

- **Token 对比**：
  - `DeepSeek (Multi-turn Debate)`：1,789,508 `[实跑]`
  - `Static Route + Debate`：1,257,677（**-29.7%**）`[离线组合估算]`
  - `Symbiotic + DeepSeek (CEGIS)`：1,562,757（**-12.7%**）`[实跑]`
  - 口径说明：API 失败重试消耗的 Token 可能未完整记录；`Static Route + Debate` 的 Token 为离线扣除静态接管题后的估算值。
- **耗时口径**：
  - 静态批次（427 题，60s 限额，`jobs=6`）：端到端墙钟耗时 **3,114.11s**（`results/full427/symbiotic_static/summary.json`）。
  - 探针累计耗时 **261.29s** 已包含在 CEGIS 交互任务耗时内。
  - 不同实验组运行并发度不同，因此各组逐题耗时之和不能直接当作端到端墙钟时间对比。

---

## 7. 程序族集中度与非重叠 327 题核对 `[实跑]` + `[离线组合]`

- **按目录分组**（完整 14 个目录见 [family_breakdown.csv](family_breakdown.csv)）：
  - `array-fpi`（124 题）：Debate **118/124**，离线分流+Debate **124/124**，CEGIS **124/124**（+6 题优势全部在此族）。
  - 其余全部目录合计（303 题）：Debate **293/303**，离线分流+Debate **293/303**，CEGIS **290/303**（-3 题）。
- **排除 `sample100.set` 后的 327 题**：
  - `Debate` = **313/327**，`Static Route + Debate` = **318/327**，`CEGIS` = **316/327**。
- **427 题配对差异（CEGIS vs Debate）**：
  - CEGIS 独对 **12 题**：6 题静态 `YES` 分流（`s329`, `s333`, `s337`, `s362`, `s376`, `s415`）+ 5 题探针命中 `YES`（`s010`, `s012`, `s066`, `s071`, `s269`）+ 1 题 R3 判对（`s270`）。
  - Debate 独对 **9 题**：7 题 CEGIS R3 判错（`s014`, `s074`, `s105`, `s106`, `s245`, `s275`, `s277`）+ 1 题 CEGIS API 失败（`s251`）+ 1 题 CEGIS 探针溢出误报（`s287`）。
  - 12 vs 9 差距很小，仅作为观察差异报告，不宣称统计显著优越。

---

## 8. 正反案例库（默认使用 427 题编号） `[实跑]` + `[人工推导]`

### 8.1 单轮证据引导 · 正例：`s333`（证据有效）
- **源码与标签**：`sv-benchmarks/c/array-fpi/ifeqn1f.c`（`expected=YES`）。
- **工具证据**：Symbiotic 报 `YES`，witness waypoint 给出第 23 行 `N = __VERIFIER_nondet_int()` 返回 `1`，目标第 15 行 `reach_error()`。
- **人工推导**：取 `N=1`，第 43 行设 `b[0] = 0`，第 51 行断言 `b[0] == 0*0 + 0 + 1`（即 `0 == 1`）失败并触发 `reach_error()`。
- **模型表现**：`llm_1turn` 误算为 `b[i] = i*i + i + 1` 而答错 `NO`；`symbiotic_1turn` 依据 witness 正确指出 `b[0]=0 != 1`，答对 `YES`。

### 8.2 单轮证据引导 · 反例：`s319`（证据被否决）
- **源码与标签**：`sv-benchmarks/c/array-fpi/condnf.c`（`expected=YES`）。
- **工具证据**：Symbiotic 报 `YES`，witness waypoint 给出第 23 行 `N = 1`、第 32 行 `a[0] = 2`。
- **人工推导**：第 37–41 行 `if (a[i] > N) a[i] = a[i]; else a[i] = N;` 使 `a[0]` 保持 `2 > 1`，第 46 行断言 `a[0] <= N` 失败。
- **模型表现**：纯单轮 `llm_1turn` 答对 `YES`；`symbiotic_1turn` 反而自相矛盾地写出 “either unchanged (>N) or set to N, so a[i]<=N always holds” 并否决工具结论答错 `NO`。

### 8.3 探针检验反例 · 正例：`s010`（R2 挑刺 + 探针命中）
- **源码与标签**：`sv-benchmarks/c/array-examples/sorting_bubblesort_2_ground.i`（`expected=YES`）。
- **实际插桩输入**：R2 传入 `nondet_sequences: {"int": [1, 0]}`, `default_values: {"int": 0}`, `fallback: "default"`（替换 1 处 `__VERIFIER_nondet_int()`）。
- **人工推导与工具结果**：第 29 行 `if (a[i] > a[i-1])` 交换相邻元素，将数组按**降序**排列；输入前缀 `[1, 0]` 与默认值 `0` 排序后仍有 `a[0]=1, a[1]=0`，在第 42 行升序断言 `a[x] <= a[y]`（`x=0, y=1`）处失败。静态 60s 超时且 `llm_1turn`/`symbiotic_1turn`/`llm_multiturn` 全判 `NO`，探针在 **3.941s** 报告 `YES`。

### 8.4 探针负反馈 · 特殊案例：`s270`（答案对但理由错）
- **源码与标签**：`sv-benchmarks/c/array-patterns/array4_pattern.c`（`expected=NO`）。
- **实际插桩输入**：R1 传入 `{"int": [1, 0], "short": [2, 0, 1, 1, 0]}`, `default: 0`，探针 2.13s 返回 `NO`。
- **人工推导**：第 53 行 `num = -1`，第 76–77 行 `array1[index1] = num * (num * count) = (-1)*(-count) = +count`，`array2[index2] = -count`，每轮向未写入槽位成对写入 `+count` 与 `-count`，故总和恒为 0。
- **模型表现**：Debate 误读为 `count^2` 而误报 `YES`；CEGIS 经探针返回 `NO` 后 R3 最终答案改为正确 `NO`，**但 R3 理由仍写成 `array1[i] = count^2` 与 `sum(count^2 - count) = 0`**，说明最终标签正确并不代表推理成立。

### 8.5 探针负反馈 · 反例：`s275`（负反馈后漏报）
- **源码与标签**：`sv-benchmarks/c/array-patterns/array6_pattern_buggy.c`（`expected=YES`）。
- **实际插桩输入**：R1 `short: [5, 2], int: [0]`（2.052s 返回 `NO`）；R2 `short: [10, 5], int: [0]`（2.048s 返回 `NO`），两次均错过第 63 行的特殊分支 `if (index == 42)`。
- **人工推导**：取 `ARR_SIZE=44, index=42, temp=0`，初始 `array1[i]=+i, array2[i]=-i`（总和为 0）。循环中 `array1[42]` 由 `42` 改为 `0`（变化 `-42`），`array2[42]` 由 `-42` 改为 `array2[41]+array2[43] = (-41)+(-43) = -84`（变化 `-42`），最终 `sum = -84 != 0`，第 79 行断言失败。
- **模型表现**：`llm_1turn`/`symbiotic_1turn`/`llm_multiturn` 均答对 `YES`，CEGIS 在两次探针 `NO` 后于 R3 误改为 `NO`。

### 8.6 探针负反馈 · 正例：`s165`（负反馈后仍坚持正确判断）
- **源码与标签**：`sv-benchmarks/c/array-programs/copysome1-2.i`（`expected=YES`）。
- **实际插桩输入**：R1 `int: [0, 0, 1]`（9.592s 返回 `NO`）；R2 18 元素前缀 `[0,...,0,1,0]`（9.377s 返回 `NO`）。
- **人工推导**：第 20、26–27 行复制循环跳过 `i = 150000`，第 30、32–33 行断言循环跳过 `x = 150001`，因此 `a1[150000] == a2[150000]` 仍会被检查。但反例格式仅提供短前缀，索引 150000 处两端均回落到默认值 `0`，导致探针无法构造该处差异。
- **模型表现**：CEGIS R3 正确识别了反例表示长度受限导致探针返回 `NO`，最终坚持正确判断 `YES`。

### 8.7 语义冲突与代码行为：`s286`–`s288`（有符号溢出 UB 与 `found_flaw=false`）
- **源码与标签**：`sv-benchmarks/c/array-cav19/array_init_var_plus_ind{,2,3}.c`（SV-COMP `unreach-call` 标签均为 `expected=NO`）。
- **实际插桩输入与结果**：三题 R2 均传入全 0 序列与 `default: 0`（`s286`/`s287` 为 `[0]`，`s288` 为 16 个 `0`），探针分别在 4.605s、4.662s、4.545s 报告 `YES`。
- **人工推导**：
  - 数学整数语义下：`s286` 中 `a[k]=k(k-1)/2 >= 0`；`s287` 中 `a[l]=l(l-1)/2 >= 0 >= -i(i-1)/2 = k`；`s288` 中 `a[k]=-k(k-1)/2 <= 0`，三题均安全。
  - 32 位补码回绕语义下：`N=100000` 且全 `x=0` 时，累加量在 `i=65537` 超过 `2^31-1`（`65537*65536/2 = 2,147,516,416`）发生回绕，使断言失败。但 **C 语言中带符号整数溢出属于未定义行为（UB）**，SV-COMP `unreach-call` 基准不以 UB 路径作为有效反例，而探针在 LLVM/KLEE 补码语义 + `--no-replay-error` 下将其报为 `YES`。
- **代码行为核查**：三题在 R2 的 JSON 输出中均出现 `found_flaw: false` 与非空 `counterexample` 并存；`symbiotic/run_multiturn.py` 第 304 行仅检查 `if r2_cex is not None:` 而未检查 `found_flaw`，因此仍执行探针并早停接受了 `YES`。

### 8.8 跨批核对：`sample100` `s002`（修正原交接文档误归因）
- **跨批映射**：经 YAML 路径 `sv-benchmarks/c/array-cav19/array_init_var_plus_ind2.yml` 关联，100 题的 `s002` 对应 427 题的 `s287`（`expected=NO`）。
- **核查结果**：在 100 题批次的 `symbiotic/multiturn/responses.jsonl` 中，`s002` 的 `probe_calls = 0`、`early_stop = "round3_judge"`，CEGIS 完全依靠语言推理判 `NO`，**从未调用探针**。原交接文档中将其列为“探针排假”的归因不成立，现已删除。
