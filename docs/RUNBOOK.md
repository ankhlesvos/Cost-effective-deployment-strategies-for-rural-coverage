# 运行手册

## 最终整合版的入口

先阅读 [交付记录](FINAL_DELIVERY.md)。若仅查看结果，使用 Python 3.12 的 Jupyter 内核运行 notebooks/final_analysis.ipynb，直接读取 results/final。制作图表的代码在核心包，Notebook 不触发任何扫描。当前版本执行读取和哈希验证，无需原始数据库。

在仓库根目录安装锁定依赖，使用可用的 Jupyter 前端打开 Notebook。最终运行的环境为 Python 3.12.11，交互展示使用 IPython 9.19.1、ipykernel 7.4.0。以下为复现路径，完整扫描另需授权。仅重建图表和汇总应跳过扫描步骤。

```bash
export PYTHONPATH="$PWD/src"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1
python -m rural_sim.cli validate
python -m rural_sim.cli grid-review
python -m rural_sim.delivery smoke
# 确认关卡通过并取得正式实验授权后执行
python -m rural_sim.delivery run --approved
python -m pytest -q -rs
# 以下仅从已核验的原始库生成新目录，目标路径必须尚不存在
python -m rural_sim.release artifacts/rebuilt_export
python -m rural_sim.final_figures artifacts/rebuilt_export
```

- 以 `ae500cc` 为本轮正式计算源码。交付提交另含图表、数据验收和说明。不同提交需重新取得当前代码的关卡记录，不能改写原清单。新运行遇到旧目录按指纹隔离。
- 首次没有正式全量 S1 库时，依赖它的交叉测试先跳过。批处理在基线生成后立即运行完整独立参考比较，失败阻断后续计算。最终检查须确认该项实际通过。
- 47 个注册变体分别做 smoke。按 M 升序单进程写库。对同一配置先算最大范围，四档对照只提取指定行，重建该范围的阈值与配对差。正式源映射保存在 artifacts/final_runs.json。只读发布脚本使用原始 run_id，不自动启动计算。
- 经济结果写入 economics 子目录。主排名只含七种完整的最近站、active_only、30 Mbps、5% 活跃率、80/20 布局与 Karlsson 修正策略。干扰极端不参与排名。其余情景供各自条件下比较。
- 以下各章节保留逐条 CLI 与历史操作说明。当前以本节和 68 行网格规则为准。


项目是什么、结果在哪见 [README](../README.md)；科学公式与工程合同见 `simulation_design_overview.md`。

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

**顺序不能乱，且前三条是一个整体。** `validate`、`grid-review`、`smoke` 的通过记录各自保存运行时的源码内容哈希和 git 状态；`run` 启动前要求三者均与当前工作区一致，否则拒绝。任何被 Git 跟踪的文件（源码、测试、配置、README、规范、`docs/`）改动后，都要重跑这三条。

**`results/` 两处都不进指纹**：`code_version()` 的 **content_sha256** 只对 `git ls-files -co` 中不属 `results/` 的文件求内容哈希；**status**（及其 `status_sha256`）则在计算前用 `filter_export_status()` 去掉 `git status --porcelain` 里的 `results/` 行——包括已跟踪的 ` M results/README.md` 与未跟踪的 `?? results/stage2/`。因此发布或新增 `results/stage2/` 不会改变运行目录名，也不会让关卡失效；源码/测试/配置/文档的改动仍会同时改变两者。只有把源文件重命名**移入** `results/` 这种真正删代码的情形才保留该行。旧的 `status` 记录（未过滤）与当前实现不兼容，需重跑三关卡。

各步说明：

- `validate`：跑 `tests/` 下的全部验收用例，日志写到 `artifacts/validation/acceptance.log`，状态写 `status.json`。任一用例失败即阻止完整扫描；不得自动修改公式或文档参考值。
- `grid-review`：按 §13.11 的扩展矩阵，对 12 个 Stage-2 无线配置、3 个经典修正配置和两种人口的 Lloyd 代表配置 × M=1/4/16/64（68 行）比较 100 m 与 50 m 的理论阴影概率面积覆盖，任一部署差值超过 1 个百分点则改用 50 m；通过后写 `artifacts/grid_review/`。详见下文"网格复核"。
- `smoke`：M=1/4/16/64、快照 0–1，读取同一缓存，只做端到端检查，不用于正式结论。
- `run`：M=1…100、R=120。必须显式 `--approved`，缺失时直接退出。运行目录名默认由「代码指纹 + 配置 + 缓存 + 依赖版本 + M 和有序快照 ID」的哈希生成（`artifacts/<mode>-<20 位哈希>`），代码或配置一改就落到新目录，不覆盖、不作废旧结果；`--run-dir` 可手动指定。`--resume` 只跳过校验和完整的 M，其余重算。
- `verify`：重算每个 M 的行级与 `.npy` 校验和，并拒绝混入其他运行、配置或 M 的行。它的范围仅限运行目录：不重新校验缓存文件的 SHA256，不比对代码指纹，不检查 `.png`。所以它证明"这份结果自生成后未被改动"，不证明"当前代码能复现它"；后者由前三条关卡的指纹绑定与 `tests/test_crosscheck.py` 共同保证。
- `report`：导出 CSV 与图到运行目录的 `exports/`。加 `--publish <目录>` 时先执行 `verify_run`，运行不完整、被改动或清单与目录不符则直接拒绝，不会创建 `exports/` 或写入发布目录；通过后复制 CSV 与三张汇总图，但排除 `loads.csv`、`lloyd_loads.csv`、`lloyd_snapshots.csv` 三个原始大表，完整数据只留 artifacts 数据库。

## Notebook

`notebooks/phase1_validation.ipynb` 仅依次调用 validate、grid-review、smoke。正式扫描须另获批准并从 CLI 启动。只读查看历史结果请运行 `notebooks/integrated_analysis.ipynb`，可从项目根或 notebooks 启动，跳过旧关联对照。

## 运行目录结构

```text
artifacts/<mode>-<hash>/
  run_manifest.json      代码指纹、配置哈希、缓存 ID 与路径、依赖版本、M 范围、完成状态
  resolved_config.json   全部配置（含派生的噪声功率、接收门限）与配置哈希
  results.sqlite         正式数值源（snapshots / sectors / loads / sites / summary / scan_summary / checkpoints）
  coverage/Mxxx/         每个 M 的 t=0 二值覆盖图、覆盖概率图（.png）与对应 .npy
  exports/               report 导出的 CSV 与汇总图
```

Lloyd 运行另有 `lloyd_trials`、`lloyd_snapshots`、`lloyd_loads`、`lloyd_trial_summary` 四张表，分别保存十组初值、全部快照、全部扇区负载及逐 trial 摘要；正式每个 M 必须有十个 trial、每个 trial 120 个快照。smoke 按 manifest 的 `snapshot_ids` 校验，不冒充正式 120 快照结果。删除所有 trial 不能绕过校验，Grid 目录出现 Lloyd 行也会被拒绝。

旧 Grid 运行库的 `resolved_config.json` 可没有 `placement`，验证时按 Grid 处理；若库中本来没有四张 Lloyd 表，scope 与 checksum 只检查原主表，保持旧结果可验证。当前 Lloyd 运行缺任一必需表会明确拒绝；Grid 库若已有 Lloyd 表且出现意外行同样拒绝。

`exports/summary.csv` 在数据库列之外另含派生列 `population_minus_area_mean`、`population_minus_area_ci95_half_width`、`idle_fraction`、`mean_throughput_mbps`。`exports/scan_summary.csv` 的 `first_threshold_neighbourhood` 给出 M95 及相邻 M 的 95% 区间与是否重叠。

共享缓存在 `artifacts/cache/<cache_id>/`，由随机契约、种子、布局、数组形状与 NumPy 版本决定 ID；`ensure_cache` 每次复用前校验 manifest 与每个数组的 SHA256，损坏即拒绝使用。

## 阶段二实验

`configs/stage2.yaml` 登记阶段二实验矩阵，`rural_sim.cli.EXPERIMENTS` 是对应的可执行登记表。每个条目都由 `--config` 指定的基准 YAML（默认 `configs/base.yaml`）加覆盖项构造完整的 `SimulationConfig`，把配置哈希写入运行清单。多重对照中的标签包含方案名，例如 `S3-full_load`、`S2-act0.10`，避免把不同方案混淆。

```powershell
.venv\Scripts\python.exe -m rural_sim.cli validate
.venv\Scripts\python.exe -m rural_sim.cli grid-review
.venv\Scripts\python.exe -m rural_sim.cli smoke --experiment power_sector --variant S3
.venv\Scripts\python.exe -m rural_sim.cli run --experiment power_sector --variant S3 --resume --approved
.venv\Scripts\python.exe -m rural_sim.cli compare --experiment power_sector
```

- `smoke [--experiment NAME] [--variant LABEL]`：默认 `baseline`，固定 M=1/4/16/64 与快照 0–1；省略 `--variant` 时逐个运行该实验的全部条目。
- **smoke 目录按登记条目寻址**：模式为 `smoke-<experiment>-<variant>`，例如 `smoke-baseline-S1-…`、`smoke-tower-h30-…`。这是必需的：`baseline/S1`、`power_sector/S1`、`tower/h30`、`interference/S1-active_only`、`association/S1-nearest`、`demand/S1-act0.05` 六个条目在配置上完全等价（同一 `config_hash`），共用一个目录会被 `execute_run` 以"experiment/variant 标签不同"拒绝。改名后每个条目各有独立目录与独立通过记录，关卡 `_check_run_gates(experiment, variant, …)` 只认本条目的记录；旧的 `smoke-<hash>` 记录保留在 `artifacts/` 但不再被任何条目的关卡接受，需按条目重跑 smoke。
- `run --experiment {baseline,power_sector,tower,interference,association,demand} [--variant LABEL] [--resume] [--approved]`：先预检所有选中条目的关卡，再逐条执行，打印每个运行目录并进行单运行的 `report` 导出。`--run-dir` 只允许与唯一的 `--variant` 一起使用。
- `baseline` 的默认前缀仍是 `baseline`，M=1…100，保持阶段一目录合同；`power_sector` 与 `tower` 也扫 M=1…100，`interference`、`association`、`demand` 为 M=1/4/16/64。正式运行均固定 120 快照。
- 每条完整扫描要求同一代码指纹的 `validate` 通过状态、网格复核记录和**本条配置哈希**的 smoke（M=1/4/16/64、2 快照）。`validate` 是全套测试的代码级验收，仍保存基准 YAML 的配置哈希，但运行关卡不拿这个哈希与各实验配置比较。`--approved` 仍不可省略。
- **网格复核已扩展到 17 个配置**：上述 12 个 Stage-2 配置、3 个经典修正配置和两种布局的 Lloyd，各取 M=1/4/16/64，共 68 行。Lloyd 行用最低 J trial 的站址，只计算理论面积覆盖，不运行无线快照。关卡要求记录属于当前规则（`rule = stage3-expanded-v2`）、68 行、17 个配置且代码指纹一致；旧的 4 行 S1-30 m 和 48 行 Stage-2 记录会被拒绝，必须重跑 `grid-review`。
- 所有条目**在整个 Stage-2 矩阵内共享**同一 `cache_id` 与同一物理缓存目录（缓存身份由人口布局、数组形状、种子、网格与阴影标准差决定，不含方案/塔高/需求）；顺序执行的每个条目各自持有缓存视图以选用正确的激活掩码。`ensure_cache` 自动创建并记录 1%、5%、10% 的掩码，保持嵌套均匀随机数，不重抽居民或阴影。**注意旧缓存可能保留遗留的 `activation_a005.npy` 文件名**：新缓存写 `activation_p0.05.npy`，读取以 manifest 中 `activation_mask` 记录为准，文件名不参与语义。
- `sectors` 导出使用核心返回的扇区元数据。S1/S2 每站一行、local_id=0、方位 0°；S3 每站三行、local_id=0/1/2、方位 0/120/240°，并保存各扇区功率、峰值增益与带宽。阶段一扇区值与旧导出逐值一致；PNG 不参与校验和。
- `compare --experiment NAME` 从登记表解析每个运行目录，先调用 `verify_run`，再汇总完整且配置哈希匹配的 SQLite 数据。输出放在 `artifacts/<experiment>-compare/`，不是单个运行目录：长表 `compare_<experiment>.csv`（variant, m, metric, mean, ci95_half_width, n）和同名 PNG。
- 功率/扇区与塔高图为面积、人口、满意率三个面板；干扰、关联与需求图只画满意率。后三种只有四个已测 M，点用很浅的连线辅助辨认，**不是插值新增结果，也不推断 M95**。
- `compare` 另有 `long_<experiment>.csv`：逐 variant、逐 M 的覆盖/满意率均值、平均扇区负载、平均干扰与失败人数均值，以及扇区行数 `sector_row_count` 与空闲扇区比例 `idle_fraction`（全部扇区行中 `is_active==0` 的比例），供不作图时直接读表。
- `load_distribution.csv`：对每个 variant 与 M，直接由原始 `loads` 行给出 `sector_row_count`、`idle_fraction`、`mean`、`p05`、`p25`、`median`、`p75`、`p95`、`max`。分位数取遍全部（快照 × 扇区）行，不设人为直方图分箱；满足 §7(s) 的空闲扇区比例与负载分布口径。`long_<experiment>.csv` 的 `idle_fraction` 与此处同值。
- `thresholds.csv`：汇总每个运行目录 `scan_summary` 的 `variant, metric, m95, peak, peak_m, reached, scanned_m_min, scanned_m_max, first_threshold_neighbourhood`。只有 **M=1…100 的完整扫描**才给出可引用的 M95 与峰值；小 M 对照的 `m95` 仅指已测档位中首次达标点，未达到时留空，**不得外推为正式 M95 或峰值站数**。
- `paired_differences.csv` 覆盖**五组**配对对照（功率/扇区、塔高、干扰、关联、需求），字段为 `comparison, m, metric, mean_difference, ci95_half_width, ci95_low, ci95_high, n`，均与半宽均为**数值**（不再有 `n/a` 占位），半宽是配对差序列的 95% t 区间；只使用双方都存在的快照，任一侧缺失则不进入该差；`n=1` 时区间缺失（空值），`n` 为双方均有效的共同快照数。
  - `power_sector`：S2−S1、S3−S2、S3−S1，指标 area/population/satisfaction。
  - `tower`：h60−h30、h100−h30、h150−h30，同一组三指标。
  - `interference`：每个方案内 noise_only−active_only 与 full_load−active_only，指标 satisfaction、satisfied_count、failure_interference、failure_resources、mean_interference_mw。
  - `association`：每个方案内 strongest−nearest，指标 area/population/satisfaction 与每快照平均扇区负载 `sector_load`（该快照全部扇区实际负载的均值）。
  - `demand`：每个方案内 act0.01−act0.05、act0.10−act0.05、rate50−act0.05，指标 satisfaction 与 `sector_load`。
- `coverage_invariance.csv` 校验"只改干扰或只改活跃率时覆盖必须逐点相同"：干扰三组与 demand 的 act0.01/act0.10 对 act0.05 要求 `area_identical`/`population_identical` 为真并给出最大绝对差；`rate50` 对 `act0.05` 因**接收门限随目标速率（30→50 Mbps）变化**而**豁免**（`exempt=True`，判定列留空）——带宽固定 20 MHz，移动门限的是目标速率，不是带宽。部分 variant 尚未跑完时，只导出双方都存在的配对，不会为缺失的一侧补行；若一组配对都不完整，文件仍写出完整表头加零行，而不是 2 字节空文件。

### 网格复核（§13.11 扩展版）

```powershell
.venv\Scripts\python.exe -m rural_sim.cli grid-review
```

输出 `artifacts/grid_review/grid_review.csv`（68 行：config / scheme / placement / association_rule / base_station_height_m / required_rate_bps / m / 两档网格的理论面积覆盖 / 差值 / 配置哈希）与 `grid_resolution.json`。冻结规则：

- 最近站关联按"最近站 + 站内最强扇区"的**被选中扇区**中值功率，取 $\Phi\big((P_{\rm med}-P_{\min})/\sigma\big)$；最强功率关联先对每站取本站最大扇区中值功率，再按**站间独立**得 $q=1-\prod_m(1-q_m)$，**绝不把同站三扇区当独立抽样**。
- $\sigma=0$ 时两条路径都退化为二值判据，与 0/1 阴影概率等价。
- 任一部署 $|C_{100}-C_{50}|>0.01$ 即冻结 50 m；否则 100 m。已冻结 50 m 时即使后续复核落在容差内也**不降级**，记录里保留 `previously_selected_grid_spacing_m`。
- 历史 Stage-2 复核的 48 行最大绝对差 0.000111793（S1-nearest-50Mbps-h30, M=16），未超过 1 个百分点；加入 Lloyd 后须由新一轮 68 行记录判定，不把旧数值冒充新范围已复核。
- 复核只重算面积，不动居民、阴影与 Lloyd 规划网格；若将来升到 50 m，先作废旧面积结果并用同一居民缓存重算。

## 不入 Git 的内容

`.venv/`、`artifacts/`（含缓存与运行结果）、`__pycache__/`、`.ipynb_checkpoints/`。正式结果以导出形式提交到 `results/`。

## 阶段三 Lloyd（仅布站对照）

`configs/stage3.yaml` 与 `EXPERIMENTS["placement"]` 登记显式 Grid、Lloyd 两臂，M=1…100。Grid 默认有独立的 `placement-Grid-…` 运行身份，不会静默冒充或复用 baseline；如通过 Python API 的 `compare_experiment(..., run_dirs=...)` 复用已验证等价 S1 运行，必须提供其真实运行目录，配置哈希与 `verify_run` 仍会核对。

```powershell
.venv\Scripts\python.exe -m rural_sim.cli smoke --experiment placement --variant Grid
.venv\Scripts\python.exe -m rural_sim.cli smoke --experiment placement --variant Lloyd
# 以下为正式命令，本轮未执行；须先更新验收/68行网格复核/smoke，并明确授权。
.venv\Scripts\python.exe -m rural_sim.cli run --experiment placement --variant Grid --resume --approved
.venv\Scripts\python.exe -m rural_sim.cli run --experiment placement --variant Lloyd --resume --approved
.venv\Scripts\python.exe -m rural_sim.cli compare --experiment placement
```

- 每个 M 只规划一次，十个 trial 各评价一次，最低 J（同 J 取最小 trial_id）的直接结果复用为主部署；**不按满意率选初值**，不会把 chosen 无线再算第十一次。
- `summary`、主快照/负载/覆盖图只代表 chosen。`lloyd_equal_weight_summary.csv` 按 §6.2 对十个逐 trial 均值等权，95% t 区间的不确定性单位为 trial（n=10）；`lloyd_snapshot_summary.csv` 是“每快照先等权十 trial、再跨快照”的辅助诊断，二者不得混称。三类失败比例也先在 trial 内对有效快照平均，再等权十 trial。
- 比较导出的三 variant 为 `Grid`、`Lloyd_best`（主 chosen）与 `Lloyd_mean`（十 trial 等权）。`paired_differences.csv` 同时含 `Lloyd_best-Grid` 与 `Lloyd_mean-Grid`：前者在共同有效快照上配对，`paired_unit=snapshot`；后者每 trial 先在共同有效快照求差均值，再对十 trial 等权并作 trial 间 t 区间，`paired_unit=trial`。`ci_basis` 均为 `paired_t`。
- `Lloyd_mean` 长表以 `trial_count`、`nominal_snapshot_count`、`snapshot_rows` 和 `independent_unit=trial` 区分存储行数与独立单位；失败人数字段保持人数均值，比例另列。`load_distribution.csv` 的 mean 负载样本为每个 `(trial, sector)` 的快照均值，`sample_unit=trial_sector_snapshot_mean`；idle 是十 trial 原 idle 比例的均值。`lloyd_trial_diagnostics.csv` 保存逐 trial 诊断。
- `verify` 对正式 Lloyd 强制十 trial、每 trial 120 快照、完整负载、最低 J chosen 及主结果逐值一致；smoke 则按显式 `snapshot_ids` 检查。续跑只跳过全部通过的 M，半套 trial 或写库/图件失败会删除该 M 的主/trial SQL 行并重算，旧覆盖文件无 checkpoint 不能生效。
- 布站对照不包含成本排名。

## 2026-12-17 整改后的运行边界

- 当前旧 strongest 和 (u) 配对已停用。新运行按每帧同槽阴影选择最大假想额定接收功率。最近站规则不变。旧运行不具备 audit_version=1 的逐帧证据，禁止续跑、直接比较或重新发布。缓存契约不变，按原校验读取，不删除历史目录。
- 新增实验名 `population` 和 `propagation`，与 placement 共用 smoke、run、verify、compare 接口。变体见 configs/stage3.yaml。两者各测 M=1/4/16/64。人口实验按布局分开缓存，核对激活均匀数和两类阴影摘要。传播只切换 Cm。正式执行仍需逐条 smoke、当前验收与 68 行复核及单独授权。旧 52 行记录不能放行。
- `domain.csv` 中 grid_service 以格心到服务站为分母，resident_site 以居民与站址的全部组合为分母。near 表示水平距离小于 1 km，beyond 表示超过 20 km。periphery.csv 用中央方形外的概率图平均，差值为同布局同 M 的 Lloyd_best 减 Grid。这里没有推断配对区间。
- `propagation_diagnostics.csv` 报告已入组用户的线性 SINR 样本均值、样本数和逐帧三类失败人数均值。干扰比较另导出 active_rate_distribution.csv 和 PNG，按活跃用户样本计数，首箱包含零。运行目录中每 M 的 coverage_audit.json 留存按 ID 排列的覆盖摘要和已入组用户干扰、SINR，不提交 Git。
- 选定发布文件后，从项目根通过 Python 调用 `rural_sim.publication.write_manifest(目标目录, 文件名列表)`，列表只含该目录下已选文件，不含清单本身。清单依据最终 LF 字节和原始 PNG 生成，补充 README 或运行索引后需再生成。未经批准不得发布。
