# -*- coding: utf-8 -*-
"""组合绩效指标（REQ-20261219-01 D1/B3-A）。

原型来源：`数据\\研究缓存\\_build\\s3_opt_budget.py` L72-L90 `metrics_from_returns`（逐行等价）。
"""

from __future__ import annotations

import math

import numpy as np


def metrics_from_returns(monthly: list[float]) -> dict:
    """由月度毛收益序列计算 `months/cum_return/annualized_return/annualized_vol/sharpe/max_drawdown/worst_month/best_month`。"""
    if not monthly:
        return {}
    r = np.asarray(monthly, float)
    nav = np.cumprod(1.0 + r)
    peak = np.maximum.accumulate(np.concatenate([[1.0], nav]))[1:]
    ann = (nav[-1]) ** (12.0 / len(r)) - 1.0 if nav[-1] > 0 else float("nan")
    vol = float(np.std(r, ddof=1) * math.sqrt(12.0)) if len(r) > 1 else float("nan")
    sharpe = float(ann / vol) if vol and vol > 0 else float("nan")
    return {
        "months": len(r),
        "cum_return": float(nav[-1] - 1.0),
        "annualized_return": float(ann),
        "annualized_vol": vol,
        "sharpe": sharpe,
        "max_drawdown": float(np.min(nav / peak - 1.0)),
        "worst_month": float(np.min(r)),
        "best_month": float(np.max(r)),
    }


__all__ = ["metrics_from_returns"]
