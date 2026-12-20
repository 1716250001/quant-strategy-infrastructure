# -*- coding: utf-8 -*-
"""开发工具目录（工具脚本不进 btf 包：核心包 diff 为零纪律）。

常驻工具（可重复跑；多数已是 `bt` 子命令的**单一真源**，CLI 只转发不复制判定）：
    check.py                  十项架构门禁（`bt check` 委托本脚本；**逐项日志落盘** + 第 3 项冷启动复跑标注，N4）
    deps_budget.py            依赖预算 ≤8（门禁 4/9）
    check_domain_whitelist.py domain 白名单（门禁 6/9）
    check_report_render.py    报告渲染级结构（门禁 7/9）
    check_data_quality.py     数据不变量（门禁 8/9）
    check_io_boundary.py      IO 单一入口（门禁 9/10）
    check_plugin_boundary.py  插件边界基线（**自 GG-6② 起为 `bt check` 第 10 项**；AA-3 显式刷新留痕）
    check_rules_four_way.py   规则四方机检（**不在十项内**：需赤潮源码树）
    cold_backup.py            跨版本源码冷备（`bt cold-backup` 委托）
    build_golden.py           黄金集构建/对账/重算（`bt dataset` 委托）
    golden_refcalc.py         独立参考计算器（构建与校验共用；纯标准库，不 import btf）
    export_rules_mirror.py    规则镜像导出（四方 ④）
    align_mdcore.py / align_v77.py          口径对齐抽检
    run_qidian_rerun.py / run_v77_robustness.py  批次复跑脚本（有对应测试锚定）
    check_data_assertions.py  独立数据质量门禁（REQ-20261218-02 D3/B2；REQ-20261220-01 C3 扩至 15 项；
                              不进 bt check/不改 selfcheck）：
                              15 项断言（#1/#2/#3/#4/#5/#8/#9/#10/#13/#14/#15/#16/#17/#18/#19）
                              + 3 类 15m 告警
                              （alert_dup >1‰ / alert_quiet 15m 等价语义 / alert_monotonic）+
                              --self-test；退出码 0 无 FAIL / 1 有 FAIL / 2 用法或配置错；
                              --out/--json 同构 data_assertions.v1 确定性输出；四元组白名单
                              data_assertions_whitelist.json（{file,rule,reason,review_by}；
                              缺项 rc=2；review_by < as_of → 过期 FAIL 不豁免）；#19 例外登记
                              data_assertions_exceptions.json（REQ-20261218-01 D2-NF5；
                              stock_basic 退市一致性：D⇒delist_date 非空、错位须命中例外；
                              必填缺失 rc=2；过期 FAIL；未使用仅记 stale）；只读数据根
    s6_monitor.py             S6 Phase1 监控重放（REQ-20261218-02 D2/B6-2）：只读 btf run
                              产物生成 monitor.v1（阈值全部来自包内 `thresholds.v1.json`；
                              独立硬上限 `L5_single_weight_p1` 与策略 max_weight 取更严双显示；
                              过期/停用规则不参与告警；确定性无墙钟——`as_of` 替代
                              `generated_at`，同输入同参数输出逐字节一致；仅 stdlib+numpy+btf；
                              退出码 0/1/2；熔断仅为跑后重放模拟）
    s6_governance.py          S6 Phase2-A 阈值治理校验（REQ-20261220-01 B7-A；opt-in）：
                              复用 thresholds.v1 加载器，逐规则校验 approver 占位/空
                              （APPROVER_UNSIGNED）、expiry=null（EXPIRY_MISSING）、
                              expiry<as_of（EXPIRY_PASSED）；任一违规 ⇒ passed=false/rc=1
                              阻断 paper/arm；不改 thresholds.v1.json、不代签；
                              CLI `[--thresholds] [--as-of] [--json] [--out]`；
                              退出码 0 通过 / 1 违规 / 2 用法或配置错
    s6_live_monitor.py        S6 Phase2-A 本地准实时巡检 + 影子/paper 干跑（REQ-20261220-01
                              B7-A）：每次调用 = 一个评估周期（one-shot/幂等/无循环/无网络）；
                              只读 btf run 产物，评估语义复用 s6_monitor.build_monitor，
                              治理门复用 s6_governance；输出 live_<run_id>.json/latest.json/
                              audit.jsonl（按键去重幂等）；paper 需治理通过（否则 rc=1 零写出），
                              产出 shadow_<run_id>.json + paper_fills.jsonl（本地模拟）；
                              仅 stdlib+btf+同目录模块；无墙钟（--as-of 唯一时间锚）；
                              退出码 0/1/2；不接券商、不下单、非实盘实时监控
    s6_kill_switch.py         S6 Phase2-A 独立 kill switch 本地状态机（REQ-20261220-01 B7-A）：
                              DISABLED/ARMED/TRIGGERED/HALTED（默认 DISABLED）；arm 需治理
                              通过；trigger 手动 / sync 按 run 产物自动 / halt / reset；
                              state.json + audit.jsonl（seq 递增、同 as_of 同命令幂等 no-op）；
                              status 只读零写入；退出码 0/1/2；不接券商、不下单、无网络
    s6_paper_gateway.py       S6 Phase3 前置本地最小可验集（REQ-20261220-02 W4/C2；
                              仅本地模拟：不接外部交易通道、不发送真实委托、无网络；
                              仅 stdlib+btf（复用 load_thresholds）、无墙钟（--as-of 或缺省
                              取 run 末快照 date）、缺省不落盘；输出确定性
                              json.dumps(..., ensure_ascii=False, sort_keys=True, indent=2)+"\n"；
                              固定 disclaimer 逐字写入每个 payload；4 子命令：
                              `precheck --intents --account [--thresholds] [--as-of]`
                                pre-trade 七项本地校验（A 股主板散户约束）：现金/可用数量、
                                T+1 可卖、100 股整数倍、涨跌停价（prev_close×1.10/×0.90
                                量化 0.01 ROUND_HALF_UP，或显式 limit_up/limit_down；
                                无 prev_close 且未提供上下限→不做 PRICE_LIMIT，checks 说明
                                见本条目）、ST/停牌、单票集中度（仅 buy；limit=
                                min(硬上限, strategy.max_weight)，策略放宽不可绕过硬上限）、
                                总敞口（仅 buy）；每单输出全部命中码（固定顺序）；
                                无参考价→REJECT NO_REFERENCE_PRICE；产出 pretrade_report.v1；
                              `oms --run [--cancels] [--as-of]`
                                本地模拟网关/OMS 订单生命周期（paper_oms.v1）：消费
                                order_submitted 订单意图（created_at<=as_of，YYYYMMDD/
                                YYYY-MM-DD 归一化，缺省 as_of=末快照），终态五选一
                                （判定顺序 REJECTED→CANCELLED→UNFILLED→PARTIALLY_FILLED→
                                FILLED）；lifecycle：REJECTED=[SUBMITTED,REJECTED]，
                                其余=[SUBMITTED,ACKED,终态]；
                              `parity --run --oms`
                                回测↔模拟一致性对照（parity_report.v1）：P1_ORDERS_SET、
                                P2_FILLS、P3_STATE_MACHINE、P4_METRICS_FILLS、P5_METRICS_NAV、
                                P6_SNAPSHOTS、P7_REJECTIONS（每项 passed/n_diff/diffs 前 20；
                                容差写死 1e-6*max(1,|b|)）；
                              `reconcile --run`
                                本地内部自对账（local_reconcile.v1，仅 run 产物内部勾稽）：
                                C1_ORDER_UNIQUE、C2_FILL_ORDER_EXISTS、C3_FILL_QTY_LE_ORDER、
                                C4_N_FILLS、C5_FILL_DATES_IN_RANGE、C6_SNAPSHOT_DATES_ASC、
                                C7_SNAPSHOT_VALUE_EQ、C8_FINAL_NAV_EQ、C9_POSITIONS_NONNEG、
                                C10_TOTAL_FEES；
                              退出码 0 成功/通过 / 1 run 数据错或对照/勾稽不通过 /
                              2 用法或输入结构错；不含实时行情/延迟类指标；不宣称实盘
    run_l2_ablation.py        L2 选股消融矩阵（7 臂 × 区间）；**HH-2 起 A5/A6 负控制
                              固化为例行对照入口**（`--a56`；每次运行输出对照块 vs
                              2026-10-01 冻结基线）；成本口径**显式 preRC**（GG-1 纪律）
    adhoc_run.py              一次性/外部回测脚本的**产物契约封装器**（HH-3 起收编为
                              `bt adhoc` 子命令；执行差分登记 / register-only / 登记台）
    bare_env_check.py         **独立环境裸验证（C-01，2026-10-11 三轮架构审查）**：
                              临时独立 venv 按两份 requirements 重建 → 真入口
                              `--version` → pytest 子集；把"依赖预算 ≤8"从文档层
                              约束升级为**环境层实测**（双工程共享 `代码/_venv` ⇒
                              隐性依赖在本机测不出）。`--plan` 零副作用预览；
                              **节奏**＝每季度或改动 requirements 后**必跑**
                              （不自动进 `bt check`——建 venv＋联网，非秒级门禁）。
                              实测（2026-10-11）：独立 venv → 底座 28 包 ＋ btf 9 包
                              → `btf 1.3.1`（真入口）→ `tests/unit` 全绿。

只读审计/预检（K-0，§163；**不在十项门禁内**，不 import btf 核心改写）：
    zero_fill_check.py        零成交 run 体检（EMPTY/SUSPECT/OK；`--selftest` 含负向）
    delist_audit.py           退市残仓审计（zombie_weight / 按退市日写零修正对照）
    stkdiv_audit.py           送转股与 adj_factor 不一致的「凭空增益」审计（P14）
    feed_universe_check.py    Feed × 标的路由预检（P17 前置；`--probe` 真数 bar）
    schema_guard.py           CLI/loader/runtime 消费键 vs schema 声明一致性守卫
    check_split_guard.py      #12 三分区间守卫（REQ-20261220-02 W2/C4；**独立工具、
                              人工/流程调用，非自动全链路强制**；不接入
                              log_experiment.py、不改 selfcheck #24/#25、不改
                              check_data_assertions.py、**不进十项门禁**）：机读三分配置
                              `split_guard.v1.json`（dev/val/future_holdout 起止 +
                              引用 S4 预注册 sha256）加载 fail-loud；记录
                              split_guard_record.v1 / 报告 split_guard_report.v1 披露
                              一致性校验（DISCLOSURE_MISMATCH / PARAM_ON_HOLDOUT /
                              FINAL_OOS_ALREADY_CONSUMED / PREREG_SHA_MISMATCH）；
                              future_holdout 调参阻断；final_oos_once 仅一次（--history /
                              --append-history）；--audit 审计（append-only、去重幂等）；
                              仅标准库（不 import btf）、无网络、无墙钟、缺省不落盘；
                              CLI `[--config] [--check-config] [--check-record]
                              [--check-report] [--history] [--append-history] [--audit]
                              [--prereg] [--as-of] [--json] [--out]`；
                              退出码 0 通过 / 1 校验拒绝 / 2 用法或配置/结构错

探针（`probes/` 子目录，CLI 审查报告-20260930 P3 归档）：
    一次性性能/等价性探针（probe_layout / probe_sort_equiv / probe_sorted /
    profile_b1 / profile_b1_breakdown）——**不被任何代码 import**、不进门禁，
    留档备查；结论已写进代码注释与 benchmarks/README.md，故不保证随版本可跑。

已迁出（**裸脚本，非 btf 口径**）：
    run_stoploss_ablation.py  已迁 `D:\量化策略\赤潮\研究\_裸脚本\`（2026-10-24，
                              19 号 §132.1 KK-2）——脚本内自算收益/胜率/回撤，
                              **绩效数字不得引用为 btf 口径**。
"""
