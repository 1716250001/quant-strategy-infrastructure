# -*- coding: utf-8 -*-
"""只读数据加载（REQ-20261219-01 D1/B3-A；参数化 `market_root`/`weights_csv`）。

原型来源映射（逐行等价移植，只读生产库与 `s3_weights.csv`，不写任何数据）：
  - `month_ends()` / `load_universe()` ← `数据\\研究缓存\\_build\\s3_risk_model.py` L31-L51；
  - `pool_symbols()`（再剔 `list_status != "L"` → N=99，剔 `600837.SH`）
    ← `s3_risk_wrapup.py` L290-L296 / `s3_opt_budget.py` L98-L101；
  - `load_market()` ← `s3_risk_wrapup.py` L60-L84；
  - `load_mv()` ← `s3_risk_wrapup.py` L87-L102；
  - `load_industry()` ← `s3_risk_wrapup.py` L105-L111；
  - `load_gmv_con_weights()` 权重透视 ← `s3_opt_budget.py` L106-L110。

默认 `market_root = D:\\全量数据\\market_data`（只读）；`END_DATE = "20261130"` 固定。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from .constants import (
    DEFAULT_MARKET_ROOT,
    DEFAULT_WEIGHTS_CSV,
    END_DATE,
)

_N_STOCKS = 100


@dataclass(frozen=True)
class MarketData:
    """`run_variant` 所需的最小只读输入集合（纯数据结构，无全局状态）。"""

    symbols: list[str]
    dates: list[str]
    ret: pd.DataFrame
    mv: pd.DataFrame
    industry_id: np.ndarray
    w_dates: list[str]
    w_pivot: pd.DataFrame


def month_ends(market_root: str | Path = DEFAULT_MARKET_ROOT) -> list[str]:
    """SSE 开市日 `20180101..20261130` 的每月末交易日（升序）。"""
    root = Path(market_root)
    cal = pq.read_table(
        root / "metadata" / "trade_cal.parquet",
        columns=["exchange", "cal_date", "is_open"],
    ).to_pandas()
    cal = cal[(cal["exchange"] == "SSE") & (cal["is_open"] == 1)]
    cal["cal_date"] = cal["cal_date"].astype(str)
    cal = cal[(cal["cal_date"] >= "20180101") & (cal["cal_date"] <= "20261130")]
    cal["ym"] = cal["cal_date"].str[:6]
    return sorted(cal.groupby("ym")["cal_date"].max().tolist())


def load_universe(market_root: str | Path = DEFAULT_MARKET_ROOT) -> list[str]:
    """2020-06-30 总市值前 100（剔除 .BJ 与名称含 ST），复刻 `s3_risk_model.py` L41-L51。"""
    root = Path(market_root)
    sb = pq.read_table(root / "metadata" / "stock_basic.parquet").to_pandas()
    sb["name"] = sb["name"].astype(str)
    db = pq.read_table(
        root / "daily_basic" / "2020.parquet",
        columns=["ts_code", "trade_date", "total_mv"],
    ).to_pandas()
    db["trade_date"] = db["trade_date"].astype(str)
    snap = db[db["trade_date"] <= "20200630"].sort_values("trade_date").groupby("ts_code").tail(1)
    snap = snap.merge(sb[["ts_code", "name"]], on="ts_code", how="left")
    snap = snap[
        ~snap["ts_code"].str.endswith(".BJ") & ~snap["name"].str.contains("ST", regex=False)
    ]
    snap = snap.sort_values("total_mv", ascending=False).head(_N_STOCKS)
    return snap["ts_code"].tolist()


def pool_symbols(market_root: str | Path = DEFAULT_MARKET_ROOT) -> list[str]:
    """固定池：`load_universe()` 再剔除 `stock_basic.list_status != "L"`（→ N=99）。"""
    root = Path(market_root)
    symbols_raw = load_universe(root)
    sb_now = pq.read_table(
        root / "metadata" / "stock_basic.parquet",
        columns=["ts_code", "name", "list_status"],
    ).to_pandas()
    dead_map = (
        sb_now[sb_now["list_status"].astype(str) != "L"].set_index("ts_code")["name"].to_dict()
    )
    return [s for s in symbols_raw if s not in dead_map]


def load_market(
    symbols: list[str],
    market_root: str | Path = DEFAULT_MARKET_ROOT,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """读取 2018–2026 日线/复权因子 → `(ret, amount_w, adv20, sigma20, close_w)`。"""
    src = Path(market_root)
    frames = []
    for y in range(2018, 2027):
        dp = src / "daily" / f"{y}.parquet"
        ap = src / "adj_factor" / f"{y}.parquet"
        if not (dp.exists() and ap.exists()):
            continue
        d = pq.read_table(dp, columns=["ts_code", "trade_date", "close", "amount"]).to_pandas()
        a = pq.read_table(ap, columns=["ts_code", "trade_date", "adj_factor"]).to_pandas()
        d["trade_date"] = d["trade_date"].astype(str)
        a["trade_date"] = a["trade_date"].astype(str)
        d = d[d["ts_code"].isin(symbols)]
        a = a[a["ts_code"].isin(symbols)]
        frames.append(d.merge(a, on=["ts_code", "trade_date"], how="left"))
    px = pd.concat(frames, ignore_index=True)
    px = px.sort_values(["ts_code", "trade_date"])
    px["adj_factor"] = px.groupby("ts_code")["adj_factor"].ffill().bfill()
    px["adj_close"] = px["close"] * px["adj_factor"]
    close_w = (
        px.pivot(index="trade_date", columns="ts_code", values="adj_close")
        .reindex(columns=symbols)
        .sort_index()
        .ffill()
    )
    close_w = close_w.loc[:END_DATE]
    amount_w = (
        px.pivot(index="trade_date", columns="ts_code", values="amount")
        .reindex(columns=symbols)
        .sort_index()
        * 1000.0
    ).loc[:END_DATE]
    ret = close_w.pct_change().fillna(0.0)
    adv20 = amount_w.rolling(20, min_periods=10).mean().shift(1)
    sigma20 = ret.rolling(20, min_periods=10).std().shift(1)
    return ret, amount_w, adv20, sigma20, close_w


def load_mv(
    symbols: list[str],
    dates_needed: list[str],
    market_root: str | Path = DEFAULT_MARKET_ROOT,
) -> pd.DataFrame:
    """总市值宽表（2018–2026 `daily_basic.total_mv`，reindex → ffill/bfill）。"""
    src = Path(market_root)
    rows = []
    dset = set(dates_needed)
    for y in range(2018, 2027):
        p = src / "daily_basic" / f"{y}.parquet"
        if not p.exists():
            continue
        db = pq.read_table(p, columns=["ts_code", "trade_date", "total_mv"]).to_pandas()
        db["trade_date"] = db["trade_date"].astype(str)
        db = db[db["ts_code"].isin(symbols) & db["trade_date"].isin(dset)]
        rows.append(db)
    mv = (
        pd.concat(rows, ignore_index=True)
        if rows
        else pd.DataFrame(columns=["ts_code", "trade_date", "total_mv"])
    )
    wide = mv.pivot(index="trade_date", columns="ts_code", values="total_mv").reindex(
        columns=symbols
    )
    wide = wide.reindex(dates_needed).sort_index()
    wide = wide.ffill().bfill()
    return wide


def load_industry(
    symbols: list[str],
    market_root: str | Path = DEFAULT_MARKET_ROOT,
) -> tuple[list[str], list[str], np.ndarray]:
    """行业映射（`stock_basic.industry` 当前快照；缺填 `UNKNOWN`）→ `(names, uniq, id)`。"""
    src = Path(market_root)
    sb = pq.read_table(
        src / "metadata" / "stock_basic.parquet",
        columns=["ts_code", "name", "industry", "list_status"],
    ).to_pandas()
    sb = sb.sort_values("list_status").drop_duplicates("ts_code", keep="last")
    mp = dict(zip(sb["ts_code"], sb["industry"].fillna("UNKNOWN"), strict=False))
    names = [mp.get(s, "UNKNOWN") for s in symbols]
    uniq, inv = np.unique(np.array(names, dtype=object), return_inverse=True)
    return names, uniq.tolist(), inv.astype(int)


def load_gmv_con_weights(csv_path: str | Path, symbols: list[str]) -> pd.DataFrame:
    """读取 `s3_weights.csv` 的 `method=gmv_con` → 宽表（index=date str，columns=symbols）。"""
    wdf = pd.read_csv(csv_path, dtype={"date": str, "method": str, "symbol": str})
    wdf = wdf[wdf["method"] == "gmv_con"]
    w_pivot = (
        wdf.pivot(index="date", columns="symbol", values="weight")
        .reindex(columns=symbols)
        .fillna(0.0)
    )
    w_pivot.index = w_pivot.index.astype(str)
    return w_pivot.sort_index()


def build_market_data(
    market_root: str | Path = DEFAULT_MARKET_ROOT,
    weights_csv: str | Path = DEFAULT_WEIGHTS_CSV,
) -> MarketData:
    """只读装载 B3-A 全流程输入（固定池 N=99 + 94 月 gmv_con 日期）。"""
    symbols = pool_symbols(market_root)
    ret, _amount_w, _adv20, _sigma20, _close_w = load_market(symbols, market_root=market_root)
    dates = ret.index.tolist()
    w_pivot = load_gmv_con_weights(weights_csv, symbols)
    date_set = set(dates)
    w_dates = [d for d in w_pivot.index.tolist() if d in date_set]
    w_pivot = w_pivot.loc[w_dates]
    mv = load_mv(symbols, w_dates, market_root=market_root)
    _names, _uniq, industry_id = load_industry(symbols, market_root=market_root)
    return MarketData(
        symbols=list(symbols),
        dates=list(dates),
        ret=ret,
        mv=mv,
        industry_id=industry_id,
        w_dates=list(w_dates),
        w_pivot=w_pivot,
    )


__all__ = [
    "MarketData",
    "build_market_data",
    "load_gmv_con_weights",
    "load_industry",
    "load_market",
    "load_mv",
    "load_universe",
    "month_ends",
    "pool_symbols",
]
