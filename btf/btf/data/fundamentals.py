# -*- coding: utf-8 -*-
"""基本面读取与 v7.7 L2 硬筛子（M3 任务 6.2；04 §8.2 H1 数据源）。

数据源（主库只读）：
    daily_basic   每日估值（pe_ttm / pb / dv_ttm / close / total_mv）
                  —— 按 trade_date 精确取数，**原生 PIT**（无前视）
    fina_indicator 财务指标（roe_waa + ann_date + end_date）
                  —— **PIT 过滤：available_at = ann_date 的下一 SSE 交易日 ≤ 回测日**
                  （REQ-20261217-02：由 T+0 `ann_date ≤ date` 对齐到与
                  `fundamental_history` / `common.reader` 一致的 T+1 口径），
                  且只取年报（end_date 尾 1231）

口径对齐（与 md_core/screening.py::screen_stocks_v75 的差异**显式留痕**）：
    - 估值口径一致：pe_ttm>0 且 <pe_max；pb<pb_max；roe_waa>roe_min；
      dv_ttm>dv_min，**roe/dv 为百分数**（与镜像 JSON units 一致）；
    - **ROE PIT 不同**：md_core 用"缓存里最新年报"（建库时点视角，历史日
      含前视），本模块按 **T+1 可见**过滤（真正 PIT）——同日对账
      时两者一致，**历史回测日可能分化**，报告须披露；
      **口径变更留痕（REQ-20261217-02）**：旧版为 T+0（ann_date ≤ date），
      若某调仓日恰好是年报公告日，旧版当日即可见、新版顺延到下一交易日；
      该变更会改变 v7.7 L2 硬筛在「公告日恰为调仓日」时的选股，历史 v77
      结论须按新口径复核后再引用；
    - exclude_bj：代码后缀 `.BJ` 排除（与 md_core 一致）；
    - 无 ST/停牌/上市天数过滤（与 md_core 一致）。
"""

from __future__ import annotations

import bisect
from pathlib import Path
from typing import TYPE_CHECKING

from btf.config.paths import MARKET_DATA_DIR

if TYPE_CHECKING:  # 仅类型注解（运行期惰性 import，无环）
    from btf.data.core import YearTableStore


def _store(root: Path | None) -> YearTableStore:
    """本模块取数口（EX-4 完全体）：**只经 core**，不再直呼 `parquet_reader`。"""
    from btf.data import core as _core

    return _core.YearTableStore(Path(root or MARKET_DATA_DIR))


#: 年报识别（end_date 尾 1231）
def _is_annual(end_date: str) -> bool:
    return str(end_date).endswith("1231")


#: R-2（19 号 §224-C/§226 S-2）：`daily_basic` **年表 + 日边界索引**缓存。
#: 键 `(root, year, columns)`；每 root 只留最近 `_DB_YEAR_CACHE` 年（≈182 MB）。
_DB_CACHE: dict[tuple[str, int, tuple[str, ...]], tuple[object, dict[str, tuple[int, int]]]] = {}
_DB_YEAR_CACHE = 2


def _db_year_slice(
    root: Path,
    date_ymd: str,
    columns: tuple[str, ...],
) -> dict[str, dict]:
    """年表排序一次 + `{ymd: (lo, hi)}` 索引 → 只物化当日 ~5,000 行。"""
    year = int(date_ymd[:4])
    resolved = str(root.resolve())
    key = (resolved, year, tuple(columns))
    cached = _DB_CACHE.get(key)
    if cached is None:
        table = _store(root).read_file("daily_basic", year=year, columns=list(columns))
        index: dict[str, tuple[int, int]] = {}
        if table is not None and table.num_rows:
            from btf.data.core import sort_by_date_int32  # 唯一实现（§181 D-3）

            table = sort_by_date_int32(table)
            grouped = table.group_by("trade_date").aggregate([("ts_code", "count")])
            ordered = grouped.sort_by("trade_date")
            start = 0
            for day, count in zip(
                ordered.column("trade_date").to_pylist(),
                ordered.column("ts_code_count").to_pylist(),
                strict=True,
            ):
                index[day] = (start, start + count)
                start += count
        cached = (table, index)
        _DB_CACHE[key] = cached
        floor = year - _DB_YEAR_CACHE + 1
        for old in [k for k in _DB_CACHE if k[0] == resolved and k[1] < floor]:
            del _DB_CACHE[old]
    table, index = cached
    if table is None:
        return {}
    span = index.get(date_ymd)
    if not span:
        return {}
    lo, hi = span
    out: dict[str, dict] = {}
    for row in table.slice(lo, hi - lo).to_pylist():
        if str(row.get("trade_date")) != date_ymd:  # 切片等价性自检
            continue
        out[row["ts_code"]] = {k: row.get(k) for k in columns if k not in ("ts_code", "trade_date")}
    return out


def daily_basic_of(
    date_ymd: str,
    root: Path | None = None,
    columns: tuple[str, ...] = (
        "ts_code",
        "trade_date",
        "close",
        "pe_ttm",
        "pb",
        "dv_ttm",
        "total_mv",
    ),
) -> dict[str, dict]:
    """某交易日全市场估值 → {ts_code: {field: value}}（NaN/None 保留为 None）。

    **S-2（19 号 §226）**：原实现 `read_range(date, date)` 每次读**整年文件**
    （~91 MB / 129 万行）再过滤当日（124 次 ≈ 8.18 s）；现改为「年表读一次
    → 排序 → 日边界索引 → 当日 slice」（与 `state._limit_date_index` 同构），
    缓存只留最近 2 年。返回值语义**逐字段不变**（不含 ts_code/trade_date）。
    """
    root = Path(root or MARKET_DATA_DIR)
    return _db_year_slice(root, date_ymd, tuple(columns))


#: SSE 开市日缓存（键=resolved root；trade_cal 是静态小表，进程内一次读）
_OPEN_DAYS_CACHE: dict[str, list[str]] = {}


def _sse_open_days(root: Path) -> list[str]:
    """SSE 开市日升序（`trade_cal` 只经 core 读取；供 T+1 available_at 计算）。"""
    key = str(root.resolve())
    cached = _OPEN_DAYS_CACHE.get(key)
    if cached is not None:
        return cached
    table = _store(root).read_file("trade_cal", columns=["exchange", "cal_date", "is_open"])
    if table is None or table.num_rows == 0:
        raise RuntimeError(f"trade_cal 不可用（root={root}）——roe_pit_of 无法计算 T+1")
    days = set()
    for ex, cal, is_open in zip(
        table.column("exchange").to_pylist(),
        table.column("cal_date").to_pylist(),
        table.column("is_open").to_pylist(),
        strict=True,
    ):
        if str(ex).strip() != "SSE":
            continue
        try:
            op = int(float(str(is_open).strip()))
        except (TypeError, ValueError):
            continue
        if op == 1 and cal is not None:
            days.add(str(cal).strip())
    if not days:
        raise RuntimeError(f"trade_cal 无 SSE 开市日（root={root}）——roe_pit_of 无法计算 T+1")
    out = sorted(days)
    _OPEN_DAYS_CACHE[key] = out
    return out


def roe_pit_of(
    date_ymd: str, root: Path | None = None, *, lookback_years: int = 3
) -> dict[str, tuple[float, str]]:
    """PIT 年报 ROE：{ts_code: (roe_waa, end_date)}（T+1 可见的最新年报）。

    `available_at = ann_date 的下一 SSE 交易日`（REQ-20261217-02 对齐
    `fundamental_history` / `common.reader` 的 T+1 口径；旧版为 T+0
    `ann_date ≤ date`，口径变更影响见模块 docstring）。

    fina_indicator 按 end_date 分年存储；PIT 需按 **ann_date** 过滤，故读取
    [date-lookback_years, date] 的年文件后在内存过滤（年报公告最迟次年 4-5 月）。

    **P-2（19 号 §217-B）**：原实现在 `for row in table.to_pylist()` 里逐行比较
    （tt 9.62 s / 十几万行物化）——现改为 Arrow 向量化：`pc.filter` 掉未公告/
    非年报/空值行 → `group_by(ts_code).max(end_date)` → 只物化「每 code 最新
    年报」行（~5,700 行）。**口径逐条保持**（ann T+1 可见、end 尾 1231、
    roe/code 非空、roe 转 float、同 end 重复行保留首行）。
    方案 B（ann_date 水位记忆化）实测**净负收益**（a1 的调仓日都跨公告期，
    水位几乎每次变化 ⇒ 只多付一次轻量读），故不入库。
    """
    import datetime as dt

    import pyarrow as pa
    import pyarrow.compute as pc

    root = Path(root or MARKET_DATA_DIR)
    day = dt.date(int(date_ymd[:4]), int(date_ymd[4:6]), int(date_ymd[6:8]))
    start = f"{day.year - lookback_years}0101"
    table = _store(root).read_range(
        "fina_indicator", start, date_ymd, columns=["ts_code", "ann_date", "end_date", "roe_waa"]
    )
    if table.num_rows == 0:
        return {}
    ts = pc.cast(table.column("ts_code"), pa.string())
    ann = pc.cast(table.column("ann_date"), pa.string())
    end = pc.cast(table.column("end_date"), pa.string())
    # T+1 可见：ann_date 的下一 SSE 交易日 ≤ date_ymd（按唯一 ann 值预计算）
    open_days = _sse_open_days(root)
    visible_ann: list[str] = []
    for raw_ann in pc.unique(ann).to_pylist():
        if raw_ann is None:
            continue
        a = str(raw_ann).strip()
        if len(a) != 8 or not a.isdigit():
            continue
        pos = bisect.bisect_right(open_days, a)
        if pos < len(open_days) and open_days[pos] <= date_ymd:
            visible_ann.append(a)
    if not visible_ann:
        return {}
    ann_visible = pc.is_in(ann, value_set=pa.array(visible_ann, type=pa.string()))
    # 语义与逐行版一致：null 一律跳过（原 `str(row.get(...) or "")` → 空串跳过）
    cond = pc.and_(
        pc.and_(pc.is_valid(ts), pc.is_valid(ann)),
        pc.and_(
            pc.is_valid(end),
            pc.and_(
                pc.is_valid(table.column("roe_waa")),
                pc.and_(ann_visible, pc.ends_with(end, pattern="1231")),
            ),
        ),
    )  # 年报识别（_is_annual）
    f = table.filter(cond)
    if f.num_rows == 0:
        return {}
    f_ts = pc.cast(f.column("ts_code"), pa.string())
    f_end = pc.cast(f.column("end_date"), pa.string())
    keys = pc.binary_join_element_wise(f_ts, f_end, "|")
    latest = f.group_by("ts_code").aggregate([("end_date", "max")])
    latest_keys = pc.binary_join_element_wise(
        pc.cast(latest.column("ts_code"), pa.string()),
        pc.cast(latest.column("end_date_max"), pa.string()),
        "|",
    )
    hit = f.filter(pc.is_in(keys, value_set=latest_keys))
    best: dict[str, tuple[float, str]] = {}
    for row in hit.to_pylist():  # 只物化「每 code 最新年报」行
        code, roe = row.get("ts_code"), row.get("roe_waa")
        end_s = str(row.get("end_date") or "")
        if code is None or roe is None or not end_s:
            continue
        if code not in best:  # 同 (code, end) 重复行：原实现保留首行
            best[code] = (float(roe), end_s)
    return best


def screen_l2(
    date_ymd: str,
    params: dict,
    *,
    root: Path | None = None,
    exclude_bj: bool = True,
    universe: set[str] | None = None,
) -> list[str]:
    """v7.7 L2 硬筛子 → 合格标的代码列表（升序，确定性）。

    params：镜像 JSON 的 `L2_filter`（pe_max/pb_max/roe_min/dv_min，
    **roe_min/dv_min 为百分数**）。
    """
    root = Path(root or MARKET_DATA_DIR)
    pe_max = float(params["pe_max"])
    pb_max = float(params["pb_max"])
    roe_min = float(params["roe_min"])
    dv_min = float(params["dv_min"])

    basics = daily_basic_of(date_ymd, root)
    if not basics:
        return []
    roes = roe_pit_of(date_ymd, root)
    picks: list[str] = []
    for code, row in basics.items():
        if exclude_bj and code.endswith(".BJ"):
            continue
        if universe is not None and code not in universe:
            continue
        pe, pb, dv = row.get("pe_ttm"), row.get("pb"), row.get("dv_ttm")
        roe_entry = roes.get(code)
        if pe is None or pb is None or dv is None or roe_entry is None:
            continue
        roe = roe_entry[0]
        if pe > 0 and pe < pe_max and pb < pb_max and roe > roe_min and dv > dv_min:
            picks.append(code)
    # ── 排序口径定序留痕（HH-1，2026-10-14）──
    #   `sorted()` = Python 默认序；对 `ts_code` 字符串即**代码字母序**
    #   （如 000001.SZ < 000002.SZ < … < 600000.SH < 688xxx；.BJ 已排除）。
    #   **此即历史 v77 全部结论的复现口径**（含 §23.2 IR 0.0548 / §54.3 Z-6 后
    #   IR 0.0504，及 L2 复算 A1 臂）；策略侧 `[:top_k]` 截取依赖本序——
    #   **改本行 = 改口径**：全部历史结论不可比，须出新口径批次并重跑基线。
    #   ⚠ 背景（L2 复算报告）：v77 docstring 曾述"低估优先（pe_ttm 升序）"，
    #   但全仓**从未存在** pe 排序实现——原为"排序口径未写死"状态；
    #   本项**只留痕、不补实现、不改行为**（"低估优先"改造须另立派单）。
    return sorted(picks)


__all__ = ["daily_basic_of", "roe_pit_of", "screen_l2"]
