# 正式结果索引

**当前交付**请使用 [final/](final/)、[正式运行映射](final/runs.csv)、[阶段四经济结果](final/economics/) 与 [交付记录](../docs/FINAL_DELIVERY.md)。每个目录均有独立字节校验清单。图表与数字均为课程仿真输出，未经教师确认。

## 以下为旧版本历史记录

旧关联规则的 strongest 输出及对照停用。旧同值比例不作为逐点证据。根目录与 stage2、stage3 的旧表供溯源，不与 final 混用。


规范尚未获老师批准，这里均为草案结果，不得表述为已批准结论。

## 阶段一 S1 基线

目录根部的 CSV 与三张汇总图来自 `artifacts/baseline-28a922e5765826d42b5c` 的完整扫描，由 `report --publish results` 导出，与该运行目录的 `exports/` 逐字节相同。

- 当前摘要：面积覆盖 M95=9，人口覆盖 M95=8；忙时满意率未达到 95%，峰值 0.383704（M=62）。
- 不含 `loads.csv`（606,000 行、约 70 MB）：扇区负载留在运行目录数据库中，需要时用 `report` 重新导出。
- 不放 `results.sqlite`、`.npy` 覆盖矩阵、缓存或环境文件；这些只在 `artifacts/`（不提交）。
- `verify` 证明运行目录自生成后未被改动；`validate`、`grid-review`、`smoke` 与 `tests/test_crosscheck.py` 共同保证当前代码可复现 S1 数值。

## 阶段二

[`stage2/`](stage2/README.md) 包含功率/扇区化、塔高、干扰、关联与需求五组实验的正式比较结果：

- [结果摘要与主要表格](stage2/README.md)
- [34 个正式运行的追溯索引](stage2/run_manifest_index.csv)
- [功率与扇区化](stage2/power_sector/thresholds.csv)、[塔高](stage2/tower/thresholds.csv)、[干扰](stage2/interference/compare_interference.csv)、[关联](stage2/association/compare_association.csv)、[需求](stage2/demand/compare_demand.csv)

阶段二最终代码内容指纹为 `013d55ff4b35e8d58ab34810268699f246a9f860142145a3e804f5417d46c137`。77 项验收、48 行扩展网格复核、35 个 smoke、34 个正式运行及 S1 独立交叉复核均通过。所有正式配置 R=120；全扫描为 M=1…100，小规模对照只报告 M=1/4/16/64，不外推 M95。

## 阶段三 (c) 布站方式：Grid 与人口加权 Lloyd

阶段三当前只实现并完成 §7(c) **布站方式**实验；人口鲁棒性、传播敏感性和经济模型不在本轮范围。

- [结果摘要与主要表格](stage3/placement/README.md)
- [Grid 与 Lloyd 两臂正式运行索引](stage3/placement/run_manifest_index.csv)
- [三指标比较曲线与配对差](stage3/placement/paired_differences.csv)、[阈值表](stage3/placement/thresholds.csv)、[逐 trial 诊断](stage3/placement/lloyd_trial_diagnostics.csv)
- [比较图](stage3/placement/compare_placement.png)、[长表](stage3/placement/long_placement.csv)、[负载分布](stage3/placement/load_distribution.csv)

两臂均为 S1、40 W、30 m、规则基准关联与需求、`active_only`、5% 活跃率、30 Mbps，M=1…100、每档 R=120。Lloyd 每个 M 有十组独立初值，以完整加权平方距离目标 J 最低者为 `Lloyd_best`，另报告十组逐 trial 均值等权的 `Lloyd_mean`。最终代码内容指纹为 `3844574f19c36386da52ec7272ceec92fc7fad372c511116af81098c6aadebe0`；94 项验收、52 行扩展网格复核（100 m）、2 个 Stage-3 smoke、2 个正式运行均通过，Grid 与阶段二 S1 全量数值逐值一致；Lloyd 1000 个 trial 全部收敛。

`results/` 同时从代码内容哈希和 Git porcelain 状态中排除，因此发布或更新本目录不会改变运行目录身份，也不会使既有验收关卡失效。
