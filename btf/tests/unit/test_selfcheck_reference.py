# -*- coding: utf-8 -*-
"""#1 随机事件流 reference 对拍单测（seeded 事件流经 golden_refcalc 独立循环 vs 引擎）。

判据：PnL 误差 < 0.01% NAV、无 panic；确定性（同 seed 两次一致）；负例注入偏差必失败。
随机源用手写线性同余（不依赖 random.random/numpy.random）。
"""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from tests.fixtures.golden import run_case

pytestmark = [pytest.mark.l1]

SYMBOLS = ("000001.SZ", "600000.SH")


class _Lcg:
    """确定性线性同余生成器（自包含；不用被 ruff 禁的 random.random/numpy.random）。"""

    def __init__(self, seed: int):
        self.state = seed & 0xFFFFFFFF

    def unit(self) -> float:
        # Numerical Recipes LCG；取高位 24 位映射到 [0,1)
        self.state = (1664525 * self.state + 1013904223) & 0xFFFFFFFF
        return ((self.state >> 8) & 0xFFFFFF) / float(0x1000000)

    def uniform(self, low: float, high: float) -> float:
        return low + (high - low) * self.unit()


def _trading_dates(n: int, start: date = date(2026, 1, 5)) -> list[str]:
    out: list[str] = []
    cur = start
    while len(out) < n:
        if cur.weekday() < 5:
            out.append(cur.strftime("%Y%m%d"))
        cur += timedelta(days=1)
    return out


def generate_case(seed: int = 20261217, n_days: int = 24) -> dict:
    """生成 seeded 随机事件流案例（bars/states/targets；数据可 JSON 化）。"""
    rng = _Lcg(seed)
    dates = _trading_dates(n_days)
    prev_close = {sym: 10.0 + i * 2.0 for i, sym in enumerate(SYMBOLS)}
    bars: list[dict] = []
    states: list[dict] = []
    for ymd in dates:
        for sym in SYMBOLS:
            prev = prev_close[sym]
            open_p = round(prev * (1.0 + rng.uniform(-0.02, 0.02)), 2)
            close_p = round(open_p * (1.0 + rng.uniform(-0.03, 0.035)), 2)
            high_p = round(max(open_p, close_p) * 1.005, 2)
            low_p = round(min(open_p, close_p) * 0.995, 2)
            bars.append(
                {
                    "symbol": sym,
                    "date": ymd,
                    "open": open_p,
                    "high": high_p,
                    "low": low_p,
                    "close": close_p,
                    "vol": 1_000_000.0,
                    "amount": 1_000_000.0 * open_p,
                    "pre_close": prev,
                }
            )
            states.append(
                {
                    "symbol": sym,
                    "date": ymd,
                    "limit_up": round(prev * 1.1, 2),
                    "limit_down": round(prev * 0.9, 2),
                    "suspended": False,
                    "is_st": False,
                    "delisted": False,
                }
            )
            prev_close[sym] = close_p
    targets: dict[str, dict[str, float]] = {}
    for i in range(0, n_days, 4):
        w0 = round(rng.uniform(0.2, 0.45), 2)
        targets[dates[i]] = {SYMBOLS[0]: w0, SYMBOLS[1]: round(0.9 - w0, 2)}
    return {
        "data": {
            "dates": dates,
            "bars": bars,
            "states": states,
            "instruments": [{"symbol": s, "board": "main", "lot_size": 100} for s in SYMBOLS],
            "actions": [],
        },
        "plan": {"initial_cash": 1_000_000.0, "lot_size": 100, "targets": targets},
    }


def _reference(case: dict) -> dict:
    import golden_refcalc as ref

    return ref.compute_case(case["data"], case["plan"])


def pnl_within_tolerance(
    ref_nav: float, eng_nav: float, initial_cash: float, tol_nav: float = 0.0001
) -> bool:
    """PnL 误差 < 0.01% NAV（tol_nav=0.0001）。"""
    pnl_ref = ref_nav - initial_cash
    pnl_eng = eng_nav - initial_cash
    return abs(pnl_eng - pnl_ref) < tol_nav * abs(ref_nav)


def test_random_event_stream_matches_reference():
    case = generate_case()
    reference = _reference(case)
    engine = run_case(case)  # 无 panic（抛异常即 FAIL）
    ref_snaps = reference["snapshots"]
    eng_snaps = engine.snapshots
    assert len(eng_snaps) == len(ref_snaps) == len(case["data"]["dates"])
    ref_nav = float(ref_snaps[-1]["total_value"])
    eng_nav = float(eng_snaps[-1].total_value)
    # ① 清单判据：PnL 误差 < 0.01% NAV
    assert pnl_within_tolerance(ref_nav, eng_nav, case["plan"]["initial_cash"])
    # ② 逐日 NAV 同口径（记账实现一致性）
    for got, want in zip(eng_snaps, ref_snaps, strict=True):
        assert got.date.to_ymd() == want["date"]
        assert float(got.total_value) == pytest.approx(
            float(want["total_value"]), rel=1e-9, abs=1e-6
        )
    # ③ 成交笔数一致（事件流确实发生了多笔交易）
    assert len(engine.fills) == len(reference["fills"])
    assert len(engine.fills) > 0


def test_negative_injected_deviation_exceeds_tolerance():
    case = generate_case()
    reference = _reference(case)
    ref_nav = float(reference["snapshots"][-1]["total_value"])
    initial = case["plan"]["initial_cash"]
    # 注入 0.02% NAV 偏差（> 0.01%）⇒ 判据必须为 False
    assert pnl_within_tolerance(ref_nav, ref_nav + 0.0002 * ref_nav, initial) is False
    # 注入 0.005% NAV 偏差（< 0.01%）⇒ 仍在容差内
    assert pnl_within_tolerance(ref_nav, ref_nav + 0.00005 * ref_nav, initial) is True


def test_same_seed_is_deterministic():
    a = generate_case(seed=12345)
    b = generate_case(seed=12345)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    c = generate_case(seed=54321)
    assert json.dumps(a, sort_keys=True) != json.dumps(c, sort_keys=True)
    result_a = run_case(a)
    result_b = run_case(b)
    assert [float(s.total_value) for s in result_a.snapshots] == [
        float(s.total_value) for s in result_b.snapshots
    ]
