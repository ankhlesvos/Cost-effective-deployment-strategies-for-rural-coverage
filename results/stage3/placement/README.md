# 阶段三 (c) 布站方式：规则 Grid 与人口加权 Lloyd

本目录是实验 §7(c) **布站方式**的正式比较导出（草案结果）。规范尚未获老师批准，以下数值不是已批准结论；本轮只完成无线指标和规划诊断，没有实现阶段四的能耗、CAPEX/OPEX/TCO 或每满意用户功率。

## 范围与口径

- 两臂均为 S1：40 W 全向、8 dBi、30 m 塔、最近站关联、`active_only`、80/20 人口、5% 活跃率、30 Mbps、20 MHz、800 MHz；M=1…100，每档 120 个快照，配对使用同一居民、激活和阴影随机输入。
- Grid 使用 §6.1 规则布站。Lloyd 在固定 100 m 规划格（10,000 个格心，权重为该格固定居民人数、含空格、总和 1000）上优化加权平方距离 `J = Σ_i w_i min_m ||x_i − b_m||²`；它不是 SINR、满意率或 TCO 优化器。
- 每个 M 有 10 组独立初值（`SeedSequence(master_seed, spawn_key=(0,4,M,r))`，`r=0…9`），完整迭代并分别用同一组 120 个快照评价。全部 1000 个 trial 收敛（迭代 2–66 次，中位 18）；人口布局有 867 个正权格，所有 `M≤100` 均未触发退化补格。
- `Lloyd_best`：每组按 `(J, trial_id)` 精确取最小，即 `J` 最低者；同 `J` 取最小 `trial_id`。不能把它称为全局最优，也不能按满意率挑选。M=1、2、4、5、10 存在精确最小 `J` 并列，均取 `trial 0`；每个 M 仍恰有一个 `chosen`。
- `Lloyd_mean`：先把每个 trial 的指标在其有效快照上求均，再对十个 trial 等权平均。`n=10` 的 95% t 区间是 **trial 间**区间，不是 1200 个独立快照的区间。`Lloyd_best-Grid` 配对差用两臂主部署的共同有效快照（正式运行 `n=120`，`paired_unit=snapshot`）；`Lloyd_mean-Grid` 先在每个 trial 的共同有效快照内求差均值，再对十个 trial 差等权（`n=10`，`paired_unit=trial`）。两者都标 `ci_basis=paired_t`。
- `M95` 是未舍入原始均值**首次**达到 0.95 的最小 M，不表示其后所有 M 都达标；曲线允许非单调。小 M 单点差异不应外推到全部范围。

## 主要结果（草案）

| 方案 | 面积覆盖 M95 | 人口覆盖 M95 | 忙时满意率 M95 | 满意率峰值（峰值 M） |
| --- | ---: | ---: | --- | ---: |
| Grid | 9 | 8 | 未达到 | 0.383704（62） |
| Lloyd_best（最低 J） | 13 | 5 | 未达到 | 0.463932（98） |
| Lloyd_mean（十组等权） | 13 | 5 | 未达到 | 0.457504（99） |

**解读**：在本扫描中，Lloyd 两种汇总口径都把人口覆盖 M95 从 8 降到 5，但把面积覆盖 M95 从 9 升到 13；这是围绕人口优化带来的取舍，不是全面占优。Lloyd 的忙时满意率峰值更高，但仍仅约 46%，**没有达到 95% 目标**，也不是主调度模型的替代结论。

部分代表站数的三指标均值（`Lloyd_best-Grid` 配对差，单位：百分点，括号内为 95% t 区间）：

| M | 面积覆盖：Grid → Lloyd_best | 面积配对差 | 人口覆盖：Grid → Lloyd_best | 人口配对差 | 满意率：Grid → Lloyd_best | 满意率配对差 |
| ---: | --- | --- | --- | --- | --- | --- |
| 4 | 0.862058 → 0.759074 | −10.2984 [−10.3654, −10.2314] | 0.854925 → 0.936000 | +8.1075 [+7.8916, +8.3234] | 0.222412 → 0.269508 | +4.7095 [+4.0419, +5.3772] |
| 9 | 0.974697 → 0.928397 | −4.6300 [−4.6814, −4.5786] | 0.962925 → 0.985417 | +2.2492 [+2.1257, +2.3726] | 0.227839 → 0.322125 | +9.4286 [+8.4672, +10.3900] |
| 16 | 0.995203 → 0.977381 | −1.7823 [−1.8110, −1.7535] | 0.996892 → 0.996667 | −0.0225 [−0.0667, +0.0217] | 0.331141 → 0.330551 | −0.0589 [−1.0450, +0.9272] |
| 62 | 0.999678 → 0.998438 | −0.1240 [−0.1312, −0.1168] | 0.999867 → 0.999733 | −0.0133 [−0.0248, −0.0019] | 0.383704 → 0.398929 | +1.5224 [+0.1850, +2.8598] |
| 98 | 0.999934 → 0.999561 | −0.0373 [−0.0420, −0.0326] | 0.999950 → 1.000000 | +0.0050 [+0.0010, +0.0090] | 0.354085 → 0.463932 | +10.9847 [+9.4481, +12.5212] |

十组等权均值的结论方向一致：例如 M=4 面积差 −10.3890 个百分点 [−10.4527, −10.3254]、人口差 +8.0378 [+7.9924, +8.0831]；M=98 满意率差 +9.6834 [+8.9767, +10.3902]。完整 100 个 M 与三指标见 [配对差](paired_differences.csv) 和 [比较表](compare_placement.csv)。高 M 时人口差异很小且符号并不处处相同：不能把局部显著或峰值差异外推为所有 M 都改善或所有人口指标单调提升。

**统计限制**：满意率 95% t 区间半宽在部分 M 超过 1 个百分点（Grid 最大 1.3070 个百分点、M=91；Lloyd_best 最大 1.4945、M=96），如实保留且未追加样本，不宣称达到 1 个百分点精度。Lloyd_mean 的 `n=10` trial 间区间另作统计口径，不能与上述快照区间直接比较宽度。

## 可追溯性与验收

- 正式代码内容指纹：`3844574f19c36386da52ec7272ceec92fc7fad372c511116af81098c6aadebe0`；共享缓存 `1bd2a9021948ffc7`。两臂均为 R=120、M=1…100。
- [运行索引](run_manifest_index.csv)：Grid 目录 `artifacts/placement-Grid-3d942753fc08bab5b086`（配置哈希 `cd1db356…`，57.236 s）；Lloyd 目录 `artifacts/placement-Lloyd-e946c57f09f40b43c8be`（配置哈希 `99c89aa2…`，490.103 s）。两臂 `verify_run` 均通过。
- 最终关卡：验证 `validate` 94/94 通过；扩展网格复核 13 配置 × 4 个 M = 52 行，100 m 与 50 m 理论面积覆盖最大差 0.000111793，正式分辨率冻结为 100 m；Grid、Lloyd 两个 smoke 各通过。单元/离线测试含独立质心与 J、十 trial 存储、完整性/续跑和从 SQL 重算均值的检查。
- 独立数值核对：Grid 正式运行与阶段二已验证 S1 参照（`power_sector-S1-39858388550ca1df7b20`）的 12,000 条快照、606,000 条负载、5,050 个站点/扇区、100 组摘要及 100 组 `probability.npy`/`binary_t0.npy` 全部逐值一致（最大绝对差 0）。Lloyd 主结果与 chosen trial 的站址、快照、负载和摘要逐值一致；存储：主 snapshots 12,000、主 loads 606,000、`lloyd_trials` 1,000、`lloyd_trial_summary` 1,000、`lloyd_snapshots` 120,000、`lloyd_loads` 6,060,000。独立规划器在 M=1/4/16/64/100 × 10 trial 的初始/最终坐标、J、迭代与收敛标志上零失配。
- 所有数字来自两臂正式运行与 `artifacts/placement-compare/` 的导出；`results/stage3/placement/` 仅发布汇总、比较图和诊断 CSV。[文件清单](file_manifest.csv) 记录了发布件大小与 SHA256。原始 `results.sqlite`、完整 trial/主负载、逐快照 `.npy/.png` 与缓存留在 `artifacts/`，不提交 Git。本目录不含 `lloyd_loads.csv`、`lloyd_snapshots.csv`、`loads.csv` 原始大表；需要逐条复查时请从对应运行数据库读取。

## 文件

- [compare_placement.csv](compare_placement.csv)：Grid、Lloyd_best、Lloyd_mean 逐 M、三指标均值、95% 区间半宽与 n（900 行）。
- [compare_placement.png](compare_placement.png)：三指标曲线与区间；Lloyd_mean 的区间标为 trial 间区间。
- [thresholds.csv](thresholds.csv)：M95、峰值、峰值 M、扫描范围与邻域。
- [paired_differences.csv](paired_differences.csv)：Lloyd_best-Grid 与 Lloyd_mean-Grid 的配对差、95% 区间、n 与统计单位（600 行）。
- [long_placement.csv](long_placement.csv)：逐 variant/M 的覆盖、满意率、负载、干扰和失败均值；Lloyd_mean 明确给出 trial 数、名义快照数、存储快照行数与独立单位，不把行数当独立样本。
- [load_distribution.csv](load_distribution.csv)：原始主负载分布；Lloyd_mean 的样本单位为 `(trial, sector)` 的快照均值（`trial_sector_snapshot_mean`），idle 比例为十 trial 原始 idle 比例的均值。
- [lloyd_trial_diagnostics.csv](lloyd_trial_diagnostics.csv)：1,000 个 `(M, trial)` 的初始/最终站址、J、迭代、收敛、chosen、三指标、失败与负载诊断。
- [run_manifest_index.csv](run_manifest_index.csv) 与 [file_manifest.csv](file_manifest.csv)：证据链与发布件校验。
