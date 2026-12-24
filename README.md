# 农村覆盖仿真：最终学习/交付副本

本项目比较农村蜂窝基站的低成本部署策略。本副本保留核心源码、三份配置、最终结果与最终 Notebook；原始 `artifacts/`、`tests/` 等已删除，完整实验链不可直接执行，边界见[运行手册](docs/RUNBOOK.md)。

## 当前入口

- [最终结果](results/final/)：交付表格、图件与 SHA256 清单。
- [最终 Notebook](notebooks/final_analysis.ipynb)：使用 Python 3.12 Jupyter 内核查看；**只读取 `results/final/`**，进行读取和哈希验证，不触发模拟扫描，也不需要原始数据库。
- [交付记录](docs/FINAL_DELIVERY.md)：实验结果与历史验证记录。
- [实现决定](docs/IMPLEMENTATION_DECISIONS.md)：关键实现取舍。
- [统一实现规范](simulation_design_overview.md)：科学模型与工程合同。
- [查看环境与图件重建](docs/RUNBOOK.md)。

## 配置与源码

- 配置：[基准](configs/base.yaml)、[阶段二](configs/stage2.yaml)、[阶段三](configs/stage3.yaml)。
- 核心实现位于 `src/rural_sim/`；最终分析入口为 `notebooks/final_analysis.ipynb`。
