# 农村覆盖仿真：阶段一

项目按 `simulation_design_overview.md` 的统一实现规范，比较农村蜂窝基站的低成本部署策略。当前只实现规范 §13.1 的**阶段一 S1 基线**：40 W 全向天线、30 m 塔高、规则布站、5% 活跃率、30 Mbps 需求、仅活动扇区产生干扰、最近站关联，扫描站数 M=1…100，每档 120 个快照。功耗与成本分析留待阶段四，但每个扇区的实际负载已随结果保存，阶段四可直接复用而无需重跑无线仿真。

规范尚未获老师批准，本项目的结果属于草案结果，**不得表述为已批准结论**。

## 从哪里看起

| 想了解 | 看 |
| --- | --- |
| 科学模型、验收用例、工程合同 | [`simulation_design_overview.md`](simulation_design_overview.md)（§1–§12 为唯一权威；§13 为工程合同） |
| 实现过程中做出的每个决定及理由 | [`docs/IMPLEMENTATION_DECISIONS.md`](docs/IMPLEMENTATION_DECISIONS.md) |
| 如何在本机运行、关卡顺序、运行目录结构 | [`docs/RUNBOOK.md`](docs/RUNBOOK.md) |
| 交给 AI 继续开发时的边界与易错点 | [`AI_ONBOARDING_GUIDE.md`](AI_ONBOARDING_GUIDE.md) |

代码在 `src/rural_sim/`：`config.py`（Pydantic 配置与接收门限）、`cache.py`（随机输入缓存）、`core.py`（传播、关联、SINR 与资源分配）、`runner.py`（SQLite、检查点、校验与导出）、`cli.py`（命令行）。`tests/` 是验收用例，`configs/base.yaml` 是基准配置。

## 结果在哪

正式结果在 [`results/`](results/README.md)：M=1…100 的逐快照数据、汇总曲线、M95 判定和三张汇总图，由 `report --publish results` 从运行目录导出，与该目录的 `exports/` 逐字节相同。每份 CSV 自带 `run_id` 与 `config_id`，可回溯到运行清单与缓存 manifest。

当前结果摘要（草案）：面积覆盖 M95 = 9，人口覆盖 M95 = 8；忙时满意率未达 95%，峰值 0.384（M=62）。注意面积覆盖曲线**非单调**——M=9 恰为完整 3×3 网格，M=10 变为 4×3 网格后边格覆盖回落——因此 M95 = 9 不表示"M ≥ 9 全部达标"，逐点数值见 `results/summary.csv`。

运行目录、缓存与 `.venv/` 不提交 Git；`tests/test_crosscheck.py` 用 `reference/s1_crosscheck/` 保存的独立复核实现数值做回归比对，核心算法一旦改动即会失败。
