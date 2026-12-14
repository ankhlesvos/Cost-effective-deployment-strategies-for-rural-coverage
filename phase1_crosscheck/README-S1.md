# IK2560 · Phase 1 独立复核

本目录保留 S1 独立实现，供与仓库根目录的主实现核对。两套入口、配置格式和 SQLite 表结构不同，缓存、检查点与数据库请分目录保存。仓库根目录的安装、命令及测试入口保持原样。

## 查看结果

打开 [S1 复核 Notebook](s1_crosscheck.ipynb)，从头执行即可读取 [结果表](results/curves_with_ci.csv)。只需 pandas 和 IPython，不需要原数据库。图表和汇总来自 2026-12-14 的正式运行 baseline-5487909e0bb4a88ef03d，原本地版本 ef77e0d。为并存而调整的模块名和入口不改变科学计算。v8 为课程草案。

S1、30 m、40 W、8 dBi，规则布站、最近站、active_only，5% 活跃、30 Mbps。种子 20261213，100 m 评估网格。1–100 站各 120 帧。人口覆盖在 8 站首次达到 95%，面积覆盖在 9 站首次达到 95%。满意率未达到 95%，最高为 62 站的 38.3704%。56 组满意率的逐点 95% t 区间半宽超过 1 个百分点。M95 用未舍入的均值判定，区间依赖固定居民布局。负载含空闲扇区，失败率按非空快照平均。

![三指标](results/curves.png)

## 本地验证

使用独立 Python 3.12 环境，从 phase1_crosscheck 目录运行。s1-versions.txt 记录实际运行的直接依赖版本，完整的间接依赖可能因平台而异。若 Windows 已启用 PYTHONSAFEPATH，请在单独的 PowerShell 会话中将当前目录加入 PYTHONPATH。

```bash
python -m pip install -r s1-versions.txt
python -m pytest -q
python -m s1_reference.baseline_cli validate
python -m s1_reference.baseline_cli smoke --resume
```

pytest.ini 限定 checks 中的独立验收。首次 smoke 生成约 1.06 GB 缓存。正式运行需要明确授权，再执行 `python -m s1_reference.baseline_cli run --experiment baseline --approved --resume`。通过验收后输出到本目录的 artifacts/。请勿提交缓存、环境、密钥、数据库或 Notebook 执行输出。

[指标与区间](results/curves_with_ci.csv) · [达标与峰值](results/scan_summary.csv) · [网格复核](results/grid.csv) · [失败及负载](results/failures_load.png)
