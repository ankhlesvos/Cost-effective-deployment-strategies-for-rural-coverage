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
.venv\Scripts\python.exe -m rural_sim.cli run --experiment baseline --resume
.venv\Scripts\python.exe -m rural_sim.cli report artifacts/baseline
```

也可在 Notebook 中调用 `rural_sim.cli.main([...])`；核心算法只在 `src/rural_sim/` 中定义。

`requirements.txt` 是安装范围，`requirements.lock.txt` 是实际安装版本的冻结结果。

## 关卡与结果

- 任一验收失败会阻止正式扫描；不得自动修改公式或文档参考值。
- smoke 使用 M=1/4/16/64、快照 0–1，不用于正式结论。
- 网格复核比较 100 m/50 m 理论阴影概率，只生成选定分辨率的阴影缓存。
- `artifacts/<run_id>/results.sqlite` 是正式数值源；`exports/` 中 CSV 为导出。
- 每个 M 的二值覆盖图、概率图与 `.npy` 在 `coverage/Mxxx/`。
- `run_manifest.json`、`resolved_config.json` 与缓存 manifest 绑定代码、配置、种子和随机流。

缓存、运行结果和 `.venv` 均不提交 Git。规范尚未获老师批准，结果不得表述为已批准结论。实现决定见 [docs/IMPLEMENTATION_DECISIONS.md](docs/IMPLEMENTATION_DECISIONS.md)。
