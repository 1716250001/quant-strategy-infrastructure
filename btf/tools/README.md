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
    check_data_assertions.py  独立数据质量门禁（REQ-20261218-02 D3/B2；不进 bt check/不改 selfcheck）：
                              10 项断言（#13/#14/#15/#16/#18/#19/#2/#10/#5/#9）+ 3 类 15m 告警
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

探针（`probes/` 子目录，CLI 审查报告-20260930 P3 归档）：
    一次性性能/等价性探针（probe_layout / probe_sort_equiv / probe_sorted /
    profile_b1 / profile_b1_breakdown）——**不被任何代码 import**、不进门禁，
    留档备查；结论已写进代码注释与 benchmarks/README.md，故不保证随版本可跑。

已迁出（**裸脚本，非 btf 口径**）：
    run_stoploss_ablation.py  已迁 `D:\量化策略\赤潮\研究\_裸脚本\`（2026-10-24，
                              19 号 §132.1 KK-2）——脚本内自算收益/胜率/回撤，
                              **绩效数字不得引用为 btf 口径**。
"""
