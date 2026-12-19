# -*- coding: utf-8 -*-
"""TCA 归因与拒单机会成本（**REQ-20261218-02 D4 / B5-2**；stdlib + numpy 可用，零随机/零墙钟）。

口径（对齐 文档/quant67精研/S5-执行与成本，单一真源在本模块）：

- **显性费用**：`fee.total`（佣金/印花税/过户费）；bps = 金额 / 成交额 × 1e4。
- **执行成本**（价内滑点）：`sign × (price − ref_price) × qty`；sign=+1 买 / −1 卖，
  `ref_price` = 撮合基准价（next_open 为当日开盘价）。
- **延迟成本**：`sign × (ref_price − pre_close) × qty`，`pre_close` = 信号日 T 收盘
  （= 成交日 T+1 的昨收）；需调用方注入 `forward`（本模块不读盘、不臆造）。
- **合计**：费用 + 执行 + 延迟（三者都可得时给合计；缺项 ⇒ `None` + 披露，不臆造）。
- **分层**：方向 / 年度 / 标的 / 算法 / 时间片；**尾部**：每笔 bps 的
  p50/p90/p95/p99/max；**负成本占比**：各分项 bps < 0 的笔数占比。
- **机会成本**（被拒委托）：h∈{1,5,20}——`entry` = T+1 开市日开盘价（`bar.open`），
  `exit` = 入场后第 h 交易日收盘价（h=1 即入场日收盘），
  `opp = sign × qty × entry × (exit/entry − 1)`；**距 run 末不足 h 日 → null +
  truncated=true（不臆造）**。
- **容量证据统计**：`pov = fill.qty / (bar.volume×100 股)` 分布（max/分位）、
  30% 红线利用、可承受名义额倍数、VPP 压力测试（衔接 selfcheck #26/#27 期望结构，
  只出结构/登记、不做真实标定——真实分钟回放/标定等 REQ-20261218-01 D5）。

输入兼容：`fills` / `rejections` 可为 `fills.jsonl` / `rejections.jsonl` 读出的
dict 行（旧产物缺 `algo/venue/time_bucket/active_passive` 键按 None → 覆盖度记
`"N/A"`），也可为 `Fill` / `(Order, Rejection)` 对象；输出纯 JSON 可序列化且同输入
逐字节确定（无墙钟/耗时/随机）。
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = [
    "capacity_stats",
    "opportunity_cost",
    "tca_summary",
]


# ─────────────────────────────────────────────────────────────
# 通用取值（dict 行 / 对象 双兼容）
# ─────────────────────────────────────────────────────────────
def _get(row: Any, key: str, default: Any = None) -> Any:
    if isinstance(row, Mapping):
        return row.get(key, default)
    return getattr(row, key, default)


def _ymd(value: Any) -> str:
    """→ 'YYYYMMDD'（None / 空 → ''；兼容 TradingDate / date / 'YYYY-MM-DD'）。"""
    if value is None:
        return ""
    if hasattr(value, "to_ymd"):
        return str(value.to_ymd())
    s = str(value).strip()
    digits = s.replace("-", "").replace("/", "").replace(".", "")
    return digits[:8] if len(digits) >= 8 and digits[:8].isdigit() else ""


def _side(value: Any) -> str:
    raw = getattr(value, "value", value)
    s = str(raw or "").strip().lower()
    if s.startswith("buy"):
        return "buy"
    if s.startswith("sell"):
        return "sell"
    return s or "unknown"


def _fee_field(fee: Any, name: str) -> float:
    val = _get(fee, name, 0.0) if fee is not None else 0.0
    try:
        return float(val or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _bps(amount: float | None, notional: float) -> float | None:
    if amount is None or notional <= 0:
        return None
    return float(amount) / float(notional) * 1e4


def _safe_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


# ─────────────────────────────────────────────────────────────
# 统计工具（确定性分位数：线性插值）
# ─────────────────────────────────────────────────────────────
def _quantile(sorted_vals: Sequence[float], q: float) -> float | None:
    n = len(sorted_vals)
    if n == 0:
        return None
    if n == 1:
        return float(sorted_vals[0])
    pos = (n - 1) * q
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac)


def _stats(values: Sequence[float]) -> dict[str, Any]:
    vals = sorted(float(v) for v in values if v is not None and math.isfinite(float(v)))
    n = len(vals)
    if n == 0:
        return {
            "n": 0,
            "mean": None,
            "min": None,
            "p50": None,
            "p90": None,
            "p95": None,
            "p99": None,
            "max": None,
        }
    return {
        "n": n,
        "mean": float(sum(vals) / n),
        "min": float(vals[0]),
        "p50": _quantile(vals, 0.50),
        "p90": _quantile(vals, 0.90),
        "p95": _quantile(vals, 0.95),
        "p99": _quantile(vals, 0.99),
        "max": float(vals[-1]),
    }


# ─────────────────────────────────────────────────────────────
# 成交/拒单归一化
# ─────────────────────────────────────────────────────────────
def _extract_fill(fill: Any) -> dict[str, Any]:
    fee = _get(fill, "fee")
    qty = int(_get(fill, "qty", 0) or 0)
    price = float(_get(fill, "price", 0.0) or 0.0)
    ref = _safe_float(_get(fill, "ref_price"))
    side = _side(_get(fill, "side"))
    sign = -1.0 if side == "sell" else 1.0
    return {
        "order_id": str(_get(fill, "order_id", "") or ""),
        "symbol": str(_get(fill, "symbol", "") or ""),
        "side": side,
        "sign": sign,
        "qty": qty,
        "price": price,
        "notional": float(qty) * price,
        "ref_price": ref,
        "fee_total": _fee_field(fee, "total"),
        "commission": _fee_field(fee, "commission"),
        "stamp_duty": _fee_field(fee, "stamp_duty"),
        "transfer_fee": _fee_field(fee, "transfer_fee"),
        "fill_date": _ymd(_get(fill, "fill_date")),
        "algo": _dim(_get(fill, "algo")),
        "venue": _dim(_get(fill, "venue")),
        "time_bucket": _dim(_get(fill, "time_bucket")),
        "active_passive": _dim(_get(fill, "active_passive")),
    }


def _dim(value: Any) -> str:
    """不可得维度统一记 'N/A'（旧产物缺键/空值）。"""
    if value is None:
        return "N/A"
    s = str(value).strip()
    return s if s else "N/A"


def _extract_rejection(item: Any) -> dict[str, Any]:
    """支持 `rejections.jsonl` 行（含嵌套 order）、扁平 dict、`(Order, Rejection)` 元组。"""
    if isinstance(item, tuple) and len(item) == 2:
        order, rej = item
        code = _get(rej, "code")
        code_s = str(getattr(code, "value", code) or "")
        row = {
            "code": code_s,
            "reason": _get(rej, "reason"),
            "message": _get(rej, "message", ""),
            "order_id": str(_get(order, "order_id", "") or ""),
            "symbol": str(_get(order, "symbol", "") or ""),
            "side": _side(_get(order, "side")),
            "qty": int(_get(order, "qty", 0) or 0),
            "created_at": _ymd(_get(order, "created_at")),
        }
        return row
    order = _get(item, "order") if isinstance(item, Mapping) else None
    src = order if isinstance(order, Mapping) else item
    code = _get(item, "code", None)
    if code is None:
        code = _get(item, "reject_code", None)
    return {
        "code": str(getattr(code, "value", code) or ""),
        "reason": _get(item, "reason"),
        "message": _get(item, "message", ""),
        "order_id": str(_get(src, "order_id", "") or ""),
        "symbol": str(_get(src, "symbol", "") or ""),
        "side": _side(_get(src, "side")),
        "qty": int(_get(src, "qty", 0) or 0),
        "created_at": _ymd(_get(src, "created_at")),
    }


# ─────────────────────────────────────────────────────────────
# forward（昨收/前向价）归一化
# ─────────────────────────────────────────────────────────────
def _normalize_pre_close(forward: Any) -> dict[tuple[str, str], float]:
    """`forward` → {(symbol, ymd): pre_close}。

    支持：None；`{(symbol, ymd): px}`；`{symbol: {ymd: px}}`；
    或外层映射含 `"pre_close"` 键（值同上两种之一）。
    """
    if forward is None or not isinstance(forward, Mapping):
        return {}
    src: Any = forward["pre_close"] if "pre_close" in forward else forward
    if not isinstance(src, Mapping):
        return {}
    out: dict[tuple[str, str], float] = {}
    for key, val in src.items():
        if isinstance(key, tuple) and len(key) == 2:
            px = _safe_float(val)
            if px is not None:
                out[(str(key[0]), _ymd(key[1]))] = px
        elif isinstance(val, Mapping):
            sym = str(key)
            for day, px_raw in val.items():
                px = _safe_float(px_raw)
                if px is not None:
                    out[(sym, _ymd(day))] = px
    return out


# ─────────────────────────────────────────────────────────────
# 分组聚合核心
# ─────────────────────────────────────────────────────────────
def _agg_core(rows: Sequence[dict[str, Any]], delay_cost_fn: Any) -> dict[str, Any]:
    """一组成交的 费用/执行/延迟/合计 聚合（缺失分项 → None + 披露计数）。"""
    n = len(rows)
    notional = float(sum(r["notional"] for r in rows))
    fee_total = float(sum(r["fee_total"] for r in rows))
    fee = {
        "total": fee_total,
        "commission": float(sum(r["commission"] for r in rows)),
        "stamp_duty": float(sum(r["stamp_duty"] for r in rows)),
        "transfer_fee": float(sum(r["transfer_fee"] for r in rows)),
        "bps": _bps(fee_total, notional),
    }
    # 执行成本（price − ref_price）
    ex_vals: list[float] = []
    ex_missing = 0
    for r in rows:
        if r["ref_price"] is None:
            ex_missing += 1
            continue
        ex_vals.append(float(r["sign"]) * (r["price"] - r["ref_price"]) * r["qty"])
    ex_sum = float(sum(ex_vals))
    execution = {
        "cost": ex_sum if ex_missing == 0 else None,
        "bps": _bps(ex_sum, notional) if ex_missing == 0 else None,
        "cost_available": ex_sum,
        "bps_available": _bps(ex_sum, notional),
        "n_total": n,
        "n_available": n - ex_missing,
        "n_missing": ex_missing,
        "complete": ex_missing == 0,
    }
    # 延迟成本（ref_price − pre_close）
    dl_vals: list[float] = []
    dl_missing = 0
    for r in rows:
        cost = delay_cost_fn(r)
        if cost is None:
            dl_missing += 1
            continue
        dl_vals.append(float(cost))
    dl_sum = float(sum(dl_vals))
    delay = {
        "cost": dl_sum if dl_missing == 0 else None,
        "bps": _bps(dl_sum, notional) if dl_missing == 0 else None,
        "cost_available": dl_sum,
        "bps_available": _bps(dl_sum, notional),
        "n_total": n,
        "n_available": n - dl_missing,
        "n_missing": dl_missing,
        "complete": dl_missing == 0,
    }
    complete = ex_missing == 0 and dl_missing == 0
    total_cost = (fee_total + ex_sum + dl_sum) if complete else None
    total = {
        "cost": total_cost,
        "bps": _bps(total_cost, notional) if complete else None,
        "complete": complete,
    }
    return {
        "n": n,
        "notional": notional,
        "fees": fee,
        "execution": execution,
        "delay": delay,
        "total": total,
        # 扁平别名（报告/证据消费方便）
        "fee_bps": fee["bps"],
        "execution_bps": execution["bps"],
        "delay_bps": delay["bps"],
        "total_bps": total["bps"],
    }


def _rejection_summary(rejections: Sequence[Any] | None) -> dict[str, Any]:
    rows = [_extract_rejection(r) for r in (rejections or [])]
    buckets: dict[str, dict[str, Any]] = {}
    for r in rows:
        code = r["code"] or "unknown"
        b = buckets.setdefault(code, {"code": code, "n": 0, "qty": 0})
        b["n"] += 1
        b["qty"] += r["qty"]
    return {
        "n": len(rows),
        "qty_total": int(sum(r["qty"] for r in rows)),
        "by_code": [buckets[k] for k in sorted(buckets)],
    }


def tca_summary(
    fills: Sequence[Any],
    rejections: Sequence[Any] | None = None,
    forward: Any = None,
) -> dict[str, Any]:
    """TCA 汇总（费用/执行/延迟/合计 bps + 分层 + 尾部 + 负成本占比）。

    `forward`：可选昨收映射（`{(symbol, ymd): pre_close}` 或 `{symbol: {ymd: px}}`
    或含 `"pre_close"` 键的映射）——缺 `pre_close` ⇒ 延迟成本 `None` + 披露，
    **不臆造**（真实前收由调用方/证据工具注入）。
    """
    rows = [_extract_fill(f) for f in (fills or [])]
    pre_map = _normalize_pre_close(forward)

    def _delay_cost(r: dict[str, Any]) -> float | None:
        if r["ref_price"] is None:
            return None
        pre = pre_map.get((r["symbol"], r["fill_date"]))
        if pre is None:
            return None
        return float(r["sign"]) * (r["ref_price"] - pre) * r["qty"]

    top = _agg_core(rows, _delay_cost)
    # 每笔 bps（尾部/负成本占比用）
    per_fill_bps: list[dict[str, float | None]] = []
    for r in rows:
        notional_i = r["notional"]
        fee_bps = _bps(r["fee_total"], notional_i)
        ex_bps: float | None = None
        if r["ref_price"] is not None:
            ex_cost = float(r["sign"]) * (r["price"] - r["ref_price"]) * r["qty"]
            ex_bps = _bps(ex_cost, notional_i)
        dl_cost = _delay_cost(r)
        dl_bps = _bps(dl_cost, notional_i) if dl_cost is not None else None
        tot_bps: float | None = None
        if ex_bps is not None and dl_bps is not None and fee_bps is not None:
            tot_bps = _bps(
                r["fee_total"]
                + (ex_cost if r["ref_price"] is not None else 0.0)
                + (dl_cost or 0.0),
                notional_i,
            )
        per_fill_bps.append(
            {
                "fee_bps": fee_bps,
                "execution_bps": ex_bps,
                "delay_bps": dl_bps,
                "total_bps": tot_bps,
            }
        )
    tail = {
        key: _stats([p[key] for p in per_fill_bps if p[key] is not None])
        for key in ("fee_bps", "execution_bps", "delay_bps", "total_bps")
    }
    negative_share: dict[str, float | None] = {}
    for key in ("fee_bps", "execution_bps", "delay_bps", "total_bps"):
        vals = [p[key] for p in per_fill_bps if p[key] is not None]
        negative_share[key] = (
            None if not vals else sum(1 for v in vals if v is not None and v < 0) / len(vals)
        )

    def _group(rows_sub: list[dict[str, Any]]) -> dict[str, Any]:
        return _agg_core(rows_sub, _delay_cost)

    # 分层：方向 / 年度 / 标的 / 算法 / 时间片
    by_side: list[dict[str, Any]] = []
    for key in sorted({r["side"] for r in rows}):
        sub = [r for r in rows if r["side"] == key]
        by_side.append({"key": key, **_group(sub)})
    by_year: list[dict[str, Any]] = []
    for key in sorted({r["fill_date"][:4] or "N/A" for r in rows}):
        sub = [r for r in rows if (r["fill_date"][:4] or "N/A") == key]
        by_year.append({"key": key, **_group(sub)})
    symbols = sorted({r["symbol"] for r in rows})
    by_symbol: list[dict[str, Any]] = []
    for sym in symbols:
        sub = [r for r in rows if r["symbol"] == sym]
        by_symbol.append({"key": sym, **_group(sub)})
    by_symbol.sort(key=lambda x: (-x["notional"], x["key"]))
    by_algo: list[dict[str, Any]] = []
    for key in sorted({r["algo"] for r in rows}):
        sub = [r for r in rows if r["algo"] == key]
        by_algo.append({"key": key, **_group(sub)})
    by_time_bucket: list[dict[str, Any]] = []
    for key in sorted({r["time_bucket"] for r in rows}):
        sub = [r for r in rows if r["time_bucket"] == key]
        by_time_bucket.append({"key": key, **_group(sub)})

    coverage: dict[str, dict[str, int]] = {}
    for dim in ("algo", "venue", "time_bucket", "active_passive"):
        counts: dict[str, int] = {}
        for r in rows:
            counts[r[dim]] = counts.get(r[dim], 0) + 1
        coverage[dim] = {k: counts[k] for k in sorted(counts)}

    notes: list[str] = [
        "成本口径：显性费用 fee.total / 执行成本 sign×(price−ref_price)×qty / "
        "延迟成本 sign×(ref_price−pre_close)×qty；bps = 金额 ÷ 成交额 × 1e4",
        "缺 ref_price 或 pre_close 的分项 = None 并披露（不臆造）",
        "venue/active_passive 无 L2 数据不可得（None/缺键 → 覆盖度记 N/A）",
    ]
    if pre_map and top["delay"]["n_missing"] > 0:
        notes.append(f"延迟成本部分缺失：{top['delay']['n_missing']}/{top['n']} 笔缺 pre_close")
    if not pre_map:
        notes.append("未注入 forward（昨收）→ 延迟成本/合计不可得（None）")

    return {
        "schema_version": "tca.v1",
        "n_fills": top["n"],
        "notional": top["notional"],
        "fees": top["fees"],
        "execution": top["execution"],
        "delay": top["delay"],
        "total": top["total"],
        "tail": tail,
        "negative_share": negative_share,
        "by_side": by_side,
        "by_year": by_year,
        "by_symbol": by_symbol,
        "by_algo": by_algo,
        "by_time_bucket": by_time_bucket,
        "coverage": coverage,
        "rejections": _rejection_summary(rejections),
        "notes": notes,
    }


# ─────────────────────────────────────────────────────────────
# 拒单机会成本（h=1/5/20；距 run 末不足 h 日 → null + truncated）
# ─────────────────────────────────────────────────────────────
def _parse_forward_prices(
    forward_prices: Any,
) -> tuple[dict[tuple[str, str], dict[str, float | None]], list[str], str]:
    """`forward_prices` → (bars{(symbol, ymd): {open,close}}, calendar, run_end)。

    支持：`{"bars": ..., "calendar": [...], "run_end": "YYYYMMDD"}`；或直接传
    bars 映射 `{(symbol, ymd): {"open":..,"close":..} | (open, close)}` /
    `{symbol: {ymd: {...}}}`（calendar 由 bars 日期并集派生、run_end 取末日）。
    """
    if not isinstance(forward_prices, Mapping):
        return ({}, [], "")
    bars_src: Any = forward_prices.get("bars") if "bars" in forward_prices else forward_prices
    cal_raw = forward_prices.get("calendar")
    run_end_raw = forward_prices.get("run_end")
    bars: dict[tuple[str, str], dict[str, float | None]] = {}

    def _put(sym: str, day: Any, val: Any) -> None:
        d = _ymd(day)
        if not sym or not d:
            return
        if isinstance(val, Mapping):
            o = _safe_float(val.get("open"))
            c = _safe_float(val.get("close"))
        elif isinstance(val, (tuple, list)) and len(val) >= 2:
            o = _safe_float(val[0])
            c = _safe_float(val[1])
        else:
            return
        bars[(sym, d)] = {"open": o, "close": c}

    if isinstance(bars_src, Mapping):
        for key, val in bars_src.items():
            if isinstance(key, tuple) and len(key) == 2:
                _put(str(key[0]), key[1], val)
            elif isinstance(val, Mapping):
                sym = str(key)
                for day, row in val.items():
                    _put(sym, day, row)
    if isinstance(cal_raw, (list, tuple)):
        calendar = sorted({_ymd(d) for d in cal_raw if _ymd(d)})
    else:
        calendar = sorted({day for (_sym, day) in bars})
    run_end = _ymd(run_end_raw) if run_end_raw is not None else (calendar[-1] if calendar else "")
    return (bars, calendar, run_end)


def opportunity_cost(
    rejections: Sequence[Any] | None,
    forward_prices: Any = None,
    *,
    horizons: Sequence[int] = (1, 5, 20),
) -> dict[str, Any]:
    """被拒委托机会成本（h=1/5/20；入场=T+1 开盘、退出=入场后第 h 交易日收盘）。

    `forward_prices`：见 `_parse_forward_prices`（bars/calendar/run_end）；为 None
    或缺数据 ⇒ 逐项 `null` + `truncated=true`（不臆造）。
    """
    hs = tuple(int(h) for h in horizons)
    rej_rows = [_extract_rejection(r) for r in (rejections or [])]
    bars, calendar, run_end = _parse_forward_prices(forward_prices)
    no_fp = not bars or not calendar
    orders: list[dict[str, Any]] = []
    for r in rej_rows:
        t_day = r["created_at"]
        sym = r["symbol"]
        side = r["side"]
        sign = -1.0 if side == "sell" else 1.0
        qty = int(r["qty"])
        rec: dict[str, Any] = {
            "order_id": r["order_id"],
            "decision_date": t_day,
            "symbol": sym,
            "side": side,
            "qty": qty,
            "entry_date": None,
            "entry_open": None,
            "notional_at_entry": None,
            "horizons": {},
            "truncated": False,
        }
        if no_fp:
            for h in hs:
                rec["horizons"][str(h)] = {
                    "exit_date": None,
                    "ret": None,
                    "opp_cost": None,
                    "truncated": True,
                    "reason": "no_forward_prices",
                }
            rec["truncated"] = True
            orders.append(rec)
            continue
        entry_idx = bisect.bisect_right(calendar, t_day)
        if entry_idx >= len(calendar):
            for h in hs:
                rec["horizons"][str(h)] = {
                    "exit_date": None,
                    "ret": None,
                    "opp_cost": None,
                    "truncated": True,
                    "reason": "no_trading_day_after_decision",
                }
            rec["truncated"] = True
            orders.append(rec)
            continue
        entry_day = calendar[entry_idx]
        entry_bar = bars.get((sym, entry_day))
        entry_open = entry_bar.get("open") if entry_bar else None
        rec["entry_date"] = entry_day
        rec["entry_open"] = entry_open
        if entry_open is None or entry_open <= 0:
            for h in hs:
                rec["horizons"][str(h)] = {
                    "exit_date": None,
                    "ret": None,
                    "opp_cost": None,
                    "truncated": False,
                    "reason": "missing_entry_bar",
                }
            orders.append(rec)
            continue
        rec["notional_at_entry"] = float(qty) * entry_open
        any_trunc = False
        for h in hs:
            exit_idx = entry_idx + (h - 1)
            if exit_idx >= len(calendar) or (run_end and calendar[exit_idx] > run_end):
                rec["horizons"][str(h)] = {
                    "exit_date": None,
                    "ret": None,
                    "opp_cost": None,
                    "truncated": True,
                    "reason": "insufficient_horizon",
                }
                any_trunc = True
                continue
            exit_day = calendar[exit_idx]
            exit_bar = bars.get((sym, exit_day))
            exit_close = exit_bar.get("close") if exit_bar else None
            if exit_close is None:
                rec["horizons"][str(h)] = {
                    "exit_date": exit_day,
                    "ret": None,
                    "opp_cost": None,
                    "truncated": False,
                    "reason": "missing_exit_bar",
                }
                continue
            ret = exit_close / entry_open - 1.0
            opp = sign * float(qty) * entry_open * ret
            rec["horizons"][str(h)] = {
                "exit_date": exit_day,
                "ret": float(ret),
                "opp_cost": float(opp),
                "truncated": False,
                "reason": None,
            }
        rec["truncated"] = any_trunc
        orders.append(rec)

    horizon_agg: dict[str, dict[str, Any]] = {}
    for h in hs:
        key = str(h)
        cells = [o["horizons"][key] for o in orders]
        valid = [c for c in cells if c["opp_cost"] is not None]
        rets = [c["ret"] for c in valid if c["ret"] is not None]
        horizon_agg[key] = {
            "n_orders": len(cells),
            "n_valid": len(valid),
            "n_null": len(cells) - len(valid),
            "n_truncated": sum(1 for c in cells if c["truncated"]),
            "total_opp_cost": float(sum(c["opp_cost"] for c in valid)) if valid else None,
            "mean_opp_cost": float(sum(c["opp_cost"] for c in valid) / len(valid))
            if valid
            else None,
            "mean_price_change": float(sum(rets) / len(rets)) if rets else None,
            "positive_cost_n": sum(1 for c in valid if c["opp_cost"] > 0),
        }
    truncated = any(o["truncated"] for o in orders)
    notes = [
        "机会成本口径：sign×qty×entry×(exit/entry−1)；buy=+1 / sell=−1；"
        "entry=T+1 开市日开盘价（bar.open），exit=入场后第 h 交易日收盘价（h=1 即入场日收盘）",
        "距 run 末不足 h 日 → null + truncated=true（不臆造）；缺 bar → null + reason 披露",
    ]
    return {
        "schema_version": "opportunity_cost.v1",
        "horizons": horizon_agg,
        "orders": orders,
        "truncated": bool(truncated),
        "notes": notes,
    }


# ─────────────────────────────────────────────────────────────
# 容量证据统计（POV 分布 / 红线利用 / 名义额倍数 / VPP 压力）
# ─────────────────────────────────────────────────────────────
def _normalize_volumes(
    volumes: Any,
) -> dict[tuple[str, str], float]:
    """`volumes` → {(symbol, ymd): volume_shares}（支持嵌套 {symbol:{ymd: v}}）。"""
    if not isinstance(volumes, Mapping):
        return {}
    out: dict[tuple[str, str], float] = {}
    for key, val in volumes.items():
        if isinstance(key, tuple) and len(key) == 2:
            v = _safe_float(val)
            if v is not None:
                out[(str(key[0]), _ymd(key[1]))] = v
        elif isinstance(val, Mapping):
            sym = str(key)
            for day, v_raw in val.items():
                v = _safe_float(v_raw)
                if v is not None:
                    out[(sym, _ymd(day))] = v
    return out


def capacity_stats(
    fills: Sequence[Any],
    volumes: Any,
    *,
    redline: float = 0.30,
    stress_caps: Sequence[float] = (0.01, 0.02, 0.05, 0.10, 0.20, 0.30),
) -> dict[str, Any]:
    """容量证据统计（只出结构/观测，不做标定）。

    口径：`pov = fill.qty ÷ (bar.volume×100 股)`；输出 POV 分布（max/统计）、
    30% 红线利用（`max_pov / redline`）、可承受名义额倍数（`redline / max_pov`
    与各笔 `redline×vol×price` 最大名义额）、VPP 压力测试（各 cap 超限笔数/金额）。
    """
    rows = [_extract_fill(f) for f in (fills or [])]
    vol_map = _normalize_volumes(volumes)
    povs: list[float] = []
    records: list[dict[str, Any]] = []
    for r in rows:
        vol = vol_map.get((r["symbol"], r["fill_date"]))
        if vol is None or vol <= 0:
            continue
        pov = float(r["qty"]) / float(vol)
        povs.append(pov)
        records.append(
            {
                "symbol": r["symbol"],
                "fill_date": r["fill_date"],
                "qty": r["qty"],
                "price": r["price"],
                "notional": r["notional"],
                "volume": float(vol),
                "pov": pov,
            }
        )
    dist = _stats(povs)
    max_pov = dist["max"]
    max_order_notional_at_redline = None
    if records:
        max_order_notional_at_redline = float(
            max(redline * rec["volume"] * rec["price"] for rec in records)
        )
    vpp_stress: list[dict[str, Any]] = []
    for cap in stress_caps:
        exceed = [rec for rec in records if rec["pov"] > cap + 1e-12]
        exceed_qty = sum(max(0.0, rec["qty"] - cap * rec["volume"]) for rec in records)
        vpp_stress.append(
            {
                "cap": float(cap),
                "n_fills_exceed": len(exceed),
                "share_fills_exceed": (len(exceed) / len(records)) if records else None,
                "exceed_notional": float(sum(rec["notional"] for rec in exceed)),
                "exceed_qty": float(exceed_qty),
            }
        )
    return {
        "n_fills": len(rows),
        "n_with_volume": len(records),
        "n_missing_volume": len(rows) - len(records),
        "pov_distribution": dist,
        "max_pov": max_pov,
        "redline": float(redline),
        "redline_utilization": (max_pov / redline)
        if (max_pov is not None and redline > 0)
        else None,
        "n_over_redline": sum(1 for p in povs if p > redline + 1e-12),
        "n_over_5pct": sum(1 for p in povs if p > 0.05 + 1e-12),
        "headroom": {
            "scale_to_redline": (redline / max_pov) if (max_pov and max_pov > 0) else None,
            "scale_to_5pct": (0.05 / max_pov) if (max_pov and max_pov > 0) else None,
            "max_order_notional_at_redline": max_order_notional_at_redline,
        },
        "vpp_stress": vpp_stress,
        "notes": [
            "pov 口径：fill.qty ÷ (bar.volume×100 股)（日 bar 级近似，无分钟盘口）",
            "只出结构/观测统计，不做真实容量标定（真实分钟回放/标定等 REQ-20261218-01 D5）",
        ],
    }
