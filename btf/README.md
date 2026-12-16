# btf — A 股日线回测工具

> 版本 **7.0.0**（单一真源 `btf/_version.py`）｜Python 3.13｜单人本机使用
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
bt --version          # btf 7.0.0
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
├─ tools/            常驻工具 28 个（门禁脚本 / 对账 / 复跑 / 冷备 / 审计）
├─ tests/            1490 项（l1–l5 + smoke 五层）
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
  `ctx.industry` 读取的 `index_daily` / `index_dailybasic` / `daily_basic` /
  `fina_indicator` / `income` / `index_classify` / `index_member_hist` 默认**不在**
  `data_version` 表集内——需在配置显式声明，如 `data.extra_tables: [index_daily]`。
  白名单为八表（`daily_basic` / `fina_indicator` / `income` / `index_classify` /
  `index_daily` / `index_dailybasic` / `index_member_hist` / `index_weight`，真源
  `btf/data/tables_meta.py::EXTRA_TABLES_ALLOWED` 与 Schema `enum` 双处同源；
  REQ-20261216-01 由三表扩为八表）；
  **声明即契约**：表缺失或零行 ⇒ 装配期 `ConfigError`（内存 Feed 同样拒跑）。
  `universe.source=index` 时 `index_weight` **自动**纳入，无需声明
  （REQ-20261213-02）；新表不入 `anchor_date` 水位（`_PRICE_TABLES` 不变）。

---

## 6. 常用命令

**14 命令族**（单一真源 `btf/cli/main.py::COMMANDS`，含 `adhoc`——7.x 保留、仍可用）。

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
| `bt cold-backup` | 跨版本源码冷备（`--verify DIR` 校验既有冷备） |
| `bt config-check <yaml>` | 仅校验配置（不跑） |

工具类（`tools/`）：`schema_guard.py` 配置键一致性 · `feed_universe_check.py` feed↔标的路由预检 · `zero_fill_check.py` 零成交普查 · `stkdiv_audit.py` 送转审计 · `delist_audit.py` 退市残仓审计 · `cold_backup.py` 冷备。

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

## 8. 四条纪律（不是建议，是硬约束）

1. **可复现性优先于便利**。同一份配置跨版本跑出不同数字，是不可接受的；宁可报错也不静默纠正。
2. **验证话术**：不以「全绿」作结论，必须附实测输出摘要。本仓的自检报告格式见历史发版自检归档 [`docs/releases/`](docs/releases/)（文件名保留当时版本号，不代表当前版本）。
3. **改动必须过门禁并在 `CHANGELOG.md` 追加条目**；架构性变更另需登记 `18-分步编码计划.md`。
4. **跨 7.0.0 边界不可比**：`is_suspended` 口径由「当天在 `suspend_d` 即停牌」
   改为「**仅 `S` 且 `suspend_timing` 为空**」——`R`（复牌）与盘中停牌不再判为
   不可交易（19 号 §172）。同日同配置若曾因此被拒单/剔除，改后可能成交/入选；
   **请勿跨 7.0.0 边界直接比较收益、回撤或持仓相关数字**。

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
- **已知数据瑕疵**：`index_weight` 有 1 条畸形日期行（`trade_date="2018 131"`，
  OBS-20261213-09）；纳入指纹后 `tables_detail.index_weight.date_min` 可能显示
  怪值——仅影响披露展示、不影响 digest，append-only 不清洗。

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

## 12. 基本面 / 估值 / 行业访问器（策略层只读）

REQ-20261216-01 新增三个只读访问器，守卫与 `valuation_history` / `index_history`
同构（未注入 loader ⇒ `RuntimeError`；`_guard_end` + `_guard_run_end`；
`n_bars <= 0` ⇒ `[]` 不触 loader；下界跨 `run.period.start`，`end` 截断在 ctx）：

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
  `pe_ttm / pb / total_mv / turnover_rate`，**`total_mv` 单位元**（库内万元
  ×10000，取 `tables_meta.DAILY_BASIC.conversions` 单一真源）；缺失保留
  `(date, None)` 行位、0/负值不剔除；无该 symbol 行（ETF）→ `[]`；缺年文件/
  缺列/重复 `trade_date`/非法日期 fail-loud。
- **`ctx.industry(symbol, end) -> str | None`** —— 数据源 `index_member_hist`（L1）
  + `index_classify`（loader `btf/data/industry.py`）。区间半开
  `in_date <= end < coalesce(out_date, 99999999)`（`end == out_date` 已退出）；
  重叠按日期版本 + 确定性消歧（`prefer_sw2014_closed` / `prefer_sw2021_new` /
  `latest_in_date` / `index_code_asc`），发生消歧计数 `overlap_resolved_count`
  且首次 `logger.warning` 披露；名称按 `src`（SW2014/SW2021）消歧；无分类/
  未覆盖/退市 → `None`；缺文件/缺列/非法日期/重复键/未分类 code fail-loud。
- **注入与缓存**：`runtime._run_engine` 每次 run 构造三个 loader 实例并注入
  `Engine` → `StrategyContext`（构造零 IO；按 symbol/字段缓存原始行，二次调用
  不增长 `load_count`）；未使用新访问器的策略/配置零额外读盘。
- **指纹**：三访问器涉及的 `daily_basic` / `fina_indicator` / `income` /
  `index_classify` / `index_member_hist` 均须经 `data.extra_tables` 显式声明才
  纳入 `data_version`（白名单八表，与 Schema `enum` 双源同源）；声明后新表也
  **不入** `anchor_date` 水位。与 `common.reader` 的逐位对拍见
  `代码/tests/test_pit_conformance.py`（CF1–CF7）。
