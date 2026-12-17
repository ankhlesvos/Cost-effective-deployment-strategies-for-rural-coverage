# IK2560 整合整改报告

2026-12-17 · feature/integrated-review · 整改前提交 55fc015

依据根目录 [simulation_design_overview.md](../simulation_design_overview.md)（用户确认的现行 v8，含 §13 工程修订）、同目录原评审报告、覆盖矩阵及整改计划。以本轮确认的 A、B、C、E 为准，D 暂缓，详见[决策记录](IMPLEMENTATION_DECISIONS.md)。下文代码位置相对 src/rural_sim/。

**结论**　11 项完成本轮代码及开发验证。IR-04 仅完成输入核验，经济模型、参数与排名暂缓。IR-05 已实现无线对照，经济排名同样依赖 IR-04。未运行正式扫描。没有整改后的 M95、策略差或成本排名可引用。

## 逐项处理

|编号与状态|修改位置与处理|验证证据与结果边界|
|---|---|---|
|IR-01 Critical 已修复|core.py 的 strongest_probe、_run_deployment_sectors 按位置块读取逐站同帧阴影。按全局 ID 处理容差并列，居民覆盖与服务共用同一赢家。config.py 的 resolved_config 为 strongest 引入新身份。|三种方案的两帧强弱翻转测试先失败后通过。分块、并列与实帧见 test_review_radio.py。旧 strongest 及所有衍生对照失效。|
|IR-02 Major 已修复|runner.py 的 frame_ids、default_run_dir、execute_run、verify_keys 绑定有序帧、M、实际站点、扇区和负载键。写入前检查同目录身份。|test_frame_identity 复现等长换帧，修复后换帧、乱序、越界与重复均拒绝，清单不变。test_wrong_grid_keys_even_with_fresh_checksum 证明即使重签摘要也拒绝错帧。|
|IR-03 Major 已修复|runner.py 的 scan_rows 用已验 summary 重建三行，核对阈值、峰值、范围、邻域与行集。verify_run 先验，报告和比较均使用。|test_threshold_integrity 在临时库把 m95 改为 999、删除行、改邻域与峰值位置。原版错误放行，现均阻断。仅派生错误可从通过验证的底表重建。|
|IR-04 Major 部分完成，D 暂缓|diagnostics.py 的 verified_load_inputs 只读检查主部署负载、扇区与站址。先按帧汇总 RF 再连接满意人数，保留空帧，排除干扰极端。|test_extracted_loads_do_not_duplicate_satisfaction 验证 S3 不重复计人数、RF 求和及缺键拒绝。未新增年度经济模型、CAPEX/OPEX/TCO、参数敏感性、预算或排名。|
|IR-05 Major 无线部分已补齐|configs/stage3.yaml、cli.py 登记 population 四臂与 propagation 六臂，每臂 M=1/4/16/64。复用 cache.py 与 lloyd.py。config.py、core.py 将 Cm 切换贯通所有路径。|test_paired_scope 对所有变体做小库比较，test_population_preflight_preserves_nonpopulation_streams 复现旧单缓存限制并验证新布局的激活及阴影哈希一致。test_classic_only_changes_cm 核对损耗差和身份。未产生正式对照结果。|
|IR-06 Major 已补齐|diagnostics.py 分列格心服务链路与居民到全部站点链路，分别报告水平距离小于 1 km、大于 20 km 的数量、比例和分母。外围计算中央方形外 Lloyd_best 减 Grid。|test_domain_denominators_and_boundaries 覆盖 1、20 km 边界及中央 1936/8100 格，test_paired_scope 检查两布局导出。旧全区指标不能替代这些诊断，未从均图推算区间。|
|IR-07 Major 已修复|core.py 的 _frame_audit 按固定 ID 顺序打包布尔值，含长度取 SHA256。runner.py 将逐帧证据纳入校验，cli.py 在写比较前检查共享随机流、完整键与逐点摘要。速率变化明确豁免。|test_swapped_points 先复现同均值换位误报，现拒绝缺摘要、漏帧和重复，换位判不同。test_audit_corruption 验证篡改阻断。历史 identical 缺逐点证据。|
|IR-08 Minor 已修复|core.py 的 scan_summary 对全空样本保留范围，峰值、峰值 M、M95 为空。runner.py 保留有效 n、覆盖和零负载，展示无有效样本。|test_empty_scan 从极低活跃率临时库运行至 verify 和 report。原版空数组最大值异常已消除。|
|IR-09 Minor 已修复|.gitattributes 固定结果文本 LF。publication.py 的 write_manifest 根据最终字节生成清单，cli.py 用于布站导出。仅刷新现有 file_manifest.csv 的校验元数据。|test_release_bytes 原来失败，现核对全部九件的长度及 SHA256。test_publication_manifest_normalizes_only_text 确认 PNG 字节保留。未修改原结果数值。|
|IR-10 Minor 已补齐|core.py 留存分组 ID、含零干扰与线性 SINR。diagnostics.py 导出干扰速率分布（全活跃样本，首箱含零）。runner.py 保存百分数展示列、原始值判定。cli.py 的 acceptance_diagnostics 写入验收日志。|test_summary_display 与 test_group_diagnostics_and_rate_distribution 验证面积达标、候选人数、负载、速率样本总数和图件。未将首箱人数当成零速率人数。|
|IR-11 Minor 已修复|notebooks/phase1_validation.ipynb 取消自动批准，独立 integrated_analysis.ipynb 只读展示阶段一至三历史表图，排除旧关联。|test_unsafe_notebook、test_analysis_notebook_from_both_directories 通过。另在新建进程内核从 notebooks 执行分析单元，数值断言通过。无界面 Agg 后端未做交互显示验收。|
|IR-12 Minor 已修复|runner.py 的 dependency_versions、default_run_dir 和 execute_run 在续跑前绑定 Python 与包版本，不覆盖旧清单及开始时间。|test_environment_drift 和 test_python_version_changes_identity 模拟 SciPy 与 Python 漂移，拒绝复用。无证据表明旧结果已因版本差发生漂移。|

## 开发验证

最终完整回归共收集 122 项，**120 通过、2 跳过、0 失败**，用时 220.24 秒。缓存测试在临时目录使用原始配置大小，验证两种人口布局的非人口随机流一致，不执行正式扫描。

- tests/test_crosscheck.py:39 未找到与基准配置匹配的完整 S1 运行目录。已单独复核公开 CSV 和独立参考曲线。
- tests/test_stage2_sectors.py:114 缺少改动前的 artifacts/stage2_ref/s1_tiny.npy。未用现代码补造历史文件。下述原提交同输入比较为独立补充证据，两项跳过均未计为通过。

- 使用本机 ik2560 环境，Python 3.12.11。工作目录为仓库根，PYTHONPATH 指向 src，pytest 临时目录与 Matplotlib 缓存隔离。执行 `python -m pytest -q -rs --tb=short`。没有调用正式 run，也未写入正式验收通过标志。
- 修复前测试分别重现了换帧、环境漂移、摘要篡改、全空汇总、同均值换位、清单换行、展示列缺失、Notebook 内置授权及三方案择强错误。新增对照注册前也观察到缺少实验入口。测试依据见 [test_remediation.py](../tests/test_remediation.py)、[test_review_radio.py](../tests/test_review_radio.py) 及原阶段测试。
- §13.11 开发复核共 17×4=68 行。理论 100 m 与 50 m 面积差最大 0.0001117930133233136（S1、50 Mbps、最近站、M=16），约 0.01118 个百分点。未触发升级，不覆盖已有 50 m 冻结，不替代正式关卡。
- 单帧复核使用 A07 的 S1 strongest、M=4、t=0、原主种子和 100 槽。修复后覆盖 9165/10000 与 953/1000，62 位活跃居民中满意 10，覆盖、干扰及资源失败分别为 2、20、30，符合独立预期。单帧不能外推实验效应。
- 另将整改前 55fc015 的核心包取到临时目录。两版共享输入，比较最近站 S1/S2/S3、M=1/4/7/16、各前两帧的快照、负载、概率图、首帧图和活跃用户速率。60 项序列化或数组字节比较一致。test_published_baseline_independent_curves 对照历史参考的 100 个 M 三均值与半宽，绝对容差 1e−12。此项不替代正式原库回归。

## 历史数据与发布限制

1. [旧关联目录](../results/stage2/association/INVALIDATED.md) 仅作追溯。旧 strongest 的地图、服务、负载、达标表、图和配对差均停用。待另获正式授权，在新关卡下重算受影响的分支与对照。
2. 原始随机流及缓存格式未改。相同输入仍按原契约和哈希读取，均匀布局独立缓存。正式 120 帧不变。旧运行缺少 audit_version=1、帧证据或依赖绑定时拒绝直接续跑、验收、比较与发布。保留源文件，先按原始底表和对应输入独立审计，再决定最小回放范围。未提供自动迁移，旧库不能手工补版本号冒充新证据。
3. 最近站与 Lloyd 历史无线草案不因 IR-01 自动失效。旧干扰及活跃率逐点结论须补证，缺失源图或逐帧证据时按需补算。旧网格记录不能用作本版扫描许可。未发现正式库被篡改的证据。
4. 组员明确暂缓 D。经济假设及排名确认前不执行年度比较，也不能从站数或额定功率推断策略优劣。实验范围及传播适用性对教师的说明仍独立于本次代码整改。
