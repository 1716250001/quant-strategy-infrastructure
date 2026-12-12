# -*- coding: utf-8 -*-
"""L2：指数价格访问器的引擎/装配接线（REQ-20261212-02；T18–T21）。

全离线：`MemoryFeed` 场景 ＋ 桩 loader（不触盘）。覆盖：
`Engine(index_loader=…)` 的 on_close 可读/on_open 当日拒且**跨 run.start**
（T18）、未注入 loader 经引擎路径 fail-loud（T19）、
`runtime._run_engine` 确实构造并注入 `IndexPriceLoader`（T20）、
估值与指数价格双 loader 共存互不串味（T21）。
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from btf.data.index_prices import IndexPriceLoader
from btf.data.memory import MemoryFeed
from btf.domain.market import Bar
from btf.domain.types import TradingDate
from btf.engine.loop import Engine
from btf.runtime import _runtime
from btf.strategy.base import StrategyBase
from btf.strategy.context import StrategyContext

from tests.fixtures.scenarios import ALL_DATES, t_plus1_scenario

pytestmark = [pytest.mark.l2]

SYMBOL = "000300.SH"
D1 = ALL_DATES[0]


def _bar(day: TradingDate, px: float) -> Bar:
    return Bar(
        symbol=SYMBOL,
        date=day,
        open=px,
        high=px + 0.1,
        low=px - 0.1,
        close=px,
        volume=1_000.0,
        amount=1_000_000.0,
        pre_close=px,
    )


def _long_index_loader(n: int = 8_000):
    """2005-01-03 起日频桩 loader（远早于 run.start=2015-01-05——下界跨 start 证据）。"""
    start = date(2005, 1, 3)
    bars = tuple(_bar(TradingDate(start + timedelta(days=i)), 1.0 + i * 0.0001) for i in range(n))
    dates = tuple(b.date for b in bars)

    def load(symbol: str):
        return (dates, bars) if symbol == SYMBOL else ((), ())

    return load


def _long_valuation_loader(n: int = 8_000):
    """同型估值桩（`field` 只允许 pb；作用于 `valuation_history`）。"""
    start = date(2005, 1, 3)
    dates = tuple(TradingDate(start + timedelta(days=i)) for i in range(n))
    values = tuple(1.0 + i * 0.0001 for i in range(n))

    def load(symbol: str, field: str):
        assert field == "pb"
        return (dates, values) if symbol == SYMBOL else ((), ())

    return load


class _IndexProbe(StrategyBase):
    """on_open 断言当日拒；on_close 记录窗口首日与点数。"""

    def __init__(self) -> None:
        self.open_blocked = 0
        self.close_first: list[TradingDate] = []
        self.close_counts: list[int] = []

    def on_open(self, ctx: StrategyContext, date: TradingDate) -> None:
        with pytest.raises(RuntimeError, match="前视封堵"):
            ctx.index_history(SYMBOL, date, n_bars=5)
        self.open_blocked += 1

    def on_close(self, ctx: StrategyContext, date: TradingDate) -> None:
        out = ctx.index_history(SYMBOL, date, n_bars=2_500)
        self.close_first.append(out[0].date)
        self.close_counts.append(len(out))


def test_t18_engine_close_ok_open_blocked_cross_start():
    """T18：on_close 可读、on_open 当日拒；点数＝loader 全历史截断（不受 start 约束）。"""
    sc = t_plus1_scenario()
    strategy = _IndexProbe()
    engine = Engine(
        sc.feed,
        strategy,
        start=D1,
        end=ALL_DATES[-1],
        initial_cash=100_000.0,
        instruments=sc.instruments,
        index_loader=_long_index_loader(),
    )
    engine.run()
    assert strategy.open_blocked == len(ALL_DATES)  # 每日 on_open 均被拒
    assert strategy.close_counts == [2_500] * len(ALL_DATES)
    # 下界回归：首个 on_close 的窗口首日**早于 run.start**
    assert strategy.close_first[0] < D1


def test_t19_engine_without_loader_fail_loud():
    """T19：`Engine()` 未传 loader，策略在 on_close 调用 ⇒ `RuntimeError`。"""

    class _NeedsIndex(StrategyBase):
        def on_close(self, ctx: StrategyContext, date: TradingDate) -> None:
            ctx.index_history(SYMBOL, date, n_bars=3)

    sc = t_plus1_scenario()
    engine = Engine(
        sc.feed,
        _NeedsIndex(),
        start=D1,
        end=ALL_DATES[-1],
        initial_cash=100_000.0,
        instruments=sc.instruments,
    )
    with pytest.raises(RuntimeError, match="index_loader"):
        engine.run()


def test_t20_runtime_injects_loader(monkeypatch):
    """T20：`_run_engine` 构造 `IndexPriceLoader` 并注入 `Engine(index_loader=…)`。"""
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
    loader = captured.get("index_loader")
    assert isinstance(loader, IndexPriceLoader)
    # 与估值 loader 成对注入（A4）
    assert callable(captured.get("valuation_loader"))


def test_t21_dual_loaders_coexist():
    """T21：同 run 内 `valuation_history` 与 `index_history` 各自可读、互不串味。"""

    class _DualProbe(StrategyBase):
        def __init__(self) -> None:
            self.val: list[list[tuple[TradingDate, float | None]]] = []
            self.idx: list[list[Bar]] = []

        def on_close(self, ctx: StrategyContext, date: TradingDate) -> None:
            self.val.append(ctx.valuation_history(SYMBOL, date, n_bars=3))
            self.idx.append(ctx.index_history(SYMBOL, date, n_bars=3))

    sc = t_plus1_scenario()
    strategy = _DualProbe()
    engine = Engine(
        sc.feed,
        strategy,
        start=D1,
        end=ALL_DATES[-1],
        initial_cash=100_000.0,
        instruments=sc.instruments,
        valuation_loader=_long_valuation_loader(),
        index_loader=_long_index_loader(),
    )
    engine.run()
    assert len(strategy.val) == len(strategy.idx) == len(ALL_DATES)
    for val, idx in zip(strategy.val, strategy.idx, strict=True):
        assert len(val) == len(idx) == 3
        assert all(isinstance(point[1], float) for point in val)  # 估值：float
        assert all(isinstance(bar, Bar) for bar in idx)  # 价格：Bar
        assert val[0][0] == idx[0].date  # 两 loader 同起点（互不串味）
    # 首个决策日窗口首日早于 run.start（下界跨 start）
    assert strategy.val[0][0][0] < D1
