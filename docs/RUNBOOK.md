# 运行手册

面向在本机复现阶段一结果的人。项目是什么、结果在哪见 [README](../README.md)；科学公式与工程合同见 `simulation_design_overview.md`。

## 环境

- Python 3.12，依赖装在 `.venv/`。`requirements.txt` 是安装范围，`requirements.lock.txt` 是实测环境的冻结版本。
- 以 `PYTHONPATH` 方式运行时不需要 `pip install`，也不需要 setuptools；只有 `pip install -e .` 会触发构建。
- 本机启用了 `PYTHONSAFEPATH`，当前目录不在导入路径上，所以必须显式设置 `PYTHONPATH`。
- 所有命令在仓库根目录执行。

### PowerShell

```powershell
$env:PYTHONUTF8 = "1"
$env:MPLCONFIGDIR = "$PWD\artifacts\mplconfig"
$env:PYTHONPATH = "$PWD\src"
```

### Git Bash / MSYS

`$PWD` 是 `/c/...` 形式，Windows Python 不识别，要用 `cygpath` 转换：

```bash
export PYTHONUTF8=1
export MPLCONFIGDIR="$(cygpath -w "$PWD/artifacts/mplconfig")"
export PYTHONPATH="$(cygpath -w "$PWD/src")"
```

## 完整流程

```powershell
.venv\Scripts\python.exe -m rural_sim.cli validate --config configs/base.yaml   # 1. 验收
.venv\Scripts\python.exe -m rural_sim.cli grid-review                           # 2. 网格复核
.venv\Scripts\python.exe -m rural_sim.cli smoke                                 # 3. 端到端冒烟
.venv\Scripts\python.exe -m rural_sim.cli run --experiment baseline --resume --approved   # 4. 完整扫描
.venv\Scripts\python.exe -m rural_sim.cli verify artifacts/baseline-<20 位哈希>            # 5. 校验
.venv\Scripts\python.exe -m rural_sim.cli report artifacts/baseline-<20 位哈希> --publish results   # 6. 导出并发布
```

**顺序不能乱，且前三条是一个整体。** `validate`、`grid-review`、`smoke` 的通过记录各自保存运行时的源码内容哈希和 git 状态；`run` 启动前要求三者均与当前工作区一致，否则拒绝。任何被 Git 跟踪的文件（源码、测试、配置、README、规范、`docs/`）改动后，都要重跑这三条。`results/` 不在指纹里，发布不会触发失效。

各步说明：

- `validate`：跑 `tests/` 下的全部验收用例，日志写到 `artifacts/validation/acceptance.log`，状态写 `status.json`。任一用例失败即阻止完整扫描；不得自动修改公式或文档参考值。
- `grid-review`：比较 100 m 与 50 m 网格的理论阴影概率，差值超过 1 个百分点则提示改用 50 m；通过后写 `artifacts/grid_review/grid_resolution.json`。
- `smoke`：M=1/4/16/64、快照 0–1，读取同一缓存，只做端到端检查，不用于正式结论。
- `run`：M=1…100、R=120。必须显式 `--approved`，缺失时直接退出。运行目录名默认由「代码指纹 + 配置 + 缓存 + 扫描范围」的哈希生成（`artifacts/<mode>-<20 位哈希>`），代码或配置一改就落到新目录，不覆盖、不作废旧结果；`--run-dir` 可手动指定。`--resume` 只跳过校验和完整的 M，其余重算。
- `verify`：重算每个 M 的行级与 `.npy` 校验和，并拒绝混入其他运行、配置或 M 的行。它的范围仅限运行目录：不重新校验缓存文件的 SHA256，不比对代码指纹，不检查 `.png`。所以它证明"这份结果自生成后未被改动"，不证明"当前代码能复现它"；后者由前三条关卡的指纹绑定与 `tests/test_crosscheck.py` 共同保证。
- `report`：导出 CSV 与图到运行目录的 `exports/`。加 `--publish <目录>` 时先执行 `verify_run`，运行不完整、被改动或清单与目录不符则直接拒绝，不会创建 `exports/` 或写入发布目录；通过后把 CSV（不含 70 MB 的 `loads.csv`）与三张汇总图复制过去。

## Notebook

`notebooks/phase1_validation.ipynb` 依次调用 `validate` → `smoke` → `grid-review` → 完整扫描 → `verify` → `report`，核心算法只在 `src/rural_sim/` 中定义，Notebook 不重新实现任何公式。最后一个单元显式加 `--approved`，并用 `default_run_dir(...)` 算出运行目录，不手写目录名。

## 运行目录结构

```text
artifacts/<mode>-<hash>/
  run_manifest.json      代码指纹、配置哈希、缓存 ID 与路径、依赖版本、M 范围、完成状态
  resolved_config.json   全部配置（含派生的噪声功率、接收门限）与配置哈希
  results.sqlite         正式数值源（snapshots / sectors / loads / sites / summary / scan_summary / checkpoints）
  coverage/Mxxx/         每个 M 的 t=0 二值覆盖图、覆盖概率图（.png）与对应 .npy
  exports/               report 导出的 CSV 与汇总图
```

`exports/summary.csv` 在数据库列之外另含派生列 `population_minus_area_mean`、`population_minus_area_ci95_half_width`、`idle_fraction`、`mean_throughput_mbps`。`exports/scan_summary.csv` 的 `first_threshold_neighbourhood` 给出 M95 及相邻 M 的 95% 区间与是否重叠。

共享缓存在 `artifacts/cache/<cache_id>/`，由随机契约、种子、布局、数组形状与 NumPy 版本决定 ID；`ensure_cache` 每次复用前校验 manifest 与每个数组的 SHA256，损坏即拒绝使用。

## 不入 Git 的内容

`.venv/`、`artifacts/`（含缓存与运行结果）、`__pycache__/`、`.ipynb_checkpoints/`。正式结果以导出形式提交到 `results/`。
