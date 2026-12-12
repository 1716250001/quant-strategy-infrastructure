# -*- coding: utf-8 -*-
"""L2：估值访问器的引擎/装配接线（REQ-20261211-01；T13–T15）。

全离线：`MemoryFeed` 场景 ＋ 桩 loader（不触盘）。覆盖：
`Engine(valuation_loader=…)` 的 on_close 可读/on_open 当日拒且**跨 run.start**
（T13）、未注入 loader 经引擎路径 fail-loud（T14）、
`runtime._run_engine` 确实构造并注入 loader（T15）。
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from btf.data.memory import MemoryFeed
from btf.domain.types import TradingDate
from btf.engine.loop import Engine
from btf.runtime import _runtime
from btf.strategy.base import StrategyBase
from btf.strategy.context import StrategyContext

from tests.fixtures.scenarios import ALL_DATES, t_plus1_scenario

pytestmark = [pytest.mark.l2]

SYMBOL = "000300.SH"
D1 = ALL_DATES[0]


def _long_loader(n: int = 8_000):
    """2005-01-03 起日频桩 loader（远早于 run.start=2015-01-05——B1 证据）。"""
    start = date(2005, 1, 3)
    dates = tuple(TradingDate(start + timedelta(days=i)) for i in range(n))
    values = tuple(1.0 + i * 0.0001 for i in range(n))

    def load(symbol: str, field: str):
        assert field == "pb"
        return (dates, values) if symbol == SYMBOL else ((), ())

    return load


class _ProbeStrategy(StrategyBase):
    """on_open 断言当日拒；on_close 记录窗口首日与点数。"""

    def __init__(self) -> None:
        self.open_blocked = 0
        self.close_first: list[TradingDate] = []
        self.close_counts: list[int] = []

    def on_open(self, ctx: StrategyContext, date: TradingDate) -> None:
        with pytest.raises(RuntimeError, match="前视封堵"):
            ctx.valuation_history(SYMBOL, date, n_bars=5)
        self.open_blocked += 1

    def on_close(self, ctx: StrategyContext, date: TradingDate) -> None:
        out = ctx.valuation_history(SYMBOL, date, n_bars=2_500)
        self.close_first.append(out[0][0])
        self.close_counts.append(len(out))


def test_t13_engine_close_ok_open_blocked_cross_start():
    """T13：on_close 可读、on_open 当日拒；点数＝loader 全历史截断（不受 start 约束）。"""
    sc = t_plus1_scenario()
    strategy = _ProbeStrategy()
    engine = Engine(
        sc.feed,
        strategy,
        start=D1,
        end=ALL_DATES[-1],
        initial_cash=100_000.0,
        instruments=sc.instruments,
        valuation_loader=_long_loader(),
    )
    engine.run()
    assert strategy.open_blocked == len(ALL_DATES)  # 每日 on_open 均被拒
    assert strategy.close_counts == [2_500] * len(ALL_DATES)
    # B1 回归：首个 on_close 的窗口首日**早于 run.start**（约 2011 年）
    assert strategy.close_first[0] < D1


def test_t14_engine_without_loader_fail_loud():
    """T14：`Engine()` 未传 loader，策略在 on_close 调用 ⇒ `RuntimeError`。"""

    class _NeedsValuation(StrategyBase):
        def on_close(self, ctx: StrategyContext, date: TradingDate) -> None:
            ctx.valuation_history(SYMBOL, date, n_bars=3)

    sc = t_plus1_scenario()
    engine = Engine(
        sc.feed,
        _NeedsValuation(),
        start=D1,
        end=ALL_DATES[-1],
        initial_cash=100_000.0,
        instruments=sc.instruments,
    )
    with pytest.raises(RuntimeError, match="valuation_loader"):
        engine.run()


def test_t15_runtime_injects_loader(monkeypatch):
    """T15：`_run_engine` 构造 loader 并注入 `Engine(valuation_loader=…)`。"""
    captured: dict = {}

    class _FakeEngine:
        def __init__(self, feed, strategy, **kwargs):
            captured.update(kwargs)

        def run(self):
            return "stub-run"

    monkeypatch.setattr(_runtime, "Engine", _FakeEngine)
    rt = _runtime.BTFRuntime()
    rt.config = {"run": {"period": {"start": "20150105", "end": "20150109"}}}
    rt.feed = MemoryFeed([])
    rt.strategy = StrategyBase()
    assert rt._run_engine(None) == "stub-run"
    loader = captured.get("valuation_loader")
    assert loader is not None and callable(loader)
