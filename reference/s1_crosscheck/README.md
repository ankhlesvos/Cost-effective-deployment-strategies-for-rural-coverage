# S1 独立复核参考（只读）

来源：分支 `feature/phase1-crosscheck`，提交 `6f5d57b`（2026-12-14，shuyao lu）。
该分支上 `phase1_crosscheck/s1_reference/` 是一套**独立编写的阶段一实现**（自己的缓存契约、CLI 与 SQLite 表结构），
用于与本仓库主实现做交叉验证。**代码不复制进 main**：它已保存在该分支上，此处只保留它正式运行发布的数值，
供 `tests/test_crosscheck.py` 作为回归夹具。

- 正式运行：`baseline-5487909e0bb4a88ef03d`，种子 20261213，S1、30 m、40 W、8 dBi，M=1…100，R=120，100 m 网格。
- `results/curves_with_ci.csv`：每个 M 的三指标均值与逐点 95% t 区间，以及 `population_minus_area`、三类失败占比、
  `mean_load`、`idle_fraction`、`mean_throughput_mbps`。
- `results/scan_summary.csv`：三指标的 M95、峰值、峰值 M 与 M95 邻域区间。
- `results/grid.csv`：100 m 与 50 m 理论面积覆盖复核。

主实现在 2026-12-14 的完整扫描与上述数值逐值一致（最大绝对差 ≤ 3.3e-16，覆盖概率图与二值图逐元素相同）。
主实现若改动核心算法，本目录的数值不会跟着变，`tests/test_crosscheck.py` 会失败。
