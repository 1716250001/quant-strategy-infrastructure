# -*- coding: utf-8 -*-
"""#4 成本/滑点敏感性单测（cost_model zero/tiered/flat vs 滑点 none/pct/sqrt_impact）。"""

from __future__ import annotations

import pytest
from btf.analytics import selfcheck as sc
from btf.data.memory import MemoryFeed
from btf.domain.market import Bar, TradingState
from btf.domain.types import AssetClass, Instrument, TradingDate
from btf.engine.loop import Engine
from btf.execution.cost import (
    AShareTieredFeeModel,
    FlatRateCostModel,
    PctSlippage,
    SqrtImpactSlippage,
    ZeroCostModel,
)
from btf.execution.handler import NextOpenHandler
from btf.portfolio.rebalancer import FullRebalancer
from btf.risk.manager import RuleChainManager

from tests.fixtures.golden import ScriptedTargets

pytestmark = [pytest.mark.l1]

D = TradingDate.from_ymd
SYM = "000001.SZ"
DATES_YMD = ["20150105", "20150106", "20150107", "20150108", "20150109"]
OPENS = [10.0, 10.2, 10.5, 10.1, 10.6]


def _run(*, cost_model, slippage_model):
    instruments = {
        SYM: Instrument(
            symbol=SYM, asset_class=AssetClass.STOCK, name="测试", board="main", lot_size=100
        )
    }
    bars = []
    states = {}
    prev_close = OPENS[0]
    for ymd, op in zip(DATES_YMD, OPENS, strict=True):
        close = round(op + 0.1, 4)
        bars.append(
            Bar(
                symbol=SYM,
                date=D(ymd),
                open=op,
                high=op + 0.3,
                low=op - 0.3,
                close=close,
                volume=1_000_000.0,
                amount=1_000_000.0 * op,
                pre_close=prev_close,
            )
        )
        states[(ymd, SYM)] = TradingState(
            symbol=SYM,
            date=D(ymd),
            limit_up_price=round(prev_close * 1.1, 2),
            limit_down_price=round(prev_close * 0.9, 2),
            is_suspended=False,
            is_st=False,
            is_delisted=False,
            is_limit_up=False,
            is_limit_down=False,
        )
        prev_close = close
    feed = MemoryFeed(
        bars=bars,
        states=states,
        instruments=instruments,
        dates=[D(d) for d in DATES_YMD],
        actions=[],
    )
    strategy = ScriptedTargets({DATES_YMD[0]: {SYM: 0.5}, DATES_YMD[2]: {SYM: 0.2}})
    handler = NextOpenHandler(
        cost_model=cost_model,
        slippage_model=slippage_model,
        instruments=instruments,
    )
    engine = Engine(
        feed,
        strategy,
        start=D(DATES_YMD[0]),
        end=D(DATES_YMD[-1]),
        initial_cash=1_000_000.0,
        handler=handler,
        rebalancer=FullRebalancer(instruments=instruments),
        risk_manager=RuleChainManager([]),
        instruments=instruments,
    )
    return engine.run()


def _fees(result) -> float:
    return sum(float(f.fee.total) for f in result.fills)


def _slip_cost(result) -> float:
    total = 0.0
    for f in result.fills:
        if f.ref_price is None:
            continue
        total += float(f.qty) * abs(float(f.price) - float(f.ref_price))
    return total


def test_cost_model_sensitivity_direction():
    zero = _run(cost_model=ZeroCostModel(), slippage_model=None)
    tiered = _run(cost_model=AShareTieredFeeModel(), slippage_model=None)
    flat = _run(cost_model=FlatRateCostModel(), slippage_model=None)
    pct = _run(cost_model=AShareTieredFeeModel(), slippage_model=PctSlippage(pct=0.001))
    sqrt = _run(cost_model=AShareTieredFeeModel(), slippage_model=SqrtImpactSlippage())

    assert zero.fills and tiered.fills
    assert _fees(zero) == 0.0
    assert _fees(tiered) > 0.0
    assert _slip_cost(tiered) == 0.0
    assert _fees(flat) > 0.0
    assert _fees(flat) != pytest.approx(_fees(tiered))
    # 滑点模型：pct / sqrt_impact 产生价内滑点成本（方向 >0），且不改变显性费用模型
    assert _slip_cost(pct) > 0.0
    assert _slip_cost(sqrt) > 0.0
    # 滑点改变成交价 ⇒ 费用同量级（±1%），但费用模型本身未被替换
    assert _fees(pct) == pytest.approx(_fees(tiered), rel=0.01)
    # 零费用 + 滑点：显性费用为 0，但滑点成本仍可观测（分项独立）
    zero_pct = _run(cost_model=ZeroCostModel(), slippage_model=PctSlippage(pct=0.001))
    assert _fees(zero_pct) == 0.0 and _slip_cost(zero_pct) > 0.0


def _junit_cost() -> list[dict]:
    item4 = next(it for it in sc.SELFCHECK_ITEMS if it["id"] == 4)
    cases = []
    for spec in item4["required_tests"]:
        mod, fn = spec.split("::", 1)
        cases.append({"classname": mod, "name": fn, "status": "passed"})
    return cases


def _payload(*, junit, signoffs=()):
    return {
        "run_id": "r1",
        "as_of": "2026-12-17",
        "manifest": {
            "config_effective": {
                "run": {"strategy": "m:C", "strategy_paths": ["x"], "price_view": "nominal"},
                "execution": {"cost_model": "tiered_v1"},
            }
        },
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
        "evidence_files": ["cost_waiver.json"],
        "signoffs": list(signoffs),
        "sources": {"btf/x.py": "X = 1\n"},
        "scan": {"scanned_files": 1, "strategy_source_missing": False},
        "whitelist": {
            "source": "tools/selfcheck_whitelist.json",
            "ok": True,
            "data": {"schema_version": "selfcheck_whitelist.v1", "entries": []},
            "error": "",
        },
    }


def _waiver():
    return {
        "file": "item-4-risk.json",
        "ok": True,
        "error": "",
        "data": {
            "schema_version": "signoff.v1",
            "item_id": 4,
            "role": "risk",
            "owner": "风控-张三",
            "signed_at": "2026-12-01",
            "decision": "WAIVED",
            "reason": "分项级/买卖价差/跨夜口径已知限制",
            "evidence_path": "cost_waiver.json",
        },
    }


def test_item4_junit_evidence_mapping_positive_and_negative():
    report = sc.evaluate(_payload(junit=_junit_cost(), signoffs=[_waiver()]))
    item = report["items"][3]
    assert item["status"] == "WAIVED"
    missing = sc.evaluate(_payload(junit=[]))["items"][3]
    assert missing["status"] == "FAIL" and missing["reason_code"] == "missing_evidence"
    failed_cases = _junit_cost()
    failed_cases[0]["status"] = "failed"
    failed = sc.evaluate(_payload(junit=failed_cases, signoffs=[_waiver()]))["items"][3]
    assert failed["status"] == "FAIL" and failed["reason_code"] == "test_failed"
