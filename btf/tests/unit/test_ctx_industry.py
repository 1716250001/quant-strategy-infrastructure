# -*- coding: utf-8 -*-
"""L1：`StrategyContext.industry`（REQ-20261216-01）守卫与透传测试。

全离线：桩 loader，不触主库、不触网。
"""

from __future__ import annotations

import pytest
from btf.domain.types import TradingDate
from btf.strategy.context import StrategyContext

pytestmark = [pytest.mark.l1]

D1 = TradingDate.from_ymd("20150105")
D2 = TradingDate.from_ymd("20150106")
D3 = TradingDate.from_ymd("20150107")
D5 = TradingDate.from_ymd("20150109")
D_OUT = TradingDate.from_ymd("20150112")

SYM = "000001.SZ"


class _Recorder:
    def __init__(self, result=None):
        self.result = result
        self.calls = []

    def __call__(self, symbol, end):
        self.calls.append((symbol, end))
        return self.result


def _ctx(*, now, phase="close", start=D1, end=D5, loader=None):
    ctx = StrategyContext(
        now=lambda: now,
        portfolio=None,
        data={},
        states={},
        history_loader=lambda s: [],
        on_submit_target=lambda t: None,
        on_submit_order=lambda o: None,
        start=start,
        end=end,
        industry_loader=loader,
    )
    ctx._set_phase(phase)
    return ctx


def test_not_injected_fail_loud():
    with pytest.raises(RuntimeError, match="industry_loader"):
        _ctx(now=D2, loader=None).industry(SYM, D2)


def test_guard_end_states():
    loader = _Recorder("银行")
    with pytest.raises(RuntimeError, match="前视封堵"):
        _ctx(now=D2, loader=loader).industry(SYM, D3)
    with pytest.raises(RuntimeError, match="前视封堵"):
        _ctx(now=D2, phase="open", loader=loader).industry(SYM, D2)
    assert _ctx(now=D2, phase="close", loader=loader).industry(SYM, D2) == "银行"
    assert loader.calls == [(SYM, D2)]


def test_guard_run_end_including_init_now_none():
    loader = _Recorder("银行")
    with pytest.raises(RuntimeError, match="超过回测区间终点"):
        _ctx(now=None, loader=loader).industry(SYM, D_OUT)
    assert _ctx(now=None, loader=loader).industry(SYM, D5) == "银行"
    assert loader.calls[-1] == (SYM, D5)


def test_returns_none_when_unclassified():
    loader = _Recorder(None)
    assert _ctx(now=D2, loader=loader).industry("510300.SH", D2) is None
