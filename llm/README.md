# DeepSeek 与 Frama-C 的配对实验

样本来自项目根目录的 `sample100.set`，共 100 题，其中 27 题可达 `reach_error()`。两组各收到 100 个有效的 API 回复。两组均使用 DeepSeek 官方 API 的 `deepseek-flash`，对应 [DeepSeek-V4.1-Flash-1017](https://api-docs.deepseek.com/)。请求采用非思考模式、温度 0、最多 384 个输出 token，并由 asyncio 管理 8 个并行请求。

两组共享相同的系统提示和去标识的程序文本。代码保留原始输入，只移除注释并替换行标记及 `__assert_fail` 参数中的来源文件名。辅助组额外收到这道题的 Eva 诊断。判题真值和数据集路径用于本地核对，没有放进 API 提示。

- [results.tex](results.tex) 是可独立编译的 LaTeX 表格，使用可达为正类的标准 F1。Recall 的分母为全部 27 个正例。可达样本上的弃权计入未检出，coverage 单独报告。Frama-C 没有报出可达，precision 未定义。
- [results/responses.jsonl](results/responses.jsonl) 保留模型回答、理由、响应模型及 token 用量。
- [results/paired.csv](results/paired.csv) 将每题的标签和三种方法的输出对齐，[results/metrics.json](results/metrics.json) 保存统计数字及两组预测的变化。

在项目根目录运行以下命令。脚本从 `DEEPSEEK_API_KEY` 或不回显的终端输入读取密钥。已有完整的 200 个预测时，脚本直接退出。重新实验可指定新的 `--output` 目录。

```bash
.venv/bin/python llm/run.py
.venv/bin/python llm/score.py
pdflatex llm/results.tex
```
