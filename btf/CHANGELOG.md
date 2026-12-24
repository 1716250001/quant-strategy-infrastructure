# 变更日志（btf 回测工具）

本文件遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 结构；
版本号遵循语义化版本（M0 由 18 号分步编码计划定义）。

## [未发布]

### 新增（Added）

- **REQ-20261223-05 G3（U3）两融 `margin_detail` + 解禁外部缓存 `unlock_cache`（2026-12-23）**：
  新增 `btf/data/margin.py`（`MARGIN_FIELDS` 8 列 `rzye/rqye/rzmre/rqyl/rzche/rqchl/rqmcl/rzrqye`
  原值无换算；`available_at = trade_date`；fail-loud：无年文件/缺列/空或异码 `ts_code`/
  非法 `trade_date`（含年份不一致）/重复主键；含 ETF/LOF 原样保留；构造零 IO 缓存）与
  `btf/data/unlock.py`（`UnlockLoader(cache_path, *, expected_sha256=None, store=None)` 显式
  路径无默认；`preflight()` 校验存在/非空/sha256/缺列；首次调用整表一次装载；`window()`
  返回 `(end, horizon_end]` 内事件升序，`horizon_end` 为 `end` 后第 h 个 SSE 开市日；
  `UNLOCK_FIELDS` 5 字段仅日程列，事后 4 列（解禁后信息）不入投影；`UNLOCK_CODE_RULES` 映射；
  PIT 例外披露：无公告日/日历提前可知/右删失 2025-12-31/周末合法）；`parquet_reader.
  read_external_table` + `YearTableStore` 委托；`tables_meta` 新增 `MARGIN`（#27）→
  `TABLES` 26→27、`EXTRA_TABLES_ALLOWED` 11→12（+`margin_detail`，不含 unlock）与 Schema
  `extra_tables.enum` 同步；`DAILY_BASIC` 白名单新增 `circ_mv`（×10000 元，7 元组）并同步
  `DAILY_BASIC_FIELDS` / `DAILY_BASIC_PIT_FIELDS` / `read_daily_basic_pit`；
  `DataVersionFingerprint.external_sources`（未声明逐位不变；声明时 `content_hash` 与
  digest 随 `sha256` 变化并披露 `info["external_sources"]`）；Schema `data.unlock_cache`
  （env 覆盖 `BTFTOOL_UNLOCK_CACHE_PATH` / `BTFTOOL_UNLOCK_CACHE_SHA256`）；
  `common.reader.read_margin_pit`；`ctx.margin_history` / `ctx.unlock_schedule`（后者不调
  PIT/区间守卫，未来窗口例外）；`Engine` / `runtime` 透传与装配 `MarginLoader` /
  `UnlockLoader`；新增测试 `btf/tests/unit/test_margin_loader.py`、`test_unlock_loader.py`
  与 CF2/CF9 等既有用例适配（测试计数漂移留 G5 统一刷新）。
- **REQ-20261223-05 G4（U2）B3 九项 OBS 修复 + W2 门禁两项（2026-12-24）**：
  ① OBS-20261216-01 `common.reader.read_financial_pit`：`include_exceptions=True` 且
  `table != "fina_indicator"` 时统计 `report_type != rt` 被过滤的异常行 `n_drop`，
  `n_drop>0` 向 stderr 输出一行告警（含 `table`/`rt`/`n_drop`/最多 3 条样本
  `(ts_code,end_date,ann_date,report_type)`，文案含「不静默剔除」），`n_drop==0` 零输出，
  返回集不变。② OBS-20261217-06 `tools/research/factor_library.py::regress` 增
  keyword-only `min_valid: int = 0` / `dropna: bool = True`（与 `load_factors` 同语义/同校验；
  默认与旧 complete-case 逐位一致；`dropna=False` 走 outer 并集并按最少非缺失因子过滤）。
  ③ OBS-20261217-10 `btf/analytics/selfcheck.py::_safe_relative_evidence` 增 `evidence_root`
  并在既有相对路径/`..`/存在性校验后追加 `resolve()` containment（越界拒绝；payload 增可选
  `evidence_root`，`run_selfcheck` 注入，调用方同步）。④ OBS-20261217-11
  `run_selfcheck`：显式 `--out` 不得落受管产物目录（runs/signoff/evidence/ledger），
  违反抛 `SelfCheckError`（CLI rc=2）。⑤ OBS-20261217-12 `_scan_nodes` 删除
  `WINSORIZE_FULL` 死分支（保留 `Attribute`/`Name`，输出不变）。⑥ OBS-20261217-14
  `item_6` 的 `extra_tables` 改读 `config_effective.data.extra_tables`（缺省/`None` → `[]`，
  不回落硬编码三表）。⑦ OBS-20261217-15 `tests/test_pit_conformance.py` CF8 改用动态
  `as_of`（`MoneyflowLoader("000001.SZ","net_mf_amount")` 末日期），保留全序列逐点对拍与
  空/None 断言。⑧ OBS-20261217-16 `fetch/daily_update.py`：micro_index 重建失败计入
  `total_fail = fail_n + (1 if micro_failed else 0)`，汇总行/`log_event`/返回值三处统一。
  ⑨ OBS-20261217-09 `btf/tests/unit/test_selfcheck_reference.py` 新增 item #1 junit 缺失
  → `FAIL` + `reason_code=="missing_evidence"` 用例。W2-A：`config/tables.py`
  `KEY_NARROW_ACK["index_global"]` 2026-12-24 重测刷新（`decided=2026-12-24`、
  `baseline_dup=298`、`alarm_ratio=1.5` 不变，evidence 按三判据实测）；
  `tests/test_key_narrow_ack.py` 文案断言改读 `KEY_NARROW_ACK` 值并加比例护栏边界例。
  测试同步：`tests/test_financial_pit.py`（+2）、`tests/test_factor_library_join.py`（+4）、
  `tests/test_daily_update_partial_fail.py`（+2）、`btf/tests/unit/test_selfcheck_signoff.py`
  （+OBS-10 三例，符号链接越界在无权限环境 skip）、
  `btf/tests/integration/test_selfcheck_cli.py`（+4 `--out` 受管根用例）；
  根 pytest 676 全绿（原 2F 转绿）；`bt check` 9/10（仅插件边界基线待 G5 刷新）。
- **REQ-20261223-05 G5（收尾）format 终批 + 独立 lint 最小修复 + 插件基线刷新 + 文档计数自洽 + 终态全门禁（2026-12-24）**：
  ① `ruff format` 终批 **28 文件**（原 27 + `common/reader.py`；gate 同口径豁免 11 个
  `_BOM_FILES`）：`28 files reformatted, 235 files left unchanged`，后 `ruff format --check .`
  （gate 口径）0 files；BOM 复核 11 文件头部恰 1 BOM、全仓双 BOM 0、G4 两 BOM 文件
  （`fetch/daily_update.py` `db9f30577cd2`、`tools/research/factor_library.py` `7d4a186bb234`）
  未触碰。② 独立 lint 最小修复（用户 2026-12-24 授权，**9 文件** `ruff check --fix`）：
  `Found 35 errors (35 fixed, 0 remaining)` → 复检 `ruff check .` 全清；全部为语义等价自动修
  （RUF046 `int(len(...))`→`len(...)`；UP017 `timezone.utc`→`datetime.UTC`；RUF100 删未启用规则
  的多余 `# noqa: BLE001`；I001 导入排序；F401 删未用 `pathlib.Path`）；其中 6 文件在 28 文件内
  （`fetch/backfill.py`、`tests/test_ingest_registry.py`、`tests/test_raw_snapshots.py`、
  `tools/db/index_weight_manifest.py`、`tools/db/ingest_ts.py`、`tools/db/raw_snapshots_rotate.py`），
  3 文件在 28 文件外经同批授权最小改（`common/parquet_store.py`、`fetch/raw_snapshot.py`、
  `tests/test_nonfinance_table_guards.py`〔仅 I001 空行位置 1 行，断言/用例零变更，bytes
  3,582 不变〕）。③ 插件边界基线一次性刷新（`check_plugin_boundary.py --update --reason
  "REQ-20261223-05 U2+U3 btf 核心契约扩展"`）：核心基线 96 文件、留痕变更 14 文件（含新增
  `btf/data/margin.py`、`btf/data/unlock.py`）；`bt check` **10/10**（日志
  `代码/logs/bt_check/20261224-073159`）。④ 文档计数终态自洽（`pytest --collect-only` 实测：
  全量 **2340**＝非 L5 **2318** ＋ L5 **22**；按标记 `l1` 1493＋`l2` 307＋`l3` 84＋`l4` 89＋
  `smoke` 15＝1988 已标层、另 330 未打层）：`btf/README.md` `tests/ 2340 项`；11 份架构文档
  （README/01/03/04/05/07/09/11/14/16/17）关键计数与全部「工作区」行改「工作区 2026-12-24」、
  全量 2340、非 L5 2318（保留 V1.2.4/V1.2.3 tag 快照历史值；`tables_meta 27 表`、15 命令族、
  METRICS 等不变）；`test_doc_claim_guards.py` T-A/T-F 全绿（守卫文件零改动）。⑤ 终态门禁：
  根 `pytest tests -q` **676/0F/0E/0S**；btf 全量 `pytest tests -q` **2340/0F/0E/14S**（含 L5
  22 例，空载隔离单跑 514s；skip 为既有 13 + L5 `test_liq_precompute.py::test_thresholds_match_mirror`）；
  `bt check` 10/10；`ruff check .` 0；`ruff format --check`（gate 口径）0；`gate.py --fast`
  rc=0；依赖预算 8/8；`check_io_boundary.py --self-test --scan` 绿；只读锚点（`db_version.json`、
  `experiments.jsonl`、`s3_wrapup_metrics.json`、`result.v1.json`、两缓存 parquet、
  `db_maintenance_daily.bat`）逐位不变；`D:\全量数据` 零写入。
- **REQ-20261222-01 G1（W1）`daily_basic` 白名单扩展 `turnover_rate_f`（2026-12-22）**：
  `btf/data/daily_basic.py::DAILY_BASIC_FIELDS` 与 `config/tables.py::DAILY_BASIC_PIT_FIELDS`
  同序扩为 6 元组（`pe_ttm / pb / total_mv / turnover_rate / turnover_rate_f / dv_ttm`；
  CF2 双源）；`turnover_rate_f` 为自由流通换手率百分数原值（`tables_meta.DAILY_BASIC.conversions`
  不加条目，缺省 ×1.0）；缺值→`None` 保留行位、不填 0、不 fail-loud，0/负值不剔除；
  `available_at = trade_date` EOD 不变；`read_daily_basic_pit` 默认输出列 +1
  （`EXPECTED_COLUMNS` 同步）；既有 5 字段取值/语义/单位/缺失行为零变更；测试
  `btf/tests/unit/test_daily_basic_loader.py`（6 元组/白名单可读/缺值/缺列/未知字段）、
  `tests/test_valuation_pit.py`（DB_SCHEMA/EXPECTED_COLUMNS/DB2/DB5）、
  `tests/test_pit_conformance.py`（CF2 + CF7 真实只读 parity）；插件基线刷新核心 2 文件
  （`btf/data/daily_basic.py`、`btf/strategy/context.py` docstring；依据
  `REQ-20261222-01 G1 W1 daily_basic.turnover_rate_f`）。

- **REQ-20261222-01 G2（W2+W3）`top_list` 龙虎榜聚合 loader + `stk_holdertrade` 股东增减持事件 loader（2026-12-22）**：
  新增 `btf/data/top_list.py`（`TOP_LIST_FIELDS` 仅可加量：`net_amount`（必需）+ `l_buy`/`l_sell`/`l_amount`/`amount`；
  `TopListLoader` 按 `(ts_code, trade_date)` 对非 null 有限值求和聚合、同键多 `reason` 不 fail-loud、全 null 组→`None`
  保留行位、部分 null 跳过求和；`available_at = trade_date` EOD；`StrategyContext.top_list_history`）与
  `btf/data/stk_holdertrade.py`（`HOLDER_TYPES=("C","G","P")`/`IN_DE_VALUES=("IN","DE")`/`HOLDER_TRADE_VALUE_FIELDS`/
  `HolderTradeEvent`/`StkHoldertradeLoader`；事件多行不聚合不去重、`holder_type`/`in_de` 可选过滤、原始值不内置 fallback、
  缺值→`None` 保留行位；**PIT `available_at = ann_date + 1 SSE 交易日`**（`trade_cal` SSE 开市日 `bisect_right`）；
  `StrategyContext.holder_trade_events`）；`tables_meta` 新增 `TOP_LIST`（#25）/`STK_HOLDERTRADE`（#26）→ `TABLES`
  24→26（19 BY_YEAR / 4 SINGLE / 3 METADATA）；`EXTRA_TABLES_ALLOWED` 9→11 与 Schema `extra_tables.items.enum` 同步
  （+`stk_holdertrade`/`top_list`）；`Engine`/`runtime._run_engine` 透传/构造两 loader；新增测试
  `btf/tests/unit/test_top_list_loader.py`（U5 真实只读 + U6 离线）、`btf/tests/unit/test_stk_holdertrade_loader.py`
  （U7 真实只读 + U8 离线）与 U9 适配（`len(TABLES)==26`、T9 白名单、`TestCtxApiBoundary.ALLOWED`）；文档计数自洽
  （`btf/README.md` `tests/ 2302 项`、11 份回测工具架构文档 `tables_meta 26 表` 与工作区测试计数 2302/2280、`09` 分层
  `l1 1462 + l2 301 + l3 84 + l4 89 + smoke 15 = 1951` + 未标层 329 = 非 L5 2280）；插件基线刷新核心 7 文件
  （`btf/data/__init__.py`、`btf/data/stk_holdertrade.py`、`btf/data/tables_meta.py`、`btf/data/top_list.py`、
  `btf/engine/loop.py`、`btf/runtime/_runtime.py`、`btf/strategy/context.py`；依据
  `REQ-20261222-01 G2 W2+W3 top_list/stk_holdertrade`）。

- **REQ-20261218-01 D2（批 1）非财务质量 NF1–NF6 + btf 防御性 guard（2026-12-19）**：
  D2-NF2 非正限价：新增 `domain/market.py::valid_limit_price` / `valid_limit_prices`
  （有限且 >0 才有效）；`data/state.py::StateSynthesizer` 装载 `stk_limit` 年表即把非正/
  非有限侧置 None（`_limits`/`_limit_day` 同源，不把 0/负值送入比较）、
  `limit_nonpositive_count` + 样本 ≤3 经 `degraded_notes()` 披露（同一行只计一次）、
  新增构造参数 `strict_limits: bool = False`（默认 warn；True 遇非正限价 `ValueError`
  fail-loud）；`execution/handler.py::NextOpenHandler._check` 涨跌停拒单加
  `valid_limit_price` guard（`0`/负值不再误拒 `LIMIT_UP`/`LIMIT_DOWN`；正限价与 `None`
  语义不变）；`data/quality.py::_check_cc5_limit` 以同口径剔除非正限价行（不计入
  `ok_rows` 亦不计入冲突），输出非阻断告警 finding `CC-5-NP`（n=剔除行数、样本 ≤3；
  `NON_BLOCKING_RULES` 纳入 `CC-5-NP`；`RuleResult.ok` 按阻断型 finding 判定，CC-7 语义
  不变；正常全正限价计数/冲突行为不变）。D2-NF5：`tools/check_data_assertions.py` 新增
  `#19 stock_basic 退市一致性`（`list_status='D' ⇒ delist_date` 非空；`delist_date` 非空∧
  `list_status!='D'` 须命中 `tools/data_assertions_exceptions.json` 登记例外；必填/四元缺失
  rc=2；`review_by < as_of` 过期 FAIL；未使用例外仅记 `stale_exception`；缺表/缺列
  UNKNOWN）；`--self-test` 增 #19 正负向 5 例（原 5 例 15m 告警自检输出/契约不变）。
  D2-NF3：`quality._full_day_suspensions` docstring 增口径告警（`suspend_timing` 全表
  99.58% 空、仅 `suspend_type` S/R 可用、不得用 `timing` 做盘中判断）。D2-NF1/NF4：
  `config/tables.py` 新增 `SNAPSHOT_ONLY_TABLES=("index_member_all",)`（当前行业快照，
  禁止作历史源）与 `DEPRECATED_TABLES=("share_float",)`（弃用/读取拦截）+ 守卫测试。
  D2-NF6：新增独立只读工具 `代码/tools/db/index_weight_manifest.py`（`build`/`verify`，
  `db_manifest.v1`，rc 0/1/2；不在 btf 包内）。新增测试
  `tests/unit/test_nonpositive_limit.py`、`tests/unit/test_index_member_guard.py`、
  `test_s1_assertions.py` 追加 #19 用例（+48 例，l1）；btf 测试 1936→1984（非 L5 1914→1962；
  l1 1101→1149）。零回归：全正限价 `states()` 逐位不变、锚点 verify digest 不变。

### 修复（Fixed）

- **REQ-20261215-04 `index_weight` 畸形日期行治理 ＋ 读层 `trade_date` fail-loud（2026-12-19）**：
  数据面（M1/M2 已完成，非代码改动）：`000989.SH / 600006.SH` 畸形日期行
  `trade_date="2018 131"` 归位 `"20180131"`（源端只读复核 427 行 / 含 600006.SH=0.151 /
  Σ=100.009；行数 6,362,428 不变、distinct `trade_date` 132→131、sha256
  `ab14caa7…a561`→`c7a5e355…e2300`、`db_version` `MD-20261219.7`→`MD-20261219.8`；
  D2-NF6 manifest 旧基线归档 `备份\回执\` 后重建）。读层：`data/index_universe.py::_load`
  逐行校验 `trade_date`（`str` + 8 位数字 + 合法日历日），非法即 `RuntimeError`（含
  `index_code`/`con_code`/`trade_date`/原因；拒绝静默跳过/规范化/选错快照），
  `snapshots`/`codes_before`/`monthly_codes`/`monthly_weights` 共用 `_load` 同受保护；
  新增离线单测 `TestTradeDateGuard` +4 例（`"2018 131"` / `"20180230"` / 长度或非数字 /
  合法 8 位日期正常通过）；btf 测试 1984→1988（非 L5 1962→1966；l1 1149→1153）；
  README §10 纠偏（meta 档 `date_min/date_max` 不受畸形行影响＝`20160129/20261130`；
  size 变化可能影响 meta `sample_hash` ⇒ `source=index` `content_hash` 可能变化）；
  插件基线刷新仅 `btf/data/index_universe.py`。版本不 bump（发版另定）。零回归：锚点
  `bt verify --run 20261216_123300_a4244e` digest 不变。

## [8.0.0] — 2026-12-19（**REQ-20261218-02 能力补齐：S0 口径 ＋ 执行时点缩量 ＋ 阈值治理 ＋ 独立数据质量门禁 ＋ 执行算法/TCA 首期**；7.0.0 以来累积变更整体定版）

> 定版范围：7.0.0（2026-10-27）之后累积的全部未发布变更（REQ-20261121-01/03/04/06、REQ-20261122-03、REQ-20261123-01、REQ-20261211-01、REQ-20261212-01/02、REQ-20261213-02、REQ-20261216-01/02、REQ-20261217-01/02/03、REQ-20261218-02）随本版整体定版为 **8.0.0**；主工程版本独立不动。
>
> **兼容性与口径**：默认 `execution.algo="next_open"` 逐位零回归；`metrics.json` 15 项与 `metrics_digest` 不变；旧 run 产物与旧 HTML 只读不变；新 run `config_hash` 因生效默认回填（`analysis`/`delisted_settlement`/`execution.cash_shrink`/`execution.algo`）而变化。
>
> **⚠ 默认配置行为差异（新 run）**：`execution.cash_shrink` 默认 **true**——执行时点现金不足的 BUY 单按费用后最大整手缩量成交（设 `false` 可回退旧整单拒行为）；默认配置下跨 7.0.0／8.0.0 的新 run 成交/拒单相关数字不可直接比较。
>
> 门禁：`bt check` **10/10**、btf 全量 pytest **1936（非 L5 1914 ＋ L5 22）**、ruff/format 清、插件边界 PASS、依赖预算 8/8、锚点 `bt verify --run 20261216_123300_a4244e` digest 不变。

### 修复（Fixed）

- **REQ-20261218-02 结项前收尾微修正批（N-1 + N-6）**：`config/loader.py::_PATH_ENV`
  增 `BTF_THRESHOLDS_PATH`（阈值路径环境变量属路径层专用，不再被 `from_env` 合并为
  顶层 `thresholds_path` 配置项）；`tests/unit/test_thresholds_v1.py` +1 例回归
  （`TestPathWhitelist::test_env_path_is_exempt_from_config_layers`）；btf 测试
  1935→1936（非 L5 1913→1914；l1 1100→1101）；`04-编码记录.md` §九回退范围补全（N-1）。

### 新增（Added）

- **REQ-20261218-02 D4（批 4）B5 执行算法与 TCA 首期**：
  B5-1：新增 `execution/algos.py`（纯 stdlib；`SESSION_BUCKETS` 连续竞价 4 片
  `09:30-10:30/10:30-11:30/13:00-14:00/14:00-15:00`，跳过午休 11:30–13:00 与集合竞价
  09:15–09:25 / 14:57–15:00；`session_slices(1..8)` 上午 `ceil`/下午 `floor` 各自等时
  切分、N=4 与常量逐项一致）；TWAP（默认 N=4、可配 1–8；每片整手向下、余量归最后一片、
  末片不足一手并入前片并披露 `twap_stats.tail_merged`；日 bar 级近似：各片价=`bar.open`
  经既有滑点模型）；POV（`rate` 缺省 0.10、硬上限 0.30，`>0.30` → 装配期
  `ConfigError`；单日 cap=`floor_lot(bar.volume×rate)`、cap 不足一手 → 拒
  `VOLUME_CAP`；与 `handler_params.volume_participation` 取更严 `min` 并披露；触发记录
  `pov_stats={pov_cap_triggered,pov_capped_qty}`）。`NextOpenHandler` 增 `algo/algo_params`
  （构造缺省 `next_open` → 既有单笔路径逐位零回归；切片前逐单 `_check` 单一真源；切片
  费用参与现金检查/缩量：`_fees_for_qty` 按片求和）。schema `backtest.v1.json` 增
  `execution.algo`（enum）/`algo_params`；runtime 装配期校验并把生效 `execution.algo`
  写回 `config_effective`（新 run config_hash 变化、默认成交路径不变）。
  B5-2：`domain/orders.py` Fill 增可选 `algo/venue/time_bucket/active_passive`、Order 增
  可选 `algo`（缺省 None，旧产物缺键兼容）；`experiment/store.py::_enc_fill`/`_enc_order`
  恒写键（旧产物读取兼容；不新增 run 产物文件，保 8 产物 doc guard）。新增
  `analytics/tca.py`（stdlib/numpy；`tca_summary(fills, rejections, forward)` 显性费用/
  执行/延迟/合计 bps + 分层（方向/年度/标的/算法/时间片）+ 尾部 p50/p90/p95/p99/max +
  负成本占比（缺项 None + 披露，不臆造）；`opportunity_cost(rejections, forward_prices)`
  h=1/5/20：entry=T+1 开市日 `bar.open`、exit=入场后第 h 交易日 `bar.close`、
  buy=+1/sell=−1，距 run 末不足 h 日 → `null` + `truncated=true`；`capacity_stats` POV
  分布/30% 红线利用/可承受名义额倍数/VPP 压力）。报告 TCA 章节
  （`app.services.assemble_tca` + `ReportBuilder(tca=...)`）：仅 `execution.algo` 非默认
  （twap/pov）的新 run 注入（旧 run/默认 next_open HTML 零回归），不可得维度统一披露
  N/A（无 L2 → venue/active_passive N/A；无日内价格路径；延迟需昨收 forward；机会成本
  见证据）。新增测试 `tests/unit/test_exec_algos.py`、`tests/unit/test_tca.py`（+88 例，
  l1）；btf 测试 1847→1935（非 L5 1825→1913；l1 1012→1100）。证据 JSON
  `回测产物/derived/req20261218_02/{tca_v1.json,capacity_evidence.v1.json}`
  （run_a 旧产物只读 + 主库只读日线；schema `reality.tca.v1` / `reality.capacity.v1`，
  `completed=false` 只出结构/登记、不做真实标定；同参重跑 sha256 一致）。
- **REQ-20261218-02 D3（批 3）B2 独立数据质量门禁**：新增独立工具
  `tools/check_data_assertions.py`（不改 `bt selfcheck` 30 条 / 不进 `bt check` 10 项 /
  `COMMANDS` 15 不变；仅 stdlib+numpy+pyarrow+btf，只读 `全量数据`/`known_gaps.json`）+
  `tools/data_assertions_whitelist.json`（四元组白名单 `{file,rule,reason,review_by}`；
  缺项 rc=2；`review_by < as_of` → 过期 FAIL 不豁免）。CLI
  `--data-root/--as-of/--run/--out/--json/--only/--self-test`；退出码 0 无 FAIL /
  1 有 FAIL / 2 用法/配置/IO 错；`--out`/`--json` 同构 `data_assertions.v1`（键排序、无墙钟；
  同数据同参数逐字节一致）。断言 9 项：#13 未来视图变质（tmp 合成 PIT fixture 注入未来行
  → 四 PIT 访问器 as_of 前逐位不变）、#14 as_of=d−1 行集 ⊆ d（按主键计数）、#15 财务表
  `ann_date >= end_date`（`config.tables.NEGATIVE_LAG_EXCEPTIONS` 四元匹配放行且校验
  exception_id/reason/status）、#16 `fina_indicator` 单版本/latest-only 声明一致、
  #18 `known_gaps.json` 结构断言（重复键/非法桶/缺必填结构 FAIL；注释键/`market_e_count`/
  `fund_basic_status_nan` 豁免；sha256 前后一致）、#2 退市/并购/借壳计数（namechange
  关键词清单写死披露；run/market 作用域）、#10 daily/daily_basic 日期 ⊆ trade_cal 开市日
  + 时区感知 timestamp FAIL、#5 策略源 AST 扫 `rolling(..., center=True)`/`center = True`、
  #9 VPP 有效值 ∈ (0,0.30] 且披露。3 类 15m 告警流式只读（413 分区/29,321,157 行）：
  `alert_dup`（重复主键占比 >1‰，恰 =1‰ 不触发）、`alert_quiet`（**15m 等价语义**：
  ≥1 根零量 15m K 线 ≈>5 分钟，不能检测 <15 分钟静默）、`alert_monotonic`（同 code 时间戳
  非严格递增，保持文件原序含跨分区回退）；`--self-test` 合成注入 5/5 通过。新增测试
  `tests/unit/test_s1_assertions.py`、`tests/unit/test_s1_alert_injection.py`（+64 例）；
  btf 测试 1783→1847（非 L5 1761→1825；l1 948→1012）。真实干跑：全量门禁旧 run
  `20261215_193520_9c9253` 12/12 PASS（rc=0，29.4s，as_of=20261218）；15m
  `--only alert_dup,alert_quiet,alert_monotonic --as-of 20261218` 3/3 PASS（0 命中，
  25.2s）；两次同参重跑 sha256 一致（`回测产物/derived/req20261218_02/data_assertions_*.json`）。
- **REQ-20261218-02 D2（批 2）B6 阈值治理**：新增包内阈值配置
  `config/thresholds.v1.json`（14 规则；治理字段 owner/who/why/approver/expiry/version/
  change_log/data_gaps）+ schema `schemas/thresholds.v1.schema.json` + 加载器
  `config/thresholds.py::load_thresholds(path=None, *, as_of=None, allow_future=False)`
  （fail-loud：坏 JSON/schema 不符/未知字段/schema_version 错/id 重复/
  `version != len(change_log)`/`change_log.at` 非严格升序/`expiry<=effective_from`/
  `effective_from` 晚于 as_of（`allow_future=True` 放行）/路径白名单（显式 path 或
  `BTF_THRESHOLDS_PATH` 须位于 `btf/btf/config/` 下 `thresholds*.json`）；过期 ⇒
  `expired=true`/`effective=false` + `WARN_EXPIRED` 不参与告警；输出 `source` 与
  `file_sha256`（`sha256:<hex>`）；`meta()` 输出 `thresholds_meta`）。独立硬上限
  `L5_single_weight_p1`（`independent_hard_limit=true`，threshold 0.20，区间 10%–25%，
  `source="hard_limit"`）；新增工具 `tools/s6_monitor.py`（由
  `数据/研究缓存/_build/s6_phase1_monitor.py` 只读迁移，原脚本不改；仅 stdlib+numpy+btf；
  CLI `--run/--out/--thresholds/--as-of/--json`；阈值全部来自 thresholds.v1（无阈值魔数）；
  `thresholds_meta` 输出来源/版本/哈希/审批/到期；`L5_single_weight_p1` 取
  `min(硬上限, 策略 max_weight)` 双显示 + `wide_policy_warning`；确定性无墙钟（`as_of`
  替代 `generated_at`，同输入同参数输出逐字节一致）；退出码 0/1/2）。`pyproject.toml`
  package-data 增 `config/*.json`。新增测试 `tests/unit/test_thresholds_v1.py`、
  `tests/unit/test_s6_monitor.py`（+56 例）；btf 测试 1727→1783（非 L5 1705→1761；
  l1 892→948）。回放差异（`回测产物/derived/req20261218_02/`）：两旧 run 由
  `L5_single_weight_p1` 旧策略值（0.55 / 1.0）→ 新 effective=0.20 且
  `wide_policy_warning=true`、新增 `SINGLE_WEIGHT` P1（0.5329 / 0.9961）；
  `L6_total_cost_high`/`L6_psr_low`/`L6_dsr_low` 新入 `thresholds` 表（11→14 键，
  告警触发状态不变）；layers 与旧脚本等价（≤1e-9）、breaker 相同。
- **REQ-20261218-02 D1（批 1）B1 S0 口径收口 + B4 执行时点现金缩量**：
  B1：新增 `config/defaults.py` 默认值单源（`DEFAULT_ANNUALIZATION=252`/
  `DEFAULT_RISK_FREE_RATE=0.0`/`DEFAULT_DELISTED_SETTLEMENT="carry"`；
  `analytics.metrics` 与 `experiment.manifest` 均引用之，metrics 再导出名不变）；
  `RunManifest` 新增 `analysis`/`delisted_settlement` 生效字段（`skeleton` 回填默认值
  并纳入 `config_hash`/`config_effective`；`to_dict` 恒写两键；旧产物缺键 ⇒ `None`，
  读取语义按默认 252/0.0/`carry`）；报告「假设与披露」新增 S0 披露行（年化基数/Rf
  几何日化/Sharpe 样本口径 `all_effective_days`/退市残值口径/订单类型/成本三项：
  `fee_ratio_explicit`、`slippage_ratio`、`total_cost_ratio` 占平均 NAV 与成交额+金额，
  `app.compute_cost_split` 确定性纯函数、`app.s0_disclosure_rows` 仅新 run 渲染，旧 run
  HTML 逐字节不变）；`RejectCode.LIMIT_UNSUPPORTED` + `NextOpenHandler._check` 首查
  限价单 fail-closed（`order_type is LIMIT` 或 `limit_price is not None` → 拒单不撮合；
  事件日志/`rejections.jsonl`/报告拒单分布与披露行可见；rebalancer 恒 MARKET 零变化）。
  B4：`execution.cash_shrink`（schema bool 缺省 true；runtime 写生效值进
  `config_effective`/`config_hash`；`false` 回退旧整单拒）；执行时点缩量（
  `_affordable_lot_qty` 二分求「滑点后成交价+费用模型（含最低佣金）后 cash≥0」的
  最大整手；≥1 手缩量成交、<1 手拒 `insufficient_cash` +
  `reason=below_lot_after_cash_shrink`；`Fill` 审计字段 `requested_qty/shrink_applied/
  shrink_reason/cash_before/cash_after`、`Rejection` 审计字段 `reason/requested_qty/
  affordable_qty/cash_before` 落 `fills.jsonl`/`rejections.jsonl`；报告「现金缩量」统计行
  仅新 run）；`metrics.json` 15 项与 `metrics_digest` 口径不变。新增测试
  `tests/unit/test_s0_disclosure.py`、`tests/unit/test_cash_shrink.py`、
  `tests/integration/test_limit_order_reject.py`，并更新 execution_handler/
  experiment_store/viz_report/report_assumptions_rc03/disclosure_wiring/domain_events；
  btf 测试 1681→1727（非 L5 1659→1705）。run_a 同配置对照
  （`回测产物/derived/req20261218_02/`）：`cash_shrink=false` 与 run_a 逐位一致
  （503 成交/5 拒单/`metrics_digest` 相同）；`cash_shrink=true` 拒单 0、6 笔缩量成交
  （含 1 笔下游联动）、`final_nav` 1,679,750.34→1,760,242.84。
- **REQ-20261217-01 回测 30 条上线自检 CI 化**：新增 `bt selfcheck`（`COMMANDS` 14→15，
  不改 `bt check` 10 项）与独立工具 `tools/selfcheck_backtest.py`（同一实现
  `btf.app.run_selfcheck`，双入口同参数输出逐字节一致）。纯计算模块
  `btf/analytics/selfcheck.py`（`SELFCHECK_ITEMS` 30 条矩阵单一真源；AST 静态 lint：
  `FULL_SAMPLE_STAT`/`SCALER_FIT`/`WINSORIZE_FULL`/`ROLLING_NO_MIN_PERIODS`/
  `BFILL_FFILL`/`ADJ_PRICE_FIELD`（策略源）/`PARSE_ERROR`；证据/签字/推断项 #16–#30
  判定；零 IO）；台账 `btf/experiment/ledger.py`（append-only JSONL、`O_CREAT|O_EXCL`
  锁+重试+fsync、坏行 fail-loud、`compute_n` narrow/broad/used=max，缺失不默认 N=1）
  与 `tools/log_experiment.py`；新增 `config/paths.py` 常量
  `SELFCHECK_DIR`/`SIGNOFF_DIR`/`EXPERIMENT_LOG_DIR`/`EXPERIMENT_LOG_PATH`（全部由
  `OUTPUT_DIR` 派生，不新增环境变量）；白名单基线 `tools/selfcheck_whitelist.json`。
  报告 `viz/report.py::ReportBuilder(..., selfcheck=None)` 为 **opt-in** 注入章节
  （默认 HTML 逐字节不变；`bt report --selfcheck|--selfcheck-report`；app 层读
  `selfcheck_report.json` 注入，viz 仍不 import analytics/experiment）。证据目录
  `回测产物/selfcheck/<run_id>/evidence/`（junit*.xml / walkforward_report.json /
  optimize_report.json / nested_cv.json / fill_policy.json / coverage_report.json /
  na_*.json / capacity_curve.json / tca_calibration.json / exit_policy.json /
  paper_live.json / dsr_limitations.json / 可选 lint_whitelist.json），签字目录
  `回测产物/signoff/<run_id>/*.json`（`signoff.v1`：只读校验、不生成/不补签；过期默认
  +180 天；`--as-of` 判定）。**局限**：文件级电子签字可被伪造，仅做结构/时效/证据
  存在性校验，由人工评审兜底；nested CV/容量曲线/真实 TCA/退出机制/纸面实盘/保证金
  引擎本单不建实现，以 FAIL/WAIVED/NOT_APPLICABLE + 书面理由+证据+签字收口。
  新增 10 个测试文件（`tests/unit/test_selfcheck_*`、`test_ledger.py`、
  `tests/integration/test_selfcheck_cli.py`）+ 改 `test_cli_commands.py`/
  `test_viz_report.py`；btf 测试 1511→1681（非 L5 1489→1659；首轮 1674/1652，R1-1/R1-2 返工 +7 例后实测 1681/1659）。
- **REQ-20261217-02 Wayland C1/C2 残留补全（moneyflow 访问器 + dv_ttm + T+1 对齐 +
  OBS-20261217-01~03 清零）**：新增只读访问器
  `ctx.moneyflow_history(symbol, end, n_bars, field="net_mf_amount")`（数据源
  `moneyflow`；loader `btf/data/moneyflow.py::MoneyflowLoader`：run 级单例、构造
  零 IO、按 `(symbol, field)` 缓存、`available_at = trade_date`（T 日 EOD）、
  白名单 18 数值列 `MONEYFLOW_FIELDS` 与 `config.MONEYFLOW_PIT_FIELDS` 双源同源；
  单位取 `tables_meta.MONEYFLOW.conversions` 单一真源：`*_vol` ×100 手→股、
  `*_amount` ×10000 万元→元；缺值 `None` 保留行位；缺年文件/缺列/重复
  `trade_date`/非法日期 fail-loud）；`common.reader.read_moneyflow_pit` 同口径
  对拍（CF8）。`daily_basic` 白名单 +`dv_ttm`（百分数原值不换算）。`tables_meta.
  MONEYFLOW.conversions` 扩为全 18 字段换算；`EXTRA_TABLES_ALLOWED` 8 → 9
  （+`moneyflow`，与 Schema `enum` 双源同源）；`Engine` / `runtime._run_engine`
  注入第四个 loader。
- **REQ-20261216-01 Wayland PIT 特征库 + btf 基本面/行业访问器**：`StrategyContext`
  新增三个只读访问器——`fundamental_history(symbol, end, n_bars, fields)`
  （`income` / `fina_indicator`；`available_at = ann_date + 1 SSE 交易日`；
  `income` 多版本按 `(ann_date, update_flag)` 取末行、`fina_indicator` 重复键
  fail-loud；已登记负滞后静默排除、未登记负滞后 fail-loud；缺值 `None` 保留
  行位；多源合并 `available_at = max(各源)`）、`daily_basic_history(symbol, end,
  n_bars, field="pe_ttm")`（`available_at = trade_date`；白名单 pe_ttm/pb/
  total_mv/turnover_rate；`total_mv` 对外单位元 ×10000；缺失保留 `(date, None)`
  行位；ETF 空 `[]`）、`industry(symbol, end)`（`index_member_hist` L1 +
  `index_classify`；半开区间、日期版本 + 确定性消歧并显式披露 `rule`/
  `overlap_resolved_count`/首次 warning；无分类/退市 `None`）。守卫与
  `valuation_history` / `index_history` 同构（未注入 loader → `RuntimeError`；
  `_guard_end` + `_guard_run_end`；`n_bars <= 0` → `[]` 不触 loader）。新增
  `btf/data/fundamentals_pit.py::FundamentalPitLoader`、
  `btf/data/daily_basic.py::DailyBasicLoader`、`btf/data/industry.py::IndustryLoader`
  （run 级单例、构造零 IO、按 symbol/字段缓存；IO 只经 `YearTableStore`），由
  `Engine` / `runtime._run_engine` 注入。`tables_meta.TABLES` 21 → 24（新增
  `income` / `index_member_hist` / `index_classify`；`TableMeta.date_col: str |
  None`）；`EXTRA_TABLES_ALLOWED` 3 → 8（`daily_basic` / `fina_indicator` /
  `income` / `index_classify` / `index_daily` / `index_dailybasic` /
  `index_member_hist` / `index_weight`，与 Schema `enum` 双源同源）；新表不入
  `_PRICE_TABLES` 水位；`version.compute` fast 档对无 `date_col`/`ts_code` 的
  静态表（`index_classify`）回退全列抽样（既有表指纹逐字不变）。与
  `common.reader` 逐位对拍见 `代码/tests/test_pit_conformance.py` CF1–CF7。
  `btf/data/fundamentals.py` 冻结零 diff；版本不 bump（发版另定）。

- **REQ-20261213-02 btf 指纹表集扩展（`index_weight` 条件纳入 + `data.extra_tables`）**：
  `data_tables()` 新增两条分支——① **仅 `run.universe.source == "index"` 宇宙**纳入
  `index_weight`（成分持仓由月末权重快照决定，快照不同必须反映到 `data_version`；
  OBS-20261212-18 闭合；判定对象是**宇宙来源**而非标的类型：`source=index` 展开后的
  `instruments` 是成分并集，本就不含指数码）；② 支持 `data.extra_tables: [表…]` 声明
  并入表集（白名单 `btf/data/tables_meta.py::EXTRA_TABLES_ALLOWED`＝`index_daily` /
  `index_dailybasic` / `index_weight`，与 Schema `enum` 双处同源；OBS-20261212-22 的
  闭合方式是**显式声明** `index_daily`，不自动纳入）。**声明即契约**：声明的表装配期
  必须存在且行数 > 0，否则 `ConfigError`（含表名与查找根；内存 Feed 无文件主库同样
  拒跑，不产假指纹）；非白名单表（含基础表）一律 `ConfigError`；`index_daily` 已由
  `report.benchmark` 纳入时重复声明幂等（set 去重）。**纯股票/ETF 配置表集逐字不变**。
  `anchor_date` 水位口径**不变**：仍取 `_PRICE_TABLES`（daily/fund_daily/index_daily）
  的 `min`——声明 `extra_tables:[index_daily]` 后水位自动变为 `min(daily, index_daily)`
  （读了该表，其滞后就该计入），`index_weight` 是成分快照**永不入水位**；跨口径对比
  须换锚点。成本提示：`index_weight` 为 SINGLE 单文件 6.36M 行，`full` 档全列抽样
  代价高（缺省 `meta` 档只读 footer，无虞）；畸形日期行 `trade_date="2018 131"`
  （OBS-20261213-09，append-only 不清洗）可能使 `tables_detail.index_weight.date_min`
  显示怪值，仅影响披露展示、不影响 digest。版本不 bump（发版另定）。

- **REQ-20261212-02 btf 策略层指数价格访问器**：新增 `ctx.index_history(symbol, end,
  n_bars) -> list[Bar]`（数据源 `index_daily`；**名义价**、不参与 `price_view`，
  `volume` 股 / `amount` 元）——守卫与 `valuation_history` 同构（`_guard_end` PIT
  ＋ 抽取共享 `_guard_run_end`：R1-1 `end > run.end` 一律拒，含 `init(ctx)` 期
  `now=None`，既有 `valuation_history` 报错文案逐字不变）；`n_bars <= 0` 返回 `[]`
  且不触 loader；未注入 loader ⇒ `RuntimeError`。**下界跨 `run.period.start`**
  （loader 装载全表历史、ctx 只按 `end` 截断——回溯窗口不得靠提前 `run.start`
  实现）；新增 `btf/data/index_prices.py::IndexPriceLoader`（签名不含区间、按
  `symbol` 全历史缓存、列集/表名/单位复用 `tables_meta`、坏行
  `OHLC/pre_close` 空值剔除并计数告警、非指数代码 `ValueError`、无年文件/
  缺列/主键重复 fail-loud）；`Engine` / `runtime._run_engine` 注入 `index_loader`。
  README §11 记已知边界：无基准 run 的 `data_version` 指纹不覆盖 `index_daily`
  （OBS-20261212-22）；**禁止**把指数码放进 `universe.symbols` 读价（OBS-20261212-23）。
  版本不 bump（发版另定）。

- **REQ-20261212-01 btf 策略层指数权重注入**：`universe.source=index` 时
  `IndexUniverseProvider` 由 3 列改读 4 列（`+weight`）并新增 `monthly_weights()`
  ——逐月 `{YYYYMM: {ts_code: w/Σw}}`（同快照过滤 `null`/`≤0` 后归一、代码升序
  累加；`weight` 单位为百分数、`raw_sum` 只披露不与 100 硬比）；键存在 ⇔ 该月
  chosen 快照存在且有效权重 ≥1 条（首月无键＝PIT 正确行为，缺失月不填 `{}`、
  不前向填充）；同主键多行 ⇒ fail-loud；镜像缺 `weight` 列 ⇒ 明确 `RuntimeError`。
  名单与权重**同一次读盘**成对产出；装配逐月 7 字段披露
  （`month/snapshot/rows/valid_rows/raw_sum/codes_rows/dropped`）＋汇总一条。
  `UniverseResolver.monthly_weights` 只读属性（`resolve()` 二元组契约不变）；
  `BTFRuntime.index_universe_weights` 仅签名声明时注入（与 `index_universe` 成对，
  `explicit`/`all` 下不注入，策略须给 `None` 默认值）。版本不 bump（发版另定）。
- **REQ-20261211-01 btf 策略层只读估值访问器**：`ctx.valuation_history(symbol, end,
  n_bars, field="pb")` 读指数 EOD 估值 `index_dailybasic`——字段白名单
  `pb/pe_ttm/pe`（非白名单 `ValueError`）、返回 `float | None`（缺失行保留行位）、
  `_guard_end` 与 `history` 单点共用（`end>now` 拒 / `on_open` 当日拒 /
  `on_close` 当日可读）；**区间上界** `end > run.end` 一律拒（含 `init(ctx)` 期
  `now=None` 的前视口，R1-1）；新增 `btf/data/valuation.py::IndexValuationLoader`
  （**下界跨 `run.period.start`**、按 `(symbol, field)` 全历史缓存、缺列 fail-loud）；
  `Engine`/`runtime._run_engine` 注入 loader（未注入 ⇒ `RuntimeError`）。
  版本不 bump（发版另定）。
- **REQ-20261121-06 全量审查修复（btf 侧）**：`meta` 指纹去 `mtime_ns` 并输出
  `fingerprint_version=2`；`schemas`/`btf_datasets` 随 wheel；缓存键含文件版本与
  `db_version` 戳；`gate.py` 全仓双 BOM 门禁；14/21/17/37/8 计数守卫；
  `refresh-hash` 补 6 例；`btf_datasets` 缺失时 `ConfigError` 不静默。
- **CC-2 基金 20% 档**：按「跟踪标的 × 时点」判定 ETF 涨跌幅上限（星 20% / 创 20% /
  其余 10%），来源表 `metadata/fund_basic.parquet`（19 号 §255；`2ecc28e`）
- **`bt data quality --start/--end`**：区间质检明细（CC-1～CC-7，`--price-table` /
  `--limit-table` / `--symbols` / `--json` / `--out`）；RC 0=`report.ok`／1=有阻断型
  finding／2=用法或前置错误；表名未登记或盘上无分片一律 RC=2（19 号 §275；`954c845`）
- 补「**已登记表零分片 ⇒ RC=2**」负向例：覆盖「表名合法、盘上没有」形态的假绿
  （19 号 §276；`9a665d3`）
- **REQ-20261122-03 CLI 可用性（btf 侧）**：`check --full` 追加 L5（22 例，约 64
  分钟；默认 10 项不变）；`test --layer` 合法值 `l1–l5/all`（非法 rc=2）；
  `report`/`verify`/`show --latest` 与 `runs --json`；`optimize --resume STATE_JSON`
  （状态 schema=1、逐组原子写、config/grid/objective 同源校验、幂等续跑）；
  `data quality` 默认按 `namechange` PIT 推导 ST，`--st-symbols` 覆盖、`--no-st` 关闭。

### 修复（Fixed）

- **双 BOM 复发根因阻断**：重复 Trae 窗口重放 `_scratch/restore_b1.py` 导致三文件
  反复加 BOM；脚本已删除、重复窗口关闭，`gate.py` 增加双 BOM 硬门禁。
  另修 `services.py` feed 构造失败静默回落为 `[WARN]`。
- **`config-check` 补 data 轴**：feed 名解析 ＋ `universe.source=explicit` 的
  feed↔标的 路由预检（与 `run` 同源）（19 号 §255；`7d81152`）
- **`config-check` 失败态不再打印 `[ok]`**：改 `[fail]` ＋ 摘要，RC=0 输出逐字节不变
  （19 号 §257；`a210599`）
- **`config-check --resolve-strategy` 假红/假绿双修**：策略可解析性判定前移到 `[ok]`
  之前，并复用 `inject_strategy_paths`（与 runtime／walkforward 同一实现）
  （19 号 §265；`f105727`）

### 变更（Changed）

- **REQ-20261217-02 C1/C2 残留补全（口径/性能/门禁）**：
  ① `btf/data/fundamentals.py::roe_pit_of` 由 **T+0**（`ann_date ≤ date`）对齐到
  **T+1**（`ann_date` 下一 SSE 交易日 ≤ date，与 `fundamental_history` 同口径；
  公告日恰为调仓日时旧版可见、新版顺延，历史 v77 L2 结论须按新口径复核后再引用）；
  ② `FundamentalPitLoader` / `DailyBasicLoader` / `MoneyflowLoader` 正常路径去掉
  逐年前置 `schema_names` 双开（缺列异常分支保留 fail-loud），`income` 冷启动实测
  1.846s → 0.283s（暖页缓存态；37 次冗余 schema 读已消除）；
  ③ `fina_indicator` 重复键检查行集扩至「该 symbol 全部 `end_date` 合法原始行」
  （与 `common.reader` 对齐，坏 `ann_date` 行不再掩盖重复）；
  ④ `common.reader.read_daily_basic_pit` 谓词下推 `ts_code == code`、as_of 早于
  1990 分区起点返回同列空表（修 `pd.concat([])` 边缘错误）；`read_moneyflow_pit`
  同构（as_of 早于 2008 返回同列空表）；
  ⑤ `REVENUE_YOY_*` 常量单源至 `config/tables.py` §7f（`common/factor_value.py`
  仅引用，CF2 断言两处一致）；
  ⑥ IO 单一入口 6 处既有违例清零（`btf/app/services.py` / `btf/data/adjust.py` /
  `btf/data/feed.py` / `btf/optimize/grid.py` 经 `btf.data.core` 的
  `data_stamp`/`table_files`/`ReaderError`/`YearTableStore` 转发）；
  `tools/check_io_boundary.py` 新增 `--scan`（可与 `--self-test` 同跑），
  `bt check` 第 9 项改为 `--self-test --scan` 双跑（正式扫描入门禁）。
- **全仓 `ruff format`（btf 238 文件，总计 377）**：纯格式化、无逻辑变更；
  11 个单 BOM 文件按 `gate.py` 豁免，裸 `ruff format --check` 的告警属已知豁免。
- **`mirror_json` 退役**：注册名保留，工厂/装配抛 `ConfigError("…已退役")`；
  3 个工具标注退役并 `return 2`。
- **`fund_basic` 换源解耦**：由孤儿快照 `fund/fund_basic_E.parquet` 改指日更
  `metadata/fund_basic.parquet`；拆掉为它专设的 `TableMeta.dir_name`/`file_name`
  与 `_file_stem()`；`_fund_meta` 按完整 `ts_code` 索引（19 号 §262；`7a5ec33`）
- **T-56 补 2 例负向测试**（`config-check` 失败态不得印 `[ok]`）＋ 摘要函数去未用参数
  （19 号 §258；`c96e7f2`）
- **`check_v77_digest.py` 校验对象改 `AGENTS.md`**：v7.7 规则镜像/策略资产退役后，
  改为校验赤潮 v7.8 单一规则源整文件 digest（CRLF→LF 归一化 sha256；新基线
  `tools/agents_digest_baseline.json`，`--update --reason` 显式重冻结；删
  `--tiers`/`--runs-dir`/`--smoke`）；smoke 测试保持单函数、扩为 6 子例
  （REQ-20261121-01）
- **v7.7 退役残留表述清理**：04 §8.3.7 / 18 §4.1/§9 / 09 §14.6/§14.7 / 旧 digest 基线 notes /
  unit docstring 统一标注镜像退役，移除现行态死链绝对路径；无代码行为变更（REQ-20261121-03）
- **`check_v77_digest.py` 低风险加固**：`--update` 与 `--out` 互斥（同用 exit 2）；基线 schema
  严格校验（必填辅助字段 ＋ `sha256:64hex` ＋ `previous` 条目结构）；基线/`--out` 写入改
  临时文件＋`os.replace` 原子替换；smoke 扩子例 7–9，正常路径 digest 与 0/1/2 退出码不变
  （REQ-20261121-04）

## [7.0.0] — 2026-10-27（**R 类停牌口径 ＋ P14 CC-7 送转检查器 ＋ 工具落点治理**；19 号 §172–§177）

> **BREAKING（交易判定变更）**：`is_suspended` 口径由「当天在 `suspend_d` 表即停牌」
> 改为「**仅 `suspend_type=S` 且 `suspend_timing` 为空**（全日停牌）」。
> `R`（复牌）与「盘中停牌」**不再判为不可交易**——与 `quality._full_day_suspensions` 对齐。
>
> **⚠ 修改前后回测结果不可比**：若某笔订单曾因 `R` 或盘中停牌被拒／被策略从候选池剔除，
> 改后可能成交或入选。**请勿跨 7.0.0 边界直接比较任何收益、回撤、持仓或拒单相关数字。**
>
> 实测边界（供参考，不改变"不可比"结论）：全历史停牌判定 **468,457 → 440,763 条**
> （剔除 **27,694 / 5.9%**）；对现有 358 个 run 的 `suspended` 拒单**实测影响为 0**
> （1,988 条中 1,527 条为 bar 缺失、461 条源于 `state is None`，**因 `is_suspended` 被拒者 0 条**）。
> 影响将在启用读 `ctx.state().is_suspended` 的策略（如 `ext_dv`）后显现。
>
> 门禁：`bt check` **10/10**、全量 pytest **1249（非 L5 1227 ＋ L5 22）/ skip 0**。

### 新增（Added）

- **P14 `CC-7` 送转一致性检查（只报不阻断）**：回看 5 年 `dividend`，筛「`stk_div > 0`
  且 `(code, ex_date)` 的 `adj_factor` 与前一日相同」，分三档披露
  `phantom_shares`（20 交易日全程未跳＝源头缺因子）／`factor_stale`（跳了但日期不对齐）／
  `review`。`CHECK_IDS` 扩至 `CC-1..CC-5 ＋ CC-7`（**跳过 `CC-6`**：该编号已用于「产物报告」）。
  实测：全库 10,614 个送转实施事件中 **62 永久缺失 ＋ 18 滞后 ＋ 10,534 正常**；
  典型 `002608.SZ@20161228`（10 送 13.87，因子恒 2.604）。
  **不参与阻断判据**——缺陷在数据侧，阻断只会让人改配置绕路。

### 变更（Changed）

- **工具默认落点（§176）**：`tools/_paths.py` 新增 `SCRATCH_ROOT`（`BTF_SCRATCH_ROOT` 可覆盖）；
  `tools/stkdiv_audit.py` 的 cache 与 hits CSV 由「写 `tools/`（污染仓）」改落 `代码/_scratch/`，
  并新增 `--out DIR` 覆盖、落点打印改绝对路径。

### 修复（Fixed）

- **`state.py::_suspensions()` 不筛 `suspend_type`**（见上方 BREAKING）。

## [6.0.0] — 2026-10-26（**P16 数据水位口径 ＋ P18 分红去重键**；19 号 §165–§168）

> **major（分红口径变更）**：`dividend` 同日重复公告合并后，**含重复公告的 run
> 分红金额下降、`total_return` 微降（≤0.04pp 年化）；跨版本数字不可直接比较**。
> 门禁：`bt check` **10/10**、全量 pytest **1242（非 L5 1220 ＋ L5 22）/ skip 0**。

### 修复（Fixed）

- **P18 `dividend` 同日重复公告**：去重键由 `(symbol, ex_date, pay_date,
  record_date, bo, co, cd, **end_date**)` 改为**不含 `end_date`**——同一笔公告因
  `end_date` 不同被留成多行（分年度文件差异），致**多派**。现同日业务参数全同 ⇒
  留首行；**金额/送转不同 ⇒ 仍保留**（真实多笔，如 `600188.SH@20230717`）。
  合并条数写入 `feed.dividend_dedup_note` 并在 `assembly_notes` 披露（无合并不出现；
  缓存命中亦还原披露）。
- **P16 数据水位（RC-14 门禁）**：`anchor_date` 原取全表 `date_max` 的 **max**，
  `stock_basic`（静态表，`date_max` 远在未来）会把水位顶高、掩盖行情表滞后。现
  **只取 `daily`／`fund_daily`／`index_daily`**、聚合改 **`min`**、并与区间末**双向夹取**；
  真滞后仍 fail-closed。`content_hash` **未动**。

### 变更（Changed）

- **分红金额**：仅影响**含重复公告的标的**——全历史 **1,349 组 / 991 只 / 1,359 行**（2016–2026 窗 **1,076 组 / 805 只 / 1,085 行**）；引擎实测合并 **1,362 条**。
  其余标的分红与指标**逐位不变**。
- **数据水位披露**：`anchor_date` 口径变更——358 个历史 run 中仅 **3** 例变 1 天
  （`20221231 → 20221230`）。
- **计数**：工作区 **1242/1220/22**（新增 15 例 l2；tag 快照 1219/1196、1183/1160 保留）。

### 说明（两条）

1. **跨版本不可比**：`6.0.0` 与 `5.0.0` 及更早的 run，若标的存在重复公告，
   分红现金流与 `total_return` 会有小幅差异；对比结论请同版本内做。
2. **派单样本与数据不符**：19 号 §165 G#6 以 `600188.SH@20230717` 为重复公告样本，
   实际两行业务参数不同（`cash 3.07＋转 0.5` / `cash 1.23`），按 C#2 **保留未合并**；
   真实重复样本为 `000958.SZ@20211115`、`600938.SH@20220715`。
## [5.0.0] — 2026-10-25（**卡夏补丁吸收批：K-0 五工具 ＋ K-1 fail-loud ＋ K-2 P10 第三档**；19 号 §163）

> **major（配置层）**：新增公开枚举值 `run.delisted_settlement=writeoff_at_delist`
> ＋ 新增 `ConfigError` 路径（feed↔标的路由不匹配）。**默认口径不变**
> （`carry` 仍默认、`tushare_parquet` 仍只读 `daily`、`n_fills>0` 指标路径不改）。
> 门禁：`bt check` **10/10**、全量 pytest **1227（非 L5 1205 ＋ L5 22）/ skip 0**。

### 新增（Added）

- **K-0 五工具（只读）**：`tools/zero_fill_check.py`／`delist_audit.py`／
  `stkdiv_audit.py`／`feed_universe_check.py`／`schema_guard.py`——全部经
  `tools/_paths.py` 派生、零盘符字面量；`schema_guard` 的 `RUNTIME_KEYS` 按本仓
  schema 重核（含 `run.strategy_paths`／`report.benchmark` string|array／
  `analysis.metrics` 名字表）；README 体例补齐。
- **K-2 第三档 `writeoff_at_delist`**：schema enum／CLI choices／Engine 三档校验；
  自该股末次 bar 的**次一交易日**起逐日扣减残值（终值与 `writeoff` 逐位相同，
  但路径正确）；`RunResult.delisted_settlement_notes` 披露逐标的起点＋残值。

### 修复（Fixed）

- **P15 零成交 fail-loud**：`n_fills == 0` ⇒ **10 项基准相对项不并入 metrics**
  （键缺失，不用 None）＋ CLI 显式告警「本次运行零成交…不得作为表现证据」＋
  manifest 增 `is_empty`（键恒在，旧产物缺键 ⇒ False）。
- **P17 feed↔标的路由**：装配期遍历宇宙，按 `daily_table_of(sym)` 与 feed
  `daily_tables` 比对；不匹配即 `ConfigError`（点名标的与所需表）。
  `TushareParquetFeed` 能力=`{"daily"}`、`MixedDailyFeed`=三表；**不采纳**
  自动改 `daily_table`（同一配置历史 run 会变数字）；`n_days == 0` 收尾告警。
- **C-3 判据统一**：`_warn_if_short_period` 与 CLI 对齐；`n_days==0` ⇒
  「未读到任何交易日（检查 feed↔标的路由/数据区间）」，`0<n_days<20` 保留
  「极短区间」措辞。

### 变更（Changed）

- **指标口径**：零成交 run 的 `benchmark_details` 不再计算（相对项无处可落，
  避免把空跑的相对值当披露）；有成交 run 的基准相对项路径**逐字不变**。
- **计数**：工作区 **1227/1205/22**（新增 K-1/K-2 反向测试 8 例；tag 快照
  1219/1196、1183/1160 保留）。

### 说明（两条）

1. **K-2 三个实现坑**：`PortfolioSnapshot.date` 是 `TradingDate` 而
   `last_trade_date` 是 8 位 str（必须 `date.to_ymd()`）；逐日**先并入 peak
   再算 drawdown**；peak **随日累积**，不能沿用一次性 `max(前 N-1)`。
2. **P15 空跑**：`metrics.json` 只允许数值，故用**键缺失**而非 `None`；下游
   `app/services.py` 的 `if k in bundle.metrics` 与 `viz/report.py` 的 `.get()`
   已核可容忍缺失。

## [4.0.1] — 2026-10-25（**遗留清理：改名 ＋ tests 路径收敛 ＋ 守卫扩 tests（修 raw docstring 漏判/正斜杠）**；19 号 §161）

> **纯 tests/ 补丁**：`btf/` 包内产品代码零改动（仅 `_version.py`）；本版无 BREAKING。
> 门禁：`bt check` **10/10**、全量 pytest **1219（非 L5 1197 ＋ L5 22）/ skip 0**。

### 变更（Changed）

- **L-1 改名**：`tests/integration/test_qidian_engine_rerun.py` →
  `tests/integration/test_etf_limit_channel.py`；docstring 首行改中性描述，
  **断言逻辑零改动**（零外部引用）。
- **L-2 tests 私有路径收敛**：新增 `tests/fixtures/private_paths.py`
  （`CHICHAO_ROOT`／`STRATEGY_ROOT`／`RULES_MIRROR`，与 `tools/_paths.py` 同名环境变量）；
  `test_v77_align`／`test_runtime_vertical`／`test_liq_precompute`／`test_rules_mirror`
  改引用；`test_config::SAMPLE_06` 的 `rules.path` 改占位符（与示例 yaml 对齐）；
  `strategy_contract.py` 再生成方法改 `<STRATEGY_ROOT>` 文字占位；
  `test_project_root_contains_chinese` 改「含非 ASCII 字符」语义断言。

### 修复（Fixed）

- **守卫 raw-docstring 漏判（D-3-1）**：`_DOC_OPEN` 认 raw 三引号前缀（如 `r`＋三引号）等；
  单行闭合判定改为「开引号之后仍有内容且以同引号闭合」，避免把裸前缀开引号误判为单行。
- **正斜杠 token 补齐（L-4）**：`_DRIVE_TOKENS` 由 4 种扩到 **8 种**
  （`D:\`／`C:\`／`d:\`／`c:\`／`D:/`／`C:/`／`d:/`／`c:/`；宁窄不宽，不泛化全盘符）。
- **tests 纳入扫描面（L-3）**：`_scan_files()` 纳入 `tests/**/*.py`，**显式豁免
  `tests/test_smoke.py`**（token 元组与反向注入样本必须含盘符字面量）；
  扫描条目 **229**（btf 83＋examples 4＋tools 23＋tests 120−守卫自身 1）。
- **三处正斜杠用法清理**：`test_config::TestMask` 的 `feed_params.root` 与断言改
  `<DATA_ROOT>`；`test_dataset_freeze_cl4` 的 `root=` 改 `str(MARKET_DATA_DIR)`。


## [4.0.0] — 2026-10-25（**解耦残留清理：tools 路径单点派生 ＋ 删 QIDIAN_REF ＋ 示例去私有路径 ＋ 守卫扩全仓**；19 号 §159）

> **major / BREAKING（仅公开导出移除）**：`btf.config.paths.QIDIAN_REF` 从 `__all__` 移除
> （外部 `from btf.config.paths import QIDIAN_REF` 会 `ImportError`）。
> **回测口径零改动**（记账／撮合／成本／风控未动；`btf/` 包内私有语义清零）。
> 门禁：`bt check` **10/10**、全量 pytest **1219（非 L5 1197 ＋ L5 22）/ skip 0**。

### 变更（Changed）

- **tools 私有路径单点派生（D-1）**：新增 `tools/_paths.py`（`CHICHAO_ROOT`／
  `STRATEGY_ROOT`／`RULES_MIRROR`／`BACKUP_ROOT`，环境变量可覆盖）；8 个策略/对账脚本
  ＋ `cold_backup.py` 改平级 import，删除硬编码盘符与私有根。
- **删除 QIDIAN_REF 死常量（D-2）**：`btf/config/paths.py` 删定义／注释／`__all__` 条目；
  插件边界基线已按 `--update --reason "§159 D-2 删除 QIDIAN_REF 死常量"` 刷新
  （history 新增 1 条；核心 79 文件）。
- **示例配置去私有路径（D-3）**：`examples/config_sample.yaml` 的 `rules.path` 改占位符
  `<RULES_MIRROR_JSON_ABS_PATH>`；`rules.source` 结构不变（`TestSample06` 覆盖保留）。
- **硬编码盘符守卫扩全仓（D-4）**：`tests/test_smoke.py` 扫描面扩至 `btf/**/*.py`
  ＋ `examples/**/*.{py,yaml}` ＋ `tools/*.py`（**110 文件**；不扫 `tests/`）；
  新增反向测试 `test_guard_catches_hardcoded_drive`（注入 `D:\` ⇒ 必检出）。
- **计数口径**：工作区 **1219/1197/22**（新增 1 例 D-4 反向测试；`l2` 219、`smoke` 15、
  未打层 271；**tag 快照 1219/1196、1183/1160 保留**）。

### 移除（Removed）

- **`btf.config.paths.QIDIAN_REF`**：零消费死常量（全仓 grep 仅定义/注释/`__all__`），
  其默认值指向 `代码/strategies/qidian.py`，是 btf 包内最后一处策略层路径耦合。
  公开导出移除即本版 major 的依据；**不删** `代码/strategies/` 任何文件。

### 修复（Fixed）

- 无（本版为解耦清理，非缺陷修复）。

## [3.0.1] — 2026-10-25（**O-1 补全：T-B 摘除审查留痕档 ＋ 删除豁免表 ＋ 反向测试**；19 号 §156）

> 纯测试/文档补丁，**产品代码零改动**（`btf/` 下仅 `_version.py`）；**本版无 BREAKING**。

### 修复（Fixed）

- **O-1 补全**：T-B 的扫描范围**移除 19 号审查留痕**（不再对账本做 warm-up 数值校验），
  `_HISTORY_MARKERS` **整表删除**（22 条），`_warmup_number_ok` 只保留「声明值／`--warmup 0`」
  两条放行；新增反向测试 `test_tb_catches_wrong_warmup_in_current_doc`
  （现状文档副本写错 warmup ⇒ 断言失败，守卫可证伪）。
- **归档清单行尾（P2，19 号 §154 D）**：v3.0.0 归档的 `SHA256SUMS.txt` 统一为 **LF**，
  恢复 `sha256sum -c` 可移植校验（内容 99/99 不变）。

## [3.0.0] — 2026-10-25（**修复版：WF 数据版本门禁兼容 ＋ 仓外策略 lookback 声明**；19 号 §149–§152；T-18）

> **本版无 BREAKING**——纯修复版；按 10-24「任一改动即大版本」规则升 major，但**无破坏性变更**，
> 不删命令、不改配置字段、不改记账/撮合/成本口径。主工程版本与 btf 自此**解耦**（19 号 §153），
> 主工程 `7.0.0` 不随本版跳动。门禁：`bt check` **10/10**、全量 pytest **1217（非 L5 1195 ＋ L5 22）/ skip 0**。
> **O-1（文档守卫豁免词回退）不在本版**：按老大 2026-10-25 裁定「先发版，O-1 待补」，
> 待审查方改账本文案后另批回缩（现行 6 条精确短语保留，见 18 号 §T-19）。

### 新增（Added）

- **回归用例 `tests/unit/test_wf_defects_149.py`（6 例）**：哈希门禁 fail-closed／折内跳哈希但保留
  `anchor_date` 水位门禁／三处 `version_gate` 披露／仓外策略 lookback 声明解析／导入失败原因可区分。
- **`version_gate` 披露字段**：manifest（`RunManifest.version_gate`，键恒在）＋ WF 结果 JSON（顶层与逐折）
  ＋ 控制台 `[warn]`，三处同源。

### 变更（Changed）

- **`inject_strategy_paths` 抽为 runtime 模块级助手**：`_load_strategy` 与
  `walkforward._lookback_probe` **共用同一实现**（幂等、绝对路径、存在即目录、只加不删）——
  消除仓外策略路径注入的第三份实现。
- **WF 折内数据版本门禁**：`version_gate=skipped_walk_forward` 时**只跳哈希门禁**，
  `anchor_date` 水位门禁照旧 fail-closed；manifest／结果 JSON／控制台三处披露同步。
- **`_resolve_warmup`** 返回 `(bars, source, why)`；`auto:default_252` 告警文案追加「原因：…」，
  与「类无该属性」可区分。
- **插件边界基线**：79 文件；history 63 条（R-1 仅重刷 `btf/runtime/run_orchestrator.py`，`--reason` 留痕）。
- **文档计数**：工作区 **1217/1195/22**（01/07/09/11/16/README 已同步；tag 快照 1219/1196、1183/1160 保留）。

### 修复（Fixed）

- **D-1（P0）`bt validate walk-forward` 与 RC-14 数据版本门禁不兼容**：折区间是整段冻结区间的子区间，
  哈希必然不同 ⇒ 原实现每折 fail-closed。现折内**只跳哈希门禁**，水位门禁保留；
  反向对照（`anchor_date` 未来）仍 EXIT 1。
- **D-2（P1）仓外策略 `lookback_bars` 声明失效**：`declared_lookback` 裸 `import_module` 时
  `sys.path` 尚未注入 ⇒ 必 `ImportError` ⇒ `--warmup auto` 静默回落 252。现导入前先
  `inject_strategy_paths`；实测 `warmup=2（auto:strategy）`，无 252 告警。
- **R-1（P0）插件边界基线过期**：`run_orchestrator.py` 基线哈希在 13:09 刷新后仍被改动 ⇒
  第 10 项门禁 FAIL；已走刷新入口重刷，`bt check` 10/10。

### 移除（Removed）

- 无。本版不删除任何命令、配置字段或行为。

### 发版说明（两条）

1. **WF 的 `version_gate=skipped_walk_forward` 是机制披露，不是数据一致性证明**：哈希门禁在折内被跳过
   （子区间指纹必然不同），但 `anchor_date` 水位门禁仍生效；若需整段指纹一致，请在整段 run 上验证。
2. **O-1 未处理**：`tests/integration/test_doc_claim_guards.py::_HISTORY_MARKERS` 仍保留 6 条精确短语；
   审查方改 19 号 §149 L16202 文案后，执行方将按 §152 A 回缩（见 18 号 §T-19）。

## [2.0.0] — 2026-10-25（**策略出仓 ＋ 性能/披露治理收口**；19 号 §134–§143；KK/LL/MM 全批）

> 本版为 **major**：策略装载范式变更 ＋ 内置策略删除（见「破坏性变更」）。记账／撮合／成本口径未变
> ——本版改动集中在**策略装载、披露、数据版本门禁与性能门槛**。门禁：`bt check` **10/10**、
> 全量 pytest **1211（非 L5 1189 ＋ L5 22）/ skip 0**。

### 破坏性变更（BREAKING）

- **策略装载范式变更（两步迁移法）**：具体策略已出仓（现址 `D:\量化策略\赤潮\研究\cc_strategies\`，
  MM-1 由 `strategies` 改名以避免与真源 `代码/strategies` 同包名撞车）。
  - 旧：`run.strategy: "btf.strategy.qidian:QidianStrategy"`
  - 新：`run.strategy: "cc_strategies.qidian_replica:QidianStrategy"`
    ＋ `run.strategy_paths: ["D:/量化策略/赤潮/研究"]`
  - 旧写法一律 `ImportError`（`btf/strategy/` 仅剩 5 个接口文件：`base/context/rebalance/rules/__init__`）。
- **删除内置策略**：`btf/strategy/{qidian,v77,monthly,l2_ablation}.py`；连带删测试 3 个
  （`tests/regression/test_qidian_l3.py`、`tests/system/test_v77_full_range.py`、
  `tests/unit/test_qidian_signals.py`）与工具 1 个（`tools/run_stoploss_ablation.py`）。
  - 说明：`ava／l5_stop／fs_events／bond_port／ext_dv` 与 3 个 `*_inputs` 数据口**早于 v1.3.4 已迁出**，
    不属本版 diff（19 号 §143 A-1 把它们计入"本版删除"，与 `git diff v1.3.4` 不符，以本处为准）。
- **配置契约放宽**：`report.benchmark` 由 `string` → `string | array`（1–3 个、`uniqueItems`）。
  向后兼容：单值语义逐字不变；数组**首个＝主基准**，只有它的相对指标进 `metrics.json`（R1 digest 不受影响）。

### 新增（Added）

- **`run.strategy_paths`（LL-2）**：`module:Class` 点路径装载 + `sys.path` 注入（只加不删、绝对路径、
  fail-closed、幂等去重）。
- **同名包冲突检测（MM-2）**：`_load_strategy` 装载前核缓存包的 `__path__`／`__file__` 归属——
  异源同名即 `ConfigError`（禁静默沿用缓存、禁 `del sys.modules` 重导）；单测 3 例。
- **文档守卫双侧互校（MM-3）**：`tests/fixtures/strategy_contract.py`（`QIDIAN_LOOKBACK_BARS=1020`，实跑取值）
  ↔ 仓外 `cc_strategies/tests/test_contract_sync.py`；原 `except ImportError: pytest.skip` 空转已删
  （夹具漂移 ⇒ btf 守卫红；策略漂移 ⇒ 仓外侧红，双向可证伪）。
- **多基准（MM-6）**：`RunManifest.benchmarks`（每基准一套 excess/年化超额/TE/IR/beta/alpha/上下行捕获）；
  报告「基准对照（多基准）」章节（≥2 个才出现，不受 `report.sections` 过滤）；`noise_baseline` 用主基准。
- **研究批次数据冻结（MM-7）**：仓外 `scripts/freeze_batch.py`（`--batch/--apply`，任一失败整批退非零、
  不写 index）＋ `freezes/README.md`；24 份研究配置改 `data.fingerprint_mode: "fast"` ＋ fast 指纹
  （批次 `20261024`，24 条清单 / 7 个不同指纹）。
- **归一化墙钟性能门槛（MM-8）**：`tests/benchmark/_perf.py`（CPU/IO 探针、`machine_factor` 只放大不缩小、
  min-of-2、`[ENV]` 与 `[PERF]` 分离）；B2/B3/B4 判定改 `raw ÷ 本机标定系数`（**预算 20/60/1800 未动**）。
- **`examples` 随安装暴露（MM-5，N15 闭环）**：`packages.find.include = ["btf*", "examples*"]` ＋
  `examples/__init__.py`（声明不做 `sys.path` 注入）；`bt run --config examples/config_rotation.yaml`
  在中性目录亦可装载。
- **新测试**：`tests/unit/{test_strategy_paths,test_load_conflict_mm2,test_benchmark_multi_mm6,
  test_symbol_range_equiv}.py`；新夹具 `tests/fixtures/{monthly_equal,strategy_contract}.py`。
- **仓外工具入仓**：`tools/run_ext_dv.py`（MM-1 路径同步）、`tools/run_patched.py`。

### 变更（Changed）

- **数据版本门禁（RC-14）改到宇宙解析之后**：门禁、`bt dataset freeze`、manifest `data_version` 三者
  **表集同源**（原 ETF 宇宙门禁按字面 `daily` 实算、实际读 `fund_daily` ⇒ 冻结值永远钉不住）；附回归例
  `TestGateTableSetMatchesActualUse`。
- **基准装配守卫**：多基准**逐个**校验形制与区间覆盖，错误信息点名具体基准（不再"主基准过了、次基准跑完才崩"）。
- **L5 判定口径**：改为 `normalized = raw ÷ k ≤ budget`（k 只许放大、上限 3.0；**先判达标，再判环境**）。
- **插件边界基线**：79 文件；history 新增 2 条（MM-6 7 文件／MM-7 2 文件，reason 带工单号，D-BASE-1）。
- **文档计数口径**：工作区 **1211/1189/22**（01/07/09/11/16/README 同步；tag 快照口径保留未动）。

### 移除（Removed）

- `btf/strategy/{qidian,v77,monthly,l2_ablation}.py`（4 个内置策略实现；实现迁至 `cc_strategies`）。
- 连带删除：`tests/regression/test_qidian_l3.py`、`tests/system/test_v77_full_range.py`、
  `tests/unit/test_qidian_signals.py`、`tools/run_stoploss_ablation.py`。
- 装载入口 `btf.strategy.<具体策略>` 不再可用（改 `cc_strategies.<模块>:<类>` ＋ `run.strategy_paths`）。
- （历史说明）`ava／l5_stop／fs_events／bond_port／ext_dv` 与 3 个 `*_inputs` 数据口在 1.3.x 已迁出，非本版 diff。

### 修复（Fixed）

- **`bt dataset freeze` 自锁**：已钉 `expected_hash` 会让 `--mode fast` 在 RC-14 处必败（换档／重冻结永远不可能）
  ——现冻结入口**进程内**放开 `data.dataset.{expected_hash,version}`（不落盘、不改配置、`bt run` 路径零影响）。
- **文档守卫空转**：`test_doc_claim_guards` 的 T-B 原经仓外包 import 取值，双包同名后沦为全量唯一 skip；
  现读 `tests/fixtures/strategy_contract.py` 并与仓外侧互校。
- **N15**：`bt run --config examples/*` 原必失败（`examples` 不在打包面）→ 已修。
- **双包同名撞车**：迁出包与真源 `代码/strategies` 同名导致 `sys.modules` 静默沿用缓存（守卫失真的根因）
  → 改名 `cc_strategies` ＋ 装载期冲突检测。

### 发版说明（三条必须转达的坑）

1. **`tests/benchmark/_perf.py` 的 `CPU_REF=0.2070s`／`IO_REF=0.0537s` 是本机空载采样**：换机须重取并留痕，
   否则标定系数失真（19 号 §141／§142）。
2. **24 份研究配置的 `expected_hash` 是 2026-10-24 的 fast 指纹**：过一天日更即失效（**设计意图**，非缺陷）；
   研究批次开跑前先 `python scripts/freeze_batch.py --batch <新批次> --apply`。
3. **`btf/strategy/` 只剩 5 个接口文件**：任何外部文档／脚本若仍写 `btf.strategy.<具体策略>` 会 `ImportError`；
   改用 `cc_strategies.<模块>:<类>` ＋ `run.strategy_paths`。

## [1.3.4] — 2026-10-14（**L2 治理批 HH-1~HH-6**；老大 21:4x 批复「一次全量派单」，19 号 §128）

### 新增（Added）

- **`bt adhoc` 子命令（HH-3；第十**四**命令族）**：`tools/adhoc_run.py`（一次性/外部
  回测脚本的**产物契约封装器**）收编为 CLI 子命令——委托单一真源（只转发不做第二实现，
  与 `bt check`/`bt cold-backup` 同法）；执行差分登记 / `--register-only` 存量登记 /
  `--list` 登记台；被封装脚本参数经 `--` 透传。21 号手册新增 §4.14；契约测试 +4
  （转发参数/register-only/list/退出码透传）。
- **A5/A6 负控制例行对照入口（HH-2）**：`tools/run_l2_ablation.py --a56`（只跑 A5/A6，
  默认 ALL 区间）＋**每次运行**输出「A5/A6 负控制对照块」（实测 vs **2026-10-01 冻结
  基线**，容差 1e-4）——每轮复算巡查"筛选/排序净效应"基线漂移（L2 复算报告 §9 待办
  第 3 条落地）。

### 修复（Fixed）

- **`run_l2_ablation` 成本口径显式 preRC（HH-2 连带①）**：`_config` 原**不声明**成本，
  隐式继承 RC-02 后全局默认（0.1% 滑点 + 5% 参与率）⇒ A5/A6 对照与 `--ee1` 锚**假漂移**
  （实测 A5 = −37.64%/−0.2961，**精确等于 §62.3 交付默认列**——口径漂移、非数据漂移；
  P1-NEW-12 同族）。现与 `run_v77_robustness COST_PROFILES` 同法**显式声明 preRC 零摩擦**。
- **`--ee1` 陈旧引用（HH-2 连带②）**：原 `rob.EE1_REF` 为 GG-1b 重构**前旧名**（现为
  `EE1_REFS` 双锚 dict）⇒ `--ee1` 自 GG-1b 起必抛 AttributeError。改取
  `rob.EE1_REFS["preRC"]` 单锚（delivered 锚见 `run_v77_robustness --ee1`）。修复后
  实测六项锚**逐位一致**（excess 0.071938 / IR 0.050426 / n_fills 441 / n_days 904）。
- **A5/A6 对照实测**（修复后）：A5 −35.17%/−0.2798/1312 笔、A6 −19.07%/−0.1877/1141 笔
  ——与 2026-10-01 基线**逐位一致**（`--a56` RC=0）。

### 修改（Changed）

- **排序口径定序留痕（HH-1；零逻辑变更）**：`data/fundamentals.py::screen_l2` 尾部
  `sorted(picks)` 邻域＋`strategy/v77.py` docstring 明示——**v77 池内取数实际＝代码
  字母序**（Python 默认序），此即历史全部结论的复现口径（含 §23.2 IR 0.0548 / §54.3
  Z-6 后 0.0504）；docstring 原述"低估优先（pe_ttm 升序）"**从未实现**，已订正为
  实际行为（"低估优先"改造属行为/口径变更，须另立派单）。**diff 仅注释/docstring**；
  零行为证据＝159934 默认 run digest 逐位一致；包源码 hash 变化随本版披露。

### 边界

- **v77 行为/策略逻辑/口径零变更**（HH-1 仅注释；HH-2/3 为工具与入口层）；**golden 零动**；
  既有 tag 零移动；OBS-9（两个 1.0.0 冷备）维持现状。
- HH-4（A1「偶然产物」加注 22 处：15/16/18/20/21 号＋09 号 §14.11＋回测 README；标注式
  零数字改动）与 HH-5（第一代背离实现并入 `_archive/背离扫描器-20260924/工作区技能版-第一代/`，
  9 文件 sha256 校验；21/20 号文档面与 19 号分别由 cb/审查方执行）为本批文档/资产侧，
  明细见 18 号回执。
- 冷备：`备份/20261014-<HHMM>-btf-1.3.4-cold`；tag `v1.3.4`。

## [1.3.3] — 2026-10-12（R66′：P-NEW-1 修复；老大 22:1x 批复「派单修复」，19 号 §125）

### 新增（Added）——**能力修复**（非口径变更；默认行为零变化）

- **`rules.overrides` 生效语义落地（P-NEW-1 销项）**：`MirrorJsonRulesProvider` 此前
  **只留痕不应用**（`get()` 直读镜像值）⇒ 规则参数网格轴不可用（R65′ 实证）。现定案：
  - **构造期一次性条目级浅合并**（覆盖同键参数、追加新键；不做深层 merge），`get()`
    返回合并后结果；
  - 条目的规则 ID 与参数键**与 `get()` 同走 aliases 归一**（文档键名 `pe_ttm_max` →
    规范名 `pe_max`）；
  - **fail-closed**：条目指向未登记规则 ⇒ 构造期 `ValueError`（禁静默 no-op——
    正是本缺陷的形态）；
  - `overrides` 属性＝**规范化生效条目**（`{rule_id, param, value}`，均为规范名）
    ⇒ **留痕集＝生效集**（G4 可断言；manifest 仍记 config 原文条目）。
- **守卫测试 +7 条**（`tests/unit/test_rules_mirror.py::TestOverridesApplied`）：
  ①override 生效 ②未 override 参数零副作用 ③留痕集＝生效集 ④别名键生效（留痕落规范名）
  ⑤未登记规则 fail-closed ⑥条目缺键 fail-closed ⑦空 overrides 与镜像逐键相等。
- **回归红线（G2）**：空 overrides（默认）⇒ 行为**逐位不变**——159934 默认 run
  `metrics_digest` 与 `sha256:77622d2b…` 一致（F6′ 同法）。
- **v77 规则轴网格补跑随之可行**（三轴 ±1 档结论见报告 §十一.5；`roe_min` 轴
  邻域退化 88% ⇒ 工具口径 sensitive=True 告警照录）。

### 修改（Changed）

- **v77 声明 `lookback_bars`（R65′ 派单授权，R59′/N61 先例）**：`V77Strategy.lookback_bars() = 6`
  ——依据：L0-LIQ 状态机最大记忆＝入闸确认期 3 ＋ 恢复期 3（`data/liq._finalize`，规则源
  Z-6 口径）；裸判定（指数涨跌幅/跌停家数）与 L2 硬筛（PIT 财报快照）均为**当日截面、
  无历史窗口**。影响面仅 `walk-forward --warmup auto` 的折热身推导（未声明时回落保守
  默认 252＋WARN）；普通 `bt run` 零影响。插件边界基线已按 AA-3 留痕刷新。

## [1.3.2] — 2026-10-12（三轮架构审查修正批次发版；老大批复 D2a，19 号 §124 B 段）

**来源**：《代码仓库三轮架构审查报告与待办-20261011.md》（赤潮，三轮独立审查）——
本批次修正报告中**涉及 btf 的全部条目**（D-01 / B-01 / B-02 / D-02 / D-03 / F-01 / C-01
＋连带：插件边界基线刷新、测试计数口径 1219→1224、文档守卫同步）。

### ⚠ 口径变更（**单列**）

- **F-01 · rf 日化统一为几何**：`analysis.risk_free_rate` 的**日化**在
  `analytics.metrics`（Sharpe）与 `analytics.benchmark`（alpha）两处**同式**
  `(1+rf)^(1/ann)−1`（原：metrics 侧线性 `rf/ann`、benchmark 侧几何 ⇒ 同一 rf
  两处口径分裂）。
  **影响面**：`rf=0.0`（默认）时两式恒等 ⇒ **既有 run 数字零变化**；
  **显式设置 rf≠0** 的 run 会计上变（夏普分子下移量不同）⇒ 跨本批次的
  rf≠0 数字**不可直接比较**；报告引用须带 `run.analysis.risk_free_rate` 值。
  独立复算守卫：`tests/unit/test_analytics_metrics.py::test_sharpe_with_risk_free`
  （含判别性断言）＋ `tests/integration/test_review19_fixes.py::test_alpha_rf_daily_is_geometric`
  （跨模块一致性，线性式可区分）。

### 修复（Fixed）

- **D-01（RunResult 契约双形态）**：`metrics` / `manifest` / `run_id` 三字段原只在
  `persist=True` 路径被**动态附加**，`persist=False`（内存回测/网格搜索）**没有** ⇒
  同一类型两种形态（`result.metrics` 一档 AttributeError、一档正常；N45 残根）。
  今在 `RunResult` dataclass **声明**（`Any`/宽松注解，不引 experiment 层），
  `persist=False` 路径**显式置 None**（＝未落盘/未计算，禁按 `{}` 兜底解读）。
- **B-01（送转取整口径订正 ＋ .5 边界黄金用例）**：`portfolio.apply_ex_date` 的送转
  取整原注释写「四舍五入」、实现是 `round()`（**银行家舍入**，.5 进偶数）——
  注释订正为与实现一致，并**钉死**边界行为：
  `tests/unit/test_portfolio.py::test_stk_div_half_boundary_pins_rounding`
  （qty=101/103、10送5 ⇒ 151.5→**152**、154.5→**154**；改 half-up 或 floor 必失败）。
  与碎份治理框架（ADR-20 第 ⑪ 条：缩股＝向下取整＋丢弃披露）的关系＝**刻意不同口径**
  （送转零股属"应得补偿"、缩股碎份属"权益减损"），已在 ADR-20 第 ⑪ 条补注登记。
  ⚠ 改口径＝口径变更，须走 CHANGELOG 单列 ＋ 同步 `golden_refcalc.py` 与黄金集断言。
- **B-02（配股 `p0` 兜底进披露通道）**：当日无 bar 时理论除权价基准 `p0` 会取
  `avg_cost`（**成本冒充市价**）——原仅代码注释自认。今事件带 `p0_source`
  （`last_close` / `avg_cost_fallback`），`runtime._corp_action_notes` 在兜底时
  追加**降级披露**行（与 RC-04 同机制），报告「假设与披露」可见。
- **D-03（upsert_by_year 注释-实现矛盾，二选一）**：docstring/注释原写"无日期列
  回退单文件"，实现是 **fail-closed 抛 KeyError**。订正为**实现口径**（回退单文件
  会在按年目录里造出"混合布局"、把 reader 布局探测打回 single/mixed ⇒ 下游读数
  静默降级），并同步 `YearBatchWriter.add` 的"无分区列"分支注释（该分支实际
  不会写成功任何文件，经 `on_error` 上报且不记断点）。
- **进程/断电安全（连带）**：`tools/check_v77_digest.py` 增 `_harden_stdout()`
  ——管道/CI 捕获时 stdout 为 GBK，`✓`(U+2713) 不在 GBK ⇒ `print` 抛
  `UnicodeEncodeError`，**check 明明通过却以退出码 1 结束**（`test_v77_digest_tool_smoke`
  实测复现）；`errors="replace"` 后符号降级、判定链保真。

### 修改（Changed）

- **D-02（`Engine.run()` 复杂度切分，行为零变更）**：三处内聚块下沉私有方法——
  `_load_actions()`（步骤①公司行动装载）／`_risk_precheck()`（步骤⑧风控预检，
  事件写出闭包 `emit` 注入以保持"日志只在 run 内直写"）／`_post_process()`
  （循环后：退市残值披露 / 清算口径 / 公司行动审计转出 / 价格视图元数据）。
  口径注释随方法迁移，**顺序与语义逐位不变**（全量 1224 测试 + 黄金集回归通过）。
- **测试计数口径（R60′/纪律九 同批复核）**：本批新增 5 例（B-01 边界黄金用例、
  B-02 兜底披露、F-01 零回归/非法域/跨模块一致性）⇒ 全量 **1219 → 1224**
  （非 L5 **1196 → 1201**，L5 23 不变）；`CURRENT_DOCS` 六份现状文档的计数声明
  已同批同步（文档守卫 T-A 机检通过）。
- **插件边界基线刷新（AA-3 留痕）**：核心 5 文件哈希更新，依据＝本批次
  （`tools/.plugin_baseline_history.jsonl` 已追加，`--update --reason` 留痕）。

### 新增（Added）

- **C-01 · `tools/bare_env_check.py`——独立环境「裸验证」**：把"依赖预算 ≤8"
  从文档层约束升级为**环境层实测**（双工程共享 venv ⇒ 本机永远测不出隐性依赖）。
  在临时独立 venv 里按 `代码/requirements.txt` ＋ `btf/requirements.txt` 重建，
  跑**真入口** `python -m btf.cli.main --version` 与 pytest 子集；
  `--plan` 零副作用预览，`--run` 真执行。**节奏**：每季度一次或改动
  requirements 后必跑（不自动进 `bt check`——建 venv＋联网不属于秒级门禁）。
  **本批实跑证据**：独立 venv → 底座 28 包 + btf 9 包 → `btf 1.3.1`（真入口）
  → `tests/unit` 全绿。

### 边界

- 本批次**不**解决 L-B2（真实业务策略 L4 全链路仍 0 次）——登记不派单；
- 测试用例数字沿用 §116 双重标注纪律（`TEST-CASE` · 不代表实际执行）；
- **发版口径**：`1.3.1 → 1.3.2`（本条目即发版条目；annotated tag `v1.3.2`，
  既有 tag 零移动）；**rf=0 阴性对照（F6′）**：159934 `metrics_digest` 与
  1.3.1 时代产物 `20261010_220524_bf4205` 逐位一致（零回归最硬证据）；
- 文档侧同批（非本 CHANGELOG 事项，此处仅交叉引用）：`12-ADR草案.md` ADR-20 **第 ⑮ 条**（B-01 口径登记）、
  `20-回测平台使用指引.md` **纪律十**（B-03 双链口径）＋ **§13.1b**（C-01 裸验证节奏）、
  `19-架构审查与重构演进记录.md` **§122/§123**（审查方补录，W-1 独占文件）。

## [1.3.1] — 2026-10-11

**发布主题：版本统一推进（与 mdf v1.3.1 对齐）——无功能变更**（老大 2026-10-11 令「把 btf 和数据库统一推进到 v1.3.1」；依据 = mdf 18 号 §13 派单 EE-V13-2）

> 边界：① **无功能变更**（代码 / 契约 / 报告零改动；全量测试与 `bt check` 复跑结果见 mdf 侧冷备说明）；② **不改已发布历史**（本条目以下 `[1.2.4]` 及更早条目原样保留）；③ **不新建 / 不移动 tag**；④ 19 号重命名引用同步（commit `fc8f48a`，2026-10-11）随附说明——`19-架构审查与重构方案-20260927.md` → `19-架构审查与重构演进记录.md`（活跃引用全量更新，历史留痕位保留）。
> 版本真源：`btf/btf/_version.py`（1.2.4 → **1.3.1**）。

## [1.2.4] — 2026-10-10

**发布主题：定版后 L4 阶段六单并入（R57′~R62′；19 号 §104–§120；老大 2026-10-10 21:1x 令「发版 v1.2.4，派单交 cb 执行」）**

> 依据链：§104–§108（R57′/R58′/R59′ 交付与验收）→ §109/§110（R60′ 文档＋测试混合单）
> → §113–§115（**N63** 根因源码级确认、R61′ 一轮修正验收）→ §117.4/§118（**N64** 裁定选 A
> ＋口径修正 qfq）→ §119（**R62′ E1~E7 独立复验全过** ＋ **L4 工具完整性五判据全通**）
> → **§120 发版派单（本版）**。**边界**：19 号审查方独占写（W-1）；本版**不**解决 L-B2
> （真实业务策略 L4 全链路仍 0 次——**登记不派单**）；提交后**禁止移动/重建 tag**。

### ⚠ 口径变更（**单列**；19 号 §120.2）

- **消费侧价格视图（R62′/N64；§118）**：`run.price_view` **默认 `adjusted`**——喂给策略的
  bar（`ctx.bar()` / `ctx.history()`）走 **qfq 后复权**（`ref = run.period.start`，**PIT 合规**；
  **禁用 hfq**——依赖全序列因子 ⇒ 前视污染）。**ADR-6 记账口径未变**：撮合价/持仓成本/
  费用/NAV/快照**恒名义价**（E3 实证：510580 **13 笔 `ref_price` 全 == 名义 open**）。
  `nominal` 为旧行为对照档（`bt run --set run.price_view=nominal`）。
- **E5 变化清单（实测；§119.1）**：**510580** 总收益 **+6.89% → +10.78%**（13 笔不变）｜
  **159922** **+13.35% → +29.01%**｜**510880** **+90.12% → +90.75%**（**23 → 28** fill；
  10 笔分红 ⇒ 信号增 5 笔）｜**159934**（无分红无折算）**`metrics_digest` 逐位不变**。
  **510580 BOLL 带宽（4σ/中轨）：300.05% → 47.29%**（与 159922 的 46.44% 同量级）。
- **引用纪律**：**跨 1.2.3 / 1.2.4 的 run 数字不可直接比较**（20 号已立）；
  任何回测数字须带 **`TEST-CASE`** 双重标注（19 号 §116：本轮全部回测＝测试用例、
  不代表实际执行）。

### 新增（Added）

- **`run.price_view`（R62′；schema `backtest.v1.json`）**：`nominal | adjusted`
  （默认 `adjusted`）；**指数**（`index_daily`）无复权语义 ⇒ 原样；**因子缺失** ⇒
  回退 1.0 ＋ `degraded_notes()` 披露（**禁静默**）；结果携带
  `price_view` / `price_view_ref` / `adjust_notes`。
- **四组文档守卫（R60′；`tests/integration/test_doc_claim_guards.py`）**：**T-A 计数**
  （双口径存在性＋工作区值 == 实测 collect）· **T-B 口径**（warm-up 上下文 ==
  `QidianStrategy.lookback_bars()`＝**1020**）· **T-C 矛盾扫描**（已验收单号不得再写
  「待 Rxx′」）· **T-D 时变量格式**（digest 条目块须含「扫描时刻」＋日期）；失败信息含
  「路径＋行号＋声明值＋实测值」；配套 **20 号纪律九「披露数字同批复核」**
  （四组守卫与纪律九均立于此版筹备期：R60′，2026-10-09）。
- **`consolidations` 透传参数（R61′）**：`build_nav_series` / `compute_all` /
  `compute_run_metrics` ＋ 落盘编排/`bt verify` 复核同源；`consolidations_from_events()`
  （复核路径从 `events.jsonl` 还原**已应用**折算）。
- **工具**：`walk-forward --warmup auto`（R58′；`auto:strategy` ＋ 逐折截断披露）。

### 修改（Changed）

- **折算感知 FIFO 配对（R61′；N63-a/b）**：折算时点对队列内**每个 lot** 做**市值守恒变换**
  （**剩余数量 ×R**（碎份向下取整；`≤0` 走 R21′ 保底＝留 1 份、成本价不变）
  **且 成本价 ÷R**，多次折算累积）；**只对 `ex_date` 之前建立的 lot 生效**；
  `_lot_pnl` 用调整后成本价、费用摊销分母＝调整后原始量。**实证**：510580
  Σ未平仓 **168,109 → 27,100**、`win_rate_trades` **1.0 → 0.667**、Trade#2 pnl
  **+76,540（错记盈利）→ −11,982（亏损）**。
- **`walk-forward` 预热与指标隔离（R58′；N60）**：`--warmup auto` 按策略声明推导
  （`QidianStrategy`＝**1020** 交易日）；预热仅供指标计算、**不进 OOS 评价**；
  逐折窗口截断披露（766/892/1018/1020×3）。
- **`QidianStrategy.lookback_bars()`（R59′；N61）**：`weeks_lookback×5+20`＝**1020**（显式声明）。
- **复权因子行共享缓存（R62′ 收尾）**：`TushareAdjustService` 因子行**进程级共享**
  （键 `{root}|{symbol}`；首载 1.5–1.9s/标的、重复 ≈0.04s/标的）；缺失登记/告警**逐实例**
  （RC-04 披露不丢）。
- **公司行动覆盖段「指标口径」措辞随视图（R62′；§118.3-6）**：`adjusted` ⇒ 复权视图、
  `nominal` ⇒ 名义价告警（禁静默）。

### 修复（Fixed）

- **N60（P1）** `walk-forward` 无 warm-up ⇒ OOS 假阴性（R58′）——六折 fill **1 → 13**。
- **N61（P3）** 预热口径声明缺失（R59′）。
- **N63（P1）** FIFO 未同步折算（R61′；拆 a/b 两缺陷）。
- **N64（P2）** 指标侧名义价失真（R62′）。
- **N62（P3）** 16 号同句矛盾；**V-1~V-6**（文档精度/计数/口径）——R57′/R60′。

### 未改数（口径变更之外）

- **v77 三档 digest 逐位不变**（纯股票、策略不读价——R62′ 复跑实证）；
  **159934 `metrics_digest` 逐位不变**（真阴性对照；§119.1 E4）。

### 门禁与计数（发版实测）

- `bt check` **10/10** · 全量 **1219**（非 L5 **1196** ＋ L5 23）**F=0 EXIT=0** ·
  `ruff` 全清 · import-linter **10 kept / 0 broken**；**发版日跨版本源码冷备**
  `备份/20261010-<HHMM>-btf-1.2.4-cold`（逐文件 sha256 ＋ MANIFEST 计数）。
  ⚠ **L5 性能基准须独占机器跑**（取证纪律 #24）；⚠ 真入口 `manifest.code_version.package_version`
  ＝ **`btf==1.2.4`**（NOTE-4 防复发）。

## [1.2.3] — 2026-10-09

**发布主题：公司行动扩维＋收口五轮（CL-2-H 全量落版；19 号 §96–§103；老大裁定「审查通过，定版 V1.2.3」）**

> 依据链：§96《编码解冻令》→ §97~§102 收口五轮派单与元审查 → **§103 第六轮独立验收通过**
> （逐单实跑取证；**G-EXIT-1~5 全部满足**——未清 0 单＋登记不派单 3 项）⇒ 老大裁定
> **定版 V1.2.3**。口径：口径变更类（`win_rate` 在场日）经裁定授权；其余全部「未改数」——
> 三例 ETF＋43 池 digest 链**可核验清单**（脚本 `_scratch/probe_v123_digest_chain.py`）——
> **⚠ 时变量（R59′/③）**：以下数字**随每次实跑单调增长**，**引用必须连同扫描时刻**：
> **扫描时刻 2026-10-09 21:23**：**43 池** @(2019-06-26, 2026-09-23) **10 次**同 digest
> `a7ec8d27…`；**510310** **14 次** `4338ae3d…`；**510880** @(2016-01-01, 2026-10-07) **11 次**
> `67cc9b94…`；**159934** **11 次** `77622d2b…`；脚本报告总 run 数 **115**
> （同一脚本 2026-10-09 早间为 96／9·12·10·9——**跨时刻数字不可混用**；
> R57′/V-1 修正原「跨 8 个版本」不可核验表述）。

### 新增（Added）

- **ETF/LOF 分红入账（R32′；ADR-20 第 ②③④ 条）**：`fund_div` 登记为**第 20 表**（数据字典
  21 项；`fund_share` **不注册**——仅披露、禁判折算）；`ex_date` 份额不变 ＋ `pay_date`
  现金到账 `qty × div_cash`（`div_cash` **即每份金额，禁除 `base_unit`**）；按
  `(ts_code, ex_date)` **去重**、只消费 `div_proc='实施'`；回退链
  `pay_date→earpay_date→ex_date`（**回退必须披露**）＋非交易日**顺延**。
- **ETF/LOF 份额折算入账（R35′）**：`shares ÷= R`、`avg_cost ×= R`（成本总额守恒）；
  **R 双证据**＝`pre_close(t)÷close(t−1)` 与 `fund_adj` 跳变**互校**（互校式
  `|R × (f_t÷f_{t−1}) − 1| < 0.5%`，N37）不符即 **fail-closed**；支持非整数比
  （512200=2.7937、515580=0.51003）；**禁用 `fund_share` 判折算**。
- **`bt data scan-consolidation`（R34′）**：数据专项扫描子命令（命令族 **11 → 13** 累计）；
  8 只 9 事件**逐位**复现；退出码 0/1/2；smoke 进 CI。
- **报告披露（R36′/R25′）**：公司行动**覆盖段**（7 项）＋**名义价告警**＋**作废横幅**
  （Q-8 ①；DOM 级渲染断言＋轻量 MD）。
- **`win_rate` 在场日口径（R26′；N31）**：`win_rate` 主口径＝在场日（510880
  **26.93% → 52.78%**）＋逐笔辅助指标 **`win_rate_trades`**；Sharpe/波动仍显式标注含空仓日。
- **工具**：`tools/check_v77_digest.py`＋`tools/v77_digest_baseline.json`（三档 digest
  基线；默认入口/`--smoke`）；`tools/run_qidian_rerun.py`（`--end` 固定锚）。

### 修改（Changed）

- **ETF/LOF 免印花税（R24′ 并入 R36′；ADR-20 第 ⑦ 条）**：`tiered_v1` 追加**品种维度**
  （复用 `is_fund_code`）——510880 印花税归零（原误收 **11,448.88** 元，占费用 61.2%）；
  **股票侧费用逐位不变**。
- **`ratio_or_default` 统一比率归一化（R54′；N58/N59 裁决 (a)）**：**五处收敛**
  （`corp_action_probe` 确证＋代理 · `events_log._dec_action` · `action_order_key` ·
  `portfolio`）；语义：`None`⇒default（静默）／**不可转/NaN/±∞** ⇒ default＋**WARN**
  （**禁崩**）／**≤0** ⇒ **不建模（份额不变）＋WARN**（**禁走 R21′ 保底清零**）；
  domain 层**零副作用**（告警经 `warn` 回调注入——03 §7.3 铁律 3 白名单）。
- **v77 三档 digest 重冻结（R37′；N43）**：`win_rate` 口径变更 ⇒ 25 项 diff **唯一差异项**；
  EE-1 六项锚逐位不变；旧值留痕（09 号 §14.4.1：`b265d114…`→`a5fddbb8…` 等）。
- **`--end` 缺省改固定锚（R52′；N56）**：`PINNED_END=20260923`（`period_end_source=
  pinned_default`；取当日须显式 `--end today`）＋ stdout/manifest/报告**三处同载**。
- **排序键限 ETF 作用域（R53′；N57）**：ADR-20 第 ⑩ 条只为 ETF/LOF 而立；股票侧第三键
  **恒 1**（不扩权）；ETF 侧经统一归一化。

### 修复（Fixed）

- **N29~N59 逐项闭合（收口五轮十九单）**：R38′ 覆盖段无非空守卫（N40）· R39′/R53′/R54′
  因子与比率判定链（N41/N57/N58/N59）· R40′ 作废横幅 MD 渲染（N42）· R41′ 21 号 ⏳/计数
  同步（N44）· R42′ digest 工具**默认入口**（N45 **P1**）· R43′ 折算候选×除息日**交叉**
  （N46，全库闭合度 100%）· R44′/R48′ `fund_div` 缺失**禁静默**（N47/N52）· R45′ 碎份口径
  ＋同日顺序「先折算后分红」（N48/N49）· R46′/R50′ 跨区间口径**强制标注**（N50/N54）·
  R47′ scan 去 `trade_cal` 硬依赖（N51）· R49′ feed **显式第三键**（N53）· R51′ 交叉
  **fail-safe**（`cross_disabled` ⇒ 退出码 2；N55）· R56′ 10-08 档**作废登记**（裁定 C-1）。
- **自查留痕**：R54′ 首版曾在 `btf/domain` 引入 `logging`/`math`（违反铁律 3）——**自行
  发现并自纠**为 `warn` 回调注入（`bt check` 该项 9/10 → **10/10**）。

### 纪律（Process）

- **收口判据 G-EXIT-1~5**（19 号 §102.7 首次定义）：**全部满足** ⇒ CL-2-H 收口条件达成。
- 定版日**跨版本源码冷备**已执行；作废登记 `回测产物/runs/作废登记-20261007.md`（Q-8：
  旧 run 不删／不复用 id）；golden `g4` 重基线 1 例（`--force` 留痕）。
- **边界**：L4 真实策略全链路执行 **0 次**——唯一实质缺口（业务侧下一步，**非工具缺口**）。

## [1.2.2] — 2026-10-07

**发布主题：完备收口版（19 号 §88.5 CL-2-G）：R12′ 实际发行比例校验（闭 G5）＋ 对账产物补全（N23）**

> 依据：19 号 **§88**（v1.2.1 独立验收通过／G11–G16 全绿／N25 登记／**CL-2-G 派单**——§88.5
> 即执行依据；开工令 17:56 已下达）。目标：**闭掉 G5**（建模 **165 → 175**、挂起 **11 → 1**），
> 使「前三层完备／D7 完全闭合」具备解锁条件。
> **✅ 已验收放行**：§89 独立验收 **D1–D6 全过** ⇒ **tag `v1.2.2` 已打**（2026-10-07 → 提交
> `5b987d7`；§89.5①）；**「前三层完备／D7 完全闭合」自 §89.5② 起解锁**——四条保留项（L4＝0 次／
> N20 路径混沌／Q-4(a) 全额行权／缩股半代理仅披露）**须随任何对外表述同时给出**。验收后订正
> N26（分布计数按建模 175 ⇒ **149**/16/10）／N27（`n_fills` 双基线固化）／N28（登记备查）。

### 修改（Changed）

- **R12′——配股校验改用实际发行比例 `r_eff`（§88.5.1）**：`validated ⇔ 名义误差 ≤0.5%` **或**
  （守卫内）**股本级误差 ≤0.5%**——挂起 11 条中 **10 条救回**（000516：0.983% → **0.0507%**；
  十条逐位对 §88.5.1 表）、**`300176.SZ` 真噪声保持挂起**（err_eff 3.09% 反而变大，**禁强建模**）；
  **既有 165 条零降级**（救回语义，非重判——D1 目标 175 由此成立）；`forward_err`（名义）与
  `forward_err_eff`（股本级）两列并存；新增 **`validation_basis`**（`nominal`／`effective_ratio`／
  `nominal_fallback`）。
- **守卫（D5）**：`r_eff/r_nom < 0.85` ⇒ 分母错（**A+H 陷阱**：H 股不参与 A 股配股）⇒
  **降级回名义判定**并写 **`denominator_guard`** 标注（16 条触发，含 002948 的 0.578——**禁静默**）。
- **口径不变声明**：份额 `M = floor(N × r_nom)` **不变**（Q-4(a) 股东权利口径；配股入账侧
  **零改动**）；`amp > 5` **只禁反推**、不拦救回（002682 amp 20.93 而正推 0.0098% 仍救回）。

### 修复（Fixed）

- **N23（对账产物补全）**：`r7p_divergence_r5.json`——**7/7** 逐 run `divergence`（首次分歧日＋
  当日分解（标的/qty Δ/cash Δ/NAV）＋`n_fills` 差）＋ `pex_source` 分布（175 `exchange_preclose`
  ＋1 `effective_ratio`）＋ 挂起条目 `r_effective` ＋ `validation_basis` 分布。实测：**6/7
  r4→r5 逐位一致**；唯一变化 `182241` 首分歧 **20091020**（000516：90×(6.91−3.98)＝**263.70
  逐位**），`n_fills` **r4→r5 +643**（原 run→r5 **+490**——N27 双基线已固化）。

## [1.2.1] — 2026-10-07

**发布主题：工具完备版（19 号 §87 CL-2-F）：N22 保底分支修复 ＋ N24 逐事件披露按来源分措辞**

> 依据：19 号 **§86**（CL-2-E 独立验收：B⁽⁴⁾ 全 ✅——缩股半与 `pex` 口径闭合）＋ **§87**
> （Q-7=(a)「1.2.1 工具完备版」＋ 门禁 G11–G16 ＋ CL-2-F 派单，§87.8 为执行唯一依据）。
> 范围：`a30e3a0`（已验收）＋ **R21′**（N22）＋ **R22′**（N24 修订版）。
> ✅ **tag `v1.2.1` 已于 §88.1/§88.2 独立验收通过后打**（2026-10-07）；表述**回避**「前三层完备／D7 完全闭合」（仍禁，§88.4）。

### 修复（Fixed）

- **N22（缩股保底分支凭空造股／浮盈；P3）**：`int(qty×cons) == 0` 时——① `avg_cost`
  **不放大**（每股成本守恒；原 `× qty_at_ex / new_qty` 使 1 股承载全部成本，与 `p0/cons`
  价格上移叠加会凭空造股）；② 事件 `qty_after` 取**保底后实际值**（原记 0，与持仓 1
  不一致 ⇒ 披露失真）；③ 新增 `forced_min_qty: true` 并 **WARN 披露**（不静默）。
  正常路径（如 000887 的 0.3266）**逐位不变**（C1）。
- **N24（逐事件披露会撒谎；P3）**：事件字典增 `source`（`confirmed` 确证／`proxy` 代理）；
  逐事件行**按来源分措辞**——确证缩股写「**确证缩股**（股本级三重证据，R18′；19 号
  §85.1）」，**不得**出现「代理口径／未被交易所公告确证」；代理缩股维持原口径（仅披露不建模）。
- **开关语义登记（§86.3）**：`BTFTOOL_CORP_ACTIONS_CONSOLIDATIONS` 是**代理缩股建模开关**
  ——**只管代理检测**（默认 off，N17 强制）；**确证缩股（`consolidations_confirmed`）默认
  建模、不受该开关约束**。此后对外一律称「**代理缩股建模开关**」，不得简称「缩股开关」。

## [1.2.0] — 2026-10-07

**发布主题：配股/缩股入链路（D7 第二段；R8′ 正推校验覆盖 86→165 条）＋ 前三层加固与收尾批合并落版**

> 依据：19 号 §72（CR-1..CL-4 派单）· §75（收尾批 N11–N15）· **§79（Q-4(a) 裁决 + CL-2 第二段正式派单）**；
> 老大令：「D7 选 (a)；所有改正内容全部合并到本次执行一次修完」＋「开工令」。
> 范围：**自 1.1.0 起（2026-09-30 之后）的全部交付批次合并本版本**——RC-01..RC-16（10-05）、
> 治理/订正批次（10-06）、CL-1..CL-4（10-06）、收尾批 N11..N15（10-06）、**CL-2 第二段（10-07）**。
> ⚠ 本批**不引入配股数据管道到主库**（离线清单路径）；`adj_factor` 消费逻辑（INV-12）**未动**。
>
> **CL-2-C 增补（2026-10-07；19 号 §80/§81——N16/N17 修复 ＋ B″ 终版 ＋ 缩股默认 off）**：
> - **N16 修复（R8′＝G1+G2）**：配股校验改**正推为主**（放大因子守卫 `amp > 5` 禁反推）⇒
>   覆盖 **86 → 165**（挂起剩 **11** 条真口径差，带「放大因子/正推误差」两列）；
>   known-16 **16/16**；2016-06-30 后 36 → **68**。
> - **N17 隔离（R9′＝G3）**：缩股佐证容差 5%→**1%** ＋ 比例门槛 `≤0.95` ＋ 同标的单次 ⇒
>   24 条「佐证」**0 存活**（全部转 uncorroborated 带 reason，**保留披露**）；**默认只披露不建模**
>   （`BTFTOOL_CORP_ACTIONS_CONSOLIDATIONS` 默认 off——§80.6 强制裁决）。
> - **B″ 终版（§80.5）＋ R10′ 重跑对账（G4）**：事件日分解 `M×(P−Pr)`（P＝除权日**有效价**，
>   有 bar 用真实收盘）；7 run 首个建模事件**逐位对账** ＋ `n_fills` 差披露；
>   v77 三档 **5/5（含 same_total）逐位回 §63.2 参照**。
> - **CL-2-D 收官（2026-10-07，§82）**：**R13′**——挂起条目补股本级披露（`r_effective`/认购率/
>   `forward_err_eff`，N19：11 条中 10 条 r_eff 误差 ≤0.0739%、300176 真噪声保持挂起；**仅披露不建模**）；
>   对账产物 `r7p_divergence.json` 增 **`divergence` 字段**（首次分歧日＋当日股数/现金/NAV Δ＋n_fills 差）。
>   **R14′（N20）**：5,040 日消融 run 对 ≤0.3% 扰动放大约 **33 倍且符号可反转** ⇒ **单点终值不得作为
>   结论依据**（判定下沉到「首次分歧日＋当日分解」层）；**v77 主口径不受影响**（20 号新增**纪律五**）。
> - **CL-2-E 收官二（2026-10-07，§83–§85：R16′/R18′/R19′/R20′）**：
>   - **R16′（N21）**：CHANGELOG 三处口径冲突/陈旧就地订正（见上方 ②注/③注/开关条 N21-① 注）；
>   - **R18′**：缩股检测换**股本级判据**（`total_share`↓≥3% ∩ `adj_factor`↓ 同窗 ±10 日、比例差 ≤1%）
>     —— 全区间（1990–2026）确证 **1 条**：`000887.SZ 2007-03-30（比例 0.32665）`**入建模**
>     （`consolidations_confirmed`；三重证据 gap 0.000269）；未佐证 **512 条保留披露**（000887 标注
>     `proxy_captured`）；股改期股本减少显式标注 `share_reform_or_buyback`（R18′-e）；
>   - **R19′（Q-6=c′）**：`pex` 三级取值（L1 交易所 `pre_close` → L2 `r_eff` → L3 名义）＋ `pex_source`
>     字段（**175 L1 ＋ 1 L2**：600256.SH 无 bar）＋ **A+H/B 分母守卫**（`r_eff/r_nom < 0.85` ⇒ 降 L3
>     并标注，禁静默）；**份额仍用名义 r**（Q-4(a) 股东权利口径——两口径分离）；600480.SH 反向偏离单独登记；
>   - **R20′（完备定义，老大）**：**完备 = 除策略本身（长期演进）外，工具部分不会因工具本身导致
>     回测出现巨大问题**——N20 路径混沌属**引用纪律**（非工具缺陷）、L4 属策略长期演进（定义排除）；
>     **自我勘误 #6 同步**：§84「2010-2026 无缩股」**不可外推全区间**（000887 在 1990-2009 段）。
> - ⚠ **表述纪律（G10）**：门禁未经审查方独立验收前，**不**表述「前三层完备／D7 已闭合」。

### 新增（Added）

- **配股/缩股入链路（CL-2 第二段；图 19 号 §79）**：
  - `btf/data/corp_action_probe.py`：**本地探针 ＋ 离线清单**——扫 `adj_factor` 相邻交易日
    跳变（`|chg−1| > 0.1%`）∩ `dividend` 无对应 `ex_date`（含 **5 年回看**）；**向上＝除权类**
    （与 akshare `stock_pg_em` 快照按 `ts_code ＋ 登记日窗口` 关联补 比例/价格/上市日，
    再做**正推校验**（`chg_pred = X(1+r)/(X+r·Pr)` vs 实测 `chg`，容差 0.5%；
    放大因子 `amp > 5` **禁反推**——R8′/N16，19 号 §80.3）；不一致 ⇒ **挂起披露、禁造数**）；
    **向下＝缩股候选**（佐证容差 1%＋比例 ≤0.95＋同标的单次；**默认只披露不建模**——
    R9′/N17，19 号 §80.4/§80.6）。产物＝
    `btf/btf_datasets/corp_actions/corp_actions.json`（含来源哈希与统计）。
  - `CorporateAction` 扩维：`rights_ratio` / `rights_price` / `rights_ex_date` /
    `rights_listing_date` / `consolidation_ratio`——**旧五字段语义与默认值不变**。
  - 引擎**除权日原子入账**（`portfolio.apply_ex_date`）：`M = floor(N × ratio)`；
    `qty/available_qty += M`、`cash −= M×配股价`、`avg_cost` 加权
    （**禁止**送转式 `avg_cost /= 1+r`）；同日以**理论除权价** `(P0 + r·Pr)/(1+r)` 重估
    （有 bar 时被真实收盘覆盖）⇒ 除权日 NAV ≈ 不变（等价性自证见 §79.2）。
  - **审计与可观测（R5′）**：`RunResult.rights_events / consolidations /
    lockup_sell_warnings` → `assembly_notes`（run 元数据＋报告披露）：获配/缴款/现金缺口/
    获配上市日/锁定期内卖出警告/缩股代理；清单**未加载**时显式披露「未建模」。
  - **二阶默认（§79.3）**：可配股数 **floor**；现金不足 **外部增资补足** ＋
    `cash_shortfall` 审计字段（logger.warning）；**不建模锁定期**但 WARN 锁定期内卖出；
    获配份额不受整手约束。
- **`bt dataset freeze`（CL-4；S-2 数据不可变快照）**：`代码\_freeze\<anchor_date>.json`
  只读清单（`anchor_date`/`tables`（名＋行数＋日期域）/`content_hash`/`mode`/`created_at`…），
  与 RC-14 门禁 / `manifest.data_version` **同源**（BB-1 实算）；同锚复冻**幂等**、
  哈希不同**显式冲突**（不静默覆写）。风险登记见 08 号 §13.5 / 20 号纪律四。
- **`bt optimize --allow-short`（CL-1）**：样本 `< 250 交易日` **默认阻断**（退出码 **3**，
  不打印排序结论）；显式放行把 `short_period_override` 写入产物（禁「绕过即静默」）。
- **退市清算口径开关（CL-3）**：`run.delisted_settlement = carry|writeoff`（CLI
  `--delisted-settlement`；默认 `carry` 数值零回归；`writeoff` 区间末按 0 核销）。

### 修改 / 订正（Changed / Fixed）

- **`ConfigError` pickle 往返崩坏（N11，P2）**：实现 `__reduce__` ⇒ 进程池
  （`bt optimize` 8 进程）错误消息不再「1 处 ⇒ N 处」假计数、不再逐字符；
  构造签名 / `__str__` 格式 / 抛点数均未动。
- **`BTFTOOL_` 前缀纪律（N7 复发一次，自纠）**：新增的 `BTFTOOL_CORP_ACTION_DIR` /
  `BTFTOOL_FREEZE_DIR` **不用** `BTF_` 前缀（后者会被配置层当覆盖键注入 ⇒ 全平台校验崩）。
- 新增披露纪律（20 号纪律四）：数据冻结有效边界 / 配股缩股未建模保留 / 退市清算口径标注。
- `examples/README.md` 补 editable（PEP 660）下须设 `PYTHONPATH` 的说明（N15）。

### 验证（本批实测）

- `bt check` **10/10**；非 L5 全量 **全绿**（含新增 CL-2 第二段用例）；
  基线（AA-3）逐文件留痕刷新。
- **真实数据 A/B（R7′）**：600030.SH 2022 配股区间——清单 ON vs OFF ⇒
  终值 **+26,826.00 元（+3.47%）**、持仓 34,000 → 39,100 股、缴款 73,593.00 元
  （获配 5,100 股 × 14.43），除权日 P0 25.70 → Pex 24.23；
  未命中标的（000001.SZ）⇒ **逐位一致**（真·零回归）。
- **R7′ 全量重跑已完成（2026-10-07；见 18 号 §九·Y）**：§78.3 的 **7 个命中 run 全跨度重跑**
  （口径对齐 preRC ＋ 清单 ON/OFF 两路）——
  · **未命中 4 个 ⇒ `metrics_digest` 逐位相同**（自 2026-10-01 起全部批次对未建模路径**零回归**）
    ——（N21-② 注：此为 **86 条时代**的对账；R8′ 覆盖 165 条后 **7/7 全部命中**，见 CL-2-C 块）；
  · **命中 3 个**：差异**全部**来自配股/缩股建模（**OFF 路 3/3 逐位回到旧值**、5,040 日快照零不一致）；
    除权日当日 **ΔNAV 上修** 且可手算逐位（603269：+6,903.25；600595：+1,822.50 ＝ 450×(11.37−7.32)）；
    终值差为**路径分叉**（周频再平衡策略 ⇒ 判据 B″ 不适用，修订建议见 §九·Y ③）。
  · **v77 三档口径（EE-1）本身未变**：零摩擦 0.071938 / 交付 0.060720 / 压力（0.3%）0.042819
    —— 与冻结参照逐位/容差内一致；**当时唯一漂移源＝代理缩股 `000011.SZ 2023-06-01`**
    （未被公告确证；**N21-③ 注：R9′ 缩股默认 off 后该漂移已消除**，三档逐位回参照）。
- **缩股建模开关（R6′ → §80.6 裁决终版）**：代理缩股**默认只披露、不建模**（N17 强制；
  `BTFTOOL_CORP_ACTIONS_CONSOLIDATIONS=on` 显式开启）；披露文案随开关变化。
  （R7′ 时「默认仍建模、建议待裁决」的表述已被 §80.6 取代——N21-① 订正。）

## [1.1.0] — 2026-09-30

**发布主题：CLI 正面收编（文档写了很久的 `bt check` 真成了命令）—— CLI 审查报告批次**

> 依据：**《CLI 审查报告-回测平台-20260930》**（赤潮）+ 老大令"按此文档修改"；
> **边界**：不改引擎/策略/数据/回测语义，改动面纯 CLI（新命令 4 条 + dataset 动作 2 个 + `--version` 1 个）；
> 核心包 diff 仅入口层（`btf/cli/*`、`btf/app/*`、包根 docstring、`_version.py`）。

### 新增（Added）——命令族 7 → 11

- **`bt check`（报告 P0）**：九项架构门禁**收编为子命令**
  （`cli._cmd_check` → `app.run_gate_check` → `tools/check.py`）。**判定逻辑不复制**：
  `bt check` ≡ `python tools/check.py`（同脚本、同退出码 0/1 原样透传）。治的病：
  CHANGELOG/19 号/记忆长期写 `bt check` 而它**不是命令**（"文档与 CLI 脱节"）；
  设计取舍：**门禁不收参数**（口径唯一优先于开关便利）。
- **`bt --version`（报告 P1）**：输出 `btf <版本>`；版本取 `btf._version` 单源
  （`pyproject` 走 `dynamic`+`attr`，未安装亦生效）。
- **`bt cold-backup`（报告 P2）**：跨版本源码冷备收编（→ `tools/cold_backup.py`）；
  `--reason/--out/--verify` 直通，`--verify` 与新建互斥；未给 `--reason` 时**不传**该参
  （保留脚本默认值——避免 CLI 与脚本两套默认）。
- **`bt runs [--latest N]` / `bt show --run <id>`（报告 P2）**：产物**只读**查询
  （经 `runtime.make_store`，入口层不直连 experiment）。`runs` 一行给
  run_id/状态/目录时间/5 个关键指标；`show` 给 manifest 摘要（期间/数据指纹/规则版本/
  配置哈希/**重算锚**/契约/代码版本）+ 指标全精度。两条纪律写进实现：
  ① 坏 manifest **不静默**（行照列 + `status=?` + `[warn]` 写明原因）；
  ② `show` **不重算**（重算属 `bt verify`），FAILED run 仍可看（审计价值）仅 stderr 告警。
- **`bt dataset verify|refcalc`（报告 P3）**：`verify`＝与主库对账（不写盘）；
  `refcalc`＝**只读案例内嵌数据**重算断言（`build_golden.py --refcalc`，**不读主库**）
  ——"黄金集自洽"与"主库一致"自此可分头证；动作走 `choices` 白名单
  （拼错动作＝参数错误，不再静默退化成构建）。
- **入口层去重**：`app._run_tool_script` 收拢子进程委托（`build_dataset` 改写 + 新 3 处复用）；
  `cli._RUN_METRIC_KEYS` 收拢 `run/runs/show` 的指标行（原为 `_cmd_run` 内联元组——
  新命令若各写一份即"同一摘要三个口径"）。

### 变更（Changed）

- **探针归档（报告 P3）**：5 个一次性探针
  `tools/{probe_layout,probe_sort_equiv,probe_sorted,profile_b1,profile_b1_breakdown}.py`
  → **`tools/probes/`**（核过：**不被任何代码 import**；`benchmarks/README.md` 引用同步）。
  `tools/` 只留常驻工具；`tools/README.md` 重写为**常驻工具 vs 探针**的真实清单
  （原文只列 3 个工具，与目录 21 个文件不符）。
- **机检口径标注（报告 P3）**：`tools/check.py` 用法加 `bt check` 同源入口；
  7 个机检脚本 docstring **逐脚本核对**后标注——4 个写"由 `bt check` 第 N/9 项编排"，
  `check_plugin_boundary.py` / `check_rules_four_way.py` 写"**不在**九项内"
  （不统一贴同一句话：并入常跑门禁会让"基线漂移"被自动刷新掩盖）。
- **帮助文本收口（报告 P1-2）**：`bt test` 明写与 `bt check` 的分工（`--layer` 默认 `l1`
  **保持不变**，仅帮助显式提示全量要 `all`——不改行为，避免自动化误变口径）；
  `btf/cli/__init__.py`、`btf/__init__.py` 命令计数 7 → 11。
- **`btf/_version.py` → `1.1.0`**（新增命令＝向后兼容的功能增量，语义化版本 MINOR；
  `pyproject` dynamic 同步，无需改）。

### 验证（本批实测）

- **`bt check`：9/9 通过**（新子命令自身跑；第 5 项实测打印 `btf 1.1.0`）——含 ruff /
  import-linter **新 10「入口层只经门面编排」KEPT**（cli → `btf._version` 属取版本单源，
  不新增门面外业务边）/ 冒烟 10 / 依赖预算 8/8 / domain 白名单 / 报告渲染 / 数据不变量 /
  IO 单一入口。
- **`tests/unit/test_cli_commands.py`：29 passed**（14 → 29，+15 用例：版本单源、
  check/cold-backup **转发目标与退出码透传**、runs/show 只读查询、坏 manifest 可见性、
  dataset 动作白名单、refcalc 转发）。
- **l1 层：379 passed, 511 deselected**；受影响文件合跑 **58 passed**
  （cli 三件 + `test_bb_cli_batch` + `test_baseline_ledger` + `test_api_facade` + `test_cli_benchmark_e2e`）。
- **真产物手工冒烟**（均为改造后当场实测）：
  `bt --version` → `btf 1.1.0`；`bt runs --latest 3` → 3 行（`20260927_163148_7ecdb4` 等）；
  `bt show --run 20260927_163148_7ecdb4` → 期间/指纹/重算锚/指标齐全；
  `bt dataset refcalc --cases all` → **16/16 ok**（不读主库的独立复算）；
  `bt cold-backup --verify`（`备份/20260929-2153-btf-1.0.0-cold` / `备份/20260930-1509-btf-1.1.0-cold`）
  → 逐文件 sha256 一致。
- **基线刷新（AA-3，两次）**：第一次核心 3 文件
  （`btf/__init__.py` `ce861b41→7ba1f8d0`、`btf/cli/__init__.py` `12d0775a→7c9d7f11`、
  `btf/cli/main.py` `63653ddd→4bd19df6`）；第二次核心 1 文件（`btf/cli/main.py`
  `4bd19df6→461d6798`，`bt runs` 指标格式改 `%g` 后随最终态刷新）；
  两次依据均留痕于 `tools/.plugin_baseline_history.jsonl`。
- **全量 pytest（本批补跑）**：`python -m pytest`（**890 collected**）→ **1 failed, 889 passed in 652.10s**；
  唯一失败 `test_b4_grid_search_budget` = **并发负载诱导**（全量期间并行跑了 `bt check` / `dataset refcalc`；
  **孤立复跑 1 passed**、外推 1686s < 预算 1800s、倍率 **1.07x**）⇒ 非代码缺陷；**老大裁决「视为通过」**（2026-09-30，以孤立复跑为准）；B4 余量仅 ~7% 的机器态观察（OBS-4）保留为技术备注（19 号 §59.3）。
- **文档 1–17 + README 计数同步（本批完成）**：版本行统一 `1.1.0`；**890** 测试 / **11** 命令；
  冷备引用补 `备份/20260930-1509-btf-1.1.0-cold`；历史留痕保留（定版日判据 / 时间线行不动——存真原则）。

## [1.0.0] — 2026-09-29

**发布主题：btf 工具 **1.0 定版**（可自证 / 可自检 / 可自退）—— FF-3 定版批次**

> 依据：**老大令「审查通过，定版 V1.0」**（2026-09-29 21:31）+ 19 号 **§56.6 FF-3 改动清单**（赤潮全仓独立扫描）；
> 执行留痕见该文 **§57**。**边界**：本文的"1.0"只对**工具**成立（可自证/自检/自退），**研究体系恒演进、无 1.0 概念**（16 号）。

### 变更（Changed）——定版动作

- **版本定版**：`btf/_version.py` → **`"1.0.0"`**（单一真源；`pyproject` 走 `dynamic` + `attr`，未安装亦生效）；
  实测 `import btf` → `1.0.0`；真入口 run 的 `manifest.code_version.package_version` = **`btf==1.0.0`**
  （防 **NOTE-4** 类"版本声明与产物不符"复发；`run_id 20260929_215213_562fd0`）。
- **两条写死版本前缀的测试改形制断言**（bump 后必红，赤潮扫描发现）：
  - `tests/test_smoke.py::test_import_and_version`：`startswith("0.5")` → **`re.fullmatch(r"\d+\.\d+\.\d+", …)`**；
  - `tests/integration/test_api_facade.py::test_import_btf_is_light`：子进程 code 串内同改（**不再写死任何前缀**，v2.0 亦不复发）。
- **文档收口（1–17）**：版本行统一 `1.0.0`；计数（**876** 测试 / `bt check` **9/9** / 契约 **10**）与基准
  （**B1 8.86s · B2 16.95s · B3 43.3s · B4 1670s · LIQ 4.90s**，隔离单跑）全量同步；
  **删除已关闭项与过时表述**（R4 剩余 / EX-4 卡口 / 0.X 托管口径 / 首版错误数字）——只保留最新内容。
- **文档 18 重建**：时间线总览表（**1–22 行**：阶段 0 / PoC-1–3 + M1–M3 / v0.2 … 0.5.16 / **1.0.0 定版**）；
  批次段**按时间正序重排** + 标题统一 `### <版本> 交付：<主题>（<日期>）` + 表列统一 `| # | 项 | 落地与实测证据 |`；
  新增 **v1.0.0 交付段**；§八·B 删除与订正总表 **+12 行**（27–38）；§八·C 收口更新为 1.0.0 态。
- **FF-1 留痕（P2-NEW-11 复核）**：§28.4 台账 #3 / §28.5 结论行 / §38.7 三区清单 已更正为
  **+43.33pp / IR 0.112 / P3 0.640 / P2 −8.60pp**；§51.6（历史审查段）保留原数字 + **勘误标注**（存真原则）；
  本轮**逐处复核通过**（19 号 §57.1）。
- **入册两条披露（赤潮 §56.2.4 增量观察）**：① 修正后 **P1 超额符号由负转正**（−26.43% → **+2.98%**）；
  ② **P2 在 `top_k` 5↔10 上符号翻转**（−8.60% / **+2.58%**）⇒「参数不稳健」的证据**比首版更强**。
- **登记（环境诱导）**：全量 pytest 在 WorkBuddy `sitecustomize` **safe-delete 守卫**下会出现
  `tests/integration/test_architecture_guard.py` 链式 4 失败（守卫拦 `unlink` ⇒ 违例文件删不掉）；
  **逐例独立单跑 4/4 全过、生产目录无残留** ⇒ 判**环境诱导**（非代码缺陷），同 §56.1。

### 定版日动作（判据 6）

- **跨版本源码冷备**：`python tools/cold_backup.py --reason "btf 1.0.0 定版…"`（**定版快照**，含本轮全部改动）；
  `--verify` 逐文件 sha256 一致 ⇒ **可回退**能力就位。

### 实测摘要（可复核，按铁律新 12）

```
$ ruff check .                          → All checks passed!
$ python -m pytest -q                   → 890 collected；全量 1 failed, 889 passed
                                          （唯一失败 = B4 预算·并发负载诱导；孤立复跑 1 passed，**裁决「视为通过」**，19 号 §59.3）
$ python tools/check.py                 → bt check: 9/9 通过
$ lint-imports                          → Contracts: 10 kept, 0 broken
$ python tools/check_data_quality.py    → PASS（正样本 + ①–⑦ 双向）
$ python tools/check_io_boundary.py     → [ok]（80 文件；仅 core + parquet_reader 触磁盘）
$ python -c "import btf; print(btf.__version__)"          → 1.1.0
$ manifest.code_version.package_version                   → btf==1.1.0
  （真入口短区间 run 20260930_153925_a66f9e；NOTE-4 防复发生效）
$ python tools/cold_backup.py --verify 备份/20260930-1509-btf-1.1.0-cold
                                        → 213 文件逐文件 sha256 一致
版本 1.0.0 → 1.1.0
```

### 余项（不阻塞定版）

- **私有托管 push**（判据 7 落地动作，老大）；数据抽样对账（需第二数据源）；数据治理 **OBS-7/8**；稳健性继续迭代（业务恒演进）。

## [0.5.16] — 2026-09-29

**发布主题：批 11 = 轮次十一处置 —— EE-3（基准端点缺陷 P1-NEW-9 定位+修正+回归）+ P3-NEW-6（档位容差可证伪化）**

> 依据：19 号 **§54 轮次十一**（**EE-1 ❌ 不通过 → P1-NEW-9**；**EE-2 ✅ 真交付 → P3-NEW-6** + 观察 5 项 + NOTE-4）；
> 执行留痕见该文 **§55**。**老大令：根据最新审查结果修正。** 性质：**证据/披露修正**（不改策略语义）。

### 修复（Fixed）——EE-3：**P1-NEW-9** 基准端点被静默截断

- **缺陷**：`tools/run_v77_robustness.py::_bench_series` 用 `start <= str(day) <= end`
  做**字典序比较**——`day` 来自 parquet（紧凑 `"20260923"`）、`start/end` 为 `"2026-09-23"`
  （连字符）；第 5 字符 `'0'(0x30) > '-'(0x2D)` ⇒ **`end` 所在年份的行被整体过滤** ⇒
  基准终点静默截到**上一年年末**（`2025-12-31`）而策略净值仍为完整区间 ⇒ **两侧端点不一致**。
- **症状**：① EE-1 对照"新口径"三格误报 `基准 +19.09% / 超额 +4.30% / IR −0.0365`
  （`+19.09%` 精确等于 `20230103→20251231` 的基准收益）；② **§50.5 稳健性矩阵 10 格全部受影响**
  （P1 基准由实值 **−13.21%** 被错算为 `+16.19%`）。
- **修复**：① 新增 `_ymd()` 规范化，**日期比较一律用紧凑式**；② `_excess_ir` 返回
  **四端点**（`strat_first/last`、`bench_first/last`），`run_cell` 逐格落盘 `aligned`；
  ③ `main` 对未对齐格打印 ⚠ 并写 `endpoint_misaligned`；④ 回归
  **`tests/unit/test_robustness_bench.py`（6 例）**——连字符≡紧凑 / **终点年份必被包含** /
  端点齐备 / 端点不一致可见 / **变异测试**（打残 `_ymd` 必红）。
- **验证**：修正后重跑 `run_id 20260929_203022_562fd0`（btf 0.5.16，端点 `aligned=True`）——
  **基准 `0.161882` / 超额 `0.071938` / IR `0.050426`**，与赤潮独立复算**逐位一致**（容差 1e-4）。
- **更正**：19 号 §50.5 / §53.1 / 时间线 #39 与
  `文档/市场研究/v7.7-多区间稳健性验证-20260929.md`（重写为 **v2**）同步；
  首版产物 `…-20260929-1436.json` 保留为**缺陷留痕**（其基准列不可用）。
- **矩阵重跑（修正后）**：P1 **+2.98%** / P2 **−8.60%** / P3 **+24.87%（IR 0.640）** /
  P4 **−0.76%** / **ALL +43.33%（IR 0.112）**——**方向性结论不变**
  （区间依赖 + 参数不稳健 + IR 远低于稳健门槛）。

### 修复（Fixed）——P3-NEW-6：档位容差由"细不可证伪"→**可区分**

- 原单测取 **+5.00%**（落在 `_PCT_TOL` 之内）⇒ 有无 1 档容差都不报（**弱断言**）；
  "恰在上界"的 +5.556% 因**浮点边界**（差 1 ULP）误报。
- **实现侧**：`_check_cc2` 比较加 **`_PCT_EPS = 1e-9`** 浮点松弛（语义：**恰在上界 ⇒ 未越界**）。
- **测试侧**：新增 `test_low_price_tick_at_upper_bound_not_reported`（1.80→1.90 ⇒ **不报**）
  ⇒ 该分支**可区分**（无容差必报）；可证伪边界写入测试 docstring。
- **变异测试（两路必红）**：`_TICK = 0.0` ⇒ exit 1；`_PCT_EPS = 0.0` ⇒ exit 1（还原后 0）。

### 登记（Registered）

- **OBS-6**：`strict=true` 只可读作"**CC-2 已标定**"——全市场十年 CC-3/4/5 仍有真实 findings
  ⇒ 整份质检**不可开 strict**（数据治理议题）。
- **OBS-7**：数据侧真实异常（**工具正确工作的证据**）：复权因子下降 **496** 行 / 除权缺因子 **12** 行 /
  停牌日有行情 **10** 行 / 收盘越涨跌停价 **6** 行。
- **OBS-8**：子口径④豁免量级 **31,145 行**（十年全市场）⇒ 与"数据完整性"合并审视。
- **NOTE-4**：版本声明与产物一致性⇒ **先定版再重跑**（本次产物记录 `btf==0.5.16`）；纪律入册。

### 实测摘要（可复核，按铁律新 12）

```
$ ruff check .                          → All checks passed!
$ python -m pytest -q                   → 876 passed（exit 0，100%；+7）
$ python tools/check.py                 → bt check: 9/9 通过
$ lint-imports                          → Contracts: 10 kept, 0 broken
$ python tools/check_data_quality.py    → PASS（正样本 + ①–⑦）
$ python tools/run_v77_robustness.py    → 10 格 / 0 失败；端点全 aligned=True
$ tools/check_plugin_boundary.py --update --reason "批 11（v0.5.16）…"
   → 核心基线刷新（72 文件）；1 文件留痕：btf/data/quality.py 346075aa → 362dd2d5
版本 0.5.15 → 0.5.16
```

### 未处置（登记，不属本批范围）

- **OBS-7 / OBS-8**：数据侧真实异常与缺口日 —— 归**数据治理议题**（本批只登记）。

## [0.5.15] — 2026-09-29

**发布主题：批 10 = EE-1..EE-2（裁决八派单）—— Z-6 新旧对照 + OBS-3 口径标定（数据不变量校验"暗角补全"）**

> 依据：19 号 **§52.3**（裁决八派单）；承 §51.5 问题二/问题三。执行留痕见该文 **§53**。
> **EE-1** 归属业务侧（执行方提供 CLI/产物支持）；**EE-2** 归属执行方、**1.0 前应完成**（不新增门槛数）。

### 修复（Fixed）——EE-2：CC-2 涨跌幅校验**口径标定**（OBS-3 收官）

**问题**：批 9 接线 ST 5% 后暴露"边界未标定"——真实主库十年仍有 **52~1024 行** 越界检出，
致 `data.quality.strict=true` 在真实长区间不可用。

**四轮归因 + 规则溯源（引交易所规则 + 生效日期，全部可复核）**，落为 **6 条子口径**：

| # | 子口径 | 依据（可核） | 效果 |
|---|---|---|---|
| 1 | **ST 5% 时点化**：主板 ST 5% 仅适用 **< 2026-07-06**；其后与普通股一致（10%）；非主板维持 20%/30% | 沪深《交易规则（2026 年修订）》**2026-04-24 发布 / 2026-07-06 施行**；证监会上海监管局 / 证券时报公告 | 消除 2026-07/08/09 的 ST 假阳性 |
| 2 | **退市整理期**：窗口 = 摘牌日前 **15 个交易日**（`≥2021-01-01`；此前 30）；窗口内上限 = 板块幅度；**首日不设涨跌幅**（豁免） | 深交所《交易规则》第 4.5.6 条 / 交易所投教问答；2020-12-31 退市新规由 30 → 15 | 消除整理期残余（含首日 −80% 类） |
| 3 | **价格档位容差**：`tol = max(0.5%, 1 档/pre_close)`（`_TICK=0.01` 元） | 涨停价 = 前收×(1±幅度) **四舍五入到分** ⇒ 低价股实际可涨略超名义上限（1.80 元股 = 0.56%） | 消除 5.56% 类轻微越界（7,114 行受影响） |
| 4 | **前一交易日无行情 ⇒ 不判**（不可比） | 原则性口径：覆盖停牌/复牌、新挂牌、数据缺口；比依赖 `suspend_d` 记录更稳健 | 31,145 行豁免（含 NEEQ 长期停牌） |
| 5 | **`*.BJ` 段整体口径外（明示豁免）** | 新三板机制多样（基础层集合竞价 ±50% / 做市·协议转让无限制）+ 北交所开市首日不限 + NEEQ `pre_close` 接续异常；**主库缺层级/交易方式/停牌标记字段** ⇒ 工具侧无法标定。**降级说明**：该段涨跌幅真实性不在 CC-2 覆盖内（待数据源补字段后收窄） | 消除 1,977 + 6 行残余（残余 2005→824→219→155→64→**0**） |
| 6 | **IPO 锚点 fallback**：`list_date` 缺失 ⇒ 以**首个行情日**为锚（窗口同 7 交易日） | 注册制上市前 5 交易日无涨跌幅；样例 688826.SH@20260818 首日 +516%（`list_date` 缺失致豁免未触发） | 22,452 行受益 |

**同时修一处自引入缺陷**：IPO 锚点分支曾把"`list_date` 存在但早于窗口起点"（老股）也送入 fallback
⇒ 老股被整体豁免 7 天（正是原守卫所防）；已改为**老股绝不豁免**（回归守卫：`test_ipo_anchor_window_expires`）。

**披露（铁律新 16）**：`data_quality_report.json` 新增 `extra.clauses`（6 条子口径 + 生效日期 +
豁免计数 + **降级说明**）——`st_source` 的等价口径标识；计数含
`exempt_delisting_first_rows` / `exempt_missing_prev_rows` / `exempt_neeq_period_rows` /
`exempt_ipo_anchor_fallback_rows` / `tick_tolerance_rows`（全部取真值）。

**实测（全市场十年，5819 标的 / 1080 万行）**：CC-2 **`ok=True`、findings=0**（标定前 2,005 行）
⇒ **CC-2 口径已标定、不再产生未标定越界**（原"暗角"消除）。
> ⚠ **精确边界（轮次十一 §54.4 观察 #3 采纳）**：本批**只标定了 CC-2**——全市场十年
> **CC-3（1）/ CC-4（2）/ CC-5（1）仍有真实 findings ⇒ `ok=False`** ⇒ **不等于"整份质检可开
> `strict`"**；启用前须逐类定性（真异常 vs 口径缺口），归**数据治理议题（OBS-6）**。

### 新增（Added）

- `tests/unit/test_data_quality_ee2.py`（**13 例**）：六条子口径**双向**断言（不误报 + 必报）
  + 时点分支（2026-07-06 前后）+ 档位容差（低价/高价对照）+ 前日无行情 + BJ 段 + IPO 锚点窗口有界。
- **质检机检第 ⑦ 项**（`tools/check_data_quality.py`）：**退市整理期双向对照**——临时造窗口后，
  首日 −80% **必须不报**、非首日 −60% **必须报**（任一侧不成立即 exit 1）。

### 实测摘要（可复核，按铁律新 12）

```
$ ruff check .                          → All checks passed!
$ python -m pytest -q                   → 869 passed（+14）
$ python tools/check.py                 → bt check: 9/9 通过
$ python tools/check_data_quality.py    → PASS（正样本 + ①–⑦ 负向对照，含整理期双向）
$ python tools/check_rules_four_way.py  → PASS（数值四方 + Z-6 语义锚点）
$ lint-imports                          → Contracts: 10 kept, 0 broken
【变异测试】打残 ST 时点分支 → 对应单测 exit 1；打残整理期首日豁免 → 机检 exit 1（还原后双绿）
【全市场十年】CC-2 findings 0（标定前 2,005 行；归因链 2005→824→219→155→64→0）
版本 0.5.14 → 0.5.15
```

### EE-1（业务侧）：Z-6 新旧对照（执行方提供产物）

同区间（2023-01-01~2026-09-23）/ 同基准（000300.SH）/ 同参数（`top_k=10`）重跑，真入口 `persist=True`：

| 指标 | 旧（§23.2，**Z-6 前**） | 新（**Z-6 口径**） |
|---|---|---|
| 总收益 | +23.62% | **+23.38%** |
| 年化 / Sharpe / 最大回撤 | 6.10% / 0.650 / −12.77% | **6.04% / 0.6446 / −12.96%** |
| 成交笔数 | 447 | **441** |
| 基准区间收益 | +16.19% | ~~+19.09%~~ ⇒ **+16.19%（勘误，见下）** |
| 超额 / IR | +7.44% / 0.0548 | ~~+4.30% / −0.0365~~ ⇒ **+7.19% / 0.0504（勘误，见下）** |

> ### ⚠ **勘误（轮次十一 §54.3 → 批 11 = EE-3 修正，v0.5.16；19 号 §55.1）**
> 上表"新（Z-6 口径）"的**基准 / 超额 / IR 三格不成立**：`+19.09% / +4.30% / −0.0365` 系
> `tools/run_v77_robustness.py::_bench_series` 的**日期比较未规范化**（紧凑 `20260923` vs
> 连字符 `2026-09-23` 的字典序）导致**基准终点被静默截到 `2025-12-31`**（**P1-NEW-9**）。
> **正确值（引擎 `metrics.json` 与赤潮独立复算「双路径」逐位一致）**：
> **基准 +16.19% / 超额 +7.19% / IR 0.0504**（`run_id 20260929_203022_562fd0`，端点 `aligned=True`）。
> ⇒ **"IR 转负 / 旧结论不再成立"不成立**；正确判定：**Z-6 净影响极小（超额 −0.25pp / IR −0.0044）、
> IR 仍为正**；但**性质不变**（IR≈0.05 ⇒ "v7.7 有效"仍站不住）。修复与回归见 **v0.5.16**。

⇒ **两点结论**：① **Z-6 对策略自身指标影响极小**（−0.24pp 收益 / −6 笔成交 / 超额 −0.25pp / IR −0.0044）；
② **旧数并未"失效"，仅微降**（+7.44%/0.0548 → +7.19%/0.0504）；**"v7.7 有效"依旧不成立**
（`IR≈0.05` ⇒ 超额波动 ≈ 超额 20 倍——与旧口径**同结论、理由不同**）。

## [0.5.14] — 2026-09-29

**发布主题：关闭项清零 —— Z-6/X-1 入闸确认期（规则源澄清 + 策略对齐）+ Y-3 技能注册
+ 冷备机制 + 托管准备 + v7.7 多区间稳健性首轮**

> 依据：19 号 §26.5 / §22.6（Z-6、X-1）· §20.7-5（Y-3）· §37.4.2 / §38.3⑥ / §39.3（冷备、托管）·
> §23.2 / §38.7.3（多区间稳健性）。执行留痕见该文 **§50**。**老大令：完成所有关闭项。**

### 变更（Changed）——Z-6 / X-1：`L0-LIQ` 入闸确认期落地（**策略语义变更**）

- **规则源先澄清**（`赤潮/rules/single-source.md` L0-LIQ 行 + `AGENTS-template.md`）：
  「原始 CRISIS 解除后须**连续 3 个交易日**「非 CRISIS 且非 WATCH」方进入 RECOVERY；
  **确认期内（含被 CRISIS/WATCH 打断后重新计时）状态归属 = CRISIS（仓位 0、禁止新增风险）**」
  —— 治 Y-1「确认期状态归属未定义」的歧义（19 号 §26.5）。
- **btf 对齐**（`btf/data/liq.py`）：状态机由"CRISIS 次日即 RECOVERY"改为
  **单步递推两段窗口**（记忆 = `phase` / `phase_days`）：
  | 原始判定 `raw` | 机器相位 | 最终状态 `status` |
  |---|---|---|
  | CRISIS | → CONFIRM:0 | **CRISIS** |
  | WATCH ∧ phase=IDLE | IDLE | WATCH（普通） |
  | WATCH ∧ phase∈{CONFIRM,RECOVERY} | → CONFIRM:0 | **CRISIS**（打断，重新计时） |
  | NORMAL ∧ phase=CONFIRM ∧ days+1 < 3 | CONFIRM:days+1 | **CRISIS（确认期，0 成）** |
  | NORMAL ∧ phase=CONFIRM ∧ days+1 ≥ 3 | → RECOVERY:0 | RECOVERY（第 3 个平静日入闸） |
  | NORMAL ∧ phase=RECOVERY ∧ days+1 < 3 | RECOVERY:days+1 | RECOVERY（≤1 成） |
  | NORMAL ∧ phase=RECOVERY ∧ days+1 ≥ 3 | → IDLE:0 | NORMAL |
  ⇒ 序列 `CRISIS → CRISIS×2（确认期）→ RECOVERY×3 → NORMAL`，**仓位上限单调恢复**
  （0 → 1 成 → 5 成）；**危机后不再直接回 5 成上限**（19 号 §21.3 的裁决点）。
- **API**：`state_of(..., prev=<前一日 LiqState>)`（原 `prev_statuses` 历史序列 →
  单步递推，O(1)）；`LiqState` 新增 `raw`（原始判定）/ `phase` / `phase_days`（机器记忆）
  ——**双字段披露**：确认期内 `raw=NORMAL/WATCH` 而 `status=CRISIS`，可核、不可混淆。
- **实测（904 日窗口）**：`NORMAL 845 | CRISIS 24 | RECOVERY 21 | WATCH 14`；
  **确认期日 15**；RECOVERY 段 7 / 最长 3 日；平均仓位上限 **47.28%**
  （X-1 修复后为 48.24%，修复前 33.90% —— 确认期按 0 成的保守化 −0.96pp）。
- **四处守卫同步更新**：四方机检（`tools/check_rules_four_way.py`）新增 Z-6 语义锚点
  （规则源须写明"确认期归属 = CRISIS"；btf 须有 `days + 1 < confirm_days` 与 `phase_days`；
  并保留 X-1 自我维持回归守卫）；系统级分布断言新增**结构性**守卫（存在确认期日 +
  每个 RECOVERY 段前恰有 ≥3 日 CRISIS）；单测序列推进（含 WATCH 打断、久远危机不误触发）；
  fixture 级变异样本（`LIQ_PY_NO_CONFIRM` / `LIQ_PY_CONFIRM_5` 必须被抓出）。

### 新增（Added）

- **`tools/cold_backup.py`（跨版本源码冷备）**：一条命令产出可独立校验的冷备包
  （`btf-src/` + `MANIFEST.json` + `SHA256SUMS.txt` + `COLD_BACKUP.md`），
  `--verify <目录>` 逐文件复算 sha256；**fail-closed**（不覆盖、自校验失败即非零）；
  配套 `tests/unit/test_cold_backup.py` **7 例**（含变异测试：篡改/缺失必被检出）。
- **`tools/run_v77_robustness.py`（多区间稳健性矩阵）**：5 区间 × 2 参数 × 双基准，
  真入口 `persist=True` 逐格落盘 + 显式超额/IR（日频 `mean/std×√252`），产物 JSON 可复核。
- **`btf/.gitignore`**：v1.0 私有托管准备（数据/产物/缓存/草稿不入库；
  **插件基线留痕入库**——它是非 git 期"核心 diff 为零"的证据链）。

### 实测摘要（可复核，按铁律新 12）

```
$ ruff check .                          → All checks passed!
$ python tools/check_rules_four_way.py  → PASS（数值四方 + 状态机语义锚点，含 Z-6）
$ python -m pytest tests/unit tests/integration tests/system tests/regression -q
                                        → 全绿（exit 0，100%）
$ python -m pytest tests/perf/test_liq_precompute.py -q -s
                                        → LIQ 十年预计算 4.42s（软目标 5s 内；2430 日）
$ tools/run_v77_robustness.py           → 10 格完成 / 0 失败（5 区间 × top_k{10,5}）
   全区间 2016-01~2026-09：+73.54%（HS300 +33.46%）| 超额 +40.08pp | **IR 0.094**
   P3 熊市震荡（2022-2024）：+4.88% | 超额 +35.11pp | IR **1.508**
   P2 结构牛（2019-2021）：+57.77% | 超额 **−17.72pp** | IR −0.632
版本 0.5.13 → 0.5.14
```

### 关闭项状态（截至本版）

| 项 | 结果 |
|---|---|
| **Z-6 / X-1**（规则源澄清 + btf 入闸对齐） | ✅ **关闭**（规则源已写明；btf 已对齐；四处守卫 + 变异样本） |
| **Y-3**（`btf-code-audit` 技能注册） | ✅ **关闭**（注册到 `赤潮/.agents/skills/`（平台位）+ `D:\量化策略\.codebuddy\skills\`；frontmatter YAML 解析通过） |
| **跨版本源码冷备** | ✅ **机制落地并已实跑**（`tools/cold_backup.py`；v0.5.14 冷备 + 自校验通过） |
| **v1.0 私有托管** | ✅ **准备就绪**（`.gitignore` + 定版日三步清单）；**执行**按裁决五-1 定于 v1.0 定版日 |
| **多区间稳健性** | ◐ **首轮证据已产出**（10 格 × 双基准，见上）；结论"区间依赖 + 参数不稳健" ⇒ 按 §38.7.3 作**体系恒演进项**持续 |

## [0.5.13] — 2026-09-29

**发布主题：EX-4 完全体 —— IO 单一入口（"只有 `data.core` 触 IO"），R4 剩余清零**

> 依据：19 号 §9.2（EX-4 原始条文）/ §47.4 余项 ②（"**EX-4 完全体**：需给 `core` 增通用
> 访问器 + 多模块迁移 + 性能复验"）；执行留痕见该文 **§49**。**老大令：开工 EX-4 完全体。**

### 变更（Changed）

- **`data` 域七模块的 20 处直连 IO 全部收拢到 `core`**（原各自 `pq.read_table` /
  `from btf.data import parquet_reader as pr`）：
  | 模块 | 迁移前 | 迁移后（经 `YearTableStore`） |
  |---|---|---|
  | `data/version.py` | `pq.ParquetFile` footer + `pq.read_schema` + `pq.read_table` + 自建布局解析 | `file_metas` / `file_stems` / `schema_names` / `read_file` |
  | `data/state.py` | 7 处 `pq.read_table`（stk_limit/suspend_d/namechange/stock_basic/daily/etf_limit/fund_daily） | `read_file(table, year=…)` / `file_stems` |
  | `data/quality.py` | 5 处 `pq.read_table`（stock_basic/trade_cal/dividend/suspend_d） | `read_file` |
  | `data/feed.py` | 6 处 `parquet_reader.{peek_columns,read_full,read_codes,iter_day_slices}` | `core` 同名方法 |
  | `data/index_universe.py` | `pq.read_table("index_weight")` | `read_file("index_weight")` |
  | `data/liq.py` / `data/fundamentals.py` | `pr.read_range` | `_store(root).read_range` |
- **`parquet_reader` 增 4 个公共 API**（磁盘知识的唯一实现处）：`table_files` /
  `file_stems` / `read_file`（缺失 → None）/ `schema_names` / `file_metas`
  （`FileMeta` 数据类：stem / size / mtime_ns / num_rows / num_row_groups /
  行组列统计 min-max **原始值**——指纹侧按 `repr` 格式化，与 BB-1 **逐字节一致**）。
- **`core.YearTableStore` 增 9 个出口**：`read_full` / `read_range` / `peek_columns` /
  `read_codes` / `iter_day_slices` / `read_file` / `schema_names` / `file_stems` /
  `file_metas`（**零新增缓存**——语义与直呼 reader 逐位一致，无性能特征变化）。
- **缺失语义保持**：`read_file` → `None`、`schema_names` → `[]`、`file_metas` → `[]`
  （列表语义**容忍缺失**）；而**读路径严格性不削弱**（目录缺失仍 `ReaderError`，
  防静默漏读）——两者边界由 `test_core_io_surface.py` 双向锁定。
- **连带收紧（登记）**：`quality._calendar_days` 移除"非登记布局兜底"
  （`root/trade_cal/trade_cal.parquet`，无测试/无部署依据）；布局唯一真源 =
  `tables_meta`（`metadata/trade_cal.parquet`），缺失仍 **fail-closed** 显式报错。

### 新增（Added）

- **`tools/check_io_boundary.py`（`bt check` 第 9 项）**：AST 扫描 `btf/**/*.py`——
  ① `import pyarrow.parquet` 只允许出现在 `data/parquet_reader.py` 与 `data/core.py`；
  ② `from btf.data.parquet_reader import …` 只允许 `core.py`；
  ③ `pq.read_table/read_schema/ParquetFile/write_table` 调用点同样受限。
  **变异性自检**（`--self-test`）：3 例注入违例必检出 + 4 例合规样本不误报；
  另做**变异测试**：把 `state.py` 改回直连 → 机检 `exit 1`。
- **契约新 9 强化（零豁免）**：`source_modules` 由 4 个上层包扩为**整个 `btf`**，
  豁免仅剩 `btf.data.core -> btf.data.parquet_reader` 一条
  （原 3 处近端豁免随迁移删除）→ `Contracts: 10 kept, 0 broken`。
- **`tests/unit/test_core_io_surface.py`（11 例）**：语义等值（`read_range`/`read_full`/
  `read_codes`/`iter_day_slices`/`peek_columns` 与 reader **逐行等价**）+ 缺失语义
  （None / [] / metadata 布局）+ 元数据档同源 + 读路径严格性回归。

### 实测摘要（可复核，按铁律新 12）

```
$ ruff check .                          → All checks passed!
$ python -m pytest tests/unit tests/integration tests/system tests/regression -q
                                        → 全绿（exit 0，100%）
$ python -m pytest --collect-only       → 843 tests collected（+11）
$ python tools/check.py                 → bt check: 9/9 通过（新增第 9 项=IO 单一入口）
$ python tools/check_io_boundary.py     → [ok] 80 文件扫描；仅 core + parquet_reader 可触磁盘
$ python tools/check_io_boundary.py --self-test
                                        → [self-test:ok] 注入违例 3 例全检出；合规 4 例全通过
$ lint-imports                          → Contracts: 10 kept, 0 broken（新 9 = 整个 btf，1 条豁免）
$ tools/check_plugin_boundary.py --update --reason "EX-4 完全体（v0.5.13）…"
   → 核心 9 文件留痕（data/{core,feed,fundamentals,index_universe,liq,parquet_reader,quality,state,version}.py）
版本 0.5.12 → 0.5.13
```

### 性能复验（实施要求第 3 条）

- **结构层零新增缓存**：委托方法皆纯转发；原 `load`/`read_year_where` 年表缓存语义不动
  ⇒ 与迁移前**同一 IO 次数**。
- **A/B 直接实测**（`core.iter_day_slices` vs `parquet_reader.iter_day_slices`，20 标的 ×
  十年 `daily` 全量流式，交替两轮）：**core 0.458 / 0.467s vs reader 0.463s**
  ⇒ **无可测开销**（首轮 0.949s 为页缓存冷启动）。
- **基准隔离复验**：B1 **8.86s**（软 10s 内）· B2 **16.95s**（硬 20s 内，超软目标）·
  B3 十年 **43.3s**（预算 60s，余量 1.39x）· **B4 1670s**（预算 1800s，余量 **1.08x**）·
  LIQ **4.90s**（软目标内）。数字与归因入 `tests/perf/BASELINE.md` §六·B。
- **OBS-5（新登记）**：B4 **并发**其它 pytest 时测得 22.5s → 外推 1871s（0.96x）**假失败**；
  **隔离单跑** 20.0s → 1670s（1.08x）通过 ⇒ **跑 L5 前须确认无并发 `python` 进程**；
  **预算 1800s（09 §14.5 需求）不因机器态放宽**。
- **OBS-4 更新**：B4 余量 1.03x → **1.08x**（仍显著偏高，机器态；未改门槛）。

### 效果（EX-4 条款逐条对照）

| §9.2 原条款 | 落地证据 |
|---|---|
| "**全系统唯一允许'认识磁盘'的公共模块 = `data.core`**" | `pyarrow.parquet` 在 `btf/` 内仅 `core.py` + `parquet_reader.py`（后者是 core 的实现细节）；其余 78 文件零触达（机检） |
| "业务模块不直呼 `parquet_reader`" | import-linter 新 9（整个 btf，1 条豁免）+ `bt check` 第 9 项 |
| "布局解析单源" | `tables_meta` + `parquet_reader.table_files`；`version.py` 自建 `_table_files` **已删除** |
| "迁移须附语义等值验证" | `test_core_io_surface.py` 5 项逐行等价断言 |

## [0.5.12] — 2026-09-29

**发布主题：R4 剩余（第三刀 / 余项 ①）—— `feed → state` 例外边**反转**：契约新 8 达成零豁免**

> 依据：19 号 §47.4 余项 ①（"`feed → state` 例外边反转（契约新 8 唯一已知例外）"）；执行留痕见该文 **§48**。
> 性质：**依赖反转**（DIP）——不改任何对外行为，消除 data 域内最后一条豁免边。

### 变更（Changed）

- **`TushareParquetFeed` / `MixedDailyFeed` 不再 import `btf.data.state`**（原为新 8 的
  唯一豁免边）：状态面板改为**构造期注入**——
  - `TushareParquetFeed(root, *, state_provider=None)` / `MixedDailyFeed(root, *, state_provider=None)`；
  - `attach_state_provider(provider)`（幂等；`MixedDailyFeed` 透传至股票侧原型，**同一对象**不各建一份）；
  - **`BTFRuntime.build`（装配根）自动注入** `StateSynthesizer(feed.root)`——经 `BTFRuntime`
    运行的一切路径行为不变；
  - **未注入而取状态 → `RuntimeError`（显式报错，不静默降级）**：状态面板是撮合
    （涨跌停/停牌/ST/退市）与风控的**唯一可交易性依据**，缺它必须失败；报错文案给出
    可执行修复指引（`state_provider=StateSynthesizer(root)`）。
- **契约新 8 豁免行移除**：`pyproject.toml` 删去 `"btf.data.feed -> btf.data.state"`
  → `lint-imports` 仍 **10 kept, 0 broken**（新 8 现为**零豁免**：data 域六模块互不依赖，
  全由机器守卫）。
- **测试站点显式注入**（5 文件）：B2/B3 基准、`test_determinism`、奇点复跑（4 处）、
  行动等价（G9）——其中 **B3 的 `universe()` 夹具保持免注入**，恰好反证"仅状态路径需要注入"。

### 新增（Added）

- **`tests/unit/test_state_injection.py`（7 例）**：① 未注入 → `states` / `trading_states`
  **必须**抛 `RuntimeError`（能触发即非伪防线）且文案可执行；② 注入可用 + 幂等覆盖；
  ③ `MixedDailyFeed` 透传**同一对象**（不各建一份）；④ 真合成器注入后端到端可用
  （`trading_states` 返回状态）。

### 实测摘要（可复核，按铁律新 12）

```
$ ruff check .                          → All checks passed!
$ python -m pytest tests/unit tests/integration tests/system tests/regression -q
                                        → 全绿（exit 0，100%）
$ python -m pytest tests/benchmark tests/perf -q
                                        → 全绿（15 项 100%；B2/B3 注入路径复验）
$ python -m pytest --collect-only       → 832 tests collected（+7）
$ python tools/check.py                 → bt check: 8/8 通过
$ lint-imports                          → Contracts: 10 kept, 0 broken（新 8 零豁免）
$ tools/check_plugin_boundary.py --update --reason "R4 余项①（v0.5.12）…"
   → 核心 72 文件；本轮 2 文件留痕（btf/data/feed.py 4b2c7226→cceea62f；
     btf/runtime/_runtime.py f040d118→5b661855）
版本 0.5.11 → 0.5.12
```

### 未执行（R4 剩余仅 1 项）

- **EX-4 完全体**（"只有 `data.core` 触 IO"）：需给 `core` 增通用访问器 +
  `state/liq/fundamentals/quality/version/index_*` 逐个迁移 + 性能复验 ⇒ 单独立批。

## [0.5.11] — 2026-09-29

**发布主题：R4 剩余（第二刀）—— `RunOrchestrator` 下沉 + `ComponentAssembler` 类化（拆分四件套齐备）**

> 依据：19 号 §46.4（R4 余项 #1：`run()` 落盘编排未抽出）。**老大令：继续。**

### 变更（Changed）

- **`btf/runtime/run_orchestrator.py::RunOrchestrator`** —— `run()` 的**落盘编排整体下沉**
  （方法体逐字搬移）：① create_run 骨架 → ② 数据指纹（**仅落盘路径**）→ ③ CC-6 质检产物
  （含"为何没校验"）→ ④ 引擎执行 → ⑤ 产物落盘 → ⑥ 指标（单点 `compute_run_metrics`）+ manifest
  补全；**异常 → `mark_failed` 后抛出**。`BTFRuntime.run` 现为**一行委托**。
  产物常量 `DATA_QUALITY` 随编排落位（单一归属在该模块）。
- **`ComponentAssembler` 由函数升级为类**（持有显式依赖 `rt`）：`guard_benchmark` /
  `data_tables` / `run_data_quality` / `compute_data_version` 四方法；`DataQualityError`
  随之下沉并再导出。

**拆分四件套现状（19 号 §9.3 / R4）**：`ConfigResolver` ✅ · `UniverseResolver` ✅ ·
`ComponentAssembler` ✅ · `RunOrchestrator` ✅ —— `btf/runtime` 包共 6 文件，门面只留状态与委托。

### 实测摘要（可复核，按铁律新 12）

```
$ ruff check .                          → All checks passed!
$ python -m pytest -q                   → 825 passed（全绿）
$ lint-imports                          → Contracts: 10 kept, 0 broken
$ tools/check_plugin_boundary.py        → [ok]（核心 71 文件；本轮 3 文件刷新留痕）
基准层（本机当前态，**全在硬门槛内**）：
  B1 8.75s / B2 16.1–17.7s / B3 42.1s / B4 外推 1753s（余量 1.03x）/ LIQ 4.83s
  ⚠ 漂移登记（BASELINE.md §六·A）：B2/B3/B4 一致偏高，改动均在热循环之外 ⇒ 判为机器态
    漂移（D-8/D-13 族），未改门槛；**OBS-4**：B4 余量降至 1.03x，待机器干净态复测/复归因
版本 0.5.10 → 0.5.11
```

### 未执行（R4 剩余，明确结转）

1. **`feed → state` 例外边反转**（契约新 8 唯一已知例外）：需把状态面板改为**构造期注入**
   （牵动 DataFeed 协议与 registry 工厂签名）⇒ 协议层变更，单独立批。
2. **EX-4 完全体**（"只有 `data.core` 触 IO"）：需给 `core` 增通用访问器 +
   `state/liq/fundamentals/quality/version/index_*` 逐个迁移 + 性能复验 ⇒ 单独立批。

## [0.5.10] — 2026-09-29

**发布主题：R4 剩余（第一刀）——《BTFRuntime` 拆分 + 重复编排收敛；并修 ST 板块口径（接线后实测暴露）**

> 依据：19 号 §41.5 / §44.4（R4 剩余：`BTFRuntime` 拆分、`compute_all` 三处链、日期 helper 三份、`feed→state` 例外边、EX-4 完全体）。
> 本批按**增量子批**推进（动核心装配根，一次做完风险过高）；已完成 3 项，**余 2 项明确结转**（见文末「未执行」）。

### 变更（Changed）—— `BTFRuntime` 拆分

- **`btf.runtime` 由单文件升为包**（对外 API **不变**：`BTFRuntime` / `make_store` / `fee_segments` /
  `DataQualityError` / `SHORT_PERIOD_TRADING_DAYS`），职责下沉到协作模块：

| 模块 | 职责（下沉内容） |
|---|---|
| `runtime/config_resolver.py` | **ConfigResolver**：四层合并 + Schema 校验（原 `load_config` 逻辑） |
| `runtime/universe_resolver.py` | **UniverseResolver**：explicit / all（期间并集 + 回退披露）/ index（月末快照 PIT）—— 三口径与两条披露路径整体搬出，只依赖 `feed` 与披露收集器 |
| `runtime/component_assembler.py` | **ComponentAssembler**：装配期门与披露（基准守卫 / 表集 / 数据不变量校验 CC 门 / 数据指纹）+ `DataQualityError` 随之下沉并再导出 |
| `runtime/_runtime.py` | `BTFRuntime` **门面**：状态 + 一行委托（不再是长方法堆叠） |

- 门面类方法改为**委托**（`_resolve_instruments` / `_guard_benchmark` / `_data_tables` /
  `_run_data_quality` / `_compute_data_version` / `load_config`）——**方法体逐字搬移**（脚本搬移 + 824 测试验证语义等价）。

### 新增 / 收敛（Added）

- **`btf/analytics/run_metrics.py::compute_run_metrics`** —— `compute_all` **三处调用链收敛为单点**
  （原 `runtime.run()` 落盘 / `runtime.verify_run()` 复核 / `optimize.grid` 组合各写一遍）：
  统一 `(snapshots, fills, config, analyzer_names, resolver, extras)`；`extras` 用于基准相对指标
  （网格场景不传 ⇒ 与既有结果逐位一致）。
- **`btf/domain/types.py`** —— 日期互转**单一真源**：新增 `parse_trading_date()` / `ymd_of()`
  （原 `runtime._ymd` / `experiment.store._ymd` / `data.state._ymd_to_date` **三份**各写一份 → 全部改用真源；
  脏日期仍按缺值处理，语义不变）。

### 修复（Fixed）—— ST 板块口径（**接线后实测暴露**）

- `quality._check_cc2`：**ST 5% 上限只适用主板**——创业板/科创板（300/301/688/689）与北交所
  （4xx/8xx/920）的 ST 股涨跌幅限制**不变**（20% / 30%）。批 9 接线前该分支从不生效故未暴露；
  生效后按"ST ⇒ 一律 5%"在 v77 十年区间产生 **4,393 行假阳性**（样例 `300089.SZ@20230103`）→
  修正后 **1,024 行**（**消除 3,369 假阳性**）。新增反向对照用例 `test_cc2_st_limit_is_board_aware`
  （创业板 ST +8% 不得报；主板 ST +8% 必须报）。

### 观察（OBS-3，登记待办）

- 修正后 v77 十年区间仍有 **1,024 行** CC-2 残留（样例 `600260.SH@20230113`）——疑为
  **退市整理期**（涨跌幅 10%、首日不限）与 ST 摘帽边界未标定所致；**默认路径为告警 + 产物 + 披露**
  （不阻断、不产生假阻断），`strict=true` 下会拒运行 ⇒ 需下一子批标定后再启用 strict。

### 实测摘要（可复核，按铁律新 12）

```
$ ruff check .                          → All checks passed!
$ python -m pytest -q                   → 825 passed（+1：ST 板块口径反向对照）
$ python tools/check.py                 → bt check: 8/8 通过
$ lint-imports                          → Contracts: 10 kept, 0 broken
$ python tools/check_data_quality.py    → PASS（5/5 + ⑥ ST 分支双向）
$ tools/check_plugin_boundary.py        → [ok]（**btf/runtime 由单文件升包 ⇒ 整体纳入 CORE 跟踪**；
                                           核心 71 文件，刷新留痕）
版本 0.5.9 → 0.5.10（btf/_version.py 单一真源）
```

### 未执行（R4 剩余，明确结转下一子批）

1. **RunOrchestrator**：`run()` 的落盘编排（create_run → 引擎 → 产物 → 指标 → 状态补全）
   尚未从门面抽出（与 ComponentAssembler 一并做成持有显式依赖的类更稳妥）。
2. **`feed → state` 例外边反转**（契约新 8 的唯一已知例外）：需把状态面板改为**构造期注入**
   （runtime 侧装配 `StateSynthesizer` 并注入 feed），牵动 DataFeed 协议与 registry 工厂签名。
3. **EX-4 完全体**（"只有 `data.core` 触 IO"）：需给 `core` 增加通用访问器并把
   `state/liq/fundamentals/quality/version/index_*` 逐个迁移 + 性能复验——**非一次可安全完成**，建议单独立批。

## [0.5.9] — 2026-09-29

**发布主题：批 9（裁决七）—— CC-2 的 **ST 5% 上限**接线（P2-NEW-8）：把"已交付但有暗角"的数据不变量校验补成"真在跑"**

> 依据：`19-架构审查与重构演进记录.md` §43.3（轮次九独立验收发现 **P2-NEW-8**）+ **§44.1 派单 DD-1..DD-3**；执行留痕见该文 **§45**。
> 性质：**修正批**（不新增能力）；影响面为**漏检**（无假阳性、不误阻断），不污染既有结论。

### 修复（Fixed）

- **【DD-1｜P2-NEW-8 核心】CC-2 的 ST 上限未接线**：`runtime._run_data_quality` 原调
  `run_checks(...)` **不传 `st_symbols`** ⇒ CC-2 **恒按板块上限**（主板 10%）⇒
  **ST 股 5%~10% 的越界漏检**（功能未接线 + 所有调用均传空集 ⇒ 零覆盖）。
  现经新增 `StateSynthesizer.st_pairs()`（事件时间线 + 二分，PF-5 已有能力）取
  **区间内真实 ST 集合**并传入：
  - **日历同源**：`cal` 用公开的 `quality.calendar_days()`（与 `run_checks` 内部同口径，§44.2 边界 1）；
  - **抽样一致**：只在抽样后的标的子集内保留（§44.2 边界 2）；
  - **fail-closed**：ST 名单取不到（`namechange` 缺失/异常）→ `st_source="unavailable"`
    + **告警 + 装配说明披露**（不静默，铁律新 16）；`strict=true` 下与其余校验一致可硬失败；
  - **性能（§44.2 边界 4）**：实测 `st_pairs` **0.014–0.020s**（20 标的 × 1 年 / × 10 年），
    相对 `run_checks`（0.19s / 1.51s）可忽略；装配期只算一次。

### 新增（Added）

- `StateSynthesizer.st_pairs(start_ymd, end_ymd, symbols=None, *, cal)` → `set[(symbol, ymd)]`
- `StateSynthesizer.st_source()` → `"namechange"` | `"unavailable"`（**取不到须披露**）
- `btf.data.quality.calendar_days()`（公开；供调用方与校验**同源**取日历）
- 产物字段：`data_quality_report.json` 新增 **`st_source`** 与 **`st_pairs_count`**（新 16：可核、非占位）

### 测试（DD-2，铁律新 15）

- 单测 `test_cc2_st_branch_is_triggerable`：**+8% 双向对照**——传 ST → 检出；不传 → **不检出**
  （证明该分支有区分度，且旧行为即漏检面）。
- 集成（**真入口**）`TestCC2STBranch` 3 例：ST 股 +8% 在 `bt run` 装配期**真检出**；
  `st_source="namechange"` / `st_pairs_count>0`；产物携带 ST 字段；无 ST 场景字段仍有值。
- 机检 `tools/check_data_quality.py` 负向对照 **⑥ ST 分支**（+8% 双向）。
- **变异测试闭环（已做）**：把 `st_pairs` 打残为 `set()` → 机检 **exit 1**
  （`[FAIL] CC-2 ST 分支未检出（伪防线）`）+ **2 个测试失败** ⇒ 防线可被证伪。

### 订正（Changed）

- **【DD-3】`quality.py` 注释语义订正**：原写 "`None` → 按板块上限（**偏保守**：ST 股只会被放宽，
  不会造成假阳性）"——**与事实相反**：`None` 时会**漏检** ST 越界（false negative）。
  改为如实表述 + 明确"调用方**必须**传入真实 ST 集合"；`run_checks` docstring 与 CC-2 分支注释同步。

### 实测摘要（可复核，按铁律新 12）

```
$ ruff check .                          → All checks passed!
$ python -m pytest -q                   → 824 passed（+4：ST 分支单测 1 + 真入口集成 3）
$ python tools/check.py                 → bt check: 8/8 通过（第 8 项含负向对照 ⑥ ST 分支）
$ lint-imports                          → Contracts: 10 kept, 0 broken
$ python tools/check_rules_four_way.py  → PASS
$ python tools/check_data_quality.py    → PASS（5/5 + ⑥ ST 分支双向）
变异测试：打残 ST 分支 → 机检 exit 1 + 2 测试失败（可证伪 ✓；已还原）
ST 开销实测：st_pairs 0.014s（1 年）/ 0.020s（10 年）；st_source=namechange
版本 0.5.8 → 0.5.9（btf/_version.py 单一真源）
```

## [0.5.8] — 2026-09-28

**发布主题：批 8（CC-1..CC-6 数据不变量校验）+ 附录 D.3 结转批 + 担保-1 + 新契约 7–10 + R4 第一刀——代码侧结转清零**

> 依据：`19-架构审查与重构演进记录.md` §39.2（裁决六-1 立批 CC，P1 级）/ §38.7.1（一区 #7 技术债、#8 风控 e2e）/
> 附录 D.3；执行留痕见该文 **§41**。验收用语按铁律新 12（实测摘要）、新 15（防线可被证伪）、新 16（禁空洞披露）。

### 新增（Added）

- **【CC-1..CC-6】数据不变量校验（新能力，P1）**：`btf/data/quality.py` —— 五项校验全部
  **Arrow 向量化 + 区间化 + 标的谓词下推**（走 `data.core` 唯一入口）：
  - **CC-1** OHLC 自相矛盾（`high≥max(o,c)` / `low≤min(o,c)` / `high≥low` / `close>0` / `vol,amount≥0`）；
  - **CC-2** 涨跌幅边界（主板 10%／创业 `300·301·302` 20%／科创 `688·689` 20%／北交所 `4xx·8xx·920` 30%／ST 5%，
    并含**新股上市 7 交易日**与**复牌首日**豁免）；
  - **CC-3** 日历一致性（行情日期 ⊆ `trade_cal` + **全日停牌日不得有行情行**——口径实测 `S` 型且无 `timing`）；
  - **CC-4** 复权因子（正性 + 除权事件 `(symbol, ex_date)` 有因子行 + 个股序列单调不减，容差 `max(1e-3, 1e-4·v)`）；
  - **CC-5** 量价互斥（有行情行 ⇒ `vol/amount>0`；收盘价落在当日 `[down, up]` 内）。
  - **装配期门**：`data.quality{enabled, strict, max_symbols}`（schema + DEFAULTS）——`strict=true` →
    `DataQualityError`（fail-closed）；缺省「告警 + 记入产物 + 报告披露」；**校验自身失败永远硬失败**（不静默跳过）。
  - **CC-6 工程化**：产物 `data_quality_report.json`（run 目录）+ **`bt check` 第 8/8 项**（正样本 +
    **负向对照 5/5 注入缺陷必检**）+ 强制章节「假设与披露」披露 + `checked_rows` 逐规则 > 0。
  - **实测**：20 标的 × 十年 **PASS 2.0s**（初版 45.6s → 谓词下推）；全市场一年 10.4s，残余
    **22 行 = 退市整理期** + **5 行 = 退市股因子断层（真异常，样例 600069.SH 6.415→0.6604）**——**保留为发现项**。
  - 测试 **22 项**（17 单测：逐条注入必红 + 豁免反向对照；5 集成：门/产物/抽样披露/渲染级）。

### 变更（Changed）

- **【IO-5/IO-6/PF-5/PF-4】** `state._closes_on` 逐日整表读 → **年表 + 按日索引**；`feed.universe()` →
  **实例级原始行缓存**；`_st_codes_on` → **事件时间线 + 二分**（O(log n)，语义逐位一致）；`_evict_year_cache`
  → **年切换触发**（`_maybe_evict` + 计数留痕）。
- **【PF-9】`btf/domain/cache.py::BoundedDict`（LRU + 容量 + `stats()`）** 替换 **5 处无界缓存**
  （`domain/types` 20k；`data/feed`·`data/adjust`·`engine/loop`·`strategy/context` 各 8k）。
- **【IO-3/P1-8】`dividend` 区间化**：全 37 年读 → **回看 5 年超集 + 行内过滤 + 进程内 memo**；
  **超集等价性单测：33,451 条逐条一致**；滞后守卫全表重测（实测最长 5 年，> 即红）。
- **【IO-7/P1-4】`optimize` 子进程 `initializer` 预热**（跨组合共享 `corporate_actions` memo + 模块装载）：
  **B4 11.1s → 7.0s**（外推 965s → **581s**，余量 **3.10x**）；进程池 vs 单跑逐位一致仍绿。
- **【IO-9】`pq.read_table(memory_map=True)`**——**仅主库路径**（Windows 下映射文件不可删，测试夹具走普通读）。
- **【IO-10/P2-1a】`atomic_write_text` 补 `fsync`**（文件 + 目录项；Windows 目录不可 open 时容错）——
  0.X 唯一兜底即"落盘可信"。
- **【PF-7/P2-2】`events_log` 预算判断前置** + 尾部 ring 存**事件对象**（延迟编码）+ 阈值 flush +
  `n_serialized`（采样模式不再"省盘不省 CPU"；**落盘行集逐行不变**）。
- **【P2-1b】`RunManifest.from_dict` 补主版本校验**（`runresult.vN` 不兼容即**拒绝解析**，不再静默错值）。
- **【P3-1】** `engine.loop` 死代码清理（`| {o.symbol for o in pending}`，此刻 `pending=[]`）——语义逐位一致。
- **【PF-10/P3-3】`registry.catalog` 按扩展点分组惰性装载**；`points()` 改静态清单（不再触发插件装载）。
- **【R5-4】`bt run --verbose`**：`runtime.step_timings` 分步耗时（装配·前置/质检/组件 ‖ 运行·指纹/引擎/落盘）
  + 数据质检与数据指纹摘要。
- **【担保-1 · 一区 #8】风控 e2e 3 → 9 例**（真实链、零逃生开关）：现金约束拒单（实测触发口径 `weight=1.2`；
  `weight=0.9` 或"现金极小"都会被再平衡器先缩量为 0 手——已留痕）/ ST·停牌·退市三态（状态注入）/ `reject_st`
  正反对照 / 规则顺序归因 / 未登记规则名装配期失败。
- **【新契约 7–10（R2-8）】import-linter 6 → 10 条**：新 7 `data.core` 纯度 / 新 8 data 域互不依赖 /
  新 9 上层不直接触 `parquet_reader` / 新 10 cli·api 只经门面 → **10 kept, 0 broken**
  （新 8 保留 1 处**已知例外** `feed → state`，R4 收敛时移除）。
- **【R4 第一刀 / P2-3】新增 `btf/app` 应用服务层**：**5 组重复收敛为单源**（环境过滤 / 类型推断 /
  run 主链路 / 报告装配 / dataset 编排）；layers 契约新增 `btf.app`；`api.py` 的"与 CLI 字节等价"
  改由**同一实现**保证（29 项 CLI/api 测试绿）。

### 修复（Fixed）

- **【D-12】`tools/check_domain_whitelist.py` 漏 `typing`**（pyproject 契约 3 注释明列，工具却未收录 →
  正常代码被误报；**声明 vs 实现不符第 13 处**）：补 `typing`；`collections` 由「仅 abc」放宽为整包
  （`BoundedDict` 需要 `OrderedDict`——标准库容器与 `dataclasses` 同级的中性依赖）。
- **【D-11】数据质检首版接线位置错**（置于 `instruments` 解析前 → 空标集静默退化为 0 行）：
  移至解析之后；由集成测试 `test_default_records_and_discloses` 抓出。

### 实测摘要（可复核，按铁律新 12）

```
$ ruff check .                          → All checks passed!
$ python -m pytest -q                   → 820 passed（+30）
$ python tools/check.py                 → bt check: 8/8 通过（第 8 项=数据不变量校验）
$ lint-imports                          → Contracts: 10 kept, 0 broken
$ python tools/check_data_quality.py    → PASS（正样本 + 负向对照 5/5）
$ python tools/check_rules_four_way.py  → PASS（数值四方 + 状态机语义锚点）

# 数据质检（主库实测）
20 标的 × 10 年：PASS 2.0s（CC-1..CC-5 全绿）
全市场 × 1 年：10.4s，残余 22 行（退市整理期）+ 5 行（退市股因子断层，真异常）

# 基准复验（隔离）
B4 7.0s（外推 581s，余量 3.10x）| IO-3 等价 33,451 条 | LIQ 4.95–4.97s | B1 9.22s

版本 0.5.7 → 0.5.8（btf/_version.py 单一真源）
```

## [0.5.7] — 2026-09-28

**发布主题：19 号轮次八（§33）+ 裁决四派单 —— 数据指纹去空洞（重路实算）+ 展示/告警/体验三项**

> 依据：`19-架构审查与重构演进记录.md` §33（四项能力验收）/ §34.3（**BB-1..BB-4**）/ **§39.4（BB-1「重路」释义与实施要点）**；
> 执行留痕见该文 **§40**。**BB-5**（铁律新 16 登记）由赤潮完成。
> **验收用语纪律（§6.3 新 12）**：以下为「命令 → 实测输出摘要」。

### 修复（Fixed）

- **【P2-NEW-7 / BB-1】`manifest.data_version` 空洞（第八种逃逸模式：空洞披露）**：
  原 `content_hash` 恒 `sha256:unknown`、`tables=[]`，而 `data/version.py::compute()`
  **零生产调用** ⇒ 报告「数据指纹」栏永为 unknown、数据更新后结论变化**无法归因**。
  **按裁决六-3 直接走「重路」（实算而非声明）**：
  - **接线点**：`run(persist=True)` **落盘路径**（`create_run` 之前）——**不是** `build()`（见下 D-7）；
  - **表集**：价格表按宇宙实际标的的 `daily_table_of` + `stock_basic`/`suspend_d`/`adj_factor`/`stk_limit`/`etf_limit`（配 `report.benchmark` 时加 `index_daily`）；
  - **区间化**：`compute(..., years=…)` 新增年过滤（只为区间涉及年份指纹）；
  - **档位**：`data.fingerprint_mode`：**`meta` 缺省**（Parquet 元数据：行数/行组统计/大小+mtime，毫秒级）／`fast`（键列抽样，10 年 6 表 ≈7.2s）／`full`（全列抽样，可检出数值级修订）；
  - **fail-closed**：计算失败即抛，**绝不**静默回落 `unknown`；内存 Feed 显式标注 `sha256:in-memory:Nsym`（非占位）。
  - **实测**：`content_hash = sha256:d43ed09d10a2bb07`／`tables` 6 表／`anchor_date = 20240630`（数据水位，裁剪到区间末）／`tables_detail` 逐表行数；报告「数据指纹」栏**渲染级可见**、全文无 `sha256:unknown`。

### 新增（Added）

- **【BB-3】`bt config-check --resolve-strategy`**：import + 类属性存在 + `StrategyBase` 子类检查
  （**默认关闭**，行为向后兼容）；类名拼错 → `exit 1` 精确到"无属性"，模块缺失 → 提示 `PYTHONPATH`。
- **【BB-4】极短区间告警**（OBS-1）：阈值单源 `runtime.SHORT_PERIOD_TRADING_DAYS = 20`；
  API 记 warning、CLI 打印 `[warn] …勿用于 optimize --objective 排序`，**不阻断**（exit 0）；≥20 交易日无告警。
- **【D-4】报告「复现说明」立为强制章节** + `DEFAULTS.report.sections` 默认**全章**：
  原默认表缺 `reproduce`/`appendix` 且过滤**只强制** `assumptions` ⇒ 真实 CLI 产物仅 4 章，
  **而「复现说明」正是承载 `metrics_digest` / 数据指纹 / 代码版本 / 种子的章节**。
  实测：`report.sections=[summary]` 时仍保留复现说明且指纹可见；默认产物 **6 章**。

### 变更（Changed）

- **【BB-2】终端 == 落盘**：`cli._fmt_metric`（`None`/NaN → `null`）——`bt run` 不再打印 Python `nan`
  （与 `metrics.json` 的 `null` 一致）。
- **【D-7】性能回归修复（BB-1 首版接线错误）**：指纹首版算在 `build()` ⇒ 网格搜索**每组合**各付一次
  （10 年 6 表 fast 档 **7.2s**）→ **B4 由 8.0s 恶化到 43.8s、外推 664s → 3647s**（超 1800s 预算）。
  改为**落盘路径** + 缺省 `meta` 档 + 进程内 memo ⇒ **B4 43.8s → 11.1–11.6s**（外推 926–965s，余量 1.9x）；
  单组合 inline **2.92s**（2430 日 / 509 成交）。不变量用例常驻：
  `test_fingerprint_only_on_persist_path` / `test_grid_path_pays_nothing`。
- **【D-8】墙钟门槛统一软/硬口径**（原仅 B2 有；治负载机假失败）：
  **B1 软 10s/硬 14s**、**LIQ 十年预计算 软 5s/硬 8s**（B2 已于 Z-4 为软 15s/硬 20s）。
  依据入 `tests/perf/BASELINE.md` §四/§六；**回归守卫交机器无关断言**（LIQ 语义等值 +
  `loads ≤ 40` 精确 IO + 分布锚点 RECOVERY 1.7%/最长 3 日 + B3 十年 <60s）。
  **归因留痕**：LIQ 3.7s→4.9s 经探针实测「带锁 4.94/4.78s vs 无锁 4.71s」⇒ X-9 锁开销仅 **2–4%**，
  非主因（属机器态/页缓存），故按口径处理而非改实现。
- **【D-9】插件边界基线补入 `btf/viz`**：原 `CORE` 列表遗漏报告层 ⇒ `viz/report.py` 多批改动
  **未被快照覆盖**（"核心 diff 为零"在报告层不可证）。本轮刷新按 AA-3 机制**两次留痕**（6 + 5 文件）。

### 实测摘要（可复核，按铁律新 12）

```
$ ruff check .                         → All checks passed!
$ python -m pytest -q                  → 789 passed（+18）
$ python tools/check.py                → bt check: 7/7 通过
$ python tools/check_rules_four_way.py → PASS（数值四方 + 状态机语义锚点）
$ tools/check_plugin_boundary.py --update --reason "批 7 …"（AA-3 留痕）
   → ① btf/{cli/main, config/loader, data/version, experiment/manifest, experiment/store, runtime}.py
   → ② btf/viz/{__init__, charts, contracts, render, report}.py（补入 viz）

# 数据指纹（真入口 bt run，1 标的 / 2024H1）
content_hash = sha256:d43ed09d10a2bb07 | tables = 6 表 | anchor_date = 20240630
报告「数据指纹」栏渲染真实值（渲染级断言）| 全文无 sha256:unknown
# 基准复验（隔离）
B4 11.1–11.6s（外推 926–965s，余量 1.9x）| 单组合 inline 2.92s
B1 9.22s（软 10s 内）| LIQ 4.95–4.97s（软 5s / 硬 8s）

版本 0.5.6 → 0.5.7（btf/_version.py 单一真源）
```

## [0.5.6] — 2026-09-28

**发布主题：19 号第七轮审查（§30）+ 裁决三派单 —— 伪防线转真断言（新 15）+ 计算链验证定性留痕 + 基线刷新留痕机制**

> 依据：`19-架构审查与重构演进记录.md` §30（第七轮独立验收）/ §31.3（**AA-1..AA-4**）；执行留痕见该文 **§32**。
> **AA-4**（铁律新 15 登记）已由赤潮完成；**Z-6**（Y-1 规则源澄清）归赤潮，本批未动。
> **验收用语纪律（§6.3 新 12）**：以下为「命令 → 实测输出摘要」。

### 修复（Fixed）

- **【P2-NEW-6 / AA-1】报告渲染机检第 6 项「恒真」（伪防线 → 真断言）**：
  判据 `"<script>alert" not in html` 写法正确，但合成 bundle 的 `title` **从不含 HTML 字符**
  ⇒ 断言**永不触发**（第七种逃逸模式：断言正确但 fixture 输入不含触发条件；轮次七实测
  "title 误加 `| safe`"这一 XSS 级真退化仍 6/6 PASS）。
  **修**：fixture 注入 `<script>alert(1)</script>` 探针（纯文本字段），第 6 项判据升级为**双向**
  （裸串**不存在** ∧ 必须**被转义**）；机检新增 **`--self-test`** 把变异性检查固化为可重跑自检。

### 新增（Added）

- **【AA-3】插件基线刷新留痕**（治 P3-NEW-2；非 git 下"核心 diff 为零"事后不可证）：
  `check_plugin_boundary.py` 新增 `--reason`；`--update` 把**变更文件 + 旧→新哈希 + 依据 + 时间**
  追加到 `tools/.plugin_baseline_history.jsonl` 并打印 **CHANGELOG 建议行**；无变更路径亦留提示。
  - **补记（retro）**：批 5（v0.5.5，09-28 16:42）那次基线刷新（机制建立前）→ 4 个核心文件
    `btf/runtime.py`、`btf/viz/report.py`、`btf/data/index_series.py`、`btf/analytics/benchmark.py`
    已事后登记，旧哈希不可得（标注 `null`）。
  - 常驻测试 `tests/unit/test_baseline_ledger.py`（3 项，按新 15 可证伪：历史可解析 /
    **变更路径真写记录** / 无变更不写噪声）。
- **【AA-2】`test_v77_full_range.py` 补「非系统级（计算链验证）」定性注**（治 P3-NEW-1）：
  文件头 ⚠️ 验证边界段 + 两处用例 docstring——明说两处 `persist=False` 覆盖不到落盘/序列化/
  报告/复核（**正是藏住 P0-NEW-7 五轮的那条路径**）并指向 `tests/system/test_cli_benchmark_e2e.py`。

### 实测摘要（可复核，按铁律新 12）

```
$ python -m pytest -q                  → 771 passed（+3：基线留痕机制用例）
$ python tools/check.py                → bt check: 7/7 通过
$ python tools/check_report_render.py --self-test
   → 变异性检查 A（去 | safe）      : PASS（断言已变红）→ 目标项 [0]=False  签名 <div=0 <script=0 转义<div=31
   → 变异性检查 B（title 误加 safe）: PASS（第 6 项已变红）→ 目标项 [5]=False  签名 <div=31 <script=9 探针裸奔=True
   → 还原后生产态                  : PASS（探针裸奔=False 探针转义=True）
$ python tools/check_plugin_boundary.py → [ok]（--update 无变更路径留痕提示）
$ ruff check .                         → All checks passed!

# AA-3 基线留痕（本批核心文件零变更 → 无需刷新；批 5 那次已 retro 补记）
tools/.plugin_baseline_history.jsonl: 1 行（kind=retro，4 文件，time=2026-09-28T16:42:00）

版本 0.5.5 → 0.5.6（btf/_version.py 单一真源）
```

## [0.5.5] — 2026-09-28

**发布主题：19 号第六轮审查（§26）+ 裁决二派单 —— 报告转义修复（P1-NEW-7）+ 渲染级断言 + 披露/性能收口**

> 依据：`19-架构审查与重构演进记录.md` §26（第六轮独立验收）/ §27.3（**Z-1..Z-6**）；执行留痕见该文 **§29**。
> **Z-6**（Y-1 规则源澄清）按裁决归属**赤潮**（文档侧），本批未动。
> **验收用语纪律（§6.3 新 12）**：以下为「命令 → 实测输出摘要」。

### 修复（Fixed）

- **【P1-NEW-7 / Z-1】HTML 报告正文整体被转义（六章节卡表失形、六图全灭）**：
  `viz/report.py` 模板 `{{ section.html }}` → **`| safe`**（`{{ css }}` 同处理；模板上方
  加**转义纪律注释**：纯文本字段**不得**加 `| safe`）。该缺陷自报告功能诞生即存在，
  因「文本级断言看不见标签」逃过 5 轮审查 + 765 测试（**第六种逃逸模式**）。
  真实产物重生成实测：**`<div>=31 / <script>=8 / <table>=6`，转义残留 = 0**
  （修复前同产物 `<div>=0 / <script>=0 / 转义=31/8`）。
- **【P2-NEW-5 / Z-3】基准取数双重 IO**：`runtime._table_store()`（共享
  `YearTableStore(max_entries=16)`）注入 `probe_index_coverage` 与 `load_index_closes`
  两处——装配期守卫与 run 期取数共用缓存，`index_daily` 只读一遍；
  `data/index_series.py` 注释与事实对齐（"不造私有缓存"仅在传参时成立）。
- **【连带】`relative_metrics` n=2 除零**：样本方差/协方差/跟踪误差除以 `(n−1)` →
  原守卫 `< 2` 使 2 日序列抛 `ZeroDivisionError`（非文档口径 `BenchmarkError`）→ 守卫改
  **`< 3`** + 明确信息 + 边界用例。

### 变更（Changed）

- **【Z-4】B2 性能门槛**：`B2_SOFT_TARGET_SECONDS = 15.0`（超限仅打印"超软目标（负载？）"）
  + **`B2_LIMIT_SECONDS = 20.0`**（隔离基线 14.03–14.55s 的 1.42x，余量 43%）——消除负载机
  假失败；取值依据写入 `tests/perf/BASELINE.md` §四「门槛余量纪律」（回归守卫交给
  B3 十年 < 60s + perf 计时套件）。

### 防线（Z-2 / Z-5；铁律新 14）

- **渲染级断言**（§6.3 新 14「渲染/序列化产物必须做渲染级断言」）三处落地：
  `tests/unit/test_viz_report.py::test_render_level_structure`（卡片/表格/脚本 + 反向断言
  `&lt;div class=` 不存在 + `<section` ≥6）、`tests/system/test_cli_benchmark_e2e.py`
  （**真入口**报告）；**旧文本级断言全部保留**（防反向退化）。
- **常跑机检**：新增 `tools/check_report_render.py`（合成产物、秒级、无需主库）并入
  **`bt check` 第 7/7 项**；**负向对照实证**：还原旧模板 → 机检判失败（exit 1），
  还原后 exit 0——证明该机检真能抓住本类缺陷。

### 实测摘要（可复核，按铁律新 12）

```
$ python -m pytest -q                  → 768 passed（+3：渲染级结构 / 共享 store / 除零边界）
$ python tools/check.py                → bt check: 7/7 通过（新增第 7 项「报告渲染级结构」）
$ python tools/check_report_render.py  → 渲染级结构通过（<div=31 <script=8 转义&lt;div=0）
$ python tools/check_rules_four_way.py → PASS（数值四方 + 状态机语义锚点）
$ ruff check .                         → All checks passed!

# Z-1 真实产物复核（重生成 20260928_150907_c4e1f5 的 report.html）
未转义 <div>=31 | <script>=8 | <table>=6 | 转义 &lt;div>=0 | 转义 &lt;script>=0

版本 0.5.4 → 0.5.5（btf/_version.py 单一真源）
```

## [0.5.4] — 2026-09-28

**发布主题：19 号第四·五轮审查（§22/§23/§24）发现项——P0-NEW-7 带基准 CLI 崩溃修复 + 披露闭环**

> 依据：`19-架构审查与重构演进记录.md` §22（第四轮独立验收）/ §23（可用性判定）/ §24（第五轮扩展性实测）
> + §22.7 / §23.3 / §24.7 待裁决；执行留痕见该文 **§25**。
> **验收用语纪律（§6.3 新 12）**：以下为「命令 → 实测输出摘要」。

### 修复（Fixed）

- **【P0-NEW-7】配置 `report.benchmark` 后 CLI run 必崩（跑完白烧）**：`relative_metrics` 的
  `benchmark_symbol`（字符串）混入数值指标集 → `store.save_metrics` 的 `float(v)` 在**回测
  跑完之后**抛 `ValueError`（长区间十几分钟白烧）。三层处置：
  ① **元信息剥离**——`benchmark_symbol` 改挂 `runtime.benchmark_symbol`（披露/报告用），
  metrics 只留 11 项数值相对指标；
  ② **数值守卫**（第二层）——`save_metrics` 对非数值键**指名报错**并给出处置建议；
  ③ **衍生修复**——`verify_run` **补算基准项**（基准号取自 `manifest.config_effective`，
  快照双形态容忍）：原复核只算基础 15 项而落盘含基准项 → 配基准的 run 复核摘要**必然不符**
  （假告警）；并修复复核路径 `self.config is None` 时的 `AttributeError`。
- **【P1-NEW-5】口径披露未闭环**：`runtime.assembly_notes`（宇宙口径，如 `source=all`
  期间并集"跨期新增 N 只"）原**零消费者**（只落日志、不进产物）。现 `RunManifest.assembly_notes`
  随产物落盘（缺键向后兼容）+ `viz/report` 新增「**口径与装配披露**」区（装配笔记 + 宇宙口径 +
  基准口径），与 `degraded_notes` **对称**。
- **【P1-NEW-6】基准无装配期守卫**：`report.benchmark` schema 加形制
  `^[0-9]{6}\.(SH|SZ|BJ)$`；runtime `_guard_benchmark` 装配期探测 `index_daily` 区间覆盖，
  **零行即 `ConfigError`**（原须跑完整段回测才报错）。
- **【P2-NEW-3】`universe_span` 回退漏网**：`MemoryFeed.universe_span`（精确窗口并集）；
  runtime 回退分支**显式披露**「起止快照并集，可能遗漏期间内上市且退市标的，量级约 0.2%」。
- **【P2-NEW-4】委托保护**：`MixedDailyFeed.universe_span` 加 `getattr` 兜底（delegate 无该
  可选方法时退化为起止快照并集，不再 `AttributeError`）。

### 防线 / 文档（§24.7）

- **铁律新 13**（§6.3）：**系统级端到端必须经"真入口"**（`bt run` → 落盘 → `bt report` →
  `bt verify`），禁止以内部 API + `persist=False` 充当系统级验收——治第五种逃逸模式
  （P0-NEW-7 逃过全部 755 测试的直接原因）。
  首例：`tests/system/test_cli_benchmark_e2e.py`（真入口四步 + 形制/无数据两种装配期拒绝）。
- **外部策略接入文档**：`examples/README.md` 补教程（策略放哪 / `PYTHONPATH` 注入 / 参数契约 /
  `rules`·`liq_series`·`index_universe` 自动注入钩子 / 基准与产物位置）。
- **§22.4 留痕**：并集优于逐日动态的实测理由（十年仅差 57s / 3%；`20160104` 并集多命中 43 只
  = 元数据噪声下超集更稳健）写入 `TushareParquetFeed.universe_span` docstring。
- **§22.6（Y-1 重定性）**：由「btf 待执行清单」转为**规则源澄清项**（`rules/single-source.md`
  明确入闸确认期状态归属），btf 侧不再列为代码待办。

### 实测摘要（可复核，按铁律新 12）

```
$ python -m pytest -q                  → 765 passed（+10：CLI 基准 e2e 3 + 披露接线 7）
$ python tools/check.py                → bt check: 6/6 通过
$ python tools/check_rules_four_way.py → PASS（数值四方 + 状态机语义锚点）
$ ruff check .                         → All checks passed!
$ tools/check_plugin_boundary.py       → [ok]

# 真入口四步（tests/system/test_cli_benchmark_e2e.py）
bt run（落盘不崩）→ metrics.json 纯数值（含 benchmark_total_return/excess_return/
tracking_error/information_ratio）→ bt report 含基准披露 → bt verify 退出码 0
# 装配期拒绝：000300（缺后缀）→ config-check 退出 1；999999.SH（无数据）→ ConfigError

版本 0.5.3 → 0.5.4（btf/_version.py 单一真源）
```

## [0.5.3] — 2026-09-28

**发布主题：19 号第三轮审查（§20）发现项——P0-NEW-4 宇宙起点冻结修复 + Y-2/Y-4 + X-11 兜底**

> 依据：`19-架构审查与重构演进记录.md` §20（第三轮独立验收）+ §20.7 建议；执行留痕见该文 **§21**。
> **验收用语纪律（§6.3 新 12）**：以下均为「命令 → 实测输出摘要」，不使用"全绿"等无据措辞。

### 修复（Fixed）

- **【P0-NEW-4】`source=all` 宇宙在起点冻结**：新增 `TushareParquetFeed.universe_span(start, end)`
  （期间并集闭式 `list_date ≤ end ∧ (delist_date 空 ∨ delist_date ≥ start)`，**一次** stock_basic 读；
  与 `universe` 共用 `_stock_basic_instruments`，差异只在在市谓词）+ `MixedDailyFeed` 委托 +
  runtime `_resolve_all_universe`（无 `universe_span` 的 Feed 回退起止快照并集）+
  **装配期强制披露**跨期新增数量（`assembly_notes`）；`runtime.py`「语义不变」注释订正。
  实测：十年 2,808 → **5,655** 标的（跨期新增 2,847 = 期末 52.4%）；v77 区间 5,067 → **5,690**（+623）；
  期间新上市锚点 688001.SH 由"全程不可见"转为可见。

### 防线（Y-2 / Y-4 / X-11 兜底）

- **Y-2**：新增 `tests/integration/test_risk_chain_e2e.py`（3 项）——**真实风控链**下端到端回测
  （不使用逃生开关），补 §20.4.3「13 处 `allow_empty_chain: true` 致风控路径覆盖偏薄」。
- **Y-4**：§6.3 立铁律**新 12**「禁止以'全绿'作验收用语，须附可复现实测输出摘要」；本段起采用该写法。
- **X-11 兜底**：`bt test` 子进程再加 `--basetemp`（显式 basetemp 下 pytest 不做历史临时目录 GC——
  第三轮审查环境实测批量删除 **329 个文件**被守卫拦截 → 退出码非 0 → 误判失败）+ 自建目录自行回收。

### 实测摘要（可复核）

```
$ python -m pytest -q                 → 755 passed（+7：universe_span 4 + risk e2e 3）
$ python tools/check.py               → bt check: 6/6 通过
$ python tools/check_rules_four_way.py → PASS（数值四方 + 状态机 RECOVERY 语义锚点）
$ ruff check .                        → All checks passed!
$ tools/check_plugin_boundary.py      → [ok]（核心 3 文件：data/feed、runtime、cli/main）

# P0-NEW-4 修复后 v77 端到端（2023-01~2026-09，source=all）
universe = 5,690（期间并集；起点快照 5,067 → 跨期新增 623，装配期已披露）
n_days 904 / fills 447 / rejections 6 / +23.62%
benchmark(000300.SH) +16.19% → excess +7.44% / IR 0.0548
LIQ 分布 {NORMAL 862, RECOVERY 19, WATCH 16, CRISIS 7} | 平均仓位上限 48.24%
```

> 未采纳项（留痕待裁决）：**Y-1**（RECOVERY 入闸侧「连续 3 日无危机+无 WATCH」）——落实后序列变为
> `CRISIS → NORMAL×3 → RECOVERY×3 → NORMAL`，与 §17.3.3 审查方已验收的 `RECOVERY×3 → NORMAL`
> 冲突，且使危机后立刻回到 5 成仓位上限（与"逐步恢复"本义相反）；现状量级已极小（十年 RECOVERY 1.7%）。

## [0.5.2] — 2026-09-28

**发布主题：19 号架构审查第二轮（§17）独立验收的待执行清单 X-1~X-12 全数执行——"语义正确性收口 + 声明与事实对齐"**

> 依据：`文档/回测工具架构/19-架构审查与重构演进记录.md` §17（第二轮独立验收）+ §18.1 老大裁决 + §18.2 待执行清单。

### 修复（Fixed）

- **【P0-NEW-1 / X-1】L0-LIQ `RECOVERY` 永久自维持（状态机卡死）**：`data/liq._finalize`
  删除自我维持子句 `or RECOVERY in prev_statuses[:1]`（CRISIS 后 3 日窗口期满自动回
  NORMAL，与规则源「CRISIS→RECOVERY→3日→NORMAL」对齐）。
  实测：十年 RECOVERY **27.1% → 1.7%**（19 段 × 最长 **3 日**，原最长 182 日）；
  v77 区间平均仓位上限 **33.90% → 48.24%**（+14.34pp，与报告修正值逐位吻合）。
  同修 `state_of` 与 `precompute_liq_series`（共用唯一口径）。
- **【X-5/X-6】`data.completeness` 死键残留清零**：删 `examples/config_rotation.yaml`
  死键；`cli/main.py` 打印改消费真实生效键 `allow_degraded_limit`；`test_config.py`
  env 夹具改用 `run.params`。全库 `grep completeness` 归零。
- **【连带修复①】样例策略缺 `contract_version`**：`examples/rotation.py` 补 S1 声明
  （死键被清后 config-check 放行、才暴露此层——版本协商期拒载）。
- **【连带修复②】配置宇宙未被 `ctx.universe()` 尊重（静默零成交）**：引擎
  `universe_loader` 原恒取 `feed.universe(date)`，与截面 `cross_section`（=
  `instruments`）**不同源** → 子集宇宙（`source=explicit|index`）下策略选出的标的
  不在截面 → 再平衡**零订单**（样例实测 728 日 0 成交 0 拒单）。现以 `instruments`
  为宇宙（无显式 `instruments` 时回落 feed）。
- **【X-9】`YearTableStore` 并发安全**：加 `threading.Lock`（缓存/计数器临界区，
  **IO 在锁外**保留 pyarrow 并行收益）+ 装载**双检**（并发重复装载只计一次 →
  `load_count` 断言可靠）；订正 `liq.py`「无共享状态」的失实注释。

### 变更（Changed）

- **【X-7 / 裁决 1】风控 Q1 改 A —— 默认 fail-closed**：默认层**不再声明**
  `allow_empty_chain` → 空风控链装配期 `ConfigError`；逃生开关须显式 `true`
  （仍进 manifest 回显 + 报告假设章节披露）。三内置规则 `strict` 默认改 **`True`**
  （缺盯市价/状态面板即拒单；需历史宽松语义者显式 `strict=false`）。
  失败面已评估并逐处显式声明调试意图（CLI/API/网格/指数宇宙/起点/运行时测试
  配置各加 `"risk": {"rules": [], "allow_empty_chain": True}`）。
- **【X-11】`bt test` 子进程隔离硬化**：子进程加 `-p no:cacheprovider` + 剥离
  `PYTEST_CURRENT_TEST`（父子共用 `.pytest_cache` 是"全量跑失败、单跑通过"最可能
  污染源）；本轮全量跑**未能复现**原失败（已转绿），硬化为防复发。
- **【X-10】perf 阈值改用镜像 JSON 真值**：`tests/perf/test_liq_precompute.py` 的
  `THRESHOLDS` 由自造副本（sh_crisis −3.0 / down_crisis 100…）改为
  `rules_mirror_v77.json` 真值（−5.0 / 800…），并加 `test_thresholds_match_mirror`
  防再次漂移。

### 防线（X-2/X-3/X-4/X-12）

- **X-2**：RECOVERY 序列测试改为**序列推进**（逐日推进 12 日断言 `RECOVERY×3 →
  NORMAL` + 60 日平静期零 RECOVERY），废弃"手工构造 prev_statuses"的伪造输入。
- **X-3**：`tests/system/test_v77_full_range.py` 补**状态分布断言**
  （NORMAL>90% / RECOVERY<5% / 连续 ≤6 日 / 平均仓位上限 >45%）。
- **X-4**：`tools/check_rules_four_way.py` 补**状态机语义锚点**——源「3 日恢复」×
  `md_core`「连续 3 日 status」× btf `_finalize` 窗口结构 + **自我维持回归守卫**
  （`_code_only` 去注释/docstring 后扫代码结构，避免修复留痕文本误报）。
- **X-12**：立铁律「**序列依赖逻辑必须做序列推进测试**」→ 写入 19 号 §6.2 依赖铁律
  第 11 条，并在 `tests/unit/test_v77_rules.py::TestRecoverySequence` 落首例。

### 测试

- 全量 **748 测试**绿（+16）· `bt check` **6/6** · 规则机检（数值四方 + 状态机语义）
  PASS · ruff 全清。

## [0.5.1] — 2026-09-27

**发布主题：19 号架构审查修正（R0 安全网 + R1 P0 止血 + 高优先 P1/P3）——"基础设施补完 + 声明收口"第一批**

### 新增

- **LIQ 序列预计算（P0-1）**：`data/liq.precompute_liq_series`——Arrow `index_in`+`take`
  对齐 / `group_by` 计数 / 逐年并行 / 免排序装载 / `index_daily` 谓词下推；
  `V77Strategy(liq_series=…)` 注入（runtime 装配期按 `L0_LIQ` 阈值预计算）。
  **十年 760s → 3.74s（203x）**，全区间 2430 日与 `state_of` 逐字段零差异。
- **表级资源层（Q2=A 最小抽象）**：`data/core.YearTableStore`——年装载 / 按日索引 /
  谓词下推（`read_year_where`）/ 有界缓存 / **装载计数**（性能断言用）；
  `data/index_series.load_index_closes`（基准取数，缺日 fail-closed）。
- **基准对比层（P1-10）**：`analytics/benchmark.relative_metrics`（11 项相对指标：
  超额/年化超额/跟踪误差/信息比率/beta/alpha/上下行捕获/基准收益/年化波动）+
  `runtime._benchmark_metrics` → `report.benchmark` **死键转活**（原校验通过但零消费）。
- **区间覆盖度守卫（P1-11）**：`data/coverage.check_coverage`——区间早于 `stk_limit`
  起点（2008-01-02）或起止倒置 → 装配期 `ConfigError`（原为**静默失效**：涨跌停约束
  消失、成交系统性偏乐观）；`data.allow_degraded_limit=true` 可降级并强制披露。
- **缺口披露对称（P2-9）**：`StateSynthesizer.stock_limit_missing_dates` →
  `degraded_notes()`（股票限价缺失与 ETF 限价回退走同一披露通道）。
- **V77 真实全区间端到端**（R1-2，首次）：`tests/system/test_v77_full_range.py`
  （2023-01~2026-09：904 日 / 408 成交 / +10.08% / Sharpe 0.359）。
- **性能门槛常跑化**（R0-2/R5-5）：`tests/perf/`（LIQ 预计算计时 + 等值 + 装载计数）
  + `tests/perf/BASELINE.md`（B1–B5 与专项基线档案）。

### 变更（Changed）

- **风控「fail-closed」（P0-3，Q1 保守 B 方案）**：`risk.rules` 为空须**显式**
  `risk.allow_empty_chain=true`（默认层已写并强制披露；`false` → 装配期
  `ConfigError`）；三内置规则新增 `strict` 参数（缺数据拒单而非放行）。
  > ⚠️ **措辞订正（2026-09-28，19 号 §17.4.2 / §18.1 裁决 1）**：本条标题
  > 「fail-closed」与实测**不符**——v0.5.1 默认层写的是 `allow_empty_chain=True`
  > （**默认放行**），实为 B 方案；三规则 `strict` 亦默认 `False`。**0.5.2 起按裁决
  > 改 A（默认拒绝）**，措辞自此与行为一致。
- **策略版本协商（P1-2/EX-2）**：`runtime._load_strategy` 经 `negotiate` 校验
  `contract_version`（未声明/主版本不符拒载）——顺带为 `MonthlyEqualWeight` /
  `QidianStrategy` / 测试夹具补声明。
- **扩展点接线（P1-1/EX-1）**：RUN_STORE 与 RULES_PROVIDER 经 registry 取用
  （未知 provider 走名字表兜底）；ANALYZER 经 `compute_all(analyzer_names, resolver)`
  注入（`analysis.metrics` 配置名字表，注册自定义指标零源码改动生效）。
- **死键清理（P1-5/P3-5）**：`data.completeness.missing_bars_action|max` **删除**
  （声明而不消费）；`report.sections` 接线（别名表映射；假设章节强制保留）。
  > ⚠️ **措辞订正（2026-09-28，19 号 §17.4.3）**：v0.5.1 仅改 schema/DEFAULTS，
  > **仍有 3 处消费点残留**（`examples/config_rotation.yaml`、`cli/main.py` 打印、
  > `tests/unit/test_config.py` env 注入）——其中样例 YAML 直接导致 2 个系统测试
  > 失败。**0.5.2 全库清零**。
- **装配顺序修复（实证 bug）**：`rules_provider` 必须先于策略加载装配——原顺序下
  `rules`/`liq_series` 注入**恒不生效**（该路径从未端到端跑通故未暴露）。
- schema：补 `analysis` 段（`risk_free_rate`/`annualization_factor`/`metrics`）+
  `risk.allow_empty_chain` + `data.allow_degraded_limit`；样例配置同步（index 宇宙新写法）。
- 性能：`closes(wanted)`（PF-3，原全截面 dict 十年 ≈9.7e6 写）、`snapshot` 真单遍
  （PF-8）、`TushareAdjustService` 经 `symbol_store.symbol_range`（P1-9，N 标的 N 次
  36 年全表 → 单次装载）。
- 版本 0.5.0 → **0.5.1**（`pyproject.toml` 改 `dynamic` 读 `btf._version`——**版本双源
  不一致修复**）；插件基线 59 文件。
- 注释/措辞订正（P3-1/P3-2/P3-6/P3-7）；`btf/_version.py` 保持单一真源。

### 测试

- 全量 **732 测试**绿（+27：19 号修正验收 22 + perf 3 + 系统 2）· `bt check` **6/6** ·
  六契约 KEPT · ruff 全清。
  > ⚠️ **措辞订正（2026-09-28，19 号 §17.4.1）**：实测**并非全绿**——3 个失败
  > （`test_example_rotation` ×2 = 样例配置死键；`test_runs_smoke_subset` = 子进程
  > 隔离）。另：v77「+10.08%」验收数字是在 **RECOVERY 状态机卡死**的世界里跑出的
  > （仓位上限被系统性低估 14.34pp），**不可采信**（19 号 §17.3.4）。
- 未执行项（R2 完整版 / R4 / R5 / P1-3/P1-4/P1-8/P2-x）与 Q1–Q4 处置**逐项留痕**于
  19 号报告附录 D（含回滚与依据）。

## [0.5.0] — 2026-09-27

**发布主题：v0.5 功能补全与性能达标（V5-1~V5-7 全项交付，v0.5 出口达成）**

### 新增

- **VPP 撮合量上限（V5-6/G10）**：`NextOpenHandler(volume_participation=rate)`——成交 =
  min(委托量, bar.volume×rate)；买入整手化（cap<一手 → 新拒单码 `VOLUME_CAP`）；部分成交
  余量当日取消（`vpp_stats` 披露）；现金检查按受限数量。配置 `execution.handler_params`。
- **G10 黄金案例（V5-1）**：`g10_vpp_partial_fill`（部分成交）+ `g10_vpp_volume_cap_rejected`
  （量上限拒单）→ **黄金集 G1–G10 共 16 案例全建，pending 清零**。
- **优化器 grid_search（V5-3）**：`btf/optimize/grid.py`（笛卡尔积保序 + ProcessPoolExecutor
  + objective 排名 NaN 末位 + workers=0 内联调试）+ registry `OPTIMIZER` 名字表 + CLI
  `bt optimize`（--grid/--objective/--workers/--out）。
- **指数成分宇宙（V5-4）**：`IndexUniverseProvider`（index_weight 月末快照机器复算，严格
  PIT：快照日<查询日；别名 hs300/zz500/sz50/zz1000/cyb；无前向填充）+ runtime
  `universe.source=index`（月度映射注入策略）+ `btf/strategy/monthly.py::MonthlyEqualWeight`。
- **ThresholdRebalancer（V5-5）**：阈值再平衡（带内不动/带外到目标/目标外全清）；
  threshold=0 与差额法逐单一致；registry `threshold` + `execution.rebalancer_params`。
- **api Facade（V5-7）**：`btf.run / btf.report / btf.dataset` 顶层函数（`__getattr__` 惰性
  暴露，import btf 零成本）；与 CLI 等价（同配置 digest 一致 / 同 run 报告字节一致）。
- **B4 参数扫描基准**：12 组合×8 进程 8.0s → 外推 1000 组 **667s < 1800s**（余量 2.70x）。

### 性能（Performance）

- **标的谓词下推**：`iter_day_slices(symbols=…)`——B2/B4 子集宇宙场景免扫全市场年表
  （12 组合×8 进程 47.9s→8.0s，6x；B3 全市场语义不变，成交数逐位一致）。
- **B3 全市场扫描十年尺度 129.3s → 32.9s（3.9x，< 60s 预算；18 号 A2 关闭 / M2 5.10 收口）**，
  语义零漂移（B2 2272 成交 / B3 十年 360,410 成交·50,998 拒单逐位一致 + 黄金集 L3 对账
  1e-10 全绿）：
  - `TradingDate.from_ymd` 进程级 memo（适配层逐 bar 调用 68 万次/年，交易日域 ≤1 万值）；
  - 列式截面 `_LazyCrossSection.closes()` 轻量收盘视图——引擎 mark 步骤免
    ~8M Bar/十年全量物化（「快照字段物化削减」）；
  - `StateSynthesizer` stk_limit **按日切片索引**：年表排序一次 + `{ymd: (lo,hi)}` 行区间 +
    (年,日) 缓存——大标的集且逐日变化场景由 ~100 万行 dict/查询（占 40% 耗时）→ ~10ms/日；
    **小标的集保留 (年, 集合) 缓存双路混合**（单路按日切片曾致 B2 15.25s>15s 回归，
    混合后 14.55s）；
  - `Portfolio.snapshot` 单遍融合（total_value/market_value/weights 三次持仓遍历 → 一次）。
- 基准 `test_b3_full_decade_scan` 解除 skip → **常跑硬门槛**
  （2431 日 / 360,410 成交 / 50,998 拒单 / 32.9s，余量 1.82x）。

### 变更（Changed）

- 版本 0.2.0 → **0.5.0**；`btf/_version.py` 版本单一真源（manifest 不经包根取版本——
  import-linter 假链治理）；`btf.api` 入口层 / `btf.optimize` 编排层入 import-linter
  layers 契约（六契约全 KEPT）。
- **B2 测试策略 PIT 订正**：Hs300TopN 决策快照由「当月快照」（前视）改为「上月末快照」
  （V5-4 同口径）；拒单码全集六→八（+VOLUME_CAP/RISK_REJECTED）；CLI 七命令（+optimize）。
- 核心 9 文件变更 + 新模块 6 个 → 插件 SHA256 基线刷新（55 文件）+ 注册点唯一性复验通过。

## [0.2.0] — 2026-09-27

**发布主题：M3 第一验收场景 —— v7.7 规则引擎回归 + 奇点战法复跑（双验收通过，MVP 完成）**

### 新增

- **规则加载（6.1）**：`strategy/rules.py::MirrorJsonRulesProvider`（指纹 `v7.7@sha256:`、取参、
  aliases 文档键桥接、units 单位显式、未登记显式报错、overrides 留痕）；`tools/export_rules_mirror.py`
  （幂等载荷 + 内容敏感指纹）；`tools/check_rules_four_way.py`（源↔镜像↔消费绑定↔btf 缓存**四方机检**）。
  registry `RULES_PROVIDER` 注册 `mirror_json`；runtime 装配（`rules.path` 缺失 → `ConfigError`）。
- **v7.7 规则策略（6.2）**：`data/fundamentals.py::screen_l2`（L2 硬筛 PE/PB/ROE_WAA/股息率，
  **真 PIT**：`ann_date ≤ 回测日` 且仅年报）；`data/liq.py`（L0-LIQ 状态机 NORMAL/WATCH/CRISIS +
  RECOVERY 序列判定 + 仓位上限）；`strategy/v77.py` 策略类；`tools/align_v77.py` 对账 CLI。
- **奇点战法信号层（6.3）**：`strategy/qidian.py` —— 真源 `代码/strategies/qidian.py` **运行时加载**
  （不复制清单，`BTF_QIDIAN_REF` 可覆盖）+ 纯 Python 复刻（W-FRI 周线自聚合 / 标准 KDJ(9,3,3) /
  CCI(20) / 阈值与买入优先 / ETF×指数双重确认）+ `pool_groups()` 真源注释分组解析 +
  `QidianStrategy`（周五决策、逐周截断无前视、`bars_provider` 可注入）。
- **ETF 身份推断**：`domain.infer_instrument` / `infer_etf_subclass`（名称优先 + 代码段兜底），
  runtime 宇宙解析对 ETF 正确推断子类 → T+N 由**资产 × 子类**双维驱动（终审 E2）。
- **验收报告**：`回测产物/场景A验收报告-20260927.md`、`回测产物/场景B验收报告-20260927.md`。

### 验收证据

- **场景 A**（09 §14.7）：A1 选股与 md_core 同日 **901=901** 零差异；A2 LIQ 状态 **NORMAL=NORMAL**；
  A3 override 为空参数逐项等于镜像 JSON + 四方机检 PASS；A4 单参数升级（pe_max 30→25）名单为子集、
  被剔除标的 `pe_ttm` 全落 [25,30)、边界外零变化。
- **场景 B**（09 §14.7）：B1 与真源实现同真实周线逐项一致 —— **42 对 ETF/指数、84 条序列零差异**
  （周线聚合 1e-12 / KDJ、CCI 1e-9 / 信号逐序列相等）；B2 「双回测一致优秀」**23 只**分组机检 + 数据可用
  **23/23**；B3 池内 **511180/511380 债券 ETF 同日往返成交**（T+0），股票型 ETF 510300 对照仍拒 `t_plus_1`。
- 全量回归 **588 项**绿；`bt check` **6/6**；插件边界（注册点唯一 + 核心 53 文件 SHA256 基线）通过。

### 变更

- 版本号 `0.1.0.dev0` → `0.2.0`（`pyproject.toml` / `btf/__init__.py`，smoke 断言同步）。
- `runtime._resolve_instruments`：非 `stock_basic` 标的由「默认 main/lot100 占位」改为
  `infer_instrument` ETF 身份推断（日志级别 warning → info）。
- `config/paths.py` 新增 `QIDIAN_REF`（外部信号源单一真源，`BTF_QIDIAN_REF` 可覆盖）。

### 修复

- `tools/align_v77.py` 与集成对账：`md_core` 顶层不导出 `screen_stocks_v75` / `get_l0_liq_state`
  （实为 `md_core/screening.py`、`md_core/market_state.py`）——改子模块导入并显式传镜像参数
  （原调用为坏链）。
- 清除中断残留的 4 处 ruff 未清欠（`bt check` 5/6 → **6/6**）。

### 已知未达标 / 回退披露

- **场景 B 引擎级全区间净值复跑未执行**（E3 回退披露）：引擎截面与 `ctx.history` 当前仅 `daily`（股票）
  通路；ETF（`fund_daily`）/指数（`index_daily`）日线通路未接入引擎 —— 归 **v0.3** 数据层（Feed 混合表
  装配）后补跑 ≥2019-06-26 全区间。
- **B3 全市场扫描十年尺度**（M2 遗留）：2 年尺度 17.5s，线性外推十年 ≈88s > 60s 预算；10 年尺度内存
  不可承载（`data/state._limits` 按年全量载入 `stk_limit`）——已 skip 留痕，触发 CP1 性能专项（v0.5）。
- **黄金集 G2–G10**：按 05 §20.1 三层数据集体系规划，G1（公司行动）已建，其余归 v0.5。
- 部分指数源端仅 `close` 无 OHLC（如 H30315.CSI）——奇点信号对账按 OHLC 齐全过滤并留痕。

## [0.1.0.dev0] — 2026-09-26

**里程碑：阶段 0 工程骨架 → PoC-1/2/3 → M1 契约与内核固化 → M2 可信回测闭环**

- 阶段 0：ruff / import-linter 六铁律契约 / pytest 分层标记 / `bt check` 五项 / 依赖预算 8/8。
- PoC-1 数据契约直读（B1 9.74s < 10s）；PoC-2 事件循环确定性（双跑 diff=0，B2 12.99s < 15s）；
  PoC-3 复权与公司行动（G1 五案例双层断言、G9 等价断言）。
- M1：`CONTRACT_VERSION="1.0"` + 主版本协商；registry 六扩展点名字表；四层配置合并 + JSON Schema +
  脱敏 + `bt config-check`；domain 白名单 + 插件边界基线。
- M2：分段费率 + 滑点；风控规则链 + 引擎⑧步接线；再平衡差额法 + 策略基类；NAV 四式 + 15 项指标；
  RunStore/manifest 四版本 + 原子写 + R1 复现；独立参考计算器 + 黄金集 G1 + L3 对账（1e-10 零漂移）；
  viz 六图 + 自包含 HTML 报告（假设章节强制）；CLI 六命令族；B3/B5 基准 + 示例轮动策略。
