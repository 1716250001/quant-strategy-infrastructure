# -*- coding: utf-8 -*-
"""L1：`ctx.valuation_history` 访问器（REQ-20261211-01；T1–T8）。

全离线：桩 loader 直接给 `(dates, values)`，不触盘。覆盖：
未注入 loader fail-loud（T1）、`n_bars` 非正（T2）、无该 symbol（T3）、
PIT 三态（T4/T5）、窗口截断与升序（T6）、边界（T7）、
缺失/0/负值**不加工**（T8）。
"""

from __future__ import annotations

import pytest
from btf.domain.types import TradingDate
from btf.strategy.context import StrategyContext

pytestmark = [pytest.mark.l1]

SYMBOL = "000300.SH"


def _d(day: int) -> TradingDate:
    return TradingDate.from_iso(2020, 1, day)


#: 5 点序列（第 3 点值缺失——T8 的 None 通道）
SERIES: tuple[tuple[TradingDate, ...], tuple[float | None, ...]] = (
    (_d(1), _d(2), _d(3), _d(4), _d(5)),
    (1.0, 1.1, None, 1.3, -0.5),
)


class StubLoader:
    """桩 loader：记录 `(symbol, field)`；仅 SYMBOL 有序列，其余 `((), ())`。"""

    def __init__(self, series=SERIES):
        self.series = series
        self.calls: list[tuple[str, str]] = []

    def __call__(self, symbol: str, field: str):
        self.calls.append((symbol, field))
        return self.series if symbol == SYMBOL else ((), ())


def _ctx(loader=None, *, now=None, phase: str = "close"):
    ctx = StrategyContext(
        now=(lambda: now) if now is not None else (lambda: None),
        portfolio=None,
        data={},
        states={},
        history_loader=lambda s: [],
        on_submit_target=lambda t: None,
        on_submit_order=lambda o: None,
        start=_d(1),
        end=_d(5),
        valuation_loader=loader,
    )
    ctx._set_phase(phase)
    return ctx


def test_t1_missing_loader_fail_loud():
    """T1：未注入 loader ⇒ `RuntimeError`（含 valuation_loader），**不返回 `[]`**。"""
    ctx = _ctx(None, now=_d(3))
    with pytest.raises(RuntimeError, match="valuation_loader"):
        ctx.valuation_history(SYMBOL, _d(3), 2)


def test_t2_n_bars_non_positive():
    """T2：`n_bars=0` / `-3` ⇒ `[]`（两次）。"""
    loader = StubLoader()
    ctx = _ctx(loader, now=_d(5))
    assert ctx.valuation_history(SYMBOL, _d(5), 0) == []
    assert ctx.valuation_history(SYMBOL, _d(5), -3) == []
    assert loader.calls == []  # 非正窗口不触装载


def test_t3_symbol_without_rows():
    """T3：loader 无该 symbol ⇒ `[]`，不抛。"""
    ctx = _ctx(StubLoader(), now=_d(5))
    assert ctx.valuation_history("000016.SH", _d(5), 3) == []


def test_t4_end_after_now_blocked():
    """T4：`end > now`（on_close 亦然）⇒ `RuntimeError`「前视封堵」。"""
    ctx = _ctx(StubLoader(), now=_d(3))
    with pytest.raises(RuntimeError, match="前视封堵"):
        ctx.valuation_history(SYMBOL, _d(4), 2)


def test_t5_same_day_open_blocked_close_allowed():
    """T5：`end == now`：on_open 拒 / on_close 可读（含当日行）。"""
    with pytest.raises(RuntimeError, match="前视封堵"):
        _ctx(StubLoader(), now=_d(4), phase="open").valuation_history(SYMBOL, _d(4), 2)
    out = _ctx(StubLoader(), now=_d(4), phase="close").valuation_history(SYMBOL, _d(4), 2)
    assert out == [(_d(3), None), (_d(4), 1.3)]


def test_t6_window_truncation_sorted_no_future():
    """T6：5 点、`end`=第 4 点、`n_bars=3` ⇒ 第 2–4 点，升序，不含第 5 点。"""
    loader = StubLoader()
    ctx = _ctx(loader, now=_d(4))
    out = ctx.valuation_history(SYMBOL, _d(4), 3)
    assert out == [(_d(2), 1.1), (_d(3), None), (_d(4), 1.3)]
    assert out[-1][0] == _d(4)
    assert all(point[0] <= _d(4) for point in out)
    assert all(point[0] != _d(5) for point in out)  # 未来行缺席
    assert loader.calls == [(SYMBOL, "pb")]  # 缺省字段


def test_t7_window_and_end_edges():
    """T7：`n_bars` 大于可用数 ⇒ 全部；`end` 早于首点 ⇒ `[]`。"""
    ctx = _ctx(StubLoader(), now=_d(5))
    assert len(ctx.valuation_history(SYMBOL, _d(5), 99)) == 5
    assert ctx.valuation_history(SYMBOL, TradingDate.from_iso(2019, 12, 31), 3) == []


def test_t8_none_and_extremes_preserved():
    """T8：`None` 原样保留；0/负值不剔除；不填前值。"""
    series = ((_d(1), _d(2), _d(3)), (0.0, None, -0.5))
    ctx = _ctx(StubLoader(series), now=_d(3))
    assert ctx.valuation_history(SYMBOL, _d(3), 3) == [
        (_d(1), 0.0),
        (_d(2), None),
        (_d(3), -0.5),
    ]


def test_t16_init_phase_upper_bound():
    """T16（R1-1）：`now=None`（init ctx）——`end > run.end` 拒；`end == run.end` 可读。"""
    loader = StubLoader()
    ctx = _ctx(loader, now=None)  # init 期空数据 ctx：_guard_end 放行
    with pytest.raises(RuntimeError, match="超过回测区间终点"):
        ctx.valuation_history(SYMBOL, _d(6), 3)  # run.end=_d(5)
    assert len(ctx.valuation_history(SYMBOL, _d(5), 5)) == 5  # 区间内预计算合法
