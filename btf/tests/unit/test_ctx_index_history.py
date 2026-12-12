# -*- coding: utf-8 -*-
"""L1：`ctx.index_history` 访问器（REQ-20261212-02；T10–T17）。

全离线：桩 loader 直接给 `(dates, bars)`，不触盘。覆盖：
未注入 loader fail-loud（T10）、`n_bars` 非正不触 loader（T11）、
PIT 三态（T12/T13）、窗口截断与升序（T14）、无该 symbol（T15）、
R1-1 区间上界含 `init` 期（T16）、下界跨 `run.start`（T17）。
"""

from __future__ import annotations

import pytest
from btf.domain.market import Bar
from btf.domain.types import TradingDate
from btf.strategy.context import StrategyContext

pytestmark = [pytest.mark.l1]

SYMBOL = "000300.SH"


def _d(day: int) -> TradingDate:
    return TradingDate.from_iso(2020, 1, day)


#: 缺省 run 区间常量（避免函数调用进默认参数，B008）
_D1 = _d(1)
_D5 = _d(5)


def _bar(day: TradingDate) -> Bar:
    px = float(day.iso.day)
    return Bar(
        symbol=SYMBOL,
        date=day,
        open=px,
        high=px + 0.2,
        low=px - 0.2,
        close=px + 0.1,
        volume=1_000.0,
        amount=1_000_000.0,
        pre_close=px - 0.1,
    )


#: 5 根升序日线（第 3 根 close=3.1——窗口断言用）
SERIES: tuple[tuple[TradingDate, ...], tuple[Bar, ...]] = (
    tuple(_d(i) for i in range(1, 6)),
    tuple(_bar(_d(i)) for i in range(1, 6)),
)


class StubLoader:
    """桩 loader：记录 symbol；仅 SYMBOL 有序列，其余 `((), ())`。"""

    def __init__(self, series=SERIES):
        self.series = series
        self.calls: list[str] = []

    def __call__(self, symbol: str):
        self.calls.append(symbol)
        return self.series if symbol == SYMBOL else ((), ())


def _ctx(loader=None, *, now=None, phase: str = "close", start=_D1, end=_D5):
    ctx = StrategyContext(
        now=(lambda: now) if now is not None else (lambda: None),
        portfolio=None,
        data={},
        states={},
        history_loader=lambda s: [],
        on_submit_target=lambda t: None,
        on_submit_order=lambda o: None,
        start=start,
        end=end,
        index_loader=loader,
    )
    ctx._set_phase(phase)
    return ctx


def test_t10_missing_loader_fail_loud():
    """T10：未注入 loader ⇒ `RuntimeError`（含 index_loader），**不返回 `[]`**。"""
    ctx = _ctx(None, now=_d(3))
    with pytest.raises(RuntimeError, match="index_loader"):
        ctx.index_history(SYMBOL, _d(3), 2)


def test_t11_n_bars_non_positive_skips_loader():
    """T11：`n_bars=0` / `-3` ⇒ `[]`，且 loader 零调用（不触发非指数码 ValueError）。"""
    loader = StubLoader()
    ctx = _ctx(loader, now=_d(5))
    assert ctx.index_history(SYMBOL, _d(5), 0) == []
    assert ctx.index_history(SYMBOL, _d(5), -3) == []
    assert loader.calls == []


def test_t12_end_after_now_blocked():
    """T12：`end > now`（on_close 亦然）⇒ `RuntimeError`「前视封堵」。"""
    ctx = _ctx(StubLoader(), now=_d(3))
    with pytest.raises(RuntimeError, match="前视封堵"):
        ctx.index_history(SYMBOL, _d(4), 2)


def test_t13_same_day_open_blocked_close_allowed():
    """T13：`end == now`：on_open 拒 / on_close 可读（含当日 bar）。"""
    with pytest.raises(RuntimeError, match="前视封堵"):
        _ctx(StubLoader(), now=_d(4), phase="open").index_history(SYMBOL, _d(4), 2)
    out = _ctx(StubLoader(), now=_d(4), phase="close").index_history(SYMBOL, _d(4), 2)
    assert [b.date for b in out] == [_d(3), _d(4)]
    assert out[-1].close == 4.1  # 当日 bar 已收盘


def test_t14_window_truncation_sorted():
    """T14：`n_bars < 可用` ⇒ 末 n 根升序；`n_bars > 可用` ⇒ 全部。"""
    ctx = _ctx(StubLoader(), now=_d(4))
    out = ctx.index_history(SYMBOL, _d(4), 3)
    assert [b.date for b in out] == [_d(2), _d(3), _d(4)]
    assert [b.close for b in out] == [2.1, 3.1, 4.1]
    whole = _ctx(StubLoader(), now=_d(5)).index_history(SYMBOL, _d(5), 99)
    assert [b.date for b in whole] == [_d(i) for i in range(1, 6)]


def test_t15_symbol_without_rows():
    """T15：loader 无该 symbol ⇒ `[]`，不抛。"""
    ctx = _ctx(StubLoader(), now=_d(5))
    assert ctx.index_history("000016.SH", _d(5), 3) == []


def test_t16_init_phase_upper_bound():
    """T16（R1-1）：`now=None`（init ctx）——`end > run.end` 拒；`end == run.end` 可读。"""
    loader = StubLoader()
    ctx = _ctx(loader, now=None)  # init 期空数据 ctx：_guard_end 放行
    with pytest.raises(RuntimeError, match="超过回测区间终点"):
        ctx.index_history(SYMBOL, _d(6), 3)  # run.end=_d(5)
    assert len(ctx.index_history(SYMBOL, _d(5), 5)) == 5  # 区间内预计算合法


def test_t17_window_lower_bound_crosses_run_start():
    """T17（下界跨 `run.start`）：init 预计算与首个 on_close 的窗口首日 < `ctx.start`。"""
    # init 期：end=run.end，窗口首日远早于 run.start（_d(3)）
    init_ctx = _ctx(StubLoader(), now=None, start=_d(3), end=_d(5))
    init_out = init_ctx.index_history(SYMBOL, _d(5), 5)
    assert init_out[0].date < init_ctx.start

    # 首个 on_close（now=run.start）：窗口仍回溯到 run.start 之前
    close_ctx = _ctx(StubLoader(), now=_d(3), phase="close", start=_d(3), end=_d(5))
    out = close_ctx.index_history(SYMBOL, _d(3), 5)
    assert [b.date for b in out] == [_d(1), _d(2), _d(3)]
    assert out[0].date < close_ctx.start
