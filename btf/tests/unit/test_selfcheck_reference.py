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


# ============================================================
# OBS-20261217-09 / OBS-20261217-14：selfcheck evaluate 载荷级负例/配置真源
# ============================================================
def _selfcheck_payload(*, junit: list[dict], data_cfg: dict | None = None) -> dict:
    cfg: dict = {
        "run": {"strategy": "m:C", "strategy_paths": ["x"], "price_view": "nominal"},
        "execution": {"cost_model": "tiered_v1"},
    }
    if data_cfg is not None:
        cfg["data"] = data_cfg
    return {
        "run_id": "r1",
        "as_of": "2026-12-17",
        "manifest": {"config_effective": cfg},
        "metrics": {},
        "snapshots": [],
        "fills": [],
        "trades": [],
        "events": [],
        "n": {
            "narrow": 0,
            "broad": 0,
            "used": None,
            "records_total": 0,
            "records_for_strategy": 0,
            "available": False,
        },
        "ledger_error": None,
        "junit": junit,
        "junit_errors": [],
        "evidence": {},
        "evidence_files": [],
        "signoffs": [],
        "sources": {"btf/x.py": "X = 1\n"},
        "scan": {"scanned_files": 1, "strategy_source_missing": False},
        "whitelist": {
            "source": "tools/selfcheck_whitelist.json",
            "ok": True,
            "data": {"schema_version": "selfcheck_whitelist.v1", "entries": []},
            "error": "",
        },
    }


def _sc_junit_for(sc, item_id: int) -> list[dict]:
    cases: list[dict] = []
    for item in sc.SELFCHECK_ITEMS:
        if item["id"] == item_id:
            for spec in item["required_tests"]:
                mod, fn = spec.split("::", 1)
                cases.append({"classname": mod, "name": fn, "status": "passed"})
    return cases


def _sc_item(report: dict, item_id: int) -> dict:
    return next(it for it in report["items"] if it["item_id"] == item_id)


def test_obs09_item1_missing_junit_fails_missing_evidence():
    """OBS-20261217-09：item #1 所需 junit 缺失 → FAIL missing_evidence。"""
    from btf.analytics import selfcheck as sc

    # 空 junit：两项必需测试全缺
    item = _sc_item(sc.evaluate(_selfcheck_payload(junit=[])), 1)
    assert item["status"] == "FAIL"
    assert item["reason_code"] == "missing_evidence"
    # 仅具备第一项、缺第二项 test_no_btf_import：仍 FAIL missing_evidence
    cases = _sc_junit_for(sc, 1)
    assert len(cases) == 2
    item2 = _sc_item(sc.evaluate(_selfcheck_payload(junit=cases[:1])), 1)
    assert item2["status"] == "FAIL"
    assert item2["reason_code"] == "missing_evidence"
    assert "test_no_btf_import" in item2["reason"]
    # 两项齐备 → PASS（对照）
    item3 = _sc_item(sc.evaluate(_selfcheck_payload(junit=cases)), 1)
    assert item3["status"] == "PASS"


def test_obs14_item6_extra_tables_from_config():
    """OBS-20261217-14：item 6 extra_tables 取 config_effective.data.extra_tables。"""
    from btf.analytics import selfcheck as sc

    junit = _sc_junit_for(sc, 6)
    payload = _selfcheck_payload(
        junit=junit, data_cfg={"extra_tables": ["daily_basic", "margin_detail"]}
    )
    item = _sc_item(sc.evaluate(payload), 6)
    assert item["status"] == "PASS"
    assert item["metrics"]["extra_tables"] == ["daily_basic", "margin_detail"]
    assert item["metrics"]["time_field"] == "available_at"
    assert item["metrics"]["knowledge_time_mapping"] == "available_at≡knowledge_time"


def test_obs14_item6_extra_tables_defaults_empty():
    """OBS-20261217-14：缺省 / None → []（不回落硬编码三表）。"""
    from btf.analytics import selfcheck as sc

    junit = _sc_junit_for(sc, 6)
    item = _sc_item(sc.evaluate(_selfcheck_payload(junit=junit)), 6)
    assert item["status"] == "PASS"
    assert item["metrics"]["extra_tables"] == []
    item_none = _sc_item(
        sc.evaluate(_selfcheck_payload(junit=junit, data_cfg={"extra_tables": None})), 6
    )
    assert item_none["metrics"]["extra_tables"] == []
