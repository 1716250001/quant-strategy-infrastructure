# -*- coding: utf-8 -*-
"""L1：`StrategyContext.daily_basic_history`（REQ-20261216-01）守卫/切片/未来注入测试。

全离线：桩 loader + `tmp_path` fixture parquet，不触主库、不触网。
"""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from btf.data.daily_basic import DailyBasicLoader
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
    def __init__(self, series=((), ())):
        self.series = series
        self.calls = []

    def __call__(self, symbol, field):
        self.calls.append((symbol, field))
        return self.series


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
        daily_basic_loader=loader,
    )
    ctx._set_phase(phase)
    return ctx


def test_not_injected_fail_loud():
    with pytest.raises(RuntimeError, match="daily_basic_loader"):
        _ctx(now=D2, loader=None).daily_basic_history(SYM, D2, 3)


def test_guard_end_states():
    loader = _Recorder(((D1, D2), (1.0, 2.0)))
    with pytest.raises(RuntimeError, match="前视封堵"):
        _ctx(now=D2, loader=loader).daily_basic_history(SYM, D3, 3)
    with pytest.raises(RuntimeError, match="前视封堵"):
        _ctx(now=D2, phase="open", loader=loader).daily_basic_history(SYM, D2, 3)
    out = _ctx(now=D2, phase="close", loader=loader).daily_basic_history(SYM, D2, 3)
    assert out == [(D1, 1.0), (D2, 2.0)]
    assert len(loader.calls) == 1


def test_guard_run_end_including_init_now_none():
    loader = _Recorder(((D1,), (1.0,)))
    with pytest.raises(RuntimeError, match="超过回测区间终点"):
        _ctx(now=None, loader=loader).daily_basic_history(SYM, D_OUT, 3)
    out = _ctx(now=None, loader=loader).daily_basic_history(SYM, D5, 3)
    assert out == [(D1, 1.0)]


def test_n_bars_nonpositive_returns_empty_without_loader():
    loader = _Recorder(((D1,), (1.0,)))
    ctx = _ctx(now=D2, loader=loader)
    assert ctx.daily_basic_history(SYM, D2, 0) == []
    assert ctx.daily_basic_history(SYM, D2, -1) == []
    assert loader.calls == []


def test_default_field_and_explicit_field():
    loader = _Recorder(((D1,), (1.5,)))
    ctx = _ctx(now=D2, loader=loader)
    ctx.daily_basic_history(SYM, D2, 1)
    ctx.daily_basic_history(SYM, D2, 1, field="total_mv")
    assert loader.calls == [(SYM, "pe_ttm"), (SYM, "total_mv")]


def test_field_whitelist_value_error(tmp_path):
    loader = DailyBasicLoader(root=tmp_path)
    ctx = _ctx(now=D2, loader=loader)
    with pytest.raises(ValueError, match="白名单"):
        ctx.daily_basic_history(SYM, D2, 3, field="close")


def test_no_symbol_rows_returns_empty():
    loader = _Recorder(((), ()))
    assert _ctx(now=D2, loader=loader).daily_basic_history("510300.SH", D2, 5) == []


def test_missing_value_keeps_row_position():
    loader = _Recorder(((D1, D2, D3), (1.0, None, 3.0)))
    out = _ctx(now=D2, loader=loader).daily_basic_history(SYM, D2, 5)
    assert out == [(D1, 1.0), (D2, None)]
    out3 = _ctx(now=D3, loader=loader).daily_basic_history(SYM, D3, 2)
    assert out3 == [(D2, None), (D3, 3.0)]


def _write_db(root: Path, rows: list[dict]) -> None:
    folder = root / "daily_basic"
    folder.mkdir(parents=True, exist_ok=True)
    cols = ("ts_code", "trade_date", "pe_ttm")
    data = {c: [r.get(c) for r in rows] for c in cols}
    pq.write_table(pa.table(data), folder / "2026.parquet")


def test_future_injection_invariant(tmp_path):
    root = tmp_path / "mkt"
    row_a = {"ts_code": SYM, "trade_date": "20260105", "pe_ttm": 5.0}
    _write_db(root, [row_a])
    t = TradingDate.from_ymd("20260105")
    t1 = TradingDate.from_ymd("20260106")
    run_end = TradingDate.from_ymd("20260130")
    before = _ctx(now=t, end=run_end, loader=DailyBasicLoader(root=root)).daily_basic_history(
        SYM, t, 5
    )
    assert before == [(t, 5.0)]

    row_b = {"ts_code": SYM, "trade_date": "20260106", "pe_ttm": 6.0}
    _write_db(root, [row_a, row_b])
    after_same = _ctx(now=t, end=run_end, loader=DailyBasicLoader(root=root)).daily_basic_history(
        SYM, t, 5
    )
    assert after_same == before
    after_next = _ctx(now=t1, end=run_end, loader=DailyBasicLoader(root=root)).daily_basic_history(
        SYM, t1, 5
    )
    assert after_next == [(t, 5.0), (t1, 6.0)]
