## 目录结构

```text
project/
├── README.md
├── pyproject.toml                  # Python 项目配置
├── uv.lock                         # Python 依赖锁文件
├── preprocess.py                   # 从 Arrays.set 筛选有效任务
├── valid_sample.set                # 有效任务的输入文件和 YAML 路径
├── sample100.set                   # 固定的 100 题清单，每行一个 YAML 路径
├── sv-benchmarks/                   # 单独获取，放在项目根目录
│   └── c/
│       ├── Arrays.set              # 数组任务的目录模式
│       ├── properties/
│       │   └── unreach-call.prp     # 可达性检查属性
│       └── array-cav19/             # 任务子目录示例
│           ├── array_init_pair_sum_const.c
│           └── array_init_pair_sum_const.yml
├── frama-c/
│   ├── README.md
│   ├── sample.py                   # 复现 100 题的分层抽样
│   ├── official/                   # 官方配置和 BenchExec 工具定义
│   ├── sample100-official.xml       # 100 题的 BenchExec 配置
│   └── results/                    # Frama-C 日志和实验结果
├── llm/
│   ├── README.md
│   ├── run.py
│   ├── results/                    # 纯 DeepSeek 和 Frama-C 辅助实验结果
│   └── results.tex
└── symbiotic/
    ├── README.md
    ├── run_static.py
    ├── run_llm.py
    ├── static/                     # Symbiotic 静态分析结果
    ├── llm/                        # Symbiotic 辅助 DeepSeek 的结果
    └── results.tex
```