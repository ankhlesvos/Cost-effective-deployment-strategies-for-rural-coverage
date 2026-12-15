# 农村覆盖仿真：阶段一

仅实现规范 §13.1 的 S1 基线：40 W 全向、30 m、规则布站、5% 活跃、30 Mbps、`active_only`、最近站关联。正式结果固定 M=1…100、R=120。功耗与成本留待阶段四，实际扇区负载已保存供复用。

## 环境与复现

依赖已由用户用 `--no-cache-dir` 安装；锁文件来自实测环境。本机 `PYTHONSAFEPATH` 隔离当前目录，因此显式设置 `PYTHONPATH`，无需另装 setuptools。

```powershell
$env:PYTHONUTF8 = "1"
$env:MPLCONFIGDIR = "$PWD\artifacts\mplconfig"
$env:PYTHONPATH = "$PWD\src"
.venv\Scripts\python.exe -m rural_sim.cli validate --config configs/base.yaml
.venv\Scripts\python.exe -m rural_sim.cli smoke
.venv\Scripts\python.exe -m rural_sim.cli grid-review
.venv\Scripts\python.exe -m rural_sim.cli run --experiment baseline --resume --approved
.venv\Scripts\python.exe -m rural_sim.cli verify artifacts/baseline-<20 位哈希>
.venv\Scripts\python.exe -m rural_sim.cli report artifacts/baseline-<20 位哈希> --publish results
```

也可在 Notebook 中调用 `rural_sim.cli.main([...])`；核心算法只在 `src/rural_sim/` 中定义。
完整扫描必须显式加 `--approved`；运行目录名默认由「代码指纹 + 配置 + 缓存 + 扫描范围」的哈希生成（`artifacts/<mode>-<哈希>`），
代码或配置一改就落到新目录，不会覆盖或作废旧结果。`--run-dir` 仍可手动指定。
`notebooks/phase1_validation.ipynb` 的最后一个单元同样显式加 `--approved`，并用 `default_run_dir(...)` 算出运行目录后再 `verify`、`report`，不手写目录名。

`report --publish` 在导出与复制之前先执行 `verify_run`：运行不完整、被改动或清单与目录不符时直接拒绝，
不会创建 `exports/` 或写入发布目录；不带 `--publish` 的导出行为不变。

`requirements.txt` 是安装范围，`requirements.lock.txt` 是实际安装版本的冻结结果。

## 关卡与结果

- 任一验收失败会阻止正式扫描；不得自动修改公式或文档参考值。
- 阶段一固定 10 km × 10 km、中央 20 km² 场景；`area_side_km`、`central_area_km2` 取其他值会被配置校验拒绝。
- smoke 使用 M=1/4/16/64、快照 0–1，不用于正式结论。
- 网格复核比较 100 m/50 m 理论阴影概率，只生成选定分辨率的阴影缓存。
- `artifacts/<run_id>/results.sqlite` 是正式数值源；`exports/` 中 CSV 为导出。
- `exports/summary.csv` 另含派生列 `population_minus_area_*`、`idle_fraction`、`mean_throughput_mbps`。
- `exports/scan_summary.csv` 的 `first_threshold_neighbourhood` 给出 M95 邻域的 95% 区间及是否与 M95 重叠。
- 每个 M 的二值覆盖图、概率图与 `.npy` 在 `coverage/Mxxx/`。
- 每个 M 写入 `checkpoints.checksum`（该 M 全部行 + 两张覆盖矩阵的 SHA256）；续跑与 `verify` 会重算，
  行或矩阵被改动即判为损坏并重算该 M；`verify_scope` 拒绝同一目录里出现其他运行、配置或 M 的行。
- `run_manifest.json`、`resolved_config.json` 与缓存 manifest 绑定代码、配置、种子和随机流。
- `reference/s1_crosscheck/` 保存独立复核实现（分支 `feature/phase1-crosscheck`）发布的数值，`tests/test_crosscheck.py` 用它做回归比对。
- `results/` 提交正式扫描导出的 CSV 与三张汇总图（`report --publish results`），与运行目录的 `exports/` 逐字节相同。

缓存、`artifacts/` 下的运行结果和 `.venv` 均不提交 Git。规范尚未获老师批准，结果不得表述为已批准结论。实现决定见 [docs/IMPLEMENTATION_DECISIONS.md](docs/IMPLEMENTATION_DECISIONS.md)。
