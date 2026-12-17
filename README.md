## 目录结构

```text
project/
├── README.md
├── pyproject.toml                  # Python 项目配置
├── uv.lock                         # Python 依赖锁文件
├── preprocess.py                   # 从 Arrays.set 筛选有效任务
├── tasks.py                        # 统一任务清单加载器（兼容 sample100.set 与 valid_sample.set）
├── tasks.csv                       # 427 个有效任务的元信息与 SHA-256 清单
├── valid_sample.set                # 有效任务的输入文件和 YAML 路径（427 题）
├── sample100.set                   # 固定的 100 题验证子集，每行一个 YAML 路径
├── sv-benchmarks/                  # 单独获取，放在项目根目录
│   └── c/
│       ├── Arrays.set              # 数组任务的目录模式
│       ├── properties/
│       │   └── unreach-call.prp    # 可达性检查属性
│       └── array-cav19/            # 任务子目录示例
│           ├── array_init_pair_sum_const.c
│           └── array_init_pair_sum_const.yml
├── llm/
│   ├── README.md
│   ├── run.py                      # 纯 DeepSeek 单轮基线运行脚本
│   ├── score.py                    # 纯 DeepSeek 评估与 LaTeX 表格生成
│   ├── results/                    # 纯 DeepSeek 单轮实验结果
│   └── results.tex
└── symbiotic/
    ├── README.md
    ├── Dockerfile                  # Symbiotic 11 运行容器
    ├── run_static.py               # Symbiotic 静态/符号执行批量运行脚本
    ├── make_prompts.py             # 提取脱敏后的 Symbiotic 诊断信息
    ├── run_llm.py                  # Symbiotic + DeepSeek 单轮辅助运行脚本
    ├── score.py                    # Symbiotic 与 DeepSeek 对比评估脚本
    ├── static/                     # Symbiotic 静态分析结果
    ├── llm/                        # Symbiotic 辅助 DeepSeek 单轮结果
    └── results.tex
```
