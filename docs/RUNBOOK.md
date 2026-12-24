# 运行手册

## 副本边界

这是**精简学习/交付副本**，不是可从原始数据重跑全部实验的完整工作区。原始 `artifacts/`、`tests/`、`conftest.py`、`reference/` 和旧 Notebook、旧结果已删除；保留 `src/rural_sim/`、三份配置、`results/final/` 与 `notebooks/final_analysis.ipynb`。

因此，`validate`、`smoke`、`run`、`release` 及其完整验收—扫描—发布链**不可直接执行**。本手册只说明当前副本的环境、最终 Notebook 查看和最终图件重建，不构成重新运行实验或重新通过历史验收的说明。

## 环境

- Python 3.12；现有依赖位于 `.venv/`。`requirements.txt` 给出安装范围，`requirements.lock.txt` 记录冻结版本。
- 所有命令在仓库根目录执行。当前 Windows 环境启用 `PYTHONSAFEPATH`，须显式设置 `PYTHONPATH`。
- Notebook 需可用的 Jupyter 前端和 Python 3.12 内核。

### PowerShell

```powershell
$env:PYTHONUTF8 = "1"
$env:PYTHONPATH = "$PWD\src"
```

### Git Bash / MSYS

`$PWD` 是 `/c/...` 形式，Windows Python 不识别，要用 `cygpath` 转换：

```bash
export PYTHONUTF8=1
export PYTHONPATH="$(cygpath -w "$PWD/src")"
```

## 查看最终 Notebook

用可用的 Jupyter 前端打开[最终 Notebook](../notebooks/final_analysis.ipynb)，选择 Python 3.12 内核后执行。Notebook **只读取 `results/final/`**，用于检查清单、读取表格和展示图件；它不触发模拟扫描，也不依赖原始 `artifacts/` 数据库。

## 从最终结果重建三图

配置上述环境后，在仓库根目录使用 `.venv` 的 Python 运行：

```powershell
.venv\Scripts\python.exe -m rural_sim.final_figures results/final
```

Git Bash / MSYS 使用：

```bash
.venv/Scripts/python.exe -m rural_sim.final_figures results/final
```

该命令只读取 `results/final/` 中既有 CSV，不执行模拟；它在 `results/final/figures/` 重建 `association_delta.png`、`service_frontier.png`、`loads.png` 三张图，并更新该目录的 SHA256 清单。
