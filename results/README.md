# 正式结果（提交进仓库）

这里只放**正式完整扫描**导出的 CSV 与汇总图，由

```powershell
.venv\Scripts\python.exe -m rural_sim.cli report artifacts/baseline-<20位哈希> --publish results
```

一次性复制而来，因此与该运行目录的 `exports/` 逐字节相同。CSV 自带 `run_id` 与 `config_id` 列，可回溯到运行目录、
`run_manifest.json` 与缓存 manifest。

当前版本来自 `artifacts/baseline-28a922e5765826d42b5c`（2026-12-16，代码含本次文档同步后的内容指纹）。

- 不含 `loads.csv`（606,000 行、约 70 MB）：扇区负载留在运行目录的数据库里，需要时用 `report` 重新导出。
- 不放 `results.sqlite`、`.npy` 覆盖矩阵、缓存与任何环境文件；那些只在 `artifacts/`（不提交）。
- 交付前用 `rural-sim verify <run_dir>` 确认每个 M 的行级与文件级校验和未变，再发布。
- `verify` 只证明运行目录内的数据自生成后未被改动，不比对代码指纹；要确认"当前代码能复现"，
  需 `validate`、`grid-review`、`smoke` 的通过记录与当前工作区一致，且 `tests/test_crosscheck.py` 通过。
- 规范尚未获老师批准，这里是草案结果，不得表述为已批准结论。
