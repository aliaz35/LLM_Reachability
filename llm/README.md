# 纯 DeepSeek 单轮基线实验

样本默认来自项目根目录的 `sample100.set`（共 100 题，其中 27 题可达 `reach_error()`），也支持通过 `--dataset` 切换至 `valid_sample.set`（427 题）或任意自定义 `.set` 子集。使用 DeepSeek 官方 API 的 `deepseek-flash`，对应 [DeepSeek-V4.1-Flash-1017](https://api-docs.deepseek.com/)。请求采用非思考模式、温度 0、最多 384 个输出 token，并由 asyncio 管理 8 个并行请求。

程序文本保留原始输入，只移除注释并替换行标记及 `__assert_fail` 参数中的来源文件名。判题真值和数据集路径仅用于本地核对，不放进 API 提示。

- [results.tex](results.tex) 是可独立编译的 LaTeX 表格，使用可达为正类的标准 F1。Recall 的分母为全部正例，可达样本上的弃权计入未检出，coverage 单独报告。
- [results/responses.jsonl](results/responses.jsonl) 保留模型回答、理由、响应模型及 token 用量。
- [results/paired.csv](results/paired.csv) 将每题的标签与模型输出对齐，[results/metrics.json](results/metrics.json) 保存统计指标。

在项目根目录运行以下命令。脚本从 `DEEPSEEK_API_KEY` 或不回显的终端输入读取密钥，支持断点续跑；重新实验可指定新的 `--output` 目录。

```bash
python3 llm/run.py --dataset sample100.set
python3 llm/score.py --dataset sample100.set
pdflatex llm/results.tex
```
