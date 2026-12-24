# btf — A 股日线回测工具

> 版本 **8.0.0**（单一真源 `btf/_version.py`）｜Python 3.13｜单人本机使用
> 一份配置 + 一个策略类 → 按日循环跑完整段回测 → 产出可复核的指标与产物。

---

## 1. 它是什么，不是什么

**是**：事件驱动日线回测内核。记账、撮合、成本、风控、绩效、产物落盘，一条链走完。

**不是**：
- **不含策略实现**。`btf/strategy/` 只有 5 个接口文件（`base` / `context` / `rebalance` / `rules` / `__init__`），策略在**仓外**，用 `run.strategy_paths` 指到父目录装载。
- **不含数据**。数据从 `data.feed` 指向的按年分区 Parquet 主库读取（默认经 `BTF_DATA_DIR` 覆盖）。
- **不含规则参数**。规则值只从 `rules_mirror.v1` 镜像 JSON 读；YAML 里出现规则参数字面量会被 schema 拒绝。

> 这三条是刻意的边界：工具可独立升级、策略可替换、口径不会被配置手抄污染。

---

## 2. 30 秒跑通

```bash
# 1) 环境（本仓已带 venv 时直接用它）
python -m pip install -e .

# 2) 版本与门禁
bt --version          # btf 8.0.0
bt check              # 十项质量门，须 10/10（--full 追加 L5 → 11/11，约 64 分钟）

# 3) 跑一个自带示例
bt run --config examples/config_rotation.yaml

# 4) 复核产物（digest 一致才算可复现）
bt verify --run <run_id>
```

产物落在 `BTF_OUTPUT_DIR`（默认工作区 `回测产物/runs/<run_id>/`）：
`manifest.json` / `metrics.json` / `snapshots.jsonl` / `fills.jsonl` / `trades.jsonl` / `rejections.jsonl` / `events.jsonl` / `data_quality_report.json`

---

## 3. 目录结构

```
btf/
├─ btf/              核心包（16 个子包：domain/data/strategy/engine/execution/risk/
│                    portfolio/analytics/experiment/optimize/runtime/app/viz/
│                    registry/config/cli）
│  └─ btf_datasets/  数据集目录（无 __init__.py、不是常规包，仅命名空间包；golden_v1 / corp_actions）
├─ schemas/          配置 JSON Schema（backtest.v1.json，唯一一份）
├─ examples/         示例策略 rotation.py + 示例配置（不进 wheel）
├─ tools/            常驻工具 32 个（门禁脚本 / 对账 / 复跑 / 冷备 / 审计 / 自检 / 台账）
├─ tests/            2340 项（l1–l5 + smoke 五层）
├─ benchmarks/       B1–B5 基准留档
├─ CHANGELOG.md      版本留痕（Keep a Changelog）
└─ pyproject.toml    ruff + import-linter 十契约 + pytest 标记
```

**进了 wheel 的只有 `btf*` 与 `examples*`**（`pyproject` 的 `packages.find.include`）。`tools/` 与 `tests/` 是仓内工具，不进发布包。

---

## 4. 策略放在哪（最容易踩的一条）

策略**不在本仓**。用 `run.strategy` 给点路径，`run.strategy_paths` 给**父目录**：

```yaml
run:
  strategy: "my_strategies.rotation:MomentumRotation"   # module:Class
  strategy_paths: ["D:/path/to/parent_of_my_strategies"]
```

装载前会做**同名包冲突检测**（异源同名 ⇒ `ConfigError`）。

`tests/fixtures/strategy_contract.py` 是策略契约的最小样例，照着它写即可。

---

## 5. 数据要求

- 布局：**按年分区 Parquet**（`daily/2015.parquet` 这类），表名与列名须符合 `05-数据架构与数据集体系.md`。
- 路径：默认由包根锚点派生，可用 `BTF_DATA_DIR` 覆盖；**不要**在配置里写死盘符。
- Feed 选择：
  - `tushare_parquet` —— **只读 `daily`**（股票宇宙）
  - `mixed` —— 按代码段自动路由三表（`daily` / `fund_daily` / `index_daily`）
  - 宇宙里有 ETF/LOF/指数却用了 `tushare_parquet` ⇒ **装配期直接 `ConfigError`**（不静默跑出 0 交易日）
- **ETF 场景必需 `metadata/fund_basic.parquet`**（`fund_type`／`benchmark` 供 CC-2 判定涨跌幅档位）；**缺表即 fail-closed 拒跑**。
- **外部输入表纳入指纹（`data.extra_tables`）**：策略经 `ctx.index_history` /
  `ctx.valuation_history` / `ctx.fundamental_history` / `ctx.daily_basic_history` /
  `ctx.moneyflow_history` / `ctx.margin_history` / `ctx.industry` /
  `ctx.top_list_history` / `ctx.holder_trade_events` 读取的 `index_daily` /
  `index_dailybasic` / `daily_basic` / `fina_indicator` / `income` /
  `moneyflow` / `margin_detail` / `index_classify` / `index_member_hist` /
  `stk_holdertrade` / `top_list` 默认**不在**
  `data_version` 表集内——需在配置显式声明，如 `data.extra_tables: [index_daily]`。
  白名单为十二表（`daily_basic` / `fina_indicator` / `income` / `index_classify` /
  `index_daily` / `index_dailybasic` / `index_member_hist` / `index_weight` /
  `margin_detail` / `moneyflow` / `stk_holdertrade` / `top_list`，真源
  `btf/data/tables_meta.py::EXTRA_TABLES_ALLOWED` 与 Schema `enum` 双处同源；
  REQ-20261216-01 由三表扩为八表；REQ-20261217-02 扩为九表 +`moneyflow`；
  REQ-20261222-01 扩为十一表 +`stk_holdertrade`/`top_list`；
  REQ-20261223-05 扩为十二表 +`margin_detail`）；
  **声明即契约**：表缺失或零行 ⇒ 装配期 `ConfigError`（内存 Feed 同样拒跑）。
  `universe.source=index` 时 `index_weight` **自动**纳入，无需声明
  （REQ-20261213-02）；新表不入 `anchor_date` 水位（`_PRICE_TABLES` 不变）。
- **解禁外部缓存（`data.unlock_cache`，REQ-20261223-05）**：`ctx.unlock_schedule` 的
  数据源是研究缓存 `restricted_release_2010_2025_raw.parquet`（非主库表、**不入
  `tables_meta`**），须在配置显式声明路径与 sha256，缺失/漂移即 `UnlockDataError`：

  ```yaml
  data:
    unlock_cache:
      path: "D:/量化策略/数据/研究缓存/s2_external/restricted_release_2010_2025_raw.parquet"
      sha256: "76bd7c76e426614934a6cfd6bea228dd6190192b7d827dc855cb461c30f96561"
  ```

  可用环境变量 `BTFTOOL_UNLOCK_CACHE_PATH` / `BTFTOOL_UNLOCK_CACHE_SHA256` 覆盖（仅
  `BTFTOOL_` 前缀）；未声明且无覆盖 ⇒ 不构造 loader、零读盘、对 `data_version` 零影响。
  **声明即契约**：该缓存以 `external_sources={"unlock_cache": {"path", "sha256"}}`
  披露并纳入 `data_version` 指纹（`content_hash` 与 `DataVersionFingerprint.digest`
  均随 `sha256` 变化；未声明时逐位不变），不入 `extra_tables` 表集、不入 `anchor_date` 水位。

---

## 6. 常用命令

**15 命令族**（单一真源 `btf/cli/main.py::COMMANDS`，含 `adhoc`——7.x 保留、仍可用；`selfcheck` 为 REQ-20261217-01 新增）。

| 命令 | 用途 |
|---|---|
| `bt check` | 十项质量门（改代码前后都跑；`--full` 追加 L5 22 例，约 64 分钟） |
| `bt run --config <yaml>` | 跑回测（`--delisted-settlement carry\|writeoff\|writeoff_at_delist` 三档） |
| `bt runs --latest 5` | 列最近几个 run 的摘要（只读） |
| `bt show --run <id>` | 单 run 的 manifest + 指标摘要（只读） |
| `bt verify --run <run_id>` | 复核 metric digest 与产物完整性 |
| `bt report --run <run_id>` | 生成 HTML/Markdown 报告（幂等） |
| `bt test` | 按层跑测试（`--layer`） |
| `bt dataset build-golden\|verify\|refcalc\|freeze\|refresh-hash` | 黄金集 5 个动作：构建 / 主库对账 / 内嵌重算 / 冻结清单 / 实算指纹写回配置 |
| `bt dataset freeze --config <yaml>` | 冻结数据集指纹（`content_hash` 与门禁同源；落点缺省 `BTFTOOL_FREEZE_DIR`＝`代码\_freeze\<anchor_date>.json`） |
| `bt dataset refresh-hash --dry-run --config <yaml>` | 实算数据指纹并列出**旧值→新值**（`--dry-run` 不写盘；写回时行级替换，不重排 YAML；批量用 `--dir`） |
| `bt data scan-consolidation --config <yaml> [--out P]` | ETF/LOF 份额折算双证据扫描（`--out` 缺省只打印） |
| `bt data quality --start <d> --end <d> [--price-table T] [--limit-table T] [--symbols A,B] [--json] [--out P]` | 区间质检明细（CC-1～CC-7）；三项缺省：`--price-table daily`、`--limit-table stk_limit`、`--symbols 全库`；`--out` 缺省只打印；RC **0**=无阻断型 finding／**1**=有／**2**=用法错 |
| `bt optimize` | 网格搜索 |
| `bt validate` | walk-forward / 蒙特卡洛（`--warmup N\|auto`：缺省 `auto` 按策略 `lookback_bars` 推导，未声明 ⇒ 252＋WARN） |
| `bt adhoc` | **一次性/外部回测脚本**的产物契约封装（跑仓外策略时用它最省事） |
| `bt selfcheck --run <run_id\|run_dir>` | **回测 30 条上线自检**（只读产物；输出 `selfcheck_report.json`；rc 0/1/2；`--selfcheck*` 可选注入报告） |
| `bt cold-backup` | 跨版本源码冷备（`--verify DIR` 校验既有冷备） |
| `bt config-check <yaml>` | 仅校验配置（不跑） |

工具类（`tools/`）：`schema_guard.py` 配置键一致性 · `feed_universe_check.py` feed↔标的路由预检 · `zero_fill_check.py` 零成交普查 · `stkdiv_audit.py` 送转审计 · `delist_audit.py` 退市残仓审计 · `cold_backup.py` 冷备 · `s6_monitor.py` S6 阈值监控重放（见 §14） · `check_data_assertions.py` 独立数据质量门禁（见 §15） · `s6_governance.py` / `s6_live_monitor.py` / `s6_kill_switch.py` S6 Phase2-A 最小闭环（见 §14）。

---

## 7. 出问题先看哪

| 症状 | 先查 |
|---|---|
| 配置被拒 | `bt config-check <yaml>` 的具体键名 |
| `0 个交易日` / `n_fills=0` | feed 是否选错（见 §5）；产物里 `data_version.tables` 是否含预期表 |
| 指标是 `null` | 零成交或零交易日时，基准相对项**按设计不输出**（不是缺 bug） |
| 数字与旧 run 对不上 | 先核 `manifest.data_version.content_hash` 与 `rules_version`，再核 `run.price_view` |
| 门禁红 | `bt check` 会逐项给原因；日志在 `logs/bt_check/` |

---

## 8. 五条纪律（不是建议，是硬约束）

1. **可复现性优先于便利**。同一份配置跨版本跑出不同数字，是不可接受的；宁可报错也不静默纠正。
2. **验证话术**：不以「全绿」作结论，必须附实测输出摘要。本仓的自检报告格式见历史发版自检归档 [`docs/releases/`](docs/releases/)（文件名保留当时版本号，不代表当前版本）。
3. **改动必须过门禁并在 `CHANGELOG.md` 追加条目**；架构性变更另需登记 `18-分步编码计划.md`。
4. **跨 7.0.0 边界不可比**：`is_suspended` 口径由「当天在 `suspend_d` 即停牌」
   改为「**仅 `S` 且 `suspend_timing` 为空**」——`R`（复牌）与盘中停牌不再判为
   不可交易（19 号 §172）。同日同配置若曾因此被拒单/剔除，改后可能成交/入选；
   **请勿跨 7.0.0 边界直接比较收益、回撤或持仓相关数字**。
5. **跨 8.0.0 边界（默认配置）**：`execution.algo` 默认仍 `next_open` 逐位零回归；但
   `execution.cash_shrink` 默认 `true`——执行时点现金不足的 BUY 单改为按费用后最大
   整手缩量成交（设 `false` 可回退旧整单拒行为）。默认配置下新 run 的成交/拒单相关
   数字与 7.0.0 不可直接比较（详见 `CHANGELOG.md` §8.0.0）。

---

## 9. 指数估值访问器（策略层只读）

`ctx.valuation_history(symbol, end, n_bars, field="pb")`（REQ-20261211-01）返回
截至 `end`（含）最近 `n_bars` 个估值点，升序 `list[tuple[TradingDate, float | None]]`。

- **数据源与字段**：`index_dailybasic`（指数 EOD 估值）。v1 白名单
  **`pb / pe_ttm / pe`**（无量纲）；非白名单 `field` ⇒ `ValueError`（不静默回退）。
  `total_mv / float_mv` 本版不开放（跨表单位一致性另案）。
  单位口径：白名单三列均无量纲，无 `tables_meta` 换算。
- **PIT**：`end > 当日` 任何阶段拒；`on_open` 且 `end == 当日` 拒；`on_close` 且
  `end == 当日` **可读**（EOD 数据，与 `history` 同一单点守卫）。
  **不建模发布时滞**：T 日估值在 `on_close` 即视为已发布。
- **区间上界**：`end > run.end` 一律拒——**含 `init(ctx)` 期**（此时 `now=None`，
  PIT 守卫不拦，靠该上界封堵「读到回测终点之后真实未来估值」的口子）；
  `end == run.end` 合法（区间内预计算）。
- **下界跨 `run.period.start`**：装载器一次读全表可用年份（表覆盖起点 20040102），
  本方法只按 `end` 截断——回溯窗口（如 W=2500 / lookback 2500）属研究口径，
  **不得**靠提前 `run.period.start` 实现（那会污染绩效区间）。
- **缺失语义**：无该 symbol/无行 ⇒ `[]`；某行值缺失 ⇒ `(date, None)` **保留行位**
  （不填 0/前值、不剔除 0/负值——有效样本规则由策略按预注册口径处理）；
  `n_bars <= 0` ⇒ `[]`。
- **注入与缓存**：`runtime` 每次 run 构造一个 `IndexValuationLoader`
  （`btf/data/valuation.py`；按 `(symbol, field)` 缓存全历史，二次调用零 IO）；
  直接构造 `Engine`/`StrategyContext` 未注入 loader 时调用 ⇒ `RuntimeError`
  （不返回 `[]` 冒充「无数据」）。表未登记/年文件缺列/重复 `trade_date` ⇒ 抛错。

---

## 10. 指数权重注入（策略层只读）

`run.universe.source=index` 时，装配期除月度成分映射（`index_universe`）外，
还产出**逐月权重**并经构造注入（REQ-20261212-01）：

```python
class ReplicateWeighted(StrategyBase):
    def __init__(self, index_universe_weights: dict[str, dict[str, float]] | None = None):
        self.weights = index_universe_weights or {}  # 必须给 None 默认值
```

- **类型与键**：`dict[str, dict[str, float]]`——外层键 `YYYYMM`，内层
  `{ts_code: w/Σw}`。
- **归一化与单位**：同一快照内过滤 `null` 与 `≤0` 后 `wᵢ/Σw`（代码升序累加，
  浮点确定性），每键 `|Σ-1| ≤ 1e-9`。`index_weight.weight` 单位为**百分数**
  （快照原始和≈100，如 `000300.SH@20160129` Σ=100.002）——归一化对单位不敏感；
  原始和只作披露（`raw_sum`），**不**与 100 硬比。
- **PIT**：与该月成分**同一 chosen 快照**（快照日 < 当月 1 日的最新一份）；
  名单与权重同一次读盘成对产出，不会错配。
- **缺失与键语义**：某月有键 ⇔ 该月 chosen 快照存在且有效权重 ≥1 条。首月早于
  首份快照（如 `201601`）**无键**——这是 PIT 正确行为，不是数据缺失；中间月无
  当月快照时**键仍存在**（指向更早快照，`snapshot=` 可查）；缺失月**不填 `{}`、
  不前向填充**。
- **注入条件**：仅 `source=index` 且策略构造签名声明 `index_universe_weights`
  时注入；`explicit` / `all` 下不注入 ⇒ 策略**必须给 `None` 默认值**，否则
  `TypeError`。
- **装配披露**：逐月一条
  `index_weight <code> <YYYYMM>: snapshot=… rows=… valid_rows=… raw_sum=… codes_rows=… dropped=…`
  ＋ 汇总一条（`指数权重注入：… n/m 个月键…`）；研究侧据此判「权重覆盖」。
- **数据前提**：镜像 `index_weight` **必须含 `weight` 列**（仅 3 列 ⇒ 装配期
  `RuntimeError`，文案含「缺列」「weight」）；表主键
  `(index_code, con_code, trade_date)` 重复 ⇒ fail-loud 抛错。
- **为何不用 ctx 访问器**（与 §9 的区别）：权重是 run 级**静态月度映射**、与
  宇宙解析**同源同快照**，不是按 bar 查询的序列 ⇒ 与 `index_universe` 成对
  **构造注入**，不复用 `ctx.valuation_history` 范式。
- **数据指纹**：`source=index` 的表集**自动**纳入 `index_weight`
  （REQ-20261213-02，OBS-20261212-18 闭合）——权重快照不同即
  `data_version.content_hash` 不同；`anchor_date` 水位仍只取行情表
  （`index_weight` 是成分快照，**永不入水位**）。
- **畸形日期行已修正 + 读层 fail-loud（REQ-20261215-04，2026-12-19）**：
  `index_weight` 唯一畸形日期行（`000989.SH / 600006.SH / trade_date="2018 131"`，
  OBS-20261213-09）已修正为 `"20180131"`（源端只读复核 427 行 / Σ=100.009）。
  `_load` 逐行校验 `trade_date` 须为 8 位数字且合法日历日期（YYYYMMDD），非法即
  `RuntimeError`（含 `index_code`/`con_code`/`trade_date`/原因；拒绝静默跳过/
  规范化/选错快照）——`snapshots`/`codes_before`/`monthly_codes`/`monthly_weights`
  同受保护。纠偏：meta 档 `date_min/date_max` 取 footer 统计（实测
  `20160129/20261130`），「畸形行使 date_min 显示怪值」不成立；但 size 变化可能
  影响 meta `sample_hash` ⇒ `source=index` 的 `data_version.content_hash` 可能变化。

---

## 11. 指数价格访问器（策略层只读）

`ctx.index_history(symbol, end, n_bars)`（REQ-20261212-02）返回截至 `end`（含）
最近 `n_bars` 个指数日线（升序 `list[Bar]`），数据源 `index_daily`。

- **与 `history` 的差异（下界不对称）**：`history` 的下界锁 `run.period.start`
  （engine 的 loader 按区间装配）；`index_history` 与 `valuation_history` 的
  装载器**一次装载全表历史**，下界**跨 `run.period.start`**——回溯窗口
  （如 `window=2500 + mom_lookback=250 + 1 = 2751`）属研究口径，**不得**靠提前
  `run.period.start` 实现（那会污染绩效区间）。
- **PIT 与区间上界**：`end > 当日` 任何阶段拒；`on_open` 且 `end == 当日` 拒；
  `on_close` 且 `end == 当日` 可读；`end > run.end` 一律拒（**含 `init(ctx)` 期**
  `now=None`，R1-1）；`end == run.end` 合法（区间内预计算）。
- **价格视图与单位**：指数价为**名义价**，**不参与** `run.price_view`
  （指数无复权语义，装载器不经过 `price_adjust`）；`volume` 单位**股**、
  `amount` 单位**元**（经 `tables_meta` 的 `INDEX_DAILY` 换算 `×100 / ×1000`）。
- **坏行与缺失**：`open/high/low/close/pre_close` 任一空的行**剔除并计数告警**
  （`index_prices(<symbol>): 剔除坏行 N 条`）；`vol/amount` 空按 `0.0`。
  某 symbol 无行 ⇒ `[]`；**不填 0、不前向填充**，坏行**不保留行位**。
  表目录无年文件 / 年文件缺列（含 `pre_close`）/ 主键 `(ts_code, trade_date)`
  重复 ⇒ fail-loud 抛错（不静默返回空）。
- **代码范围**：仅指数代码（如 `000300.SH`）；非指数代码 ⇒ `ValueError`
  （装载器经 `daily_table_of` 判定）。**禁止**把指数码放进 `universe.symbols`
  以读价——指数会进入 `instruments`/截面并可被成交（OBS-20261212-23，另案）。
- **注入与缓存**：`runtime` 每次 run 构造一个 `IndexPriceLoader`
  （`btf/data/index_prices.py`；按 `symbol` 缓存全历史，二次调用零 IO，
  首次装载全部年文件）；直接构造 `Engine`/`StrategyContext` 未注入 loader 时
  调用 ⇒ `RuntimeError`（不返回 `[]` 冒充「无数据」）。
- **数据指纹（已闭合）**：`index_daily` 在配置 `report.benchmark` 时**自动**纳入
  `data_version`；无基准 run 调用 `index_history` 时，须显式声明
  `data.extra_tables: [index_daily]` 才纳入指纹（`index_dailybasic` 同理——
  OBS-20261212-22 的闭合方式是**声明**而非自动纳入）。声明即契约（缺失/零行 ⇒
  `ConfigError`）；声明后 `anchor_date` 水位自动变为 `min(daily, index_daily)`
  （读了该表，其滞后就该计入），跨口径对比须换锚点。白名单语义＝「策略经
  ctx/注入可达、且不在基础表集内的表」——**新增访问器须同步扩**白名单常量与
  Schema `enum`（单测双向断言防漂移），否则 `extra_tables` 无法声明。
  **口径边界**（R1）：存在性/行数按**全表**校验，指纹按**区间年份**取样（声明表
  仅区间外有数据时指纹贡献 0 行、不报错）；`persist=False`（网格/内存回测）不计算
  指纹 ⇒ `extra_tables` 声明在该路径**不校验**（落盘路径与内存 Feed 均 fail-closed）。

---

## 12. 基本面 / 估值 / 行业 / 资金流访问器（策略层只读）

REQ-20261216-01 新增三个只读访问器 + REQ-20261217-02 新增 `moneyflow_history`
（第四个）+ REQ-20261222-01 新增 `top_list_history` / `holder_trade_events`
（第五/第六个）+ REQ-20261223-05 新增 `margin_history` / `unlock_schedule`
（第七/第八个），除 `unlock_schedule` 按契约**不调** PIT/区间守卫外，其余守卫与
`valuation_history` / `index_history` 同构（未注入 loader ⇒
`RuntimeError`；`_guard_end` + `_guard_run_end`；`n_bars <= 0` ⇒ `[]` 不触
loader；下界跨 `run.period.start`，`end` 截断在 ctx）：

- **`ctx.fundamental_history(symbol, end, n_bars, fields)`** —— 数据源 `income` /
  `fina_indicator`（loader `btf/data/fundamentals_pit.py`）。返回
  `list[(end_date, {field: value|None})]`（升序、末 `n_bars` 期）；`fields` 白名单
  真源 `FUNDAMENTAL_FIELDS`（income：revenue/total_revenue/operate_profit/
  total_profit/n_income/n_income_attr_p/ebit/ebitda；fina_indicator：roe/roe_yearly/
  roe_waa/roe_dt/bps/or_yoy/tr_yoy/netprofit_yoy/debt_to_assets），非白名单
  `ValueError`。PIT：`available_at = ann_date + 1 SSE 交易日`，可见性
  `available_at <= end`；`income` 多版本（`report_type='1'`，按 `(ann_date,
  update_flag 数值)` 取末行）；`fina_indicator` 同 `(ts_code, end_date)` 多行
  fail-loud；已登记负滞后行静默排除（与 config 3 行双实现对拍），未登记负滞后
  fail-loud；缺值 `None` 保留行位；多源表合并 `available_at = max(各源)`。
- **`ctx.daily_basic_history(symbol, end, n_bars, field="pe_ttm")`** —— 数据源
  `daily_basic`（loader `btf/data/daily_basic.py`）。返回
  `list[(date, value|None)]`（升序、末 `n_bars` 个交易日）；`available_at =
  trade_date`（T 日 EOD：`on_close` 可读 / `on_open` 当日拒）；字段白名单
  `pe_ttm / pb / total_mv / circ_mv / turnover_rate / turnover_rate_f / dv_ttm`，**`total_mv` / `circ_mv` 单位元**（库内万元
  ×10000，取 `tables_meta.DAILY_BASIC.conversions` 单一真源），`dv_ttm` 为百分数
  原值不换算（REQ-20261217-02），`turnover_rate_f` 为自由流通换手率百分数原值
  不换算（REQ-20261222-01）；缺失保留
  `(date, None)` 行位、0/负值不剔除；无该 symbol 行（ETF）→ `[]`；缺年文件/
  缺列/重复 `trade_date`/非法日期 fail-loud。
- **`ctx.moneyflow_history(symbol, end, n_bars, field="net_mf_amount")`** —— 数据源
  `moneyflow`（loader `btf/data/moneyflow.py`；REQ-20261217-02）。返回
  `list[(date, value|None)]`（升序、末 `n_bars` 个交易日）；`available_at =
  trade_date`（T 日 EOD：`on_close` 可读 / `on_open` 当日拒）；字段白名单
  `MONEYFLOW_FIELDS` 18 数值列（buy/sell × sm/md/lg/elg × vol/amount +
  net_mf_vol/net_mf_amount，与 `config.MONEYFLOW_PIT_FIELDS` 双源同源）；
  单位换算取 `tables_meta.MONEYFLOW.conversions` 单一真源（`*_vol` ×100 手→股、
  `*_amount` ×10000 万元→元）；缺失保留 `(date, None)` 行位、0/负值不剔除；
  无该 symbol 行（ETF）→ `[]`；缺年文件/缺列/重复 `trade_date`/非法日期 fail-loud。
- **`ctx.top_list_history(symbol, end, n_bars, field="net_amount")`** —— 数据源
  `top_list`（loader `btf/data/top_list.py`；REQ-20261222-01 W2）。返回
  `list[(date, value|None)]`（升序、末 `n_bars` 条**上榜日聚合记录**，非连续
  交易日）；`available_at = trade_date`（T 日 EOD：`on_close` 可读 / `on_open`
  当日拒）；字段白名单 `TOP_LIST_FIELDS`（仅可加量：`net_amount`（必需）+
  `l_buy` / `l_sell` / `l_amount` / `amount`），非白名单 `ValueError`；同
  `(ts_code, trade_date)` 多 `reason` 多行**不 fail-loud**、按日对非 null 有限值
  求和（组内全 null → `(date, None)` 保留行位；部分 null 跳过求和）；无上榜
  `[]`；缺年文件/缺列/空或异码 `ts_code`/非法 `trade_date`（含年份与年文件不一致）
  fail-loud。
- **`ctx.holder_trade_events(symbol, end, n_bars, *, holder_type=None, in_de=None)`**
  —— 数据源 `stk_holdertrade`（loader `btf/data/stk_holdertrade.py`；
  REQ-20261222-01 W3）。返回 `list[(ann_date, {field: value|None})]`（升序、末
  `n_bars` 条**事件**，非交易日数；事件多行不聚合不去重）；`holder_type` ∈
  {C,G,P} / `in_de` ∈ {IN,DE} 可选过滤（None=不过滤），非法枚举 `ValueError`；
  **PIT `available_at = ann_date + 1 SSE 交易日`**（公告日当日不可见、下一 SSE
  开市日可见；可见性 `available_at <= end`；与研究口径 `ann_date <= T` 差 1
  交易日，btf 验算须按 btf 口径重跑）；原始值不内置 fallback（如
  `change_vol/total_share*100`），缺值 `None` 保留行位；无可见事件 `[]`；
  缺年文件/缺列/空或异码 `ts_code`/非法 `ann_date`/非法枚举/无下一 SSE 开市日/
  `trade_cal` 缺失 fail-loud。
- **`ctx.margin_history(symbol, end, n_bars, field="rqye")`** —— 数据源
  `margin_detail`（loader `btf/data/margin.py`；REQ-20261223-05）。返回
  `list[(date, value|None)]`（升序、末 `n_bars` 个交易日）；`available_at =
  trade_date`（T 日 EOD：`on_close` 可读 / `on_open` 当日拒）；字段白名单
  `MARGIN_FIELDS` 8 列（`rzye / rqye / rzmre / rqyl / rzche / rqchl / rqmcl /
  rzrqye`，与 `config.MARGIN_PIT_FIELDS` 双源同源），**原值无换算**（
  `tables_meta.MARGIN.conversions` 为空）；缺失保留 `(date, None)` 行位、0/负值
  不剔除；无该 symbol 行 → `[]`；含 ETF/LOF 原样保留；缺年文件/缺列/空或异码
  `ts_code`/非法 `trade_date`（含年份与年文件不一致）/重复 `(ts_code, trade_date)`
  fail-loud。
- **`ctx.industry(symbol, end) -> str | None`** —— 数据源 `index_member_hist`（L1）
  + `index_classify`（loader `btf/data/industry.py`）。区间半开
  `in_date <= end < coalesce(out_date, 99999999)`（`end == out_date` 已退出）；
  重叠按日期版本 + 确定性消歧（`prefer_sw2014_closed` / `prefer_sw2021_new` /
  `latest_in_date` / `index_code_asc`），发生消歧计数 `overlap_resolved_count`
  且首次 `logger.warning` 披露；名称按 `src`（SW2014/SW2021）消歧；无分类/
  未覆盖/退市 → `None`；缺文件/缺列/非法日期/重复键/未分类 code fail-loud。
- **`ctx.unlock_schedule(symbol, end, horizon_trading_days=60) -> list[(TradingDate, dict)]`**
  —— 数据源解禁外部缓存（loader `btf/data/unlock.py`；REQ-20261223-05；**不入
  `tables_meta`**，经 `data.unlock_cache` 显式声明）。返回 `(end, horizon_end]`
  内解禁事件升序列表（`horizon_end` 为 `end` 之后第 `horizon_trading_days` 个
  SSE 开市日；`bisect_right` 后取第 h 个，`end` 当日事件不含）；每项 dict 固定
  四键：`release_shares / actual_unlock_shares / release_ratio_float_mv /
  limit_share_type`（**事后字段隔离**：`实际解禁市值 / 解禁前20日涨跌幅 /
  解禁后20日涨跌幅 / 解禁前一交易日收盘价` 不入投影、不进输出；`unlock_date`
  在 tuple 第一项）；`limit_share_type` 缺失/空白 → `None` 保留事件；
  **PIT 例外披露**：无公告日（日历提前可知，`on_open`/`on_close` 均可见
  未来日程）、`end > run.end` 不拒、**不调** `_guard_end`/`_guard_run_end`；
  右删失 2025-12-31、周末解禁日合法；守卫顺序：loader 未注入 ⇒ `RuntimeError`
  含 `unlock_loader` → `symbol` 空 / `horizon_trading_days` 非 int（含 bool）或
  不在 `1..120` ⇒ `ValueError` → `loader.window`（`trade_cal` 缺失/缺列/无开市日/
  不足 h 日 ⇒ `UnlockDataError`）；代码映射 `UNLOCK_CODE_RULES`：`920→.BJ`、
  `6→.SH`、`0/2/3→.SZ`、`4/8→.BJ`，否则 `UnlockDataError`；`preflight()` 校验
  存在/非空/sha256/缺列（错误含路径与原因）；构造零 IO，首次调用整表一次装载
  （`load_count == 1`），失败不缓存半成品。
- **注入与缓存**：`runtime._run_engine` 每次 run 构造八个 loader 实例（`fundamental` /
  `daily_basic` / `moneyflow` / `industry` / `top_list` / `holder_trade` /
  `margin` / `unlock`）并注入
  `Engine` → `StrategyContext`（构造零 IO；按 symbol/字段缓存原始行，二次调用
  不增长 `load_count`）；未使用新访问器的策略/配置零额外读盘。
- **指纹**：访问器涉及的 `daily_basic` / `fina_indicator` / `income` /
  `moneyflow` / `margin_detail` / `index_classify` / `index_member_hist` /
  `stk_holdertrade` / `top_list` 均须经
  `data.extra_tables` 显式声明才纳入 `data_version`（白名单十二表，与 Schema
  `enum` 双源同源）；声明后新表也
  **不入** `anchor_date` 水位。`unlock_schedule` 的数据源为外部缓存，不经
  `extra_tables`，经 `data.unlock_cache` 以 `external_sources` 纳入指纹（见 §5）。
  与 `common.reader` 的逐位对拍见
  `代码/tests/test_pit_conformance.py`（CF1–CF9）、`代码/tests/test_valuation_pit.py`。

---

## 13. 回测 30 条上线自检（REQ-20261217-01）

把 quant67 第 20 篇 §八「回测自检清单」30 条落成**可执行门禁 / 证据 / 人工签字**：
`bt selfcheck`（与独立工具 `python tools/selfcheck_backtest.py` 同一实现
`btf.app.run_selfcheck`，同参数报告逐字节一致）。**不加入 `bt check` 10 项**
（`bt check` 保持 10/10 口径）；`bt run` 零改动，发布前显式执行自检。

### 13.1 命令与退出码

```bash
bt selfcheck --run <run_id|run_dir> [--out PATH] [--out-dir DIR] [--signoff-dir DIR] \
    [--evidence-dir DIR] [--ledger PATH] [--scan-root DIR ...] [--whitelist PATH] \
    [--as-of YYYY-MM-DD] [--json]
```

- 退出码：`0` = 30 条均 `PASS` 或合规 `WAIVED` / `NOT_APPLICABLE` 且无全局错误；
  `1` = 任一 `FAIL`/缺证据/未签/过期/lint 命中/阈值不达标/`errors` 非空；
  `2` = 用法或 IO 错（run 不存在、manifest 不可读、`--as-of` 非法、报告写盘失败）。
- 默认输出：`<OUTPUT_DIR>/selfcheck/<run_id>/selfcheck_report.json`（`selfcheck.v1`）；
  **只写 `--out` 一个文件**（原子写），禁写 run 目录 / signoff / evidence / ledger；
  同输入（run 产物 + evidence + signoff + ledger + 扫描源 + `--as-of`）⇒ 报告逐字节一致。
- stdout 恒列 30 行 `#NN <STATUS> <modes> [owner] <title>`（非 PASS 附 `reason_code`）
  + `SUMMARY ... exit=..` + `report: <path>`（**不静默通过**）。
- 报告注入（opt-in）：`bt report --run <id> --selfcheck`（取默认路径）或
  `--selfcheck-report PATH` 在「假设与披露」后、「复现说明」前插入「回测自检（30 条上线清单）」
  章节；不传时 HTML 与旧版逐字节一致，注入后幂等；缺报告 ⇒ stderr + rc=2。

### 13.2 30 条矩阵（单一真源 `btf/analytics/selfcheck.py::SELFCHECK_ITEMS`）

形态：`T`=pytest junit 证据 · `L`=AST 静态 lint · `R`=run 产物/证据 JSON 计算 ·
`S`=人工签字 · `N/A`=书面不适用+签字。缺证据一律 `FAIL(missing_evidence)`，不自动豁免。

| # | 形态 | owner | 判据摘要 | 证据 |
|---:|---|---|---|---|
| 1 | R,T | engine | seeded 随机事件流经 `golden_refcalc` vs 引擎：PnL 误差 <0.01% NAV、无 panic | junit |
| 2 | T | engine | T+1/停牌/涨跌停/ST 测试过；新股/次新无独立执行规则（如实披露） | junit |
| 3 | L,R,T | strategy | `price_view=nominal` 且 `ADJ_PRICE_FIELD` 0 命中；`adjusted` 须 `risk` WAIVED（禁止以名义记账判 PASS） | manifest/junit/lint |
| 4 | R,S,T | cost | `cost_model` 非 zero；分项级仅 flat_rate 可分别置零、价差未建模、跨夜现金账户 N/A；`risk` WAIVED | junit + 签字 |
| 5 | N/A,S | risk | 现金账户无融资/杠杆/保证金/强平；`na_5_margin.json` + `risk`/`strategy_owner` NOT_APPLICABLE | 证据+签字 |
| 6 | R,T | data | root `test_financial_pit`/`test_pit_conformance` + btf loader/ctx 全过；披露 `available_at≡knowledge_time` | junit |
| 7 | T | data | `available_at = ann_date + 1 交易日`（CF3 四界点） | junit |
| 8 | R,S,T | data | 行业/指数 PIT 测试过；评级/ESG 未接入（`na_8_rating_esg.json` + `risk`/`strategy_owner` WAIVED） | junit+证据+签字 |
| 9 | L | strategy | `FULL_SAMPLE_STAT`/`SCALER_FIT`/`WINSORIZE_FULL` 未豁免命中=0 且扫描文件>0 | lint |
| 10 | L,T | strategy | `ROLLING_NO_MIN_PERIODS` 0 命中 + 跨截面/expanding `min_periods` 夹具测试过 | lint+junit |
| 11 | R,T | engine | RC-10 双时间戳断言测试过 + events `payload.order.created_at` < fills `fill_date`（按 order_id） | junit+run |
| 12 | T | strategy | next_open/history 截止 + 策略级 off-by-one 夹具测试过 | junit |
| 13 | L,R,S | strategy | `BFILL_FFILL` 0 命中 + `fill_policy.json`（`covers_future_observations=false`）+ 非 none 须 `strategy_owner` 签字 | lint+证据+签字 |
| 14 | R,T | data | 退市披露测试过 + `coverage_report.json`（run_id 一致、`reconciled=true`、`n_delisted_missing=0`） | junit+证据 |
| 15 | N/A,S | risk | 无 CUSIP/ISIN 映射（`ts_code` 主键）；`na_15_identifier.json` + 双角色 NOT_APPLICABLE | 证据+签字 |
| 16 | R,T | experiment | 台账可读且本策略有 `counted_in_N` 记录（`available`） | `experiment_log/experiments.jsonl` |
| 17 | R,T | experiment | `narrow`/`broad`/`used=max(narrow,broad)` 完整输出且 available | 台账 |
| 18 | R,S,T | risk | `PSR(0)≥0.95` 且 `DSR(N_used)≥0.95`；否则 `risk` WAIVED 或 FAIL（数值如实披露，`rf_unadjusted=true`） | snapshots+台账 |
| 19 | R,S,T | analytics | `sr_period > E[max SR | N_used, T]`；否则 `risk` WAIVED 或 FAIL | snapshots+台账 |
| 20 | R,S,T | analytics | WF 证据有效折≥2；`|IS−OOS|<1.0` 且 win_rate/盈亏比/最大回撤量级一致；否则 `risk` WAIVED/FAIL；缺证据 FAIL | `walkforward_report.json` |
| 21 | R,S,T | analytics | `optimize_report.json` 的 `perturbation.deltas` 含 0.1、`sensitive=false` 且 `coverage.all_numeric_params_covered=true`；否则 `risk` WAIVED/FAIL | `optimize_report.json` |
| 22 | R,S,T | analytics | 月收益（月内 `daily_return` 复利）前 5 正贡献月之和 / 总收益 ≤0.50；总收益≤0/正贡献月<5/超阈值 `risk` WAIVED/FAIL | snapshots |
| 23 | R | analytics | 必披露 `skew/kurt/max_drawdown/longest_underwater_days/max_recovery_days/unrecovered_days`（未恢复 `max_recovery_days=null` 语义） | snapshots |
| 24 | R,S,T | analytics | WF 证据每折 `direction*sharpe>0`；否则 `risk` WAIVED/FAIL；缺证据 FAIL | `walkforward_report.json` |
| 25 | R,S,T | risk | `narrow≥n_trials_optimize`、`used≥optimize.n_trials`；`nested_cv.json` `performed=true`；否则 `risk` WAIVED/FAIL（本单不建 nested CV 引擎） | `nested_cv.json` |
| 26 | R,S | release | `capacity_curve.json` 合法 + 三方签字（不建容量引擎，实现另案） | 证据+三方签 |
| 27 | R,S | release | `tca_calibration.json` 合法 + 三方签字（真实 TCA 数据依赖另案） | 证据+三方签 |
| 28 | R,S | release | `exit_policy.json`（四类触发条件齐全）+ 三方签字（退出实现另案） | 证据+三方签 |
| 29 | R,S | release | `paper_live.json`（纸面/小额实盘各≥28 天且 `oos_consistent=true`）+ 三方签字（无 paper/live 链路） | 证据+三方签 |
| 30 | R,S | release | `dsr_limitations.json`（`acknowledged=true`、`limitations` 非空）+ 自检自动填 N/σ_SR/T/skew/kurt/annualization/rf/iid + 三方签字 | 证据+三方签 |

### 13.3 证据目录与 schema

```
回测产物/selfcheck/<run_id>/
├── selfcheck_report.json          # 自检唯一产物（selfcheck 原子写）
└── evidence/                      # 证据输入（人工/工具落盘；selfcheck 只读）
    ├── junit*.xml                 # pytest --junitxml（可多个，跨套件合并；classname/name 匹配）
    ├── walkforward_report.json    # #20/#24（bt validate walk-forward --out）
    ├── optimize_report.json       # #21/#25（bt optimize --out --perturb 0.1）
    ├── nested_cv.json             # #25（schema nested_cv.v1）
    ├── fill_policy.json           # #13（fill_policy.v1）
    ├── coverage_report.json       # #14（coverage.v1，run_id 须一致）
    ├── na_5_margin.json / na_8_rating_esg.json / na_15_identifier.json  # #5/#8/#15 N/A 证据
    ├── capacity_curve.json / tca_calibration.json / exit_policy.json /
    │   paper_live.json / dsr_limitations.json                           # #26–#30 证据
    └── lint_whitelist.json        # 可选：per-run 白名单（覆盖仓基线）
```

所有证据 JSON：UTF-8 可解析、顶层 object、`schema_version` 精确匹配；缺失/不可解析/
字段非法 ⇒ 对应项 FAIL（`missing_evidence` / `invalid_evidence`），不静默跳过。

### 13.4 签字（signoff）

目录：`回测产物/signoff/<run_id>/*.json`（`--signoff-dir` 可覆盖），单文件单签字：
`schema_version="signoff.v1"`、`item_id`(1–30)、`role ∈ {risk, compliance, operations,
strategy_owner}`、`owner`、`signed_at`(YYYY-MM-DD ≤ as_of；未来签字 FAIL
`signoff_future_dated`)、`expires_at`（缺省 `signed_at+180 天`；`as_of > expires_at` ⇒
`signoff_expired`）、`decision ∈ {PASS, WAIVED, NOT_APPLICABLE}`（WAIVED/NA 必填非空
`reason`）、`evidence_path`（必填非空**相对**路径，不得绝对/含 `..`；文件须存在于
evidence 目录且非空，否则 `invalid_evidence_path`）。同 `(item_id, role)` 重复 ⇒
`duplicate_signoff`；不可解析/字段非法 ⇒ 该项 `invalid_signoff`（缺 item_id ⇒ 全局
`errors` 非空 → rc=1）。

必需角色：**第 4 组 #26–#30 须 `risk + compliance + operations` 三方齐签**（全 PASS 且
证据 `completed=true` → PASS；含 WAIVED 且无 NA → WAIVED；全 NA → NOT_APPLICABLE；
PASS+NA 混合 `inconsistent_signoff`；completed=false 却全签 PASS `inconsistent_evidence`）；
#5/#15 须 `risk + strategy_owner` 均 NOT_APPLICABLE；#8 须两者均 WAIVED；#3/#4 与阈值类
（#18–#22/#24/#25）不达标时须 `risk` WAIVED（#4 理由须含分项级/价差/跨夜口径）；#13
`policy != "none"` 须 `strategy_owner` 签字。**校验器只读**：无写签字/生成默认 PASS 的
API；自检运行前后 signoff/evidence 目录哈希不变。

### 13.5 中央台账与 N 口径

`回测产物/experiment_log/experiments.jsonl`（append-only JSONL；
`btf/experiment/ledger.py` 为唯一写 API，写入经 `O_CREAT|O_EXCL` 锁文件 + 重试 +
`flush`+`os.fsync`，坏行/坏 schema `read_records` fail-loud 含行号；无删改 API）。
`tools/log_experiment.py --run <id>` 为唯一追加 CLI：

```bash
python tools/log_experiment.py --run <run_id> [--n-scope narrow|broad] \
    [--n-trials-batch N] [--no-count] [--params JSON|@file] [--params-hash STR] \
    [--command STR] [--script STR] [--operator STR] [--note STR] [--ledger PATH]
```

N 口径：狭义 `narrow` = 本策略本报告选择过程 `counted_in_N=true && n_scope="narrow"` 的
`n_trials_batch` 之和；广义 `broad` = 团队/历史累计 `counted_in_N=true && n_scope="broad"`
之和（跨策略）；`used = max(narrow, broad)`；两者均为 0/缺失 ⇒ `used=null`（**禁止默认
N=1**）⇒ #16/#17/#18/#19/#25 FAIL（`n_unavailable`）。

### 13.6 静态 lint 与白名单

- 扫描根：仓 `btf/`（`btf/**/*.py` + `examples/**/*.py`）＋ `--scan-root` 追加目录
  （排除路径含 `tests` / `tools` / `benchmarks` / `__pycache__` / `btf_datasets`）＋
  manifest `run.strategy`/`run.strategy_paths` 定位的仓外策略模块（全部找不到 ⇒ lint
  相关项 FAIL `strategy_source_missing`；扫描文件=0 ⇒ `no_source_scanned`）。
- AST + 轻量来源追踪（不执行/不 import 被扫代码）：`.rolling(...)`/`.expanding(...)`/
  `.groupby(...)`/`.resample(...)`/`.ewm(...)` 赋值、下标切片/布尔掩码赋值及其传递
  闭包视为 safe 来源；注释/字符串不参与匹配。
- 规则：`FULL_SAMPLE_STAT`（全样本 `.mean/.std/.var/.median/.quantile/.skew/.kurt`）、
  `SCALER_FIT`（StandardScaler/MinMaxScaler/RobustScaler/PCA 及拟合）、
  `WINSORIZE_FULL`、`ROLLING_NO_MIN_PERIODS`、`BFILL_FFILL`、`ADJ_PRICE_FIELD`、
  `PARSE_ERROR`（语法错误不静默跳过）。`ADJ_PRICE_FIELD`（复权价字段标识符）**仅约束
  策略源/仓外源码**（`strategy/`、`examples/`、`scan/` 路径前缀）——仓内核心数据层
  （`btf/data/adjust.py` 等）合法引用 `adj_factor`，不适用该规则；其余 5 条规则扫描全部源
  （仓内 `btf/` 基线实测 0 findings）。
- 白名单：`<evidence>/lint_whitelist.json`（存在时）优先，否则仓基线
  `tools/selfcheck_whitelist.json`（`{"schema_version":"selfcheck_whitelist.v1","entries":[]}`）；
  每条须 `{file, rule, reason, expires}` 四元组；`as_of > expires` 不豁免且记入
  `whitelist_expired`；未知 rule 忽略并记 warning。

### 13.7 局限与边界

- **文件级电子签字可被伪造**：自检仅做结构/时效/证据存在性校验，防伪造由人工评审兜底；
  校验器只读、不生成签字。
- **本单不建实现**：nested CV 引擎、容量估计引擎、真实 TCA 采集、策略退出机制、
  paper/live 交易链路、保证金/杠杆引擎 —— 对应条目以 WAIVED/NOT_APPLICABLE + 书面理由 +
  证据 + 签字收口；业务需要时另立需求。
- **#3 口径**：默认 `run.price_view=adjusted`（qfq 价格水平喂策略）不满足「未复权价格
  水平」；须 `nominal` 或 `risk` WAIVED 签字并写明具体理由/证据。
- **#21 覆盖**：`bt optimize --perturb` 当前只扫 top1 数值参数邻域；`coverage` 缺省视为
  未全参数覆盖 ⇒ 不达标时须 WAIVED/FAIL，不得冒充全参数通过。
- **#22 边界**：月数为 0 ⇒ FAIL；总收益 ≤0 或正贡献月 <5 ⇒ WAIVED/FAIL（不静默通过）；
  `top5_share <= 0.50` 为 PASS（边界 PASS）。
- **#23 语义**：`max_recovery_days` 有水下段但均未恢复时为 `null`（字段保留不省略）；
  `longest_underwater_days`/`unrecovered_days` 按快照点数计。
- **依赖边界**：自检仅标准库 + `btf.analytics.inference`（无 pandas/sklearn/scipy；依赖
  预算 8/8 不变）；`viz` 不 import `analytics`/`experiment`，`analytics` 不 import
  `experiment`；`metrics.json` 15 项与 `metrics_digest` 语义不变。

---

## 14. S6 阈值治理与监控重放（REQ-20261218-02 D2 / B6）

- **阈值配置单一真源**：`btf/config/thresholds.v1.json`（包内资源，git 版本化；14 条规则，
  schema 见 `btf/schemas/thresholds.v1.schema.json`）。每条含治理字段
  `owner/who/why/approver/effective_from/expiry/version/change_log/data_gaps`。
  - 加载器 `btf.config.thresholds.load_thresholds(path=None, *, as_of=None, allow_future=False)`：
    fail-loud（`ConfigError`）覆盖坏 JSON/schema 不符/未知字段/`schema_version` 错/id 重复/
    `version != len(change_log)`/`change_log.at` 非严格升序/`effective_from` 晚于 `as_of`
    （`allow_future=True` 放行）/`expiry <= effective_from`；
  - 过期（`expiry < as_of`）⇒ 规则 `expired=true`/`effective=false` + `WARN_EXPIRED`
    （logger.warning + `warnings`），**不参与告警评估**；
  - 路径覆盖白名单：显式 `path` 或环境变量 `BTF_THRESHOLDS_PATH` 解析后须位于
    `btf/btf/config/` 下且文件名匹配 `thresholds*.json`（否则 `ConfigError`）；
  - 输出 `source`（`"default"` 或路径）与 `file_sha256`（`sha256:<hex>`）；`meta()`
    序列化为 `thresholds_meta`。
- **独立硬上限**：`L5_single_weight_p1`（`independent_hard_limit=true`，`threshold=0.20`，
    允许区间 10%–25%）`source="hard_limit"`，**不读策略 `risk.rules.max_weight`**；
    监控工具取更严 `effective = min(硬上限, 策略 max_weight)`（策略缺省/≤0 ⇒ 硬上限），
    `strategy_value` 原值双显示，策略宽于硬上限 ⇒ `wide_policy_warning=true` 并以生效值告警。
- **监控重放工具** `python tools/s6_monitor.py --run <run_dir> [--out <dir>] [--thresholds <path>] [--as-of YYYY-MM-DD] [--json]`：
  只读 btf run 产物生成 `monitor.v1`（`layers` L1–L6 + `alerts` + `alert_summary` +
  `circuit_breaker_simulation` + `thresholds`（14 键）+ `thresholds_meta`）。
  仅 stdlib + numpy + btf（无 pandas/scipy/pyarrow）；**所有比较阈值只来自 thresholds.v1**
  （`TOTAL_COST_HIGH`/`PSR_LOW`/`DSR_LOW` 等无硬编码）；确定性不写墙钟——`as_of`
  替代 `generated_at`（`--as-of` 缺省取 run 末快照 date），同输入同参数逐字节一致；
  默认输出目录 `回测产物/derived/s6_monitor/`；退出码 0 成功 / 1 run 数据错 / 2 用法或阈值配置错。
  熔断仅为**跑后重放模拟**（不执行动作；实时熔断/接口属 B7 另立需求）。
- **B7-A 最小闭环（REQ-20261220-01，2026-12-20）**：三个独立工具（`btf/tools/`，仅 stdlib +
  btf + 同目录模块；不改 `thresholds.v1.json`、不改 `s6_monitor.py` 行为、不改 `btf/btf/**`、
  不新增依赖；不接券商、不下真实订单、无网络；输出固定 disclaimer——本地准实时/影子干跑，
  不代表实盘实时监控或实时熔断）：
  - `python tools/s6_governance.py [--thresholds <path>] [--as-of YYYY-MM-DD] [--json] [--out <json>]`
    —— opt-in 治理校验（`governance.v1`）：逐规则 `APPROVER_UNSIGNED`（approver 空/占位词
    待确认/待签认/待定/pending/tbd）、`EXPIRY_MISSING`（expiry=null）、`EXPIRY_PASSED`
    （expiry < as_of）；任一违规 ⇒ `passed=false`/rc=1，阻断 paper 与 arm；`violation_counts`
    恒含 3 键；缺省不落盘；现状（2026-12-20 用户授权，回执 `REQ-20261220-02-C1-20261220`）：
    `thresholds.v1` 14 条 `approver=用户授权（2026-12-20）`、14 条 `expiry=2027-03-31`、规则
    `version=2`、`change_log` 追加 2026-12-20 条目并保留原条目、阈值数值零变更，默认
    `s6_governance` rc=0；
  - `python tools/s6_live_monitor.py --run <run_dir> [--out <dir>] [--thresholds <path>]
    [--as-of YYYY-MM-DD] [--mode {dry_run,paper}] [--json]` —— 本地准实时巡检（one-shot）：
    只读 run 产物，评估复用 `s6_monitor.build_monitor`；默认 `dry_run`（无论治理是否通过都
    写出并列出 violations 计数/≤10 样本）；`paper` 需治理通过，否则 rc=1 且零文件写出；
    输出目录缺省 `回测产物/derived/s6_live_monitor/`：`live_<run_id>.json`
    （`s6_live_monitor.v1`）、`latest.json`、`audit.jsonl`（append-only；EVALUATION/ALERT/
    BREAKER_FIRST_TRIGGER/PAPER_DRYRUN 按键去重，重复运行逐字节一致）；paper 通过时另写
    `shadow_<run_id>.json`（`shadow_dryrun.v1`）+ `paper_fills.jsonl`（消费 `order_submitted`
    订单意图且 `created_at <= as_of`，按 `order_id` 匹配 `fills.jsonl`：SIMULATED_MATCH /
    UNFILLED_SHADOW，`fill_rate = n_matched/n_orders`，0 订单为 null）；`--as-of` 缺省取 run
    末快照 date；无墙钟；退出码 0/1/2；
  - `python tools/s6_kill_switch.py [--state-dir <dir>] [--thresholds <path>]
    [--as-of YYYY-MM-DD] <command> [options]` —— 独立本地状态机（`kill_switch.v1`）：
    `DISABLED`（默认，无状态文件即此态）/`ARMED`/`TRIGGERED`/`HALTED`；`status` 只读零写入；
    `arm` 前置 = 治理 `passed=true`（否则 rc=1 零写入）；`trigger --reason <text>
    [--source manual|auto]`（ARMED→TRIGGERED）；`sync --run <run_dir>`（ARMED 时按
    `s6_monitor` 熔断模拟自动转移：`triggered` 任一为真或 `state_reached ∈ {SOFT_HALT,
    HARD_HALT}` ⇒ `source=auto`、`reason=auto:<首个触发键>`；干净 run 保持 ARMED 不追加）；
    `halt --reason`（ARMED|TRIGGERED→HALTED）；`reset --reason`（TRIGGERED|HALTED→DISABLED）；
    `state.json` + `audit.jsonl`（`seq` 递增；同 as_of 同命令重复 = no-op，逐字节不变）；
    缺 reason/非法转移 rc=1 零写入，坏 state rc=2；缺省状态目录
    `回测产物/derived/s6_kill_switch/`；退出码 0/1/2；
  - 边界：以上仅为本地干跑/审计能力，不宣称 S6 Phase2/3 上线、实时熔断或实盘监控；
    模拟网关/OMS、pre-trade、R1–R9 对账、实时 L1–L6、回测↔模拟一致性等不在本批（见
    REQ-20261220-01 03 §2.3）。

---

## 15. 独立数据质量门禁（REQ-20261218-02 D3 / B2）

- **定位**：`tools/check_data_assertions.py` —— 独立门禁（**不改 `bt selfcheck` 30 条、不进
  `bt check` 10 项、不新增 CLI 命令族/子命令**）；只读 `D:\全量数据` / 研究缓存 /
  `代码/tools/db/data/known_gaps.json`；依赖仅 stdlib + numpy + pyarrow + btf（+ 只读
  加载 `代码/config/tables.py` 常量）。
- **CLI**：`python tools/check_data_assertions.py [--data-root <dir>] [--as-of YYYYMMDD]
  [--run <run_dir>] [--out <json>] [--json] [--only <ids>] [--self-test]`；退出码
  **0 无 FAIL（可含 PASS/UNKNOWN/SKIP）/ 1 有 FAIL / 2 用法/配置/IO 错**。
  `--data-root` 缺省取 `<工作区根>/全量数据`（若存在）否则 `MARKET_DATA_DIR.parent`；
  `--as-of` 缺省取只读 trade_cal 最新开市日（≤ daily 最新交易日；缺则 daily 最新；仍缺 rc=2）；
  `--run` 未提供时 run 作用域 6 项（#1/#4/#5/#8/#9/#17）记 `UNKNOWN`（reason="no --run"）；
  `--out`/`--json` 同构 `data_assertions.v1`（键排序、无墙钟，同数据同参数逐字节一致）。
- **15 项断言**（REQ-20261220-01 C3 新增 #1/#3/#4/#8/#17；`--run` 作用域
  #1/#4/#5/#8/#9/#17）：#1 PIT ST 历史口径 + 退市窗口数据面（`data_quality_report`
  `st_source=="namechange"` 且 `st_pairs_count` 非 bool int ≥0；`stock_basic` 四列 +
  `namechange` 四列齐备；`namechange.name` 至少 1 行含 ST，否则 FAIL）；
  #3 数据层复权字段命名守卫（`daily`/`fund_daily`/`index_daily` 最新年 schema 必含
  nominal 列且列名不得含 qfq/hfq/fwd/bwd/复权 或前缀 adj_/adjusted_，命中 FAIL；
  复权由 `adj_factor`/`fund_adj` 因子表承载）；#4 研究代码 `report_date` 静态 AST 守卫
  （strategy_paths + 仓内 fixtures 命中 Name/Attribute/keyword/Constant `report_date` →
  FAIL，财报联表须按 ann_date；无文件可扫 UNKNOWN）；#8 可交易池/限价质检披露
  （`ok is True`、CC-1/CC-2/CC-3/CC-5 均 ok、CC-5 findings 仅允许 `CC-5-NP`、
  `extra.full_day_suspensions` 非 bool int ≥0、`extra.clauses` 五键齐备）；
  #17 run 级 `data_version` + 表级指纹强制断言（anchor_date 8 位 / content_hash
  `sha256:<hex>` / tables 非空 / tables_detail 覆盖且 row_count>0、sample_hash hex
  len≥16、fingerprint_version≥2）；#13 未来视图变质（tmp PIT fixture + 四 PIT 访问器注入未来行 as_of 前
  逐位不变）；#14 decision_date 前挪一天子集（as_of=d−1 ⊆ as_of=d 按主键计数）；
  #15 财务表 `ann_date >= end_date`（`config.tables.NEGATIVE_LAG_EXCEPTIONS` 四元匹配
  放行且例外须含 exception_id/reason/status=="known_exception"；缺表/缺列 UNKNOWN）；
  #16 `fina_indicator` 单版本/latest-only 声明（REVISION_POLICY 非空 +
  `PIT_DEDUPE['fina_indicator']['latest_by']==[]`）；#18 `known_gaps.json` 结构断言
  （重复键/非法桶/缺必填结构 FAIL；`_comment*`/`_audit`/`market_e_count`/
  `fund_basic_status_nan` 豁免；前后 sha256 一致）；#19 `stock_basic` 退市一致性
  （REQ-20261218-01 D2-NF5：`list_status='D' ⇒ delist_date` 非空；`delist_date` 非空∧
  `list_status!='D'` 须命中 `tools/data_assertions_exceptions.json` 登记例外，否则 FAIL；
  `review_by < as_of` 过期 FAIL；未使用例外只记 `stale_exception` 不 FAIL；必填/四元缺失
  rc=2；缺表/缺列 UNKNOWN）；#2 退市/并购/借壳计数
  （namechange 关键词清单：退市=退市/终止上市、并购=并购/重大资产重组、借壳=借壳/重组上市；
  run 快照并集或 market 作用域；缺源表 UNKNOWN）；#10 daily/daily_basic 日期 ⊆
  trade_cal 开市日 + 时区感知 timestamp 列 FAIL；#5 AST 扫描 strategy_paths + 仓内模板
  的 `rolling(..., center=True)`/`center = True` FAIL；#9 VPP 有效值 ∈ (0, 0.30] 且披露。
- **3 类分钟级告警（15m 流式只读）**：`alert_dup`（重复主键占比 **>1‰** 触发，恰 =1‰
  不触发）；`alert_quiet`（**15m 等价语义**：≥1 根零量 15m K 线 ≈>5 分钟，**不能检测
  <15 分钟静默**——docstring/evidence/notes 三处披露）；`alert_monotonic`（同 code 时间戳
  非严格递增，保持文件原序并含跨分区回退）。白名单
  `tools/data_assertions_whitelist.json`（四元组 `{file,rule,reason,review_by}`；缺项/
  非法 → rc=2；`review_by < as_of` → 过期 FAIL 且不豁免）。
- `--self-test`：仅合成注入（干净样本 + 3 类告警正例 + 白名单过期 + #19 退市一致性正负 5 例），
  只写系统临时目录，rc=0/1。

---

## 16. 非财务质量防御性守卫（REQ-20261218-01 D2）

- **非正限价（NF2）**：`domain/market.py::valid_limit_price(v)` / `valid_limit_prices(up, down)`
  （有限且 >0 才有效；None/NaN/±inf/≤0 → False）为统一口径出口。
  `data/state.py::StateSynthesizer` 装载 `stk_limit` 年表即把非正/非有限侧置 None
  （`_limits`/`_limit_day` 同源，不把 0/负值送入比较）；`limit_nonpositive_count` +
  样本 ≤3 经 `degraded_notes()` 披露（同一行只计一次）；构造参数 `strict_limits: bool = False`
  （默认 warn；True 遇非正限价 `ValueError` fail-loud）。`execution/handler.py`
  `NextOpenHandler._check` 涨跌停拒单加 `valid_limit_price` guard（`limit_up_price=0` /
  `limit_down_price=0` 不再误拒 `LIMIT_UP`/`LIMIT_DOWN`；正限价与 `None` 语义不变）。
  `data/quality.py::_check_cc5_limit` 以同口径剔除非正限价行（不计入 `ok_rows` 亦不计入
  冲突），输出非阻断告警 finding `CC-5-NP`（n=剔除行数、样本 ≤3；`NON_BLOCKING_RULES`
  含 `CC-5-NP`；正常全正限价冲突/计数不变）。
- **退市一致性（NF5）**：独立门禁 `#19` + 例外登记文件 `tools/data_assertions_exceptions.json`
  （schema `data_assertions_exceptions.v1`，当前 `entries=[]`——NF5 1 行修正已于 2026-12-19
  完成：`changed=1`，`list_status@636 'L'->'D'`，回执 `REQ-20261218-01-NF5-fix-20261219.md`；
  原例外 `NF5-688496-20261219` 已移除；`stale_exceptions=[]`）。
- **截面/弃用/停牌口径（NF1/NF3/NF4）**：`config/tables.py::SNAPSHOT_ONLY_TABLES`（`index_member_all`
  当前行业快照，禁止作历史源）与 `DEPRECATED_TABLES`（`share_float` 弃用、读取拦截）；
  `quality._full_day_suspensions` docstring 明注 `suspend_timing` 全表 99.58% 为空、
  仅 `suspend_type` S/R 可用、不得用 `timing` 做盘中判断。
