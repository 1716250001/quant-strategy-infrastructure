# -*- coding: utf-8 -*-
"""
common/reader.py — 全量库统一读取层（布局无关）
================================================
为什么需要它
------------
全量库存在三种存储布局，下游若各自硬编码路径，一旦布局调整就要全量改代码：
    by_code   {table}/{ts_code}.parquet        一标的一文件
    by_year   {table}/{YYYY}.parquet           一年一文件
    single    {table}/{key}.parquet            单文件

本模块提供**布局无关**的读取接口：调用方只说"要哪张表、哪个标的、哪段区间"，
由本层自动适配当前布局。布局调整时**下游零改动**。

设计要点
--------
1. 布局自动探测 + 结果缓存（避免重复扫目录）
2. 兼容两种布局共存 —— 迁移可渐进执行，中途随时可用/可回滚
3. 读单标的时用 parquet 谓词下推（filters），避免全文件载入后再筛
4. 代码清单优先取元数据表（含退市股），不依赖"遍历文件名"

用法
----
    from common import reader

    # 取代码清单
    codes = reader.list_codes("daily")                  # 含退市
    codes = reader.list_codes("daily", listed_only=True) # 仅在市

    # 读单标的（自动适配布局）
    df = reader.read_code("daily", "600519.SH")
    df = reader.read_code("fund_daily", "510050.SH",
                          columns=["trade_date", "close"],
                          start_date="20260101", end_date="20260917")

    # 读区间全市场（用于截面扫描）
    df = reader.read_range("daily", start_date="20260901", end_date="20260917")

    # 迭代年度文件（需要自己控制读取时）
    for year, path in reader.iter_year_files("moneyflow"):
        ...

    # 财务四表 PIT 读取（REQ-20261215-01；as_of 必填、决策时点口径）
    df = reader.read_financial_pit("fina_indicator", "000001.SZ", "20260430",
                                   fields=["end_date", "ann_date", "available_at", "roe_waa"])

财务 PIT 读取口径（REQ-20261215-01，机读真源见 config/tables.py §7e）
-------------------------------------------------------------------
- 可见性唯一判据 `available_at <= as_of`（as_of 为决策时点、必填）；
  `available_at = ann_date + 1 交易日`，是**保守近似、非严格 bitemporal**（全库无 ingest_ts）。
- 财务四表按报告期 end_date 分区，只读 as_of 当年会漏掉跨年年报；本入口回看
  `lookback_months`（默认 15）个月，区间内缺年文件 fail-loud（PITPartitionMissingError）。
- `fina_indicator` 为**单版本存量**（keep_first_nonnull 先写入版），历史修订不可回放；
  三表按 `(ts_code, end_date, report_type)` 取最新 `ann_date`，同公告日取 `update_flag` 数值大者。
- 负滞后行默认排除；登记于 `config.NEGATIVE_LAG_EXCEPTIONS`（恰 3 行），
  `include_exceptions=True` 时追加返回；未登记负滞后/空 ann_date 走 stderr 告警，不静默剔除。
  `include_exceptions=True` 且 `table != "fina_indicator"` 时，异常行按请求 `report_type` 过滤，
  被过滤的非请求口径异常行若存在则 stderr 告警（不静默剔除）。
"""

import bisect
import os
import re
import sys
from datetime import datetime
from typing import NamedTuple

import pandas as pd
import pyarrow.parquet as pq

from common.parquet_store import list_parquet_files
from config import (
    DAILY_BASIC_PARTITION_START,
    DAILY_BASIC_PIT_FIELDS,
    DAILY_BASIC_START_DATE,
    DAILY_BASIC_TOTAL_MV_FACTOR,
    DEFAULT_LOOKBACK_MONTHS,
    FINANCIAL_PIT_PARTITION_START,
    FINANCIAL_PIT_TABLES,
    INDUSTRY_PIT_LEVEL,
    INDUSTRY_PIT_SW2014_OUT_MAX,
    INDUSTRY_PIT_SWITCH_DATE,
    MARGIN_PARTITION_START,
    MARGIN_PIT_FIELDS,
    MARGIN_START_DATE,
    MARKET_DATA_DIR,
    MONEYFLOW_AMOUNT_FACTOR,
    MONEYFLOW_PARTITION_START,
    MONEYFLOW_PIT_FIELDS,
    MONEYFLOW_START_DATE,
    MONEYFLOW_VOL_FACTOR,
    NEGATIVE_LAG_EXCEPTIONS,
    PIT_DEDUPE,
    TABLE_DATE_COL,
)

# 布局探测结果缓存 {(root, table): layout}
_LAYOUT_CACHE = {}

# 代码清单缓存 {(root, table, listed_only, from_store): codes}
#   ⚠ 写入后必须失效 —— parquet_store 的写函数已接入（见 _invalidate_reader_cache）
_CODES_CACHE = {}

# 各表「代码清单」的元数据来源
# by_year 布局下无法再从文件名取代码，改为读元数据表（含退市，更完整）
META_SOURCE = {
    "daily": ("stock_basic.parquet", "ts_code", None),
    "daily_basic": ("stock_basic.parquet", "ts_code", None),
    "adj_factor": ("stock_basic.parquet", "ts_code", None),
    "stk_limit": ("stock_basic.parquet", "ts_code", None),
    "moneyflow": ("stock_basic.parquet", "ts_code", None),
    "margin_detail": ("stock_basic.parquet", "ts_code", None),
    "fund_daily": ("fund_basic.parquet", "ts_code", None),
    "fund_adj": ("fund_basic.parquet", "ts_code", None),
    "fund_share": ("fund_basic.parquet", "ts_code", None),
    "fund_nav": ("fund_basic.parquet", "ts_code", None),
    "cb_daily": ("cb_basic.parquet", "ts_code", None),
    "index_daily": ("index_basic.parquet", "ts_code", None),
    "index_dailybasic": ("index_basic.parquet", "ts_code", None),
    "fx_daily": ("fx_obasic.parquet", "ts_code", None),
    "hk_hold": ("hk_basic.parquet", "ts_code", None),
}

# single 布局下的代码列映射（未列出的表默认 ts_code；无代码列的表返回 []）
SINGLE_CODE_COL = {
    "index_weight": "index_code",
    "index_classify": "index_code",
    "index_member_hist": "index_code",
}

# 「在市」判定列（不同元数据表列名不同）
LISTED_COL = {
    "stock_basic.parquet": ("list_status", "L"),
    "fund_basic.parquet": ("market", "E"),  # 场内才有行情
    "cb_basic.parquet": ("delist_date", None),  # 空值=在市
    "index_basic.parquet": (None, None),
    "fx_obasic.parquet": (None, None),
    "hk_basic.parquet": (None, None),
}

# 元数据缺「在场」列时的 ts_code 后缀兜底（2026-09-30 R12 事故修复）:
#   fund_basic.parquet 曾丢失 market 列，而上面 `if col and col in md.columns`
#   直接**跳过过滤**（静默放行）→ 场外 .OF 混入场内表清单。
#   与 fetch/full_download.py / fetch/backfill_spec.py 保持同一判定优先级。
VENUE_SUFFIX = {
    "fund_basic.parquet": ("SH", "SZ"),
}


# ============================================================
# 消费侧防护：畸形 .OF 码双计（默认不启用）
# ============================================================
# 背景（§286 / §297 G2 / §303）:
#   fund_nav 里有 75 个**码长 >6** 的畸形 `.OF` 码（如 `0055301.OF`），
#   它们是同一基金的旧码格式，与 6 位同胞（`005530.OF` / `005530.SH`）
#   在重叠期**逐日同值**。按 `ts_code` 聚合净值会把同一只基金算两遍。
#   这些畸形码另有 70.9% 的行是**独有历史**（同胞那时还没数据）——
#   所以只能删"同日同值"的重复行，绝不能整码删除。
# ⚠ 本函数**没有任何调用方**（§297 要求"默认不启用、现有调用方零改动"）。
_DEDUPE_NA = "__NA__"


def dedupe_of_fund_codes(
    df,
    code_col="ts_code",
    date_col=None,
    value_cols=("unit_nav", "accum_nav"),
    return_dropped=False,
):
    """剔除"畸形 `.OF` 码 ↔ 6 位同胞"的**同日同值**重复行。

    规则（保守口径，只删证据确凿的重复）:
      1. 畸形码 = 后缀 `.OF` 且数字码长 > 6（如 `0055301.OF`）
      2. 同胞   = 同一前 6 位数字、码长 == 6 的任意后缀（`.OF/.SH/.SZ`）
      3. 同一 `date_col` 下 `value_cols` 全部相等 ⇒ 判双计，删除**畸形码行**
         （保留 6 位码；畸形码在同胞无数据日期的独有历史**原样保留**）
         ⚠ **NaN 视为相等**（实现用 `fillna("__NA__")` 统一键）：401 行
         "双方 `accum_nav` 皆空"的重复全靠此语义才删得掉；若改成严格 `==`，
         会静默少删 401 行且总量仍"看起来正常"（§305 G2c）。

    参数:
      date_col : 日期列；None 时按 nav_date → trade_date → end_date 探测
      value_cols: 判同值的列，默认 unit_nav + accum_nav（adj_nav 两侧重算时点
                  不同、本来就会不等，不能纳入）
      return_dropped: True 时返回 (去重后 df, 删除行数)

    实测（2026-11-04，fund_nav 29 分区 24,860,315 行，逐分区调用）:
      畸形码合计 **74,883 行 / 75 码**；本函数删除 **22,084 行 / 16 码**，
      其余 **52,799 行**为独有历史（同胞无该日数据、或无 6 位同胞），全部保留。
      删减构成: 15 个 `.OF↔.OF` 同胞对 **20,812 行**
              ＋ `1611211.OF ↔ 161121.SZ` **1,272 行**（同为逐日同值）。
      ⚠ 与 §297 票据"应剔 21,765 行"的口径差（未为凑数放宽规则）:
        21,765 是 §286 A 类 15 对的**畸形码总行数**，不是可删重复行数；
        这 15 对同日同值真正可删的是 20,812 行，其余约 953 行为独有历史
        （`0900201.OF` 322 行、`5197141.OF` 622 行、其余 13 对 8~9 行）。
        另本函数同胞不限后缀，多识别 `1611211.OF ↔ 161121.SZ` 1,272 行。

    用法（人工按需）:
      >>> from common.reader import dedupe_of_fund_codes
      >>> nav = dedupe_of_fund_codes(pd.read_parquet(...))   # 默认不接线
    """
    if not len(df):
        return (df, 0) if return_dropped else df

    if date_col is None:
        date_col = next(
            (c for c in ("nav_date", "trade_date", "end_date") if c in df.columns), None
        )
    if date_col is None:
        raise ValueError(f"dedupe_of_fund_codes: 找不到日期列（{list(df.columns)}）")
    miss = [c for c in value_cols if c not in df.columns]
    if miss:
        raise ValueError(f"dedupe_of_fund_codes: 缺少判值列 {miss}")

    codes = df[code_col].astype(str)
    parts = codes.str.rsplit(".", n=1, expand=True)
    stem, suf = parts[0], parts[1]
    malformed = suf.eq("OF") & stem.str.len().gt(6)
    if not bool(malformed.any()):
        return (df, 0) if return_dropped else df

    prefixes = set(stem[malformed].str[:6])
    sib = (~malformed) & stem.str.len().eq(6) & stem.str[:6].isin(prefixes)
    if not bool(sib.any()):
        return (df, 0) if return_dropped else df

    def _keys(frame, prefix_col):
        cols = [prefix_col, date_col, *value_cols]
        return list(frame[cols].fillna(_DEDUPE_NA).itertuples(index=False, name=None))

    sib_set = set(_keys(df[sib].assign(_p=stem[sib].str[:6]), "_p"))
    drop_mask = [
        k in sib_set for k in _keys(df[malformed].assign(_p=stem[malformed].str[:6]), "_p")
    ]

    # 保持原行序（只做过滤，不重排）
    keep_mask = ~malformed
    keep_mask.loc[malformed] = [not x for x in drop_mask]
    keep = df.loc[keep_mask]
    dropped = int(sum(drop_mask))
    if return_dropped:
        return keep, dropped
    return keep


# ============================================================
# 布局探测
# ============================================================
def table_dir(table, root=None):
    """表目录（不保证存在）

    root 为库根，None 则用 config.MARKET_DATA_DIR。
    部分工具（fund_pool_builder / build_micro_index）带 data_dir 参数，
    需要指定库根，故这里支持显式传入。
    """
    return os.path.join(root or MARKET_DATA_DIR, table)


def _meta_dir(root=None):
    return os.path.join(root or MARKET_DATA_DIR, "metadata")


def _cache_key(table, root=None):
    return (root or MARKET_DATA_DIR, table)


def detect_layout(table, refresh=False, root=None):
    """探测表的存储布局。返回 'by_code' / 'by_year' / 'single' / 'none'。

    - by_year: 文件名形如 2026.parquet
    - by_code: 文件名形如 600519.SH.parquet
    - single : 其他（含单文件表）
    - none   : 目录不存在或无 parquet
    """
    key = _cache_key(table, root)
    if not refresh and key in _LAYOUT_CACHE:
        return _LAYOUT_CACHE[key]

    d = table_dir(table, root)
    files = list_parquet_files(d)
    if not files:
        _LAYOUT_CACHE[key] = "none"
        return "none"

    year_like = [f for f in files if len(f) == 12 and f[:4].isdigit()]
    if len(year_like) == len(files):
        layout = "by_year"
    elif any("." in f[:-8] for f in files):  # xxx.SH.parquet
        layout = "by_code"
    else:
        layout = "single"

    _LAYOUT_CACHE[key] = layout
    return layout


def clear_cache(table=None, root=None):
    """清空布局/代码清单缓存。

    调用时机:
      - 迁移或写入数据后（parquet_store 的写函数已自动接入）
      - 测试时重置状态

    参数:
        table: 只清该表；None 则清空全部
        root:  库根

    ⚠ root 的语义（易错）:
        root=None 时**清该表在所有 root 下的缓存**，而非只清默认根。
        原因：写入方（parquet_store）只知道路径、不知道调用方的 root，
        若只清默认根，带 root 参数的调用方（如 alt 库、测试用临时目录）
        会读到陈旧值 —— 实证该场景曾导致缓存失效静默失败。
    """
    if not table:
        _LAYOUT_CACHE.clear()
        _CODES_CACHE.clear()
        return

    if root is not None:
        r = root
        _LAYOUT_CACHE.pop(_cache_key(table, r), None)
        for k in [k for k in _CODES_CACHE if k[0] == r and k[1] == table]:
            _CODES_CACHE.pop(k, None)
        return

    # root 未指定 → 清该表在所有 root 下的缓存
    for k in [k for k in list(_LAYOUT_CACHE) if k[1] == table]:
        _LAYOUT_CACHE.pop(k, None)
    for k in [k for k in list(_CODES_CACHE) if k[1] == table]:
        _CODES_CACHE.pop(k, None)


def inspect_layout(table, root=None):
    """布局详情（含**混合布局**检测），供"如实报告"类工具使用。

    与 detect_layout 的分工:
      detect_layout   → 返回单一标签，供**读取路径分支**用（by_year/by_code/single）
      inspect_layout  → 在标签之外给出文件构成，能识别"年度文件 + 其他文件并存"
                        的异常状态（此时 detect_layout 会给出误导性的 single/by_code）

    ⚠ 为什么需要它:
      实证 margin 目录曾有 margin.parquet(旧单文件) + 2026.parquet(年度文件) 并存，
      detect_layout 的两条判定都不满足 → 落 single 分支 → 只读旧单文件，
      年度文件里的新数据成为静默黑洞。报告工具必须能看出这种状态。

    返回 dict:
        layout      主判定（与 detect_layout 一致）
        display     报告用标签（混合布局时为 "mixed"）
        npart       分区数（by_year=年份数 / by_code=代码数 / single=1）
        is_mixed    是否存在"年度文件 + 非年度文件"并存
        year_files / code_files / other_files   各类型文件数
        files       文件总数
    """
    d = table_dir(table, root)
    files = list_parquet_files(d)
    if not files:
        return {
            "layout": "none",
            "display": "none",
            "npart": 0,
            "is_mixed": False,
            "year_files": 0,
            "code_files": 0,
            "other_files": 0,
            "files": 0,
        }

    year_like = [f for f in files if len(f) == 12 and f[:4].isdigit()]
    code_like = [f for f in files if "." in f[:-8]]
    other = [f for f in files if f not in year_like and f not in code_like]
    is_mixed = bool(year_like) and len(year_like) != len(files)

    layout = detect_layout(table, root=root)
    if layout == "by_year":
        npart = len(year_like)
    elif layout == "by_code":
        npart = len(code_like)
    else:
        npart = len(files)

    return {
        "layout": layout,
        "display": "mixed" if is_mixed else layout,
        "npart": npart,
        "is_mixed": is_mixed,
        "year_files": len(year_like),
        "code_files": len(code_like),
        "other_files": len(other),
        "files": len(files),
    }


# ============================================================
# 代码清单
# ============================================================
def list_codes(table, listed_only=False, root=None):
    """返回该表的证券代码清单。

    by_year → 从元数据表读取（含退市，比遍历文件完整）
    by_code → 从文件名提取
    其他    → 返回 []

    参数:
        listed_only: True 则只返回在市标的（无元数据的表忽略此参数）

    性能: 结果带缓存（key 含 listed_only）。
          ⚠ 写入数据后需失效缓存 —— parquet_store 的写函数已自动接入。
    """
    ck = (root or MARKET_DATA_DIR, table, bool(listed_only), False)
    if ck in _CODES_CACHE:
        return _CODES_CACHE[ck]

    codes = _list_codes_uncached(table, listed_only, root)
    _CODES_CACHE[ck] = codes
    return codes


def _list_codes_uncached(table, listed_only=False, root=None):
    """list_codes 的实际实现（无缓存）"""
    layout = detect_layout(table, root=root)

    if layout == "by_code":
        codes = [f[:-8] for f in list_parquet_files(table_dir(table, root))]
        return sorted(codes)

    if layout == "none":
        return []

    # by_year / single → 走元数据
    src = META_SOURCE.get(table)
    if not src:
        # 无元数据映射 → 退回"从年度文件提取 ts_code"
        return _codes_from_year_files(table, listed_only, root)

    meta_file, code_col, _ = src
    meta_path = os.path.join(_meta_dir(root), meta_file)
    if not os.path.exists(meta_path):
        return _codes_from_year_files(table, listed_only, root)

    md = pd.read_parquet(meta_path)
    if code_col not in md.columns:
        return _codes_from_year_files(table, listed_only, root)

    if listed_only:
        col, val = LISTED_COL.get(meta_file, (None, None))
        if col and col in md.columns:
            if val is None:
                # delist_date 型: 空值=在市
                m = md[col].isna() | (md[col] == "")
                md = md[m]
            else:
                md = md[md[col] == val]
        elif meta_file in VENUE_SUFFIX:
            # ⚠ 缺列时不许静默放行（原实现直接跳过过滤 → 场外 .OF 混入）
            _suf = md[code_col].astype(str).str.split(".").str[-1]
            md = md[_suf.isin(VENUE_SUFFIX[meta_file])]
    return sorted(md[code_col].dropna().unique().tolist())


def single_code_col(table):
    """single 布局下的代码列名（SINGLE_CODE_COL 映射，默认 ts_code）。"""
    return SINGLE_CODE_COL.get(table, "ts_code")


def has_code_column(table, root=None):
    """single 布局：任一 parquet 文件是否含目标代码列（只读 schema，不读数据）。"""
    col = single_code_col(table)
    d = table_dir(table, root)
    for f in list_parquet_files(d):
        if col in pq.read_schema(os.path.join(d, f)).names:
            return True
    return False


def _codes_from_single_files(table, root=None):
    """single 布局：遍历目录 parquet，按目标代码列提取去重排序码集。

    目标列不存在于任何文件 → 返回 []（不抛错，宏观/日历等无码表既有行为不变）；
    任一文件读取失败 → stderr [WARN] 并抛出，不得静默当空集。
    """
    col = single_code_col(table)
    d = table_dir(table, root)
    codes = set()
    for f in list_parquet_files(d):
        path = os.path.join(d, f)
        try:
            if col not in pq.read_schema(path).names:
                continue
            s = pd.read_parquet(path, columns=[col])[col]
            codes.update(s.dropna().unique().tolist())
        except Exception as exc:
            print(f"[WARN] 读取 {path} 失败: {type(exc).__name__}: {exc}", file=sys.stderr)
            raise
    return sorted(codes)


def _codes_from_year_files(table, listed_only=False, root=None):
    """兜底：从年度文件里提取 ts_code 唯一值（只读该列，较快）"""
    codes = set()
    for _, path in iter_year_files(table, root=root):
        try:
            s = pd.read_parquet(path, columns=["ts_code"])["ts_code"]
            codes.update(s.dropna().unique().tolist())
        except Exception as exc:
            print(
                f"[WARN] 读取年度文件失败 {path}: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
    return sorted(codes)


def codes_from_store(table, root=None):
    """库内**实际存在数据**的代码全集。

    与 list_codes 的差别：list_codes 在 by_year 布局下优先读元数据表
    （含从未入库的标的）；本函数只反映"库里真的有数据"，用于覆盖率、
    "是否下载过"这类判定。

    性能: 结果带缓存。by_year 布局下需扫**全部年度文件**的 ts_code 列
          （实测 daily 37 文件 0.63s / moneyflow 11 文件 0.46s），
          而本函数被 7 处调用（fund_pool_builder / check_coverage /
          export_lof / list_lof / full_download / cb_download / backfill）。
          ⚠ 写入数据后需失效缓存 —— parquet_store 的写函数已自动接入。
    """
    ck = (root or MARKET_DATA_DIR, table, False, True)
    if ck in _CODES_CACHE:
        return _CODES_CACHE[ck]

    layout = detect_layout(table, root=root)
    if layout == "none":
        codes = []
    elif layout == "by_code":
        codes = sorted(f[:-8] for f in list_parquet_files(table_dir(table, root)))
    elif layout == "single":
        codes = _codes_from_single_files(table, root=root)
    else:
        codes = _codes_from_year_files(table, root=root)

    _CODES_CACHE[ck] = codes
    return codes


def iter_year_files(table, root=None):
    """迭代 (年份, 完整路径)。仅对 by_year 布局有效。"""
    if detect_layout(table, root=root) != "by_year":
        return
    for f in list_parquet_files(table_dir(table, root), sort=True):
        yield f[:4], os.path.join(table_dir(table, root), f)


# ============================================================
# 读取
# ============================================================
def _filters(code=None, code_col="ts_code", start_date=None, end_date=None, date_col="trade_date"):
    """构造 parquet 谓词下推过滤器（减少读入量）"""
    flt = []
    if code is not None:
        flt.append((code_col, "==", code))
    if start_date is not None:
        flt.append((date_col, ">=", str(start_date)))
    if end_date is not None:
        flt.append((date_col, "<=", str(end_date)))
    return flt or None


def _read_one(path, columns=None, flt=None):
    """读单个 parquet，带 filters 兜底（老 pandas 无 filters 时退化为读后筛）

    ⚠ 为什么 filters 失败要降级而不是直接返回空表:
      parquet 谓词下推要求 flt 里的列**存在于文件 schema 中**，否则 pyarrow
      整体报错。而调用方常按默认 date_col="trade_date" 传区间过滤，遇到
      cb_issue / fund_adj 这类"没有 trade_date 列"的表就会命中该错误。
      若在此直接返回空表，会被误读成"这只标的那段区间确实没数据"——
      静默丢数据比报错更危险。故降级为"读全列 + 内存筛选"。
    """
    try:
        return pd.read_parquet(path, columns=columns, filters=flt)
    except TypeError:
        return _read_one_manual(path, columns, flt)
    except Exception as exc:
        print(
            f"[common.reader] 谓词下推读取失败 {path}，改内存筛选: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        if flt:
            try:
                return _read_one_manual(path, columns, flt)
            except Exception as exc2:
                print(
                    f"[common.reader] 内存筛选也失败 {path}（返回空表）: "
                    f"{type(exc2).__name__}: {exc2}",
                    file=sys.stderr,
                )
                return pd.DataFrame()
        return pd.DataFrame()


def _read_one_manual(path, columns=None, flt=None):
    """不带谓词下推的读取（读后在内存里筛选）"""
    df = pd.read_parquet(path, columns=columns)
    if flt:
        for col, op, val in flt:
            if col not in df.columns:
                continue
            if op == "==":
                df = df[df[col] == val]
            elif op == ">=":
                df = df[df[col] >= val]
            elif op == "<=":
                df = df[df[col] <= val]
    return df


def _guard_financial_range(table, start_date, end_date, date_col):
    """财务表区间读取守卫（REQ-20261215-01）。

    财务四表按 end_date 分区；若调用方按默认 date_col='trade_date' 传区间，
    by_year 路径的谓词下推会因缺列失败并降级为内存筛选，内存筛选又跳过缺失列，
    最终静默返回该标的全历史。此处入口拦截，要求改用 read_financial_pit 或显式
    传 date_col='end_date'（显式时维持既有行为）。
    """
    if table in FINANCIAL_PIT_TABLES and (start_date is not None or end_date is not None):
        expected = TABLE_DATE_COL.get(table, "end_date")
        if date_col != expected:
            raise ValueError(
                f"{table} 为按 {expected} 分区的财务表，区间过滤请用 "
                f"read_financial_pit(table, code, as_of=...)，或显式传 "
                f"date_col={expected!r}；当前 date_col={date_col!r} 会产生静默全历史返回"
            )


def read_code(
    table,
    code,
    columns=None,
    start_date=None,
    end_date=None,
    date_col="trade_date",
    code_col="ts_code",
    root=None,
):
    """读单个标的的数据（布局无关）。

    参数:
        table:      表名（目录名）
        code:       ts_code，如 "600519.SH"
        columns:    需要的列（None=全部）
        start_date: 起始日期 YYYYMMDD（含）
        end_date:   结束日期 YYYYMMDD（含）
        date_col:   日期列名（默认 trade_date）
        code_col:   代码列名（默认 ts_code）
        root:       库根（None=config.MARKET_DATA_DIR）
    返回:
        DataFrame（按日期升序；无数据返回空 DataFrame）
    """
    _guard_financial_range(table, start_date, end_date, date_col)
    layout = detect_layout(table, root=root)
    d = table_dir(table, root)

    if layout == "none":
        return pd.DataFrame()

    if layout == "by_code":
        path = os.path.join(d, f"{code}.parquet")
        if not os.path.exists(path):
            return pd.DataFrame()
        flt = _filters(None, start_date=start_date, end_date=end_date, date_col=date_col)
        df = _read_one(path, columns=columns, flt=flt)
        return _sort(df, date_col)

    if layout == "single":
        # 单文件表：读后筛代码
        df = _read_one(os.path.join(d, f"{table}.parquet"), columns=columns)
        if df.empty:
            return df
        if code_col in df.columns:
            df = df[df[code_col] == code]
            if start_date is not None and date_col in df.columns:
                df = df[df[date_col] >= str(start_date)]
            if end_date is not None and date_col in df.columns:
                df = df[df[date_col] <= str(end_date)]
        return _sort(df, date_col)

    # by_year：按年份逐个读，谓词下推到行组
    flt = _filters(
        code, code_col=code_col, start_date=start_date, end_date=end_date, date_col=date_col
    )
    parts = []
    for year, path in iter_year_files(table, root=root):
        if start_date is not None and year < str(start_date)[:4]:
            continue
        if end_date is not None and year > str(end_date)[:4]:
            continue
        one = _read_one(path, columns=columns, flt=flt)
        if not one.empty:
            parts.append(one)
    if not parts:
        return pd.DataFrame()
    return _sort(pd.concat(parts, ignore_index=True), date_col)


def read_range(
    table, columns=None, start_date=None, end_date=None, date_col="trade_date", root=None
):
    """读某段日期的全市场数据（用于截面扫描 / 区间回测）。

    by_year 布局下这是**顺序读年度文件**，比遍历数千小文件快得多。
    """
    _guard_financial_range(table, start_date, end_date, date_col)
    layout = detect_layout(table, root=root)
    d = table_dir(table, root)

    if layout == "none":
        return pd.DataFrame()

    if layout == "by_year":
        flt = _filters(None, start_date=start_date, end_date=end_date, date_col=date_col)
        parts = []
        for year, path in iter_year_files(table, root=root):
            if start_date is not None and year < str(start_date)[:4]:
                continue
            if end_date is not None and year > str(end_date)[:4]:
                continue
            one = _read_one(path, columns=columns, flt=flt)
            if not one.empty:
                parts.append(one)
        return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()

    if layout == "by_code":
        parts = []
        for f in list_parquet_files(d):
            one = _read_one(os.path.join(d, f), columns=columns)
            if not one.empty:
                if start_date is not None and date_col in one.columns:
                    one = one[one[date_col] >= str(start_date)]
                if end_date is not None and date_col in one.columns:
                    one = one[one[date_col] <= str(end_date)]
                if not one.empty:
                    parts.append(one)
        return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()

    # single
    df = _read_one(os.path.join(d, f"{table}.parquet"), columns=columns)
    if df.empty:
        return df
    if start_date is not None and date_col in df.columns:
        df = df[df[date_col] >= str(start_date)]
    if end_date is not None and date_col in df.columns:
        df = df[df[date_col] <= str(end_date)]
    return df


def _sort(df, date_col):
    if df is None or df.empty:
        return pd.DataFrame() if df is None else df
    if date_col in df.columns:
        df = df.sort_values(date_col).reset_index(drop=True)
    return df


# ============================================================
# 财务 PIT 读取（REQ-20261215-01）
# ============================================================
_AS_OF_RE = re.compile(r"^\d{8}$")
_COMPUTED_PIT_COLUMNS = ("available_at", "pit_ok", "is_negative_lag", "exception_id")


class PITPartitionMissingError(FileNotFoundError):
    """财务 PIT 回看区间内必需的年分区文件缺失（fail-loud，不得返回空表）。"""


class PITDataIntegrityError(ValueError):
    """fina_indicator 同 (ts_code,end_date) 出现多行等结构性异常（不静默任取一行）。"""


def _validate_as_of(as_of):
    """as_of 必填：YYYYMMDD 8 位字符串且为合法日历日，否则 ValueError。"""
    if not isinstance(as_of, str) or not _AS_OF_RE.fullmatch(as_of):
        raise ValueError(f"as_of 必须为 YYYYMMDD 8 位字符串（决策时点，必填），收到 {as_of!r}")
    try:
        datetime.strptime(as_of, "%Y%m%d")
    except ValueError:
        raise ValueError(f"as_of 不是合法日历日: {as_of!r}") from None


def _shift_months(yyyymmdd, months):
    """YYYYMMDD 往前推 months 个自然月（日按目标月最大天数截断）。"""
    y, m, d = int(yyyymmdd[:4]), int(yyyymmdd[4:6]), int(yyyymmdd[6:8])
    total = y * 12 + (m - 1) - months
    ny, nm0 = divmod(total, 12)
    nm = nm0 + 1
    if nm in (1, 3, 5, 7, 8, 10, 12):
        last = 31
    elif nm in (4, 6, 9, 11):
        last = 30
    else:
        leap = (ny % 4 == 0 and ny % 100 != 0) or ny % 400 == 0
        last = 29 if leap else 28
    return f"{ny:04d}{nm:02d}{min(d, last):02d}"


def _parse_yyyymmdd_set(values):
    """{YYYYMMDD str: date.toordinal}，空/非法值剔除（用于 lag 与排序）。"""
    out = {}
    for v in values:
        if not isinstance(v, str) or not _AS_OF_RE.fullmatch(v):
            continue
        try:
            out[v] = datetime.strptime(v, "%Y%m%d").date().toordinal()
        except ValueError:
            continue
    return out


def _load_sse_open_days(root):
    """读 {root}/metadata/trade_cal.parquet 的 SSE 开市日（升序 YYYYMMDD 字符串）。"""
    cal_path = os.path.join(root, "metadata", "trade_cal.parquet")
    if not os.path.exists(cal_path):
        raise FileNotFoundError(f"财务 PIT 读取失败：缺少交易日历 {cal_path}")
    cal = pd.read_parquet(cal_path, columns=["exchange", "cal_date", "is_open"])
    ex = cal["exchange"].astype("string").str.strip()
    cd = cal["cal_date"].astype("string").str.strip()
    op = pd.to_numeric(cal["is_open"], errors="coerce").fillna(0).astype(int)
    days = sorted(set(cd[(ex == "SSE") & (op == 1)].dropna().tolist()))
    if not days:
        raise FileNotFoundError(f"财务 PIT 读取失败：交易日历无 SSE 开市日 {cal_path}")
    return days


def _financial_pit_frame(
    table,
    code,
    as_of,
    fields=None,
    *,
    report_type="1",
    lookback_months=DEFAULT_LOOKBACK_MONTHS,
    include_exceptions=False,
    root=None,
):
    """财务 PIT 读取共用实现（read_financial_pit 与 factor_value 批量构建共用）。

    code=None 为内部批量分支（构建全市场因子用）；其余校验/口径与单标的完全一致。
    """
    if not isinstance(table, str) or table not in FINANCIAL_PIT_TABLES:
        raise ValueError(
            f"read_financial_pit: 不支持的 table={table!r}，仅支持 {FINANCIAL_PIT_TABLES}"
        )
    _validate_as_of(as_of)
    if code is not None and (not isinstance(code, str) or not code.strip()):
        raise ValueError("read_financial_pit: code 必须是非空字符串（如 '000001.SZ'）")
    if (
        isinstance(lookback_months, bool)
        or not isinstance(lookback_months, int)
        or lookback_months <= 0
    ):
        raise ValueError(f"lookback_months 必须为正整数，收到 {lookback_months!r}")
    if not isinstance(report_type, str) or not report_type.strip():
        raise ValueError(f"report_type 必须是非空字符串，收到 {report_type!r}")
    rt = report_type.strip()
    if fields is not None and (
        not isinstance(fields, (list, tuple)) or not all(isinstance(x, str) for x in fields)
    ):
        raise ValueError("fields 必须为 None 或字符串列表/元组")

    root = root or MARKET_DATA_DIR
    cutoff = _shift_months(as_of, lookback_months)
    start_year = FINANCIAL_PIT_PARTITION_START[table]
    years = range(max(int(cutoff[:4]), start_year), int(as_of[:4]) + 1)
    tdir = os.path.join(root, table)
    paths = []
    for year in years:
        p = os.path.join(tdir, f"{year}.parquet")
        if not os.path.exists(p):
            raise PITPartitionMissingError(
                f"财务 PIT 读取失败：{table} 缺少年分区 {year}（{p}）；"
                f"as_of={as_of}，lookback_months={lookback_months}，cutoff={cutoff}"
            )
        paths.append(p)

    open_days = _load_sse_open_days(root)

    schema_cols = set()
    for p in paths:
        schema_cols.update(pq.read_schema(p).names)

    meta_cols = []
    for c in (*PIT_DEDUPE[table]["key"], *PIT_DEDUPE[table]["latest_by"]):
        if c not in ("ts_code", "end_date", "ann_date") and c not in meta_cols:
            meta_cols.append(c)
    required = ["ts_code", "ann_date", "end_date", *meta_cols]
    missing_meta = [c for c in required if c not in schema_cols]
    if missing_meta:
        raise ValueError(f"read_financial_pit: {table} 年分区缺少必需列 {missing_meta}")

    req_fields = list(fields) if fields is not None else []
    unknown = [c for c in req_fields if c not in schema_cols and c not in _COMPUTED_PIT_COLUMNS]
    if unknown:
        raise ValueError(
            f"read_financial_pit: {table} 不存在请求列 {sorted(set(unknown))}"
            f"（可用列 {len(schema_cols)} 列）"
        )
    extra_fields = []
    for c in req_fields:
        if c in ("ts_code", "ann_date", "end_date") or c in meta_cols:
            continue
        if c in _COMPUTED_PIT_COLUMNS:
            continue
        if c not in extra_fields:
            extra_fields.append(c)

    read_cols = list(dict.fromkeys(["ts_code", "ann_date", "end_date", *meta_cols, *extra_fields]))
    frames = [pd.read_parquet(p, columns=read_cols) for p in paths]
    df = pd.concat(frames, ignore_index=True)

    # 字符串列统一转 nullable "string" 并 strip（空串视作 NA）
    for c in list(df.columns):
        s = df[c]
        if pd.api.types.is_object_dtype(s) or pd.api.types.is_string_dtype(s):
            cleaned = s.astype("string").str.strip()
            df[c] = cleaned.mask(cleaned == "", pd.NA)

    if code is not None:
        df = df[df["ts_code"] == code.strip()]
    df = df[df["end_date"].notna() & (df["end_date"] >= cutoff)].reset_index(drop=True)

    ann_ord_map = _parse_yyyymmdd_set(pd.unique(df["ann_date"].dropna()))
    end_ord_map = _parse_yyyymmdd_set(pd.unique(df["end_date"].dropna()))
    ann_ord = df["ann_date"].map(ann_ord_map).astype("float64")
    end_ord = df["end_date"].map(end_ord_map).astype("float64")
    valid_ann = df["ann_date"].isin(list(ann_ord_map))
    valid_end = df["end_date"].isin(list(end_ord_map))
    lag = ann_ord - end_ord
    is_negative_lag = (lag < 0).astype(bool)

    avail_map = {}
    for k in ann_ord_map:
        pos = bisect.bisect_right(open_days, k)
        avail_map[k] = open_days[pos] if pos < len(open_days) else None
    available_at = df["ann_date"].map(avail_map).astype("string")
    pit_ok = (valid_ann & valid_end & (~is_negative_lag) & available_at.notna()).astype(bool)

    bad_ann = df[~valid_ann]
    if len(bad_ann):
        samples = bad_ann[["ts_code", "end_date", "ann_date"]].head(5).to_dict("records")
        print(
            f"[common.reader] 财务 PIT {table}: {len(bad_ann)} 行 ann_date 为空/非法"
            f"（pit_ok=False，不用 end_date 兜底）样本={samples}",
            file=sys.stderr,
        )

    exc_registry = {
        (e["table"], e["ts_code"], e["end_date"], e["ann_date"], int(e["lag_days"])): e[
            "exception_id"
        ]
        for e in NEGATIVE_LAG_EXCEPTIONS
    }
    exception_ids = pd.Series([None] * len(df), index=df.index, dtype=object)
    unregistered = []
    for i in df.index[is_negative_lag]:
        key = (
            table,
            str(df.at[i, "ts_code"]),
            str(df.at[i, "end_date"]),
            str(df.at[i, "ann_date"]),
            int(lag.at[i]),
        )
        eid = exc_registry.get(key)
        if eid is None:
            eid = f"NEG_LAG_{key[1]}_{key[2]}"
            unregistered.append(key)
        exception_ids.at[i] = eid
    if unregistered:
        print(
            f"[common.reader] 财务 PIT unregistered negative lag {table}: {len(unregistered)} 行"
            f"（pit_ok=False，默认排除；样本={unregistered[:5]}）",
            file=sys.stderr,
        )

    df = df.assign(
        available_at=available_at,
        pit_ok=pit_ok,
        is_negative_lag=is_negative_lag,
        exception_id=exception_ids,
    )

    avail_le = available_at.fillna("").le(as_of)
    visible = (pit_ok & available_at.notna() & avail_le).astype(bool)
    normal = df[visible]

    if table == "fina_indicator":
        # 单版本存量声明：同 (ts_code,end_date) 多行属于结构性异常，fail-loud
        dup_mask = df.duplicated(subset=["ts_code", "end_date"], keep=False)
        if bool(dup_mask.any()):
            dup_keys = df.loc[dup_mask, ["ts_code", "end_date"]].drop_duplicates()
            samples = [tuple(x) for x in dup_keys.head(5).itertuples(index=False, name=None)]
            raise PITDataIntegrityError(
                f"fina_indicator 同 (ts_code,end_date) 重复：重复行数={int(dup_mask.sum())}，"
                f"重复键数={len(dup_keys)}，样本键前5={samples}；单版本存量要求同键唯一，"
                f"拒绝静默任取一行"
            )
        result = normal.copy()
    else:
        normal = normal[normal["report_type"] == rt].copy()
        uf_num = pd.to_numeric(normal["update_flag"], errors="coerce").fillna(-1)
        normal = normal.assign(
            _ann_ord=normal["ann_date"].map(ann_ord_map).astype("float64"),
            _uf_num=uf_num.astype("float64"),
        ).sort_values(
            ["ts_code", "end_date", "report_type", "_ann_ord", "_uf_num"], kind="mergesort"
        )
        normal = normal.drop_duplicates(subset=["ts_code", "end_date", "report_type"], keep="last")
        normal = normal.drop(columns=["_ann_ord", "_uf_num"])
        result = normal

    if include_exceptions:
        exc_mask = ((~pit_ok) & available_at.notna() & avail_le).astype(bool)
        if table != "fina_indicator":
            # 异常行只返回请求口径 report_type==rt；被过滤行不静默剔除（OBS-20261216-01）
            rt_keep = (df["report_type"] == rt).fillna(False).astype(bool)
            drop_mask = exc_mask & ~rt_keep
            n_drop = int(drop_mask.sum())
            if n_drop > 0:
                samples = [
                    tuple(str(v) for v in tup)
                    for tup in df.loc[drop_mask, ["ts_code", "end_date", "ann_date", "report_type"]]
                    .head(3)
                    .itertuples(index=False, name=None)
                ]
                print(
                    f"[common.reader] 财务 PIT {table}: report_type={rt} 异常行中 {n_drop} 行"
                    f" report_type!=rt 被过滤（不静默剔除；样本"
                    f"(ts_code,end_date,ann_date,report_type)={samples}）",
                    file=sys.stderr,
                )
            exc_mask = exc_mask & rt_keep
        result = pd.concat([result, df[exc_mask]], ignore_index=True)

    out_cols = ["ts_code", "ann_date", "end_date", *meta_cols, "available_at", *extra_fields]
    if include_exceptions:
        out_cols += ["pit_ok", "is_negative_lag", "exception_id"]
    result = result.sort_values(["end_date", "ann_date"], kind="mergesort").reset_index(drop=True)
    return result[out_cols]


def read_financial_pit(
    table,
    code,
    as_of,
    fields=None,
    *,
    report_type="1",
    lookback_months=DEFAULT_LOOKBACK_MONTHS,
    include_exceptions=False,
    root=None,
):
    """财务四表 PIT 读取唯一入口（REQ-20261215-01）。

    as_of 为决策时点、必填（无默认值）；可见性唯一判据 available_at <= as_of
    （公告日 T+0 不新可见，下一交易日首次可见）。回看 lookback_months 个自然月，
    区间内缺年文件抛 PITPartitionMissingError；fina_indicator 同键重复抛
    PITDataIntegrityError；负滞后行默认排除，include_exceptions=True 追加返回。

    返回列：基础列 ts_code/ann_date/end_date[/report_type/update_flag]/available_at，
    再按 fields 顺序追加请求列；include_exceptions=True 末尾追加 pit_ok/is_negative_lag/exception_id。
    """
    if not isinstance(code, str) or not code.strip():
        raise ValueError("read_financial_pit: code 必须是非空字符串（如 '000001.SZ'）")
    return _financial_pit_frame(
        table,
        code.strip(),
        as_of,
        fields=fields,
        report_type=report_type,
        lookback_months=lookback_months,
        include_exceptions=include_exceptions,
        root=root,
    )


# ============================================================
# 行业 / 估值 PIT 读取（REQ-20261216-01；机读真源见 config/tables.py §7f）
# ============================================================
def _validate_ymd(value, name):
    """YYYYMMDD 8 位字符串且为合法日历日，否则 ValueError（文案含 name）。"""
    if not isinstance(value, str) or not _AS_OF_RE.fullmatch(value):
        raise ValueError(f"{name} 必须为 YYYYMMDD 8 位字符串，收到 {value!r}")
    try:
        datetime.strptime(value, "%Y%m%d")
    except ValueError:
        raise ValueError(f"{name} 不是合法日历日: {value!r}") from None


def _is_valid_ymd(value):
    """合法 YYYYMMDD 8 位日历日判定（不抛错）。"""
    if not isinstance(value, str) or not _AS_OF_RE.fullmatch(value):
        return False
    try:
        datetime.strptime(value, "%Y%m%d")
    except ValueError:
        return False
    return True


class IndustryDataError(ValueError):
    """行业 PIT 数据配置/完整性错误（缺文件/缺列/非法日期/重复键/未分类代码）。"""


class IndustryMatch(NamedTuple):
    ts_code: str
    end: str
    index_code: str
    industry_name: str
    name_src: str  # "SW2014" | "SW2021"
    n_active: int  # 当日活跃区间条数（≥1）
    rule: str  # "single" 或消歧步骤以 "+" 连接（如 "prefer_sw2014_closed"）


_INDUSTRY_HIST_COLUMNS = (
    "index_code",
    "con_code",
    "in_date",
    "out_date",
    "is_new",
    "src_tier",
)
_INDUSTRY_CLASSIFY_COLUMNS = ("index_code", "industry_name", "level", "src")


def _clean_str_col(series):
    cleaned = series.astype("string").str.strip()
    return cleaned.mask(cleaned == "", pd.NA)


def read_industry_pit(code, end, *, root=None):
    """申万 L1 行业 PIT 读取（REQ-20261216-01）。

    数据源 `index_member_hist`（`src_tier == 'L1'`）+ `index_classify`
    （`level == 'L1'`，名称按 `src` 消歧）；区间半开
    `in_date <= end < coalesce(out_date, 99999999)`（`end == out_date` 已退出）。
    重叠按日期版本 + 确定性消歧（`prefer_sw2014_closed` / `prefer_sw2021_new` /
    `latest_in_date` / `index_code_asc`），`rule` 显式披露。无分类/退市/未覆盖
    → `None`。结构性异常（缺文件/缺列/非法日期/重复键/未分类代码）抛
    `IndustryDataError`（`ValueError` 子类）。
    """
    if not isinstance(code, str) or not code.strip():
        raise ValueError("read_industry_pit: code 必须是非空字符串（如 '000001.SZ'）")
    _validate_ymd(end, "end")
    root = root or MARKET_DATA_DIR
    hist_path = os.path.join(root, "index_member_hist", "index_member_hist.parquet")
    if not os.path.exists(hist_path):
        raise IndustryDataError(f"行业 PIT 读取失败：缺少 {hist_path}")
    cls_path = os.path.join(root, "index_classify", "index_classify.parquet")
    if not os.path.exists(cls_path):
        raise IndustryDataError(f"行业 PIT 读取失败：缺少 {cls_path}")
    try:
        hist = pd.read_parquet(hist_path)
        cls = pd.read_parquet(cls_path)
    except Exception as exc:
        raise IndustryDataError(f"行业 PIT 读取失败：文件不可读 {exc}") from exc

    missing = [c for c in _INDUSTRY_HIST_COLUMNS if c not in hist.columns]
    if missing:
        raise IndustryDataError(
            f"行业 PIT 读取失败：index_member_hist 缺少必需列 {missing}（文件 {hist_path}）"
        )
    missing = [c for c in _INDUSTRY_CLASSIFY_COLUMNS if c not in cls.columns]
    if missing:
        raise IndustryDataError(
            f"行业 PIT 读取失败：index_classify 缺少必需列 {missing}（文件 {cls_path}）"
        )
    for c in _INDUSTRY_HIST_COLUMNS:
        hist[c] = _clean_str_col(hist[c])
    for c in _INDUSTRY_CLASSIFY_COLUMNS:
        cls[c] = _clean_str_col(cls[c])

    cls = cls[cls["level"] == INDUSTRY_PIT_LEVEL]
    dup_cls = cls.duplicated(subset=["index_code", "src"], keep=False)
    if bool(dup_cls.any()):
        samples = [
            tuple(x)
            for x in cls.loc[dup_cls, ["index_code", "src"]]
            .drop_duplicates()
            .head(5)
            .itertuples(index=False, name=None)
        ]
        raise IndustryDataError(
            f"行业 PIT 读取失败：index_classify L1 同 (index_code,src) 重复 "
            f"（重复行数={int(dup_cls.sum())}，样本前5={samples}）"
        )
    name_map = {}
    for r in cls.itertuples(index=False):
        if pd.isna(r.index_code) or pd.isna(r.src) or pd.isna(r.industry_name):
            continue
        name_map[(str(r.index_code), str(r.src))] = str(r.industry_name)

    sym = code.strip()
    hist = hist[hist["src_tier"] == INDUSTRY_PIT_LEVEL]
    rows = hist[hist["con_code"] == sym]
    entries = []
    seen = set()
    for r in rows.itertuples(index=False):
        if pd.isna(r.index_code):
            raise IndustryDataError(
                f"行业 PIT 读取失败：index_member_hist index_code 为空（code={sym}）"
            )
        in_date = None if pd.isna(r.in_date) else str(r.in_date)
        out_date = None if pd.isna(r.out_date) else str(r.out_date)
        if not _is_valid_ymd(in_date):
            raise IndustryDataError(
                f"行业 PIT 读取失败：index_member_hist 非法 in_date={in_date!r}（code={sym}）"
            )
        if out_date is not None and not _is_valid_ymd(out_date):
            raise IndustryDataError(
                f"行业 PIT 读取失败：index_member_hist 非法 out_date={out_date!r}（code={sym}）"
            )
        index_code = str(r.index_code)
        key = (index_code, sym, in_date)
        if key in seen:
            raise IndustryDataError(
                f"行业 PIT 读取失败：index_member_hist 主键 (index_code,con_code,in_date) 重复 {key}"
            )
        seen.add(key)
        entries.append((index_code, in_date, out_date))

    active = [e for e in entries if e[1] <= end < (e[2] if e[2] is not None else "99999999")]
    if not active:
        return None
    n_active = len(active)
    if n_active == 1:
        chosen = active[0]
        rule = "single"
    else:
        cand = list(active)
        steps = []
        if end < INDUSTRY_PIT_SWITCH_DATE:
            sub = [e for e in cand if e[2] is not None and e[2] <= INDUSTRY_PIT_SW2014_OUT_MAX]
            if 0 < len(sub) < len(cand):
                cand = sub
                steps.append("prefer_sw2014_closed")
        else:
            sub = [e for e in cand if e[1] >= INDUSTRY_PIT_SWITCH_DATE]
            if 0 < len(sub) < len(cand):
                cand = sub
                steps.append("prefer_sw2021_new")
        if len(cand) > 1:
            mx = max(e[1] for e in cand)
            sub = [e for e in cand if e[1] == mx]
            if len(sub) < len(cand):
                cand = sub
                steps.append("latest_in_date")
        if len(cand) > 1:
            cand = sorted(cand, key=lambda e: e[0])
            steps.append("index_code_asc")
        chosen = cand[0]
        if any(e[0] == chosen[0] for e in cand[1:]):
            raise IndustryDataError(
                f"行业 PIT 读取失败：{sym} @ {end} 重叠区间无法唯一消歧（候选 {cand}）"
            )
        rule = "+".join(steps)

    order = ("SW2014", "SW2021") if end < INDUSTRY_PIT_SWITCH_DATE else ("SW2021", "SW2014")
    industry_name = None
    name_src = None
    for src in order:
        name = name_map.get((chosen[0], src))
        if name is not None:
            industry_name = name
            name_src = src
            break
    if name_src is None:
        raise IndustryDataError(
            f"行业 PIT 读取失败：index_member_hist 引用未分类 index_code={chosen[0]!r}"
            f"（code={sym} @ {end}）"
        )
    return IndustryMatch(
        ts_code=sym,
        end=end,
        index_code=chosen[0],
        industry_name=industry_name,
        name_src=name_src,
        n_active=n_active,
        rule=rule,
    )


def _empty_pit_frame(req_fields):
    """PIT 读取的「同列空表」（无命中 / as_of 早于分区起点）。"""
    data = {
        "ts_code": pd.Series(dtype="string"),
        "trade_date": pd.Series(dtype="string"),
        "available_at": pd.Series(dtype="string"),
    }
    for f in req_fields:
        data[f] = pd.Series(dtype="float64")
    return pd.DataFrame(data)[["ts_code", "trade_date", "available_at", *req_fields]]


def _read_year_pit_tables(table, tdir, years, read_cols, sym, start_date, as_of):
    """按年分区读取 `ts_code == sym` 的子集（OBS-20261217-02 谓词下推）。

    只读 `read_cols` 且把 `ts_code == sym` 下推到 parquet 过滤层（不再整表读入
    后内存筛选）。缺年分区抛 `PITPartitionMissingError`、缺列抛
    `PITDataIntegrityError`（与旧行为一致）。
    """
    frames = []
    for year in years:
        p = os.path.join(tdir, f"{year}.parquet")
        if not os.path.exists(p):
            raise PITPartitionMissingError(
                f"{table} PIT 读取失败：缺少年分区 {year}（{p}）；"
                f"as_of={as_of}，start_date={start_date}"
            )
        names = pq.read_schema(p).names
        missing = [c for c in read_cols if c not in names]
        if missing:
            raise PITDataIntegrityError(
                f"{table} PIT 读取失败：年分区 {year} 缺列 {missing}（{p}）"
            )
        frames.append(pd.read_parquet(p, columns=read_cols, filters=[("ts_code", "==", sym)]))
    if not frames:
        return _empty_pit_frame([c for c in read_cols if c not in ("ts_code", "trade_date")])
    df = pd.concat(frames, ignore_index=True)
    for c in ("ts_code", "trade_date"):
        df[c] = _clean_str_col(df[c])
    df = df[df["ts_code"] == sym].reset_index(drop=True)
    if len(df):
        invalid = ~df["trade_date"].map(_is_valid_ymd)
        if bool(invalid.any()):
            samples = df.loc[invalid, ["ts_code", "trade_date"]].head(5).to_dict("records")
            raise PITDataIntegrityError(
                f"{table} PIT 读取失败：{sym} 存在非法 trade_date {int(invalid.sum())} 行，"
                f"样本={samples}"
            )
        dup_mask = df.duplicated(subset=["ts_code", "trade_date"], keep=False)
        if bool(dup_mask.any()):
            samples = [
                tuple(x)
                for x in df.loc[dup_mask, ["ts_code", "trade_date"]]
                .drop_duplicates()
                .head(5)
                .itertuples(index=False, name=None)
            ]
            raise PITDataIntegrityError(
                f"{table} PIT 读取失败：{sym} 存在重复 (ts_code,trade_date)"
                f"（重复行数={int(dup_mask.sum())}，样本键前5={samples}）"
            )
    return df


def read_daily_basic_pit(code, as_of, fields=None, *, start_date=None, root=None):
    """daily_basic 估值 PIT 读取（REQ-20261216-01；REQ-20261217-02 +dv_ttm / 下推）。

    按 `trade_date` 年分区读取（`ts_code == code` 谓词下推至 parquet）；
    `available_at = trade_date`（T 日 EOD 收盘后可得）；字段白名单
    `pe_ttm / pb / total_mv / turnover_rate / turnover_rate_f / dv_ttm / circ_mv`；
    `total_mv` / `circ_mv` 对外单位 **元**（×10000），`dv_ttm` 为百分数原值（不换算）；
    缺失值保留行位（NaN），
    0/负值不剔除；该标的无命中 / `as_of` 早于 1990 分区起点返回同列空表
    （不抛错）。缺年文件抛 `PITPartitionMissingError`，缺列/非法日期/重复主键
    抛 `PITDataIntegrityError`。
    """
    label = "daily_basic"
    if not isinstance(code, str) or not code.strip():
        raise ValueError("read_daily_basic_pit: code 必须是非空字符串（如 '000001.SZ'）")
    _validate_as_of(as_of)
    if fields is None:
        req_fields = list(DAILY_BASIC_PIT_FIELDS)
    else:
        if (
            not isinstance(fields, (list, tuple))
            or not fields
            or not all(isinstance(f, str) and f for f in fields)
        ):
            raise ValueError(
                f"read_daily_basic_pit: fields 必须为 None 或非空字符串列表/元组"
                f"（字段白名单 {DAILY_BASIC_PIT_FIELDS}），收到 {fields!r}"
            )
        unknown = [f for f in fields if f not in DAILY_BASIC_PIT_FIELDS]
        if unknown:
            raise ValueError(
                f"read_daily_basic_pit: 字段 {unknown} 不在白名单 {DAILY_BASIC_PIT_FIELDS}"
            )
        req_fields = list(dict.fromkeys(fields))
    if start_date is None:
        start_date = DAILY_BASIC_START_DATE
    else:
        _validate_ymd(start_date, "start_date")
        if start_date > as_of:
            raise ValueError(
                f"read_daily_basic_pit: start_date={start_date} 不得晚于 as_of={as_of}"
            )
    root = root or MARKET_DATA_DIR

    sym = code.strip()
    years = range(max(int(start_date[:4]), DAILY_BASIC_PARTITION_START), int(as_of[:4]) + 1)
    if len(years) == 0:
        return _empty_pit_frame(req_fields)
    tdir = os.path.join(root, "daily_basic")
    read_cols = list(dict.fromkeys(["ts_code", "trade_date", *req_fields]))
    df = _read_year_pit_tables(label, tdir, years, read_cols, sym, start_date, as_of)
    df = df[(df["trade_date"] >= start_date) & (df["trade_date"] <= as_of)].reset_index(drop=True)

    out = df[["ts_code", "trade_date"]].copy()
    out["available_at"] = df["trade_date"].astype("string")
    for f in req_fields:
        vals = pd.to_numeric(df[f], errors="coerce").astype("float64")
        if f in ("total_mv", "circ_mv"):
            vals = vals * DAILY_BASIC_TOTAL_MV_FACTOR
        out[f] = vals
    for c in ("ts_code", "trade_date", "available_at"):
        out[c] = out[c].astype("string")
    out = out.sort_values("trade_date", kind="mergesort").reset_index(drop=True)
    return out[["ts_code", "trade_date", "available_at", *req_fields]]


def read_moneyflow_pit(code, as_of, fields=None, *, start_date=None, root=None):
    """moneyflow 资金流 PIT 读取（REQ-20261217-02；与 btf `moneyflow_history` 同口径）。

    按 `trade_date` 年分区读取（`ts_code == code` 谓词下推至 parquet）；
    `available_at = trade_date`（T 日 EOD 收盘后可得，on_close 可读 / on_open
    当日拒）；字段白名单 `MONEYFLOW_PIT_FIELDS`（18 数值列）；单位换算单一真源
    `tables_meta.MONEYFLOW.conversions`：`*_vol` ×100（手→股）、`*_amount`
    ×10000（万元→元）；缺失值保留行位（NaN），0/负值不剔除；该标的无命中 /
    `as_of` 早于 2008 分区起点返回同列空表（不抛错）。缺年文件抛
    `PITPartitionMissingError`，缺列/非法日期/重复主键抛 `PITDataIntegrityError`。
    """
    label = "moneyflow"
    if not isinstance(code, str) or not code.strip():
        raise ValueError("read_moneyflow_pit: code 必须是非空字符串（如 '000001.SZ'）")
    _validate_as_of(as_of)
    if fields is None:
        req_fields = list(MONEYFLOW_PIT_FIELDS)
    else:
        if (
            not isinstance(fields, (list, tuple))
            or not fields
            or not all(isinstance(f, str) and f for f in fields)
        ):
            raise ValueError(
                f"read_moneyflow_pit: fields 必须为 None 或非空字符串列表/元组"
                f"（字段白名单 {MONEYFLOW_PIT_FIELDS}），收到 {fields!r}"
            )
        unknown = [f for f in fields if f not in MONEYFLOW_PIT_FIELDS]
        if unknown:
            raise ValueError(
                f"read_moneyflow_pit: 字段 {unknown} 不在白名单 {MONEYFLOW_PIT_FIELDS}"
            )
        req_fields = list(dict.fromkeys(fields))
    if start_date is None:
        start_date = MONEYFLOW_START_DATE
    else:
        _validate_ymd(start_date, "start_date")
        if start_date > as_of:
            raise ValueError(f"read_moneyflow_pit: start_date={start_date} 不得晚于 as_of={as_of}")
    root = root or MARKET_DATA_DIR

    sym = code.strip()
    years = range(max(int(start_date[:4]), MONEYFLOW_PARTITION_START), int(as_of[:4]) + 1)
    if len(years) == 0:
        return _empty_pit_frame(req_fields)
    tdir = os.path.join(root, "moneyflow")
    read_cols = list(dict.fromkeys(["ts_code", "trade_date", *req_fields]))
    df = _read_year_pit_tables(label, tdir, years, read_cols, sym, start_date, as_of)
    df = df[(df["trade_date"] >= start_date) & (df["trade_date"] <= as_of)].reset_index(drop=True)

    out = df[["ts_code", "trade_date"]].copy()
    out["available_at"] = df["trade_date"].astype("string")
    for f in req_fields:
        vals = pd.to_numeric(df[f], errors="coerce").astype("float64")
        if f.endswith("_vol"):
            vals = vals * MONEYFLOW_VOL_FACTOR
        elif f.endswith("_amount"):
            vals = vals * MONEYFLOW_AMOUNT_FACTOR
        out[f] = vals
    for c in ("ts_code", "trade_date", "available_at"):
        out[c] = out[c].astype("string")
    out = out.sort_values("trade_date", kind="mergesort").reset_index(drop=True)
    return out[["ts_code", "trade_date", "available_at", *req_fields]]


def read_margin_pit(code, as_of, fields=None, *, start_date=None, root=None):
    """margin_detail 两融明细 PIT 读取（REQ-20261223-05 U3-E；与 btf `margin_history` 同口径）。

    按 `trade_date` 年分区读取（`ts_code == code` 谓词下推至 parquet）；
    `available_at = trade_date`（T 日 EOD 收盘后可得）；字段白名单
    `MARGIN_PIT_FIELDS`（8 数值列，全开）；**原值无换算**；缺失值保留行位（NaN），
    0/负值不剔除；该标的无命中 / `as_of` 早于 2012 分区起点返回同列空表（不抛错）。
    缺年文件抛 `PITPartitionMissingError`，缺列/非法日期/重复主键抛
    `PITDataIntegrityError`。
    """
    label = "margin_detail"
    if not isinstance(code, str) or not code.strip():
        raise ValueError("read_margin_pit: code 必须是非空字符串（如 '000001.SZ'）")
    _validate_as_of(as_of)
    if fields is None:
        req_fields = list(MARGIN_PIT_FIELDS)
    else:
        if (
            not isinstance(fields, (list, tuple))
            or not fields
            or not all(isinstance(f, str) and f for f in fields)
        ):
            raise ValueError(
                f"read_margin_pit: fields 必须为 None 或非空字符串列表/元组"
                f"（字段白名单 {MARGIN_PIT_FIELDS}），收到 {fields!r}"
            )
        unknown = [f for f in fields if f not in MARGIN_PIT_FIELDS]
        if unknown:
            raise ValueError(f"read_margin_pit: 字段 {unknown} 不在白名单 {MARGIN_PIT_FIELDS}")
        req_fields = list(dict.fromkeys(fields))
    if start_date is None:
        start_date = MARGIN_START_DATE
    else:
        _validate_ymd(start_date, "start_date")
        if start_date > as_of:
            raise ValueError(f"read_margin_pit: start_date={start_date} 不得晚于 as_of={as_of}")
    root = root or MARKET_DATA_DIR

    sym = code.strip()
    years = range(max(int(start_date[:4]), MARGIN_PARTITION_START), int(as_of[:4]) + 1)
    if len(years) == 0:
        return _empty_pit_frame(req_fields)
    tdir = os.path.join(root, "margin_detail")
    read_cols = list(dict.fromkeys(["ts_code", "trade_date", *req_fields]))
    df = _read_year_pit_tables(label, tdir, years, read_cols, sym, start_date, as_of)
    df = df[(df["trade_date"] >= start_date) & (df["trade_date"] <= as_of)].reset_index(drop=True)

    out = df[["ts_code", "trade_date"]].copy()
    out["available_at"] = df["trade_date"].astype("string")
    for f in req_fields:
        out[f] = pd.to_numeric(df[f], errors="coerce").astype("float64")
    for c in ("ts_code", "trade_date", "available_at"):
        out[c] = out[c].astype("string")
    out = out.sort_values("trade_date", kind="mergesort").reset_index(drop=True)
    return out[["ts_code", "trade_date", "available_at", *req_fields]]


# ============================================================
# 便捷封装（供明确知道表含义的场景）
# ============================================================
def read_stock_daily(code, **kw):
    """个股日线"""
    return read_code("daily", code, **kw)


def read_fund_daily(code, **kw):
    """ETF/LOF 日线"""
    return read_code("fund_daily", code, **kw)


def read_index_daily(code, **kw):
    """指数日线"""
    return read_code("index_daily", code, **kw)


def read_cb_daily(code, **kw):
    """可转债日线"""
    return read_code("cb_daily", code, **kw)


def latest_date(table, date_col="trade_date", root=None):
    """该表的最新日期。

    by_year → 读最后一个年度文件（快）
    by_code → 优先用 config.GAP_UPDATE_SAMPLE_CODES 里为该表配置的采样标的
              （避免抽到已退市标的，如 fund_daily 里的分级基金 150xxx）
    """
    layout = detect_layout(table, root=root)
    d = table_dir(table, root)
    if layout == "none":
        return None

    if layout == "by_year":
        files = list_parquet_files(d, sort=True)
        for f in reversed(files):
            try:
                s = pd.read_parquet(os.path.join(d, f), columns=[date_col])[date_col]
                if len(s):
                    return str(s.max())
            except Exception as exc:
                print(
                    f"[common.reader] 读日期列失败 {f}: {type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )
                continue
        return None

    # by_code / single：优先采样标的
    try:
        from config import GAP_UPDATE_SAMPLE_CODES

        for code in GAP_UPDATE_SAMPLE_CODES.get(table, []):
            p = os.path.join(d, f"{code}.parquet")
            if os.path.exists(p):
                try:
                    s = pd.read_parquet(p, columns=[date_col])[date_col]
                    if len(s):
                        return str(s.max())
                except Exception as exc:
                    print(
                        f"[common.reader] 读样本代码日期失败 {p}: {type(exc).__name__}: {exc}",
                        file=sys.stderr,
                    )
                    continue
    except Exception:
        pass

    # 兜底：多抽一些文件取最大值（而非第一个命中）
    best = None
    for f in list_parquet_files(d)[:200]:
        try:
            s = pd.read_parquet(os.path.join(d, f), columns=[date_col])[date_col]
            if len(s):
                mx = str(s.max())
                if best is None or mx > best:
                    best = mx
        except Exception as exc:
            print(
                f"[common.reader] 兜底扫描读日期失败 {f}: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            continue
    return best
