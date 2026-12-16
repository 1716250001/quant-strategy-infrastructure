# -*- coding: utf-8 -*-
"""L1：`StrategyContext.fundamental_history`（REQ-20261216-01）守卫/切片/未来注入测试。

全离线：桩 loader + `tmp_path` fixture parquet，不触主库、不触网。
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from btf.data.fundamentals_pit import FundamentalPitLoader, FundamentalPoint
from btf.domain.types import TradingDate
from btf.strategy.context import StrategyContext

pytestmark = [pytest.mark.l1]

D1 = TradingDate.from_ymd("20150105")
D2 = TradingDate.from_ymd("20150106")
D3 = TradingDate.from_ymd("20150107")
D5 = TradingDate.from_ymd("20150109")
D_OUT = TradingDate.from_ymd("20150112")  # > run.end(D5)

SYM = "000001.SZ"
INCOME_COLUMNS = ("ts_code", "ann_date", "end_date", "report_type", "update_flag", "revenue")


class _Recorder:
    def __init__(self, result=()):
        self.result = result
        self.calls = []

    def __call__(self, symbol, fields, end_ymd):
        self.calls.append((symbol, fields, end_ymd))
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
        fundamental_loader=loader,
    )
    ctx._set_phase(phase)
    return ctx


def test_not_injected_fail_loud():
    ctx = _ctx(now=D2, loader=None)
    with pytest.raises(RuntimeError, match="fundamental_loader"):
        ctx.fundamental_history(SYM, D2, 3, ["revenue"])


def test_guard_end_states():
    loader = _Recorder()
    # end > now 任何阶段拒
    with pytest.raises(RuntimeError, match="前视封堵"):
        _ctx(now=D2, loader=loader).fundamental_history(SYM, D3, 3, ["revenue"])
    # on_open 且 end == now 拒
    with pytest.raises(RuntimeError, match="前视封堵"):
        _ctx(now=D2, phase="open", loader=loader).fundamental_history(SYM, D2, 3, ["revenue"])
    # on_close 且 end == now 可
    assert (
        _ctx(now=D2, phase="close", loader=loader).fundamental_history(SYM, D2, 3, ["revenue"])
        == []
    )
    assert len(loader.calls) == 1


def test_guard_run_end_including_init_now_none():
    loader = _Recorder()
    # init 期 now=None 且 end > run.end → 拒
    with pytest.raises(RuntimeError, match="超过回测区间终点"):
        _ctx(now=None, loader=loader).fundamental_history(SYM, D_OUT, 3, ["revenue"])
    # init 期 now=None 且 end == run.end → 放行
    assert _ctx(now=None, loader=loader).fundamental_history(SYM, D5, 3, ["revenue"]) == []
    assert loader.calls[-1] == (SYM, ["revenue"], "20150109")


def test_n_bars_nonpositive_returns_empty_without_loader():
    loader = _Recorder()
    ctx = _ctx(now=D2, loader=loader)
    assert ctx.fundamental_history(SYM, D2, 0, ["revenue"]) == []
    assert ctx.fundamental_history(SYM, D2, -5, ["revenue"]) == []
    assert loader.calls == []


def test_fields_whitelist_value_error(tmp_path):
    loader = FundamentalPitLoader(root=tmp_path)
    ctx = _ctx(now=D2, loader=loader)
    with pytest.raises(ValueError, match="白名单"):
        ctx.fundamental_history(SYM, D2, 3, ["not_a_field"])
    with pytest.raises(ValueError):
        ctx.fundamental_history(SYM, D2, 3, [])


def test_returns_last_n_bars_as_pairs_with_none():
    points = (
        FundamentalPoint(
            end_date=TradingDate.from_ymd("20140930"),
            available_at="20141030",
            values={"revenue": 1.0},
        ),
        FundamentalPoint(
            end_date=TradingDate.from_ymd("20141231"),
            available_at="20150317",
            values={"revenue": None},
        ),
        FundamentalPoint(
            end_date=TradingDate.from_ymd("20150331"),
            available_at="20150428",
            values={"revenue": 3.0},
        ),
    )
    loader = _Recorder(points)
    ctx = _ctx(now=D2, loader=loader)
    out = ctx.fundamental_history(SYM, D2, 2, ["revenue"])
    assert loader.calls == [(SYM, ["revenue"], "20150106")]
    assert out == [
        (TradingDate.from_ymd("20141231"), {"revenue": None}),
        (TradingDate.from_ymd("20150331"), {"revenue": 3.0}),
    ]
    # 升序保持
    assert [d for d, _ in out] == sorted(d for d, _ in out)
    # n_bars 大于长度 → 全量
    assert len(ctx.fundamental_history(SYM, D2, 10, ["revenue"])) == 3


# ─────────────────────────────────────────────────────────────
# 未来视图注入（真实装载器 + fixture parquet）：end=t 逐位不变
# ─────────────────────────────────────────────────────────────
def _bdays(start: date, end: date) -> list[str]:
    out: list[str] = []
    cur = start
    while cur <= end:
        if cur.weekday() < 5:
            out.append(cur.strftime("%Y%m%d"))
        cur += timedelta(days=1)
    return out


def _write_year(root: Path, rows: list[dict]) -> None:
    meta = root / "metadata"
    meta.mkdir(parents=True, exist_ok=True)
    days = _bdays(date(2024, 1, 1), date(2026, 12, 31))
    pq.write_table(
        pa.table({"exchange": ["SSE"] * len(days), "cal_date": days, "is_open": [1] * len(days)}),
        meta / "trade_cal.parquet",
    )
    folder = root / "income"
    folder.mkdir(parents=True, exist_ok=True)
    cols = list(INCOME_COLUMNS)
    pq.write_table(pa.table({c: [r.get(c) for r in rows] for c in cols}), folder / "2025.parquet")


def test_future_injection_invariant(tmp_path):
    root = tmp_path / "mkt"
    row_a = {
        "ts_code": SYM,
        "ann_date": "20250314",  # 周五 → available_at 20250317
        "end_date": "20241231",
        "report_type": "1",
        "update_flag": "0",
        "revenue": 100.0,
    }
    _write_year(root, [row_a])
    t = TradingDate.from_ymd("20250317")
    t1 = TradingDate.from_ymd("20250318")
    run_end = TradingDate.from_ymd("20251231")
    before = _ctx(now=t, end=run_end, loader=FundamentalPitLoader(root=root)).fundamental_history(
        SYM, t, 5, ["revenue"]
    )
    assert before == [(TradingDate.from_ymd("20241231"), {"revenue": 100.0})]

    row_b = {
        "ts_code": SYM,
        "ann_date": "20250317",  # → available_at 20250318
        "end_date": "20240930",
        "report_type": "1",
        "update_flag": "0",
        "revenue": 50.0,
    }
    _write_year(root, [row_a, row_b])
    after_same = _ctx(
        now=t, end=run_end, loader=FundamentalPitLoader(root=root)
    ).fundamental_history(SYM, t, 5, ["revenue"])
    assert after_same == before
    after_next = _ctx(
        now=t1, end=run_end, loader=FundamentalPitLoader(root=root)
    ).fundamental_history(SYM, t1, 5, ["revenue"])
    assert after_next == [
        (TradingDate.from_ymd("20240930"), {"revenue": 50.0}),
        (TradingDate.from_ymd("20241231"), {"revenue": 100.0}),
    ]
