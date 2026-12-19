# -*- coding: utf-8 -*-
"""版本单一真源（v0.5）：`__init__`、`pyproject.toml`（dynamic）与 manifest
共用——子模块取版本**不经包根**（`from btf import __version__` 会形成
experiment→btf→api 假链，import-linter 拦截；详见 pyproject 契约注记）。

**1.1.0 → 1.2.0**（2026-10-07；19 号 §79.7 第 4 项）：配股/缩股入链路落版——
RC-01..RC-16（2026-10-05 交付、未 bump）＋ 2026-10-06 治理/订正批次（GG/§66/F8/F9/
H/N4 加固）＋ 前三层加固 CL-1..CL-4（2026-10-06）＋ 收尾批 N11..N15（2026-10-06）
＋ **CL-2 第二段**（配股/缩股入链路，Q-4(a) 默认全额行权；2026-10-07）合并落此版本。

**1.2.0 → 1.2.1**（2026-10-07；19 号 §87 CL-2-F「工具完备版」）：
CL-2-C/D/E 收官（正推校验 165 条；缩股代理默认只披露；股本级确证 1 例入建模；
`pex` 三级取值 175+1）＋ **N22 修复**（缩股保底分支成本不放大／`qty_after`／
`forced_min_qty`）＋ **N24 修订**（逐事件披露按 `source` 分措辞）。

**1.2.1 → 1.2.2**（2026-10-07；19 号 §88.5 CL-2-G「完备收口版」）：
**R12′**（校验改用实际发行比例 `r_eff`：挂起 11 → 1、建模 165 → **175**，闭 **G5**；
A+H 分母守卫降级可见）＋ **N23**（对账产物 7/7 ＋逐 run `divergence`）。

**1.2.2 → 1.2.3**（2026-10-09；老大裁定「**审查通过，定版 V1.2.3**」；19 号 §96–§103）：
**CL-2-H 公司行动全量扩维**（ADR-20 落地）——ETF/LOF **分红入账**（`fund_div` 登记为
**第 20 表**；去重/回退/顺延）＋ **份额折算入账**（`pre_close`×`fund_adj` **双证据
fail-closed**；510310 市值连续 **0.0001%**）＋ **`bt data scan-consolidation`**
（**13 命令族**）＋ 报告**覆盖段/名义价告警/作废横幅** ＋ **`win_rate` 在场日口径**
（510880 26.93% → **52.78%**）＋ ETF/LOF **免印花税**；收口五轮 **R37′~R54′/R56′
（共十九单）全清**（N40~N59 逐项闭合；含 **`ratio_or_default`** 统一比率归一化——
N58 禁崩/N59 禁清零）＋ golden **g4 重基线 1 例**（`--force` 留痕）＋ v77 三档 digest
**按新口径重冻结**（N43，旧值留痕）；**§103 第六轮独立验收通过、G-EXIT-1~5 全部满足**
⇒ 收口条件达成；文档 01–17/20/21 按 1.2.3 收口、18 号全量时间线重建；
**定版日跨版本源码冷备已执行**。

**1.2.3 → 1.2.4**（2026-10-10；老大 21:1x 令「**发版 v1.2.4，派单交 cb 执行**」；19 号 §119/§120）：
**定版后 L4 阶段六单并入**——R57′（`optimize --objective` 基准同源；V-1~V-6 文档精度）
＋ **R58′（N60）** `walk-forward` **warm-up**（`--warmup auto` 按策略 `lookback_bars` 推导）
＋指标隔离（逐折只取窗口内）＋ **R59′（N61）** `QidianStrategy` 声明 `lookback_bars`
（**1020**，`auto:strategy`）＋ **R60′（N62）** 文档精度补丁＋ **四组文档守卫（T-A~T-D）**
（配套 20 号 **纪律九「披露数字同批复核」**）＋ **R61′（N63-a/b）** **折算感知 FIFO**
（剩余 ×R 且 成本价 ÷R；`trades`/`win_rate_trades` 与组合层同源）＋ **R62′（N64）**
**消费侧价格视图** `run.price_view`（**默认 `adjusted`**＝qfq＠`period.start`；
**⚠ 口径变更**——ADR-6 记账侧未动：撮合/成本/费用/NAV/快照恒名义价）。
**§119.1 E1~E7 独立复验全过**（510580 带宽 300.05% → **47.29%**；13 笔 `ref_price` 全＝名义 open；
159934 digest 逐位不变）＋ **§119.4 L4 工具完整性五判据全通**（wf/mc/optimize/成本三档；
三处**诚实呈现**：mc 不显著、optimize 疑似过拟合、wf 汇总含最差折）；**L1–L3 工具层全通**
（§117.1）且 N64 闭合后「指标失真」保留项**解除**；**`bt check` 10/10**、全量 **1219**
（非 L5 **1196** ＋ L5 23）；发版日跨版本源码冷备已执行。

**1.2.4 → 1.3.1**（2026-10-11；与 mdf 统一版本号，老大令；本次无功能变更）：
mdf（全量数据库线）v1.3.1 发版同步——`btf` 侧**仅版本号对齐**（代码/契约/报告零改动）
＋ 19 号重命名引用收尾（`19-架构审查与重构方案-20260927.md` → `19-架构审查与重构演进记录.md`，
commit `fc8f48a`）；依据 = mdf 18 号 §13 派单 EE-V13-2。

**1.3.1 → 1.3.2**（2026-10-12；三轮架构审查修正批次发版，老大批复 D2a；19 号 §124 B 段）：
修正批次 19/19 落地并经审查方独立验收（报告 §十）——**F-01 口径变更**（rf 日化统一**几何**，
与 benchmark alpha 同式；**rf=0 时两式恒等 ⇒ 默认行为零回归**；rf≠0 的 run 跨 1.3.1/1.3.2
不可直接比较）＋ **D-01** RunResult 契约补全（`metrics/manifest/run_id` 三字段声明，
`persist=False` 显式 None）＋ **B-01** 送转取整口径黄金用例（银行家舍入钉死）＋ **B-02**
配股 `pex` 兜底降级披露（`p0_source`）＋ **D-02** `Engine.run()` 三私有方法切分（行为零变更）
＋ 测试计数 **1219 → 1224**（新增 **5** 例：B-01 送转 .5 边界钉死 1／B-02 配股兜底
披露 1／F-01 几何口径·零回归·失效域回退·跨模块 alpha 共 3）；
`F6′ rf=0 阴性对照`：159934 `metrics_digest` 与 1.3.1 时代逐位一致。

**1.3.2 → 1.3.3**（2026-10-12；R66′——P-NEW-1 修复，老大 22:1x 批复「派单修复」；19 号 §125）：
**能力新增（非口径变更）**——`MirrorJsonRulesProvider` 的 `rules.overrides` **生效语义落地**
（此前只留痕不应用，致规则参数网格轴不可用）：构造期一次性**条目级浅合并**（覆盖同键/追加
新键）、条目键名与 `get()` 同走 **aliases 归一**（`pe_ttm_max→pe_max`）、未登记规则
**构造期 fail-closed**（禁静默 no-op）、`overrides` 属性＝**规范化生效条目**（留痕集＝生效集）；
**空 overrides ⇒ 行为逐位不变**（G2 红线：159934 默认 run `metrics_digest`
`sha256:77622d2b…` 逐位一致）；守卫测试 **+7 条**（生效/零副作用/留痕=生效/别名键/
fail-closed×2/空表）＋ AA-3 基线刷新（rules.py）。v77 规则轴网格补跑（三轴 ±1 档）
随之可行，结论见报告 §十一.5。

**1.3.3 → 1.3.4**（2026-10-14；**L2 治理批（HH-1~HH-6）**，老大 21:4x 批复「一次全量派单」；19 号 §128）：
**工具与入口层治理（v77 行为/口径零变更；golden 零动）**——**HH-1 排序口径定序留痕**
（`data/fundamentals.screen_l2` 尾部＋`strategy/v77` docstring：v77 池内取数**实际＝代码
字母序**，即历史全部结论的复现口径；"低估优先"从未实现；**仅注释/docstring**＋
159934 digest 阴性对照逐位一致）＋ **HH-2 A5/A6 负控制固化为例行对照入口**
（`tools/run_l2_ablation.py --a56`；每次运行输出对照块 vs 2026-10-01 冻结基线；
**连带修复两处**：① 成本口径**显式 preRC**——原隐式继承 RC-02 后全局默认，致 A5/A6 对照
与 `--ee1` 锚假漂移（P1-NEW-12 同族；实测数字精确等于 §62.3 交付默认列）② `--ee1`
陈旧引用 `rob.EE1_REF` → `rob.EE1_REFS["preRC"]`（GG-1b 重构后旧名不存在，原必抛
AttributeError））＋ **HH-3 `adhoc` 收编为 `bt adhoc`**（**十四命令族**；委托
`tools/adhoc_run.py` 单一真源；执行差分登记/register-only/登记台；21 号手册 §4.14）
＋ 测试计数 **1231 → 1235**（+4 委托测试；非 L5 1208→**1212**）。
**文档侧**：HH-4 **A1「偶然产物」加注 22 处**（标注式：仅追加、零历史数字改动；
19 号部分由审查方）＋ HH-5 第一代背离实现并入归档
（`_archive/背离扫描器-20260924/工作区技能版-第一代/`，9 文件 sha256 校验）。
**1.3.4 → 2.0.0**（2026-10-25；**策略出仓 ＋ 性能/披露治理收口**；KK/LL/MM 全批，19 号 §134–§143）：
**major（破坏性：策略装载范式变更）**——具体策略出仓至 `cc_strategies`（`run.strategy` 改点路径
＋ `run.strategy_paths` 注入；删 `btf/strategy/{qidian,v77,monthly,l2_ablation}.py` 及连带测试 3 个、
工具 1 个）；`report.benchmark` 放宽为 `string | array(1–3)`（首个＝主基准，R1 digest 口径不变）。
能力/修复：LL-2 装载范式＋MM-2 同名包冲突检测＋MM-3 文档守卫双侧互校＋MM-6 多基准披露＋
MM-7 研究批次数据冻结（并修 `bt dataset freeze` 自锁、RC-14 门禁表集错位）＋MM-8 归一化墙钟门槛
（`tests/benchmark/_perf.py`；预算 20/60/1800 未动）＋MM-5 `examples` 可装载（N15 闭环）。
**记账/撮合/成本口径未变**；`bt check` **10/10**、全量 **1211**（非 L5 **1189** ＋ L5 **22**）/ skip 0；
发版说明三条坑见 `CHANGELOG.md` §2.0.0。

**2.0.0 → 3.0.0**（2026-10-25；**修复版**，19 号 §149–§152；T-18）：**无 BREAKING**——
D-1（WF 与 RC-14 门禁不兼容：折内只跳哈希门禁、保留 `anchor_date` 水位门禁，三处 `version_gate`
披露）＋ D-2（仓外策略 `lookback_bars` 声明失效：`declared_lookback` 导入前注入
`run.strategy_paths`，`--warmup auto` 实测 2）＋ R-1（插件边界基线重刷）；O-1（文档守卫豁免词
回退）按老大裁定**暂缓**。主工程版本与 btf **解耦**（19 号 §153），主工程 7.0.0 不动。

**3.0.0 → 3.0.1**（2026-10-25；19 号 §156 O-1 补全；**纯测试/文档补丁**）：
T-B 扫描范围**摘除 19 号审查留痕**（不再做 warm-up 数值校验），`_HISTORY_MARKERS` **整表删除**
（22 条），`_warmup_number_ok` 只保留「声明值／`--warmup 0`」；新增反向测试
`test_tb_catches_wrong_warmup_in_current_doc`（写错 ⇒ 必红）。产品代码零改动。

**3.0.1 → 4.0.0**（2026-10-25；19 号 §159 解耦残留清理；**major：移除公开导出 QIDIAN_REF**）：
tools/ 私有路径收敛为 `tools/_paths.py` 单点派生（8 脚本＋cold_backup）；删除
`btf.config.paths.QIDIAN_REF` 死常量；`examples/config_sample.yaml` 去私有路径（占位符）；
硬编码盘符守卫扩至 btf/examples/tools 全仓（含反向测试）。回测口径零改动。

**4.0.0 → 4.0.1**（2026-10-25；19 号 §161 遗留清理；**纯 tests/ 补丁**）：
L-1 `test_qidian_engine_rerun.py` → `test_etf_limit_channel.py`；L-2 tests 私有路径收敛到
`tests/fixtures/private_paths.py`；L-3 守卫 raw-docstring 前缀识别 ＋ 纳入 tests（自指豁免）；
L-4 正斜杠 token 补齐（8 种）。产品代码零改动。

**4.0.1 → 5.0.0**（2026-10-25；19 号 §163 卡夏补丁吸收批；**major：新增公开枚举值
`writeoff_at_delist` ＋ 新增 ConfigError 路径**；默认口径不变）：K-0 五工具移植；
K-1 P15 零成交 fail-loud／P17 feed 路由／C-3 判据统一；K-2 P10 第三档。计数
1227/1205/22；`carry`／`tushare_parquet`／有成交指标口径均不变。

**5.0.0 → 6.0.0**（2026-10-26；19 号 §165–§168；**major：分红口径变更**——`dividend` 同日重复公告合并后，**含重复公告的 run 分红金额下降、`total_return` 微降（≤0.04pp 年化）；跨版本数字不可直接比较**）：**P16 数据水位口径**（只取 `daily`／`fund_daily`／`index_daily`、聚合改 **`min`**、**双向夹取区间末**；`stock_basic` 等静态表不参与；`content_hash` **未动**；358 run 回归仅 **3** 例 `anchor_date` 变 1 天）＋ **P18 `dividend` 去重键去 `end_date`**（真实多笔保留，合并条数入 `dividend_dedup_note` 披露，缓存命中不丢）；计数 **1242**（非 L5 1220 ＋ L5 22）。

**6.0.0 → 7.0.0**（2026-10-27；19 号 §172–§177；**major：交易判定变更**）：
**R 类停牌判定修复**——`is_suspended` 由「当天在 `suspend_d` 表即停牌」改为「**仅
`suspend_type=S` 且 `suspend_timing` 为空**」，`R`（复牌）与盘中停牌放行，与
`quality._full_day_suspensions` 对齐；**跨 7.0.0 边界回测结果不可比**（可能由「拒单／
剔除」变为「成交／入选」）。＋ **P14 `CC-7` 送转一致性检查（只报不阻断）**：回看 5 年
`dividend`，按「`stk_div>0` 且除权日 `adj_factor` 未跳」分 `phantom_shares`／
`factor_stale`／`review` 三档披露（`CHECK_IDS` 跳过 `CC-6`），不计入 `QualityReport.ok`。
＋ **工具落点治理**（`tools/_paths.py::SCRATCH_ROOT`，`stkdiv_audit` 不再污染仓内）。
计数 **1249**（非 L5 1227 ＋ L5 22）。

**7.0.0 → 8.0.0**（2026-12-19；**REQ-20261218-02 btf 工具与回测/风控/执行/实盘能力补齐**——7.0.0 以来累积未发布变更整体定版；主工程版本独立不动）：
**B1 S0 口径**（新 run manifest 恒含生效 `analysis`（年化 252/Rf 0.0）/`delisted_settlement`（默认 `carry`）与 `config_effective` 同步、报告口径与成本三项披露、`OrderType.LIMIT` fail-closed 拒单 `LIMIT_UNSUPPORTED`）＋ **B4 执行时点现金缩量**（`execution.cash_shrink` 默认 true：费用后最大整手缩量成交并落审计字段，<1 手拒 `INSUFFICIENT_CASH` + `reason` 可区分；设 false 回退旧整单拒；卖单/T+1/涨跌停/停牌/VPP 不变量零改动）＋ **B6 阈值治理**（包内 `config/thresholds.v1.json` 14 规则 + `thresholds.py` 加载器 fail-loud/过期不生效/路径白名单 + `tools/s6_monitor.py`（去 pandas、确定性）独立硬上限 20% 取更严并双显示）＋ **B2 独立数据质量门禁**（`tools/check_data_assertions.py`：9 项断言 + 3 类 15m 告警 + 四元组白名单（过期 FAIL）+ 确定性输出；**不改 `bt selfcheck` 30 条 / `bt check` 10 项 / `COMMANDS` 15**）＋ **B5 首期执行算法与 TCA**（`execution.algo` enum `next_open|twap|pov` 默认 `next_open` 逐位零回归；`execution/algos.py` 时间片网格/跨午休/TWAP 切分/POV≤30%/VPP 取严；`analytics/tca.py` 费用/执行/延迟/合计 bps/分层/尾部/负成本占比/机会成本 h=1/5/20 truncated/容量统计；Fill 可选 `algo/venue/time_bucket/active_passive`；报告 TCA 章节仅 twap/pov 注入）＋ 收尾（`config/loader.py::_PATH_ENV` 豁免 `BTF_THRESHOLDS_PATH`）。
**兼容性**：默认 `next_open` 零回归、`metrics.json` 15 项与 `metrics_digest` 不变、旧 run 产物与旧 HTML 只读不变；新 run `config_hash` 因生效默认回填变化；**默认 `execution.cash_shrink=true` 使新 run 现金不足 BUY 单改为整手缩量成交（跨 7.0.0/8.0.0 默认配置的新 run 成交/拒单数字不可直接比较）**。计数 **1936**（非 L5 1914 ＋ L5 22）；`bt check` **10/10**；15 命令族；依赖 8/8。
"""

__version__ = "8.0.0"
