# Frama-C-SV 的 Arrays 复现实验

实验属性是从 `main` 开始能否调用 `reach_error()`。427 个任务中，314 个的 YAML 标签为 `true`（不可达），113 个为 `false`（可达）。任务输入来自 YAML 的 `input_files`，共 256 个 `.c`、171 个 `.i`，数据模型全部为 ILP32。

## 100 题快速实验

[`sample100.set`](../sample100.set) 每行一个相对于该文件的 YAML 路径。按 427 个有效任务所在目录的大小用最大余数法分配 100 个名额，再用同一方法在目录内按标签分配。固定种子 224，以种子和路径的 SHA-256 排序后按配额无放回选取。11 个有有效题目的目录均入选，共 73 题不可达、27 题可达。小目录中个别标签的比例名额会舍入为 0。[`sample-allocation.txt`](results/sample100/sample-allocation.txt) 记录各目录配额。

在项目根目录用现有 Python 环境运行下面的命令。已解压的 `frama-c-sv/` 来自下文的官方归档。

```bash
.venv/bin/python frama-c/sample.py
bash frama-c/quick_run.sh /path/to/extracted/frama-c-sv
```

快速运行采用官方归档、原版 wrapper、默认 YAML、ILP32 和官方命令行选项。Docker 内固定 6 题并行，每题墙钟 60 秒。脚本把每题日志、可用的 Eva 报告、逐题结果和统计写入 `results/sample100/run.*/`。超时时保存最后可用的报告，报告可能来自尚未得出最终判定的分析。相同 100 题的官方记录一并写入逐题 CSV。

本次运行约 14 分 25 秒。100 题得到 11 个 `unknown`、81 个超时、8 个 `error`、0 个确定判定。公开记录对同一批题给出 71 个 `unknown`、21 个超时、8 个 `error`、0 个确定判定。8 个 `error` 逐题相同，日志显示 Frama-C 25.0 只支持第一维为变量长度的数组，这些题用了第二维或更后维为变量长度的数组。[`results.csv`](results/sample100/run.ebQ3ISwY/results.csv) · [`summary.json`](results/sample100/run.ebQ3ISwY/summary.json)

在支持 BenchExec 的 Linux 环境中，可以用 [`sample100-official.xml`](sample100-official.xml) 对同一抽样清单使用官方资源上限。

```bash
cd frama-c
benchexec --tool-directory /path/to/extracted/frama-c-sv \
    --outputpath results/sample100/ sample100-official.xml
```

## 已核对的结果

SV-COMP 2026 公布的 Frama-C-SV 结果在这 427 题上是 **334 unknown、54 TIMEOUT、39 error、0 个确定判定**。逐题检查了 YAML 标签、官方输入路径和输入 SHA-256。原表 440 行中其余 13 行标为 `invalid task (unknown)`。确认可达的召回率是 0/113，阳性精确率因没有阳性预测而未定义。[官方逐题表](https://sv-comp.sosy-lab.org/2026/results/results-verified/frama-c-sv.2026-01-10_13-28-16.results.SV-COMP26_unreach-call.C.unreach-call.Arrays.xml.bz2.fixed.xml.bz2.table.html)

- [results/official/](results/official/) 有从官方表提取的 CSV 和统计 JSON。
- [results/prior-pilot/](results/prior-pilot/) 有此前本机运行的 8 题原日志和 CSV。每题墙钟上限 120 秒，得到 1 个 unknown 和 7 个超时。这 8 题的官方记录均为 unknown。
- [results/config-validation.txt](results/config-validation.txt) 记录用真实任务调用原版 wrapper 的参数解析、插桩和配置生成逻辑得到的命令选项。427 题全量重跑和增强配置仍待测。

## XML 配置

在 [profiles.xml](profiles.xml) 中修改配置。[`prepare.py`](prepare.py) 生成 BenchExec 可执行的 [benchmark.xml](benchmark.xml)，并为需要调整 Eva 的配置生成 `generated/*.yml`。这是原版 `frama-c-sv.py` 的 `--config` 所接受的格式。三组共用以下设置。

- 官方归档 `svcomp24`、Frama-C 25.0 Manganese、`--reach-as-overflow --allow-unsafe`。前一选项把调用可达性编码为 `reach_error` 函数内的人工溢出。后一选项用于 wrapper 的安装目录检查。[`frama-c-sv.xml`](official/frama-c-sv.xml) · [官方参赛工具列表](https://sv-comp.sosy-lab.org/2026/systems.php) · [归档 DOI](https://doi.org/10.5281/zenodo.10125011)
- 使用同一份 [arrays.set](arrays.set)、同一属性、同一数据模型、15 分钟软 CPU 时间、16 分钟硬 CPU 时间、15 GB 内存和 4 核上限。脚本固定每次只跑一个任务。官方 XML 的指定 CPU 型号要求仅保留在参考文件中，本地 XML 在实际机器上使用同一设置进行组间比较。
- `official` 使用归档默认 YAML，让 Eva 按 0、3、6、9、11 依次尝试。
- `eva11` 直接使用预设 11。与 `official` 比较可测出省去低级别分析对结论及时间的影响。
- `eva11-arrays` 以 `eva11` 为对照，显式将 `-eva-auto-loop-unroll` 从 1024 调到 2048、`-eva-ilevel` 从 256 调到 512。前者允许自动展开更多循环迭代，后者让 Eva 在放宽成周期区间前保留较大的整数集合。两者都可能避免数组内容或下标被过早合并，也可能增加资源开销。这组数值在查阅 25.0 的实际预设后选定，尚无性能结果。[Eva 25.0 手册](https://frama-c.com/download/eva-manual-25.0-Manganese.pdf)

该 wrapper 在看到人工溢出点的状态为 `Dead` 时返回 `true`，遇到 `Invalid or unreachable` 时返回 `unknown`。因此精度参数可能增加不可达证明，仍要单独检查是否增加了正确的可达判定。比较时同时看确定判定率、错误判定、可达召回率和超时数。提供给 LLM 的静态分析文本应来自同一配置和同一题的日志，移除真值及可能暴露标签的路径。调参题与最终比较题应按代码家族划分。

## 运行

在可使用 cgroup 和用户命名空间的 **x86_64 Linux** 上运行。将 `frama-c/` 放在 `sv-benchmarks/` 和 `valid_sample.set` 旁边。BenchExec 的默认容器模式隔离每题的 `output/` 和 `/tmp`，以免旧版 wrapper 复用 `report.csv`。环境安装见 [BenchExec 安装手册](https://github.com/sosy-lab/benchexec/blob/3.34/doc/INSTALL.md)。

下面以 Ubuntu 22.04 为例，从项目根目录执行。

```bash
sudo apt-get install gcc unzip python3-venv python3-pandas python3-pycparser python3-yaml
python3 -m venv --system-site-packages frama-c/.venv
source frama-c/.venv/bin/activate
python -m pip install 'benchexec==3.34'
curl -fL https://zenodo.org/records/10125011/files/frama-c-sv.zip -o frama-c/frama-c-sv.zip
bash frama-c/run.sh frama-c/frama-c-sv.zip
```

脚本检查归档 MD5 并生成输入清单，再调用官方 BenchExec tool-info 和原版 wrapper。每批新运行产生一个 `results/run.*/`，里面有 BenchExec XML、日志、逐题 CSV、`paired.csv` 和 `summary.json`。XML 也请求保留 wrapper 生成的 `report.csv`。三个配置使用完整清单且串行执行，遇到很多超时用时可能达数天。原始 BenchExec 的硬件记录保留在结果 XML 中。

可下载上面的官方逐题 HTML 并重算已公布的参考结果。脚本会再次核验每个输入文件的 SHA-256 和 YAML 标签。

```bash
python frama-c/score.py --published-table /path/to/official-arrays.html \
    --output frama-c/results/official
```
