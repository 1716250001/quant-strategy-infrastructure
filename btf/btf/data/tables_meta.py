# -*- coding: utf-8 -*-
"""27 张核心表元数据登记（05 §9.4 数据字典的数字化）。

口径与架构文档一致（含终审勘误：E3 etf_limit=2019-06-26、E4 moneyflow=2008-01-02）；
主键/起点与 db_schema.json 快照对齐。单位换算在此声明、由 Feed 落地（1.4 契约）。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum


class Layout(Enum):
    """Parquet 物理布局（实测：by_year 16 表 / single 2 表 / metadata 3 表）。"""

    BY_YEAR = "by_year"  # {表}/{YYYY}.parquet，一年一文件含全市场
    SINGLE = "single"  # {表}/{表名}.parquet（宏观/静态/小快照）
    METADATA = "metadata"  # {主库}/metadata/{表名}.parquet


@dataclass(frozen=True)
class UnitConversion:
    """单位换算声明（05 §9.4：库内原始单位 → 契约单位）。"""

    field: str
    factor: float  # 契约值 = 原始值 × factor
    raw_unit: str
    contract_unit: str


@dataclass(frozen=True)
class TableMeta:
    """单表元数据：布局 / 日期列 / 契约起点 / 主键 / 单位换算 / 回测用途。"""

    name: str
    layout: Layout
    date_col: str | None  # 主时间列（YYYYMMDD 字符串；None=无日期列静态表）
    start: str | None  # 实测数据起点（YYYYMMDD；None=静态表）
    pk: tuple[str, ...]  # 逻辑去重主键
    conversions: tuple[UnitConversion, ...] = ()
    note: str = ""


# ── 股票行情与状态（T-01..T-08）──
DAILY = TableMeta(
    name="daily",
    layout=Layout.BY_YEAR,
    date_col="trade_date",
    start="19901219",
    pk=("ts_code", "trade_date"),
    conversions=(
        UnitConversion("vol", 100.0, "手", "股"),
        UnitConversion("amount", 1000.0, "千元", "元"),
    ),
    note="个股日线·不复权；撮合基准价",
)
#: 引擎（行情截面）读取 `daily` 的列集——**单一真源**（D11）。
#: `feed.bars/bars_of` 与 `state._close_table` 共用同一列集，使按年文件只解码一次
#: （状态侧 3 列是它的子集，`select` 投影零拷贝）。
DAILY_ENGINE_COLUMNS: tuple[str, ...] = (
    "ts_code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "vol",
    "amount",
)
#: 状态面板只消费的三列（`_close_table` 的 `select` 目标）。
DAILY_CLOSE_COLUMNS: tuple[str, ...] = ("ts_code", "trade_date", "close")
ADJ_FACTOR = TableMeta(
    name="adj_factor",
    layout=Layout.BY_YEAR,
    date_col="trade_date",
    start="19910703",
    pk=("ts_code", "trade_date"),
    note="复权因子；复权一律消费侧计算",
)
STK_LIMIT = TableMeta(
    name="stk_limit",
    layout=Layout.BY_YEAR,
    date_col="trade_date",
    start="20080102",
    pk=("ts_code", "trade_date"),
    note="涨跌停价（回测撮合硬约束）",
)
SUSPEND_D = TableMeta(
    name="suspend_d",
    layout=Layout.BY_YEAR,
    date_col="trade_date",
    start="20000104",
    pk=("trade_date", "ts_code"),
    note="停复牌；口径=当天在表即停牌",
)
NAMECHANGE = TableMeta(
    name="namechange",
    layout=Layout.BY_YEAR,
    date_col="start_date",
    start="19901201",
    pk=("ts_code", "start_date"),
    note="曾用名=ST 唯一来源（name 含 'ST' ∧ start≤d<end）",
)
DIVIDEND = TableMeta(
    name="dividend",
    layout=Layout.BY_YEAR,
    date_col="ex_date",
    start="19901231",
    pk=("ts_code", "end_date", "ann_date", "div_proc"),
    note="分红送转；仅'实施'态进入引擎；pay_date 两时点（N7-A/E5）",
)
STOCK_BASIC = TableMeta(
    name="stock_basic",
    layout=Layout.METADATA,
    date_col="list_date",
    start=None,
    pk=("ts_code",),
    note="股票列表；宇宙快照与退市口径（L/D/P）",
)
TRADE_CAL = TableMeta(
    name="trade_cal",
    layout=Layout.METADATA,
    date_col="cal_date",
    start=None,
    pk=("exchange", "cal_date"),
    note="交易日历唯一真源（至 2027-12-31）",
)

# ── 指数与估值（T-09/T-10/T-15/T-16）──
INDEX_DAILY = TableMeta(
    name="index_daily",
    layout=Layout.BY_YEAR,
    date_col="trade_date",
    start="19931014",
    pk=("ts_code", "trade_date"),
    conversions=(
        UnitConversion("vol", 100.0, "手", "股"),
        UnitConversion("amount", 1000.0, "千元", "元"),
    ),
    note="指数日线·基准收益",
)
DAILY_BASIC = TableMeta(
    name="daily_basic",
    layout=Layout.BY_YEAR,
    date_col="trade_date",
    start="19901219",
    pk=("ts_code", "trade_date"),
    conversions=(
        UnitConversion("total_mv", 10000.0, "万元", "元"),
        UnitConversion("circ_mv", 10000.0, "万元", "元"),
    ),
    note="每日估值；v7.7 L2 硬筛子数据源（MVP，H1）；circ_mv 万元→元",
)
INDEX_WEIGHT = TableMeta(
    name="index_weight",
    layout=Layout.SINGLE,
    date_col="trade_date",
    start=None,
    pk=("index_code", "con_code", "trade_date"),
    note="指数成分权重（月末快照）",
)
INDEX_DAILYBASIC = TableMeta(
    name="index_dailybasic",
    layout=Layout.BY_YEAR,
    date_col="trade_date",
    start="20040102",
    pk=("ts_code", "trade_date"),
    note="指数每日估值；v7.7 估值定锚（MVP，H1）",
)

# ── 事件与资金（T-11/T-13/T-14/T-17）──
NEW_SHARE = TableMeta(
    name="new_share",
    layout=Layout.SINGLE,
    date_col="ipo_date",
    start="20160122",
    pk=("ts_code",),
    note="IPO；次新股过滤",
)
MONEYFLOW = TableMeta(
    name="moneyflow",
    layout=Layout.BY_YEAR,
    date_col="trade_date",
    start="20080102",
    pk=("ts_code", "trade_date"),
    # REQ-20261217-02：全字段单位换算（vol 手→股 ×100；amount 万元→元 ×10000），
    # 与 config/tables.py §7f MONEYFLOW_VOL_FACTOR / MONEYFLOW_AMOUNT_FACTOR 双源同源
    conversions=(
        UnitConversion("buy_sm_vol", 100.0, "手", "股"),
        UnitConversion("buy_sm_amount", 10000.0, "万元", "元"),
        UnitConversion("sell_sm_vol", 100.0, "手", "股"),
        UnitConversion("sell_sm_amount", 10000.0, "万元", "元"),
        UnitConversion("buy_md_vol", 100.0, "手", "股"),
        UnitConversion("buy_md_amount", 10000.0, "万元", "元"),
        UnitConversion("sell_md_vol", 100.0, "手", "股"),
        UnitConversion("sell_md_amount", 10000.0, "万元", "元"),
        UnitConversion("buy_lg_vol", 100.0, "手", "股"),
        UnitConversion("buy_lg_amount", 10000.0, "万元", "元"),
        UnitConversion("sell_lg_vol", 100.0, "手", "股"),
        UnitConversion("sell_lg_amount", 10000.0, "万元", "元"),
        UnitConversion("buy_elg_vol", 100.0, "手", "股"),
        UnitConversion("buy_elg_amount", 10000.0, "万元", "元"),
        UnitConversion("sell_elg_vol", 100.0, "手", "股"),
        UnitConversion("sell_elg_amount", 10000.0, "万元", "元"),
        UnitConversion("net_mf_vol", 100.0, "手", "股"),
        UnitConversion("net_mf_amount", 10000.0, "万元", "元"),
    ),
    note="个股资金流向；v7.7 买点双条件（MVP，H1）；起点 2008-01-02（终审 E4）",
)
#: **T-25 `top_list`**（REQ-20261222-01 W2）：龙虎榜；同 `(ts_code,trade_date)` 多
#: `reason` 多行，`TopListLoader` 按可加量求和聚合（不 fail-loud）。
TOP_LIST = TableMeta(
    name="top_list",
    layout=Layout.BY_YEAR,
    date_col="trade_date",
    start="20080102",
    pk=("ts_code", "trade_date"),
    note="龙虎榜；同 (ts_code,trade_date) 多 reason 多行，TopListLoader 按可加量求和聚合",
)
#: **T-26 `stk_holdertrade`**（REQ-20261222-01 W3）：股东/高管增减持事件；同
#: `ts_code+ann_date` 可多行（逻辑键非唯一）；PIT `available_at = ann_date + 1 SSE 交易日`。
STK_HOLDERTRADE = TableMeta(
    name="stk_holdertrade",
    layout=Layout.BY_YEAR,
    date_col="ann_date",
    start="19940810",
    pk=("ts_code", "ann_date"),
    note="股东/高管增减持；事件多行（同 ts_code+ann_date 可多行，逻辑键非唯一）",
)
FINA_INDICATOR = TableMeta(
    name="fina_indicator",
    layout=Layout.BY_YEAR,
    date_col="end_date",
    start="19901231",
    pk=("ts_code", "end_date"),
    note="财务指标；ROE_WAA（年报缓存口径，PIT 按 ann_date）",
)
#: **T-22 `income`**（REQ-20261216-01）：利润表，`revenue_yoy` 因子源表 /
#: `ctx.fundamental_history` 数据源（PIT 按 `ann_date`，多版本按 `report_type`
#: + `update_flag` 选取）。主键与 `config.DB_AUDIT_PKEYS["income"]` 一致。
INCOME = TableMeta(
    name="income",
    layout=Layout.BY_YEAR,
    date_col="end_date",
    start="19901231",
    pk=("ts_code", "end_date", "report_type", "update_flag"),
    note="利润表；revenue_yoy 源表 / fundamental_history（PIT 按 ann_date）",
)
#: **T-23 `index_member_hist`**（REQ-20261216-01）：申万历史成分区间（L1/L2/L3）；
#: 行业 PIT 源（半开区间 `[in_date, coalesce(out_date, 99999999))`）。
INDEX_MEMBER_HIST = TableMeta(
    name="index_member_hist",
    layout=Layout.SINGLE,
    date_col="in_date",
    start="19901210",
    pk=("index_code", "con_code", "in_date"),
    note="申万历史成分区间；行业 PIT 源（L1，半开区间）",
)
#: **T-24 `index_classify`**（REQ-20261216-01）：申万分类映射（静态表，无日期列）；
#: 行业名称按 `src`（SW2014/SW2021）消歧。`date_col=None`：fast 档指纹走全列回退。
INDEX_CLASSIFY = TableMeta(
    name="index_classify",
    layout=Layout.SINGLE,
    date_col=None,
    start=None,
    pk=("index_code", "level", "src"),
    note="申万分类映射（静态表，无日期列；按 src 消歧）",
)
FX_DAILY = TableMeta(
    name="fx_daily",
    layout=Layout.BY_YEAR,
    date_col="trade_date",
    start="19380104",
    pk=("ts_code", "trade_date"),
    note="外汇/贵金属；奇点 XAU 依赖（backlog，R12；缺 BRLCNY 已知）",
)

# ── ETF（T-12，H1：奇点战法第一验收场景）──
FUND_DAILY = TableMeta(
    name="fund_daily",
    layout=Layout.BY_YEAR,
    date_col="trade_date",
    start="19980407",
    pk=("ts_code", "trade_date"),
    conversions=(
        UnitConversion("vol", 100.0, "手", "份"),
        UnitConversion("amount", 1000.0, "千元", "元"),
    ),
    note="ETF/基金日线；列同构 daily",
)
ETF_LIMIT = TableMeta(
    name="etf_limit",
    layout=Layout.BY_YEAR,
    date_col="trade_date",
    start="20190626",
    pk=("ts_code", "trade_date"),
    note="ETF 涨跌停价；起点 2019-06-26（终审 E3）——更早由 BoardRule 计算回退并披露",
)
#: ETF 复权因子（**RC-04，2026-10-05**；T-19，18 → 19 表）：份额折算 /
#: 不定期折算的**唯一来源**——`adj_factor` 只含股票，ETF 查该表必然无行
#: （原实现静默回落 1.0 ⇒ ETF 未复权价的折算日跳变污染回测价格序列）。
#: 起点经主库实测（`fund_adj/1999.parquet` 最小 trade_date = 19991022）。
FUND_ADJ = TableMeta(
    name="fund_adj",
    layout=Layout.BY_YEAR,
    date_col="trade_date",
    start="19991022",
    pk=("ts_code", "trade_date"),
    note="ETF 复权因子；ETF/LOF 复权唯一口径（股票走 adj_factor；RC-04）",
)
#: **ETF/LOF 分红（CL-2-H / R32′；19 号 §96.4；20 → 21 表，DOC-8 先行）**：
#: `ex_date` 份额不变、`pay_date` 现金到账 `qty × div_cash`；`div_cash` **即每份
#: 金额（禁除 base_unit）**；按 `(ts_code, ex_date)` 去重、只消费 `div_proc='实施'`。
#: 起点经主库实测（`fund_div` 最小 ex_date = 20070426，19 号 §92.2）。
FUND_DIV = TableMeta(
    name="fund_div",
    layout=Layout.BY_YEAR,
    date_col="ex_date",
    start="20070426",
    pk=("ts_code", "ex_date"),
    note="ETF/LOF 分红；div_cash 即每份金额；pay_date 两时点（ADR-20/R32′）",
)

#: **基金列表**（D-1／D-3；19 号 §255／§262）：CC-2 判定 20% 档 ETF 的
#: **跟踪标的**来源。物理路径 `metadata/fund_basic.parquet`（日更链路），
#: 主键 `ts_code`（完整带后缀）；`fund_type` 用于排除混合型/债券型。
#: `date_col` 必须保留 `list_date`：`fast` 档指纹要拼 `[date_col, ts_code]`。
FUND_BASIC = TableMeta(
    name="fund_basic",
    layout=Layout.METADATA,
    date_col="list_date",
    start=None,
    pk=("ts_code",),
    note="基金列表（benchmark / fund_type）；CC-2 20% 档判定（D-1/D-3）",
)

#: **两融明细**（REQ-20261223-05 U3-E；20 → 27 表）：融资/融券原值，
#: 含 ETF/LOF 原样保留；`available_at=trade_date` EOD；只读；主库 15 分区 2012–2026。
MARGIN = TableMeta(
    name="margin_detail",
    layout=Layout.BY_YEAR,
    date_col="trade_date",
    start="20120104",
    pk=("ts_code", "trade_date"),
    conversions=(),
    note="两融明细（融资/融券；含 ETF/LOF 原样保留；available_at=trade_date EOD；只读；2012–2026）",
)

#: 全部 27 表注册表（05 §9.4 + D-1；T-20 `fund_div` 为 CL-2-H/R32′ 新增；
#: T-22..T-24 为 REQ-20261216-01 新增 `income` / `index_member_hist` /
#: `index_classify`；T-25/T-26 为 REQ-20261222-01 新增 `top_list` /
#: `stk_holdertrade`；T-27 为 REQ-20261223-05 新增 `margin_detail`）
TABLES: dict[str, TableMeta] = {
    t.name: t
    for t in (
        DAILY,
        ADJ_FACTOR,
        STK_LIMIT,
        SUSPEND_D,
        NAMECHANGE,
        DIVIDEND,
        STOCK_BASIC,
        TRADE_CAL,
        INDEX_DAILY,
        DAILY_BASIC,
        INDEX_WEIGHT,
        INDEX_DAILYBASIC,
        NEW_SHARE,
        MONEYFLOW,
        TOP_LIST,
        STK_HOLDERTRADE,
        FINA_INDICATOR,
        INCOME,
        INDEX_MEMBER_HIST,
        INDEX_CLASSIFY,
        FX_DAILY,
        FUND_DAILY,
        ETF_LIMIT,
        FUND_ADJ,
        FUND_DIV,
        FUND_BASIC,
        MARGIN,
    )
}

#: `data.extra_tables` 白名单（**REQ-20261213-02** / OBS-20261212-18、-22；
#: REQ-20261216-01 扩为 8 表；REQ-20261217-02 扩为 9 表 +`moneyflow`；
#: REQ-20261222-01 扩为 11 表 +`stk_holdertrade`/`top_list`；
#: REQ-20261223-05 扩为 12 表 +`margin_detail`）：
#: 策略可经 ctx 访问器（`index_history` / `valuation_history` /
#: `fundamental_history` / `daily_basic_history` / `moneyflow_history` /
#: `industry` / `top_list_history` / `holder_trade_events` /
#: `margin_history`）或权重注入到达、但**不在基础表集内**的外部输入表。
#: 解禁外部缓存不走 `extra_tables`（经 `data.unlock_cache` 独立声明）。
#: 新增访问器须同步扩此常量 **与** `schemas/backtest.v1.json` 的 `enum`，
#: 否则 `extra_tables` 无法声明（单测 T9 双向断言防两处漂移）。
#: 声明即契约：表缺失/零行 ⇒ 装配期拒跑。
EXTRA_TABLES_ALLOWED = frozenset(
    {
        "daily_basic",
        "fina_indicator",
        "income",
        "index_classify",
        "index_daily",
        "index_dailybasic",
        "index_member_hist",
        "index_weight",
        "margin_detail",
        "moneyflow",
        "stk_holdertrade",
        "top_list",
    }
)


# ─────────────────────────────────────────────────────────────
# 标的路由（V3-1；M3 任务 6.3）——股票 / ETF·LOF / 指数 三表判定
# ------------------------------------------------------------
# 歧义处理（实证，必须双维判定）：`000xxx.SH` 是**沪市指数段**（上证指数
# 000001.SH），而 `000xxx.SZ` 是**深市主板股票**（平安银行 000001.SZ）
# ——后缀与代码段各自都不足以区分。
# ─────────────────────────────────────────────────────────────
#: 指数专用后缀（中证 / 国证）
INDEX_SUFFIXES = frozenset({"CSI", "CNI"})
#: 指数代码段（399/93x=深证与中证行业主题、H3x=国证、98x=国证产业）
INDEX_PREFIXES = ("399", "93", "H3", "98")
#: 沪市股票代码段（B 股 900 亦归 daily）
STOCK_PREFIXES = ("600", "601", "603", "605", "688", "689", "900")
#: 深市 / 北交所股票代码段前缀（两位）
STOCK_SHORT = frozenset({"00", "30", "20", "43", "83", "87", "92"})


def daily_table_of(symbol: str) -> str:
    """标的路由：股票 `daily` / ETF·LOF `fund_daily` / 指数 `index_daily`。"""
    code, _, suffix = symbol.partition(".")
    # 退市代码（tushare `T` + 原 6 位，如 T600018.SH = 原 600018 上港集箱）：
    # 按剥离后判定，否则落到 fund_daily 兜底（19 号 §183 B-3）
    if len(code) == 7 and code[0] == "T" and code[1:].isdigit():
        code = code[1:]
    if suffix in INDEX_SUFFIXES or code.startswith(INDEX_PREFIXES):
        return "index_daily"
    if code.startswith("000") and suffix == "SH":
        return "index_daily"
    if code.startswith(STOCK_PREFIXES) or code[:2] in STOCK_SHORT:
        return "daily"
    return "fund_daily"  # ETF/LOF（51x/56x/58x/159x/16x/50x）


def factor_table_of(symbol: str) -> str:
    """**复权因子表路由**（RC-04，2026-10-05）：股票 → `adj_factor`；ETF/LOF → `fund_adj`。

    判定**复用 `daily_table_of`**（同一套代码段/后缀逻辑）——禁止另写第二套
    判定（双真源必然漂移）。指数无复权因子（btf 内不复权指数），回落
    `adj_factor` 保持既有行为。
    """
    return "fund_adj" if daily_table_of(symbol) == "fund_daily" else "adj_factor"


# ─────────────────────────────────────────────────────────────
# feed↔标的 能力路由（D-2；19 号 §255）——`run` 与 `config-check` **共用**
# ------------------------------------------------------------
# `run` 用**实例**能力表（第三方 Feed 可写在 `__init__` 里，现行为必须保留），
# `config-check` 用**类属性**（不实例化 Feed）；两侧只共用「纯比对」与
# 「消息格式化」，避免第二个判断真源（19 号 §254-C）。
# ─────────────────────────────────────────────────────────────
def routing_conflicts(symbols: Iterable[str], caps: Iterable[str] | None) -> list[tuple[str, str]]:
    """标的 × 能力表 → `[(sym, 所需表)]`；`caps` 为 None/空 ⇒ 不判（第三方豁免）。"""
    if not caps:
        return []
    cap_set = frozenset(caps)
    return [(sym, daily_table_of(sym)) for sym in symbols if daily_table_of(sym) not in cap_set]


def format_routing_conflicts(
    conflicts: Iterable[tuple[str, str]], feed_name: str, caps: Iterable[str] | None
) -> list[str]:
    """路由冲突 → `run` 现行 item 文本（**逐字保持**；D-2 判据 D2-2/D2-5）。"""
    supported = sorted(caps or ())
    return [
        f"feed↔标的路由不匹配：{sym} 需要 `{table}` 表，但 data.feed="
        f"{feed_name} 仅支持 {supported}——请改用 data.feed="
        f"`mixed`（三表自动路由），或从宇宙移除该标的"
        for sym, table in conflicts
    ]


__all__ = [
    "INDEX_PREFIXES",
    "INDEX_SUFFIXES",
    "STOCK_PREFIXES",
    "STOCK_SHORT",
    "TABLES",
    "Layout",
    "TableMeta",
    "UnitConversion",
    "daily_table_of",
    "factor_table_of",
    "format_routing_conflicts",
    "routing_conflicts",
]
