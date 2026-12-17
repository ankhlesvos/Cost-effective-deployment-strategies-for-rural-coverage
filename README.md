# 农村覆盖仿真：阶段一至阶段四

> **最终整合版**　请使用 [正式结果](results/final/)、[只读 Notebook](notebooks/final_analysis.ipynb) 和 [交付记录](docs/FINAL_DELIVERY.md)。旧目录保留作历史复核，旧 strongest 及其配对已停用。新结果按逐帧含阴影功率选站。

![同一服务目标下的站数与成本](results/final/figures/service_frontier.png)

项目按 `simulation_design_overview.md` 的统一实现规范，比较农村蜂窝基站的低成本部署策略。当前实现：

- **阶段一 S1 基线**：40 W 全向天线、30 m 塔、规则布站、5% 活跃率、30 Mbps、`active_only`、最近站关联，M=1…100、每档 120 快照。
- **阶段二**：通用扇区结构；S2（120 W 全向）与 S3（三个固定扇区、峰值 15 dBi、共享 20 MHz reuse-1）；S1 塔高 30/60/100/150 m；三种干扰模式；最近站与最强接收功率关联；活跃率 1%/5%/10% 与 30/50 Mbps 需求对照。S1/S2 隔离功率效应，S2/S3 在相同 120 W 额定站点 RF 功率下比较扇区化，S1/S3 比较完整策略。
- **阶段三 (c) 布站方式**：规则 Grid 与人口加权 Lloyd，M=1…100；最低 J trial 为 `Lloyd_best`，另报告十个逐 trial 均值等权的 `Lloyd_mean` 及两种配对差。

- **阶段三 (p)、(h)**：新增四档人口与传播对照。均匀布局独立规划 Lloyd，经典传播修正只切换 Cm。四档比较只报告实测点。

每个部署保存三指标、失败归因、`Q_unlimited`、实际扇区负载、扇区元数据、覆盖概率矩阵和运行清单。阶段四以实际负载核算年能耗、CAPEX、OPEX 与十年 TCO，并进行目标、预算及单因素敏感性比较。规范尚未获老师批准，所有结果均属草案，**不得表述为已批准结论**。

## 从哪里看起

| 想了解 | 看 |
| --- | --- |
| 科学模型、验收用例、工程合同 | [`simulation_design_overview.md`](simulation_design_overview.md)（§1–§12 为唯一权威；§13 为工程合同） |
| 实现决定及理由 | [`docs/IMPLEMENTATION_DECISIONS.md`](docs/IMPLEMENTATION_DECISIONS.md) |
| 本机运行、关卡顺序、Stage 2 实验命令与目录 | [`docs/RUNBOOK.md`](docs/RUNBOOK.md) |
| 阶段二可执行实验矩阵的公开说明 | [`configs/stage2.yaml`](configs/stage2.yaml) |
| 阶段三布站范围、Lloyd 常量与网格复核 | [`configs/stage3.yaml`](configs/stage3.yaml) |
| 阶段一开发边界与易错点（历史记录） | [`AI_ONBOARDING_GUIDE.md`](AI_ONBOARDING_GUIDE.md) |

代码在 `src/rural_sim/`：`config.py`（Pydantic 配置与接收门限）、`cache.py`（共享随机输入缓存）、`core.py`（传播、扇区方向图、关联、SINR、资源分配与理论覆盖）、`lloyd.py`（人口加权 Lloyd 十 trial 规划）、`runner.py`（SQLite、检查点、校验与导出）、`cli.py`（实验注册表和命令行）。`tests/` 是验收用例，`configs/base.yaml` 是基准配置。

## 结果在哪

旧版历史导出在 [`results/`](results/README.md)：阶段一完整扫描的 CSV/图位于该目录根部；阶段二各实验的汇总、配对差与比较图位于 `results/stage2/`。旧版校验不覆盖本次新增检查。数据库、完整扇区负载、`.npy` 覆盖矩阵和共享缓存只在 `artifacts/`，不提交 Git。

阶段一当前结果摘要（草案）：面积覆盖 M95 = 9，人口覆盖 M95 = 8；忙时满意率未达 95%，峰值 0.384（M=62）。面积覆盖曲线**非单调**，M95 = 9 不表示“M ≥ 9 全部达标”。当前全量配对表见 [最终实验目录](results/final/)，各实验使用独立子目录。

`tests/test_crosscheck.py` 只选择基准 S1 配置的完整扫描，与 `reference/s1_crosscheck/` 的独立实现数值比对；后续 S2/S3 或塔高扫描不会被误作 S1 基线。
