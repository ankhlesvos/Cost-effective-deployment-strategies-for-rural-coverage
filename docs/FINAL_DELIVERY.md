# IK2560 最终整合交付

2026-12-17 · 正式计算提交 `ae500cce8b518e3cec2892433fb0fe66d9de14ed` · 根目录 [统一实现规范](../simulation_design_overview.md) · [小组决定](IMPLEMENTATION_DECISIONS.md)

本次结果使用 [results/final](../results/final/)。[只读 Notebook](../notebooks/final_analysis.ipynb) 可从干净内核检查清单、读取表格和展示图件。复现命令见 [运行手册](RUNBOOK.md)。旧目录保留作历史复核，整改前的固定中位功率关联结果已停用。这里的正式实验指按项目合同完成计算，不代表教师批准或实际投资建议。

## 结论

**覆盖目标不同，最低成本方案也不同。** 以 10 km × 10 km 区域、固定 1000 名居民、80/20 布局、5% 活跃率、30 Mbps、最近站及活动扇区干扰为主情景。七种策略各测 1 至 100 站，每档固定 120 帧。成本单位为相对值 CU，TCO 为十年期现值。

|95% 目标|最低成本配置|该指标均值|忙时功率|年电量|CAPEX|年 OPEX|TCO|
|---|---|---:|---:|---:|---:|---:|---:|
|面积|S1，150 m，2 站|96.3556%|636 W|3924.48 kWh|8.0|0.852448|14.5824|
|人口|S1，100 m，1 站|95.0550%|318 W|1962.24 kWh|3.3|0.426224|6.5912|
|忙时满意率|无可行方案|—|—|—|—|—|—|
|三个指标同时达标|无可行方案|—|—|—|—|—|—|

两个覆盖目标对应的最少站数分别为 2 和 1。面积最优点的 95% t 区间半宽约 0.0333 个百分点。人口最优点约为 94.946%–95.164%，跨过 95%。按 §5.4 采用未舍入均值判定，不能声称置信下限达标。站数和成本的决策字段分开保存在[约束表](../results/final/economics/targets.csv)。[部署明细](../results/final/economics/deployments.csv)包含全部 700 行及效率指标。

![站数、功率与十年期成本](../results/final/economics/service_cost.png)

## 按实验解读

- **基线与塔高 (a, b)**　S1 30 m 的人口、面积首次达标点为 8、9 站。8 站时人口减面积为 1.530 个百分点，配对区间半宽约 0.122 个百分点。10 站面积降至 94.65%，不可从首次达标推断此后全部达标。按 30、60、100、150 m 顺序，面积目标最低 TCO 分别为 51.56、24.36、26.36、14.58 CU。均值、邻域与区间重叠见[基线](../results/final/baseline/scan_summary.csv)、[塔高](../results/final/tower/thresholds.csv)。
- **选址与人口 (c, p)**　十初值按最小 J 选主部署。Lloyd 将人口首次达标站数从 8 降至 5，面积从 9 升至 13。4 站时，80/20 布局的外围格心覆盖从 86.81% 降至 70.34%，均匀人口对照则从 86.81% 升至 87.07%。[外围表](../results/final/population/periphery.csv)只给概率图均值差。[主部署与十初值配对](../results/final/placement/paired_differences.csv)分别使用共同有效帧和十个 trial 均值，不按 1200 个独立样本解释。
- **功率和扇区化 (d)**　S1、S2、S3 的面积首次达标分别为 9、4、6 站，人口为 8、4、7 站。[同站数对照](../results/final/power_sector/paired_differences.csv)与[实际扇区负载](../results/final/figures/loads.png)分列。S2 与 S3 均额定 120 W，扇区数和实际电功率不同。主扫描中最高忙时满意率为 S3 在 86 站的 50.17%，不能据此给出 95% 服务目标的最低成本。
- **干扰、需求与关联 (i, s, u)**　仅测 1、4、16、64 站。干扰与仅活跃率变化共 12 对，每对 480 个共同帧键，格心和居民逐点摘要全部一致。50 Mbps 改变门限，按设计豁免。见[干扰分布](../results/final/interference/active_rate_distribution.png)和[需求配对](../results/final/demand/paired_differences.csv)。逐帧最强关联使用含同站共享阴影的额定探测功率。S1 在 4 站时相对最近站提高面积覆盖 5.6576、人口覆盖 9.3317 个百分点。见[配对及区间](../results/final/association/paired_differences.csv)、[成本差](../results/final/association/strongest_minus_nearest_cu.csv)。
- **传播 (h)**　仅切换 Cm，固定站址和随机输入。限 30 m 三种方案及四个测点，两个覆盖目标下 Karlsson 均选 S2、4 站、30.25 CU，经典修正均选 S1、1 站、5.79 CU。[分情景排名](../results/final/propagation/measured_rankings.csv)不能外推完整 M95。模型选择会改变结论。距离小于 1 km 使用连续扩展，64 站规则网格所有格心服务链路均在该段。详见[距离诊断](../results/final/propagation/domain.csv)及[入组用户 SINR 与失败人数](../results/final/propagation/propagation_diagnostics.csv)。
- **经济比较 (e, E07)**　先按站点扇区的实际负载求 RF 和电功率，再按全年 8760 小时静态与 4380 等效动态小时折算。空帧保留，满意人数按帧平均后作分母，零分母留空。按 5% 折现。基准加 11 个参数各 ±30%，共 23 种情景。最低成本覆盖策略均未改变，面积最低成本范围 13.08–16.08 CU，人口为 6.05–7.13 CU。S2 功耗斜率下调 30% 时，人口目标 S2 从第 5 升至第 4，超过 Lloyd。仅报告[实测情景](../results/final/economics/sensitivity.csv)，不插值推断临界点。六档共同预算的两个独立最优配置见[预算表](../results/final/economics/budgets.csv)。干扰极端未参与主排名。

## 运行证据与限制

1. Python 3.12.11。扫描前 129 项通过，1 项依赖完整 S1 扫描而延后。S1 生成后立即运行独立交叉测试，3 项通过。随后完整回归 130 项全通过，无跳过。新增 4 项发布数据测试全通过，包含最终文件清单、原始负载与年成本恒等式、目标与预算、独立曲线、配对和只读 Notebook。另从 notebooks 目录启动新内核并全部执行成功。
2. [网格复核](../results/final/grid_review.csv) 17 类 × 4 档，最大面积差 0.000111793，冻结 100 m。47 个变体均完成两帧、四档 smoke，正式实验按配置、缓存及范围共用 30 份独立运行，17 次等价复用。共 792 个主部署、95,040 条主快照、5,831,400 条主负载，逐帧四类人数守恒。Lloyd 另存 124,800 条 trial 快照，含 chosen，不能直接与主表相加。
3. [变体映射](../results/final/runs.csv)记录实际源目录 ID 和提取范围。[源码与环境](../results/final/version.json)保留当时指纹。运行时工作区还含原有未跟踪的三份评审文档和系统文件，不属于发布内容。数据库、全量随机缓存及逐帧诊断留在本地 artifacts。发布的是精选表图和 SHA256 清单。
4. 区间以有效帧为单位，配对使用双方均有效的交集。固定布局不能代表不同地形。主表 700 档中 427 档满意率区间半宽超过 1 个百分点，需求对照最大约 3.04 个百分点。未增加样本，未宣称全部达到精度目标。S2 功耗、归一化价格、传播物理适用性和静态干扰均为解释限制。

## 问题关闭记录

[原整改报告](REMEDIATION_REPORT.md)保留整改当时的状态。用户随后确认 D。IR-04 已由 economics.py、diagnostics.py、release.py 及 tests/test_economics.py 完成，IR-05 已补充传播情景成本。IR-01 的正式替换数据位于 final/association，IR-02、03、07、12 的关卡用于本次运行，IR-06、08–11 的输出和交付检查已完成。旧报告中的暂缓与缺件记录不代表本次交付状态。
