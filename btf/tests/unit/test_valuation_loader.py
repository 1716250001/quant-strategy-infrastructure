# -*- coding: utf-8 -*-
"""L1：`IndexValuationLoader` 真装载器（REQ-20261211-01；T9–T12）。

全离线：`tmp_path` 构造 `index_dailybasic` 年文件（pyarrow 写入），
不触主库、不触网。覆盖：跨年合并/升序/仅目标标的（T9）、
字段白名单（T10）、`(symbol, field)` 缓存零 IO（T11）、缺列 fail-loud（T12）。
"""

from __future__ import annotations

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from btf.data.core import YearTableStore
from btf.data.valuation import IndexValuationLoader, ValuationDataError
from btf.domain.types import TradingDate
from btf.strategy.context import StrategyContext

pytestmark = [pytest.mark.l1]

COLS = ("ts_code", "trade_date", "pb", "pe_ttm", "pe")


def _write_year(root, year: int, rows: list[dict], *, columns=COLS) -> None:
    """按主库布局写 `root/index_dailybasic/YYYY.parquet`。"""
    target = root / "index_dailybasic"
    target.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.table({c: [r.get(c) for r in rows] for c in columns}),
        target / f"{year}.parquet",
    )


def _row(code: str, day: str, pb, pe_ttm=10.0, pe=10.5) -> dict:
    return {"ts_code": code, "trade_date": day, "pb": pb, "pe_ttm": pe_ttm, "pe": pe}


@pytest.fixture
def two_years(tmp_path):
    """2019/2020 两个年文件（含他标的干扰行与一个缺失值行）。"""
    _write_year(
        tmp_path,
        2019,
        [
            _row("000016.SH", "20190102", 9.9, 99.0, 99.5),  # 干扰行
            _row("000300.SH", "20190102", 1.2, 10.0, 10.5),
            _row("000300.SH", "20191231", 1.4, 12.0, 12.5),
        ],
    )
    _write_year(
        tmp_path,
        2020,
        [
            _row("000300.SH", "20200102", None, 13.0, 13.5),  # 有行无值
            _row("000016.SH", "20200102", 8.8, 88.0, 88.5),  # 干扰行
            _row("000300.SH", "20201231", 1.8, 15.0, 15.5),
        ],
    )
    return tmp_path


def test_t9_cross_year_merge_sorted_filtered(two_years):
    """T9：跨年合并、升序、仅目标 symbol、值正确（含 None 保留行位）。"""
    loader = IndexValuationLoader(root=two_years)
    dates, values = loader("000300.SH", "pb")
    assert [d.to_ymd() for d in dates] == ["20190102", "20191231", "20200102", "20201231"]
    assert values == (1.2, 1.4, None, 1.8)
    assert list(dates) == sorted(dates)
    # 他字段同源同序（pe_ttm）
    dates2, values2 = loader("000300.SH", "pe_ttm")
    assert dates2 == dates and values2 == (10.0, 12.0, 13.0, 15.0)
    # 他标的独立成序列（干扰行不串味）
    d16, v16 = loader("000016.SH", "pb")
    assert [d.to_ymd() for d in d16] == ["20190102", "20200102"] and v16 == (9.9, 8.8)
    # 无该 symbol ⇒ 空序列，不抛
    assert loader("000905.SH", "pb") == ((), ())


def test_t10_field_whitelist(two_years):
    """T10：非白名单字段 ⇒ `ValueError`（含白名单）；经 ctx 调用同报。"""
    loader = IndexValuationLoader(root=two_years)
    for bad in ("total_mv", "float_mv", "close"):
        with pytest.raises(ValueError, match="白名单"):
            loader("000300.SH", bad)
    ctx = StrategyContext(
        now=lambda: TradingDate.from_ymd("20201231"),
        portfolio=None,
        data={},
        states={},
        history_loader=lambda s: [],
        on_submit_target=lambda t: None,
        on_submit_order=lambda o: None,
        start=TradingDate.from_ymd("20190102"),
        end=TradingDate.from_ymd("20201231"),
        valuation_loader=loader,
    )
    with pytest.raises(ValueError, match="白名单"):
        ctx.valuation_history("000300.SH", TradingDate.from_ymd("20201231"), 3, field="total_mv")


def test_t11_cache_hits_zero_io(two_years):
    """T11：同 `(symbol, field)` 连续 3 次 ⇒ 第 2/3 次零 IO（load_count 不增长）。"""
    store = YearTableStore(root=two_years, max_entries=32)
    loader = IndexValuationLoader(store=store)
    first = loader("000300.SH", "pb")
    loads_after_first = store.load_count
    assert loads_after_first > 0
    assert loader("000300.SH", "pb") == first
    assert loader("000300.SH", "pb") == first
    assert store.load_count == loads_after_first


def test_t12_missing_column_fail_loud(tmp_path):
    """T12：年文件缺 `pb` 列 ⇒ 抛错（消息含表名/列名），不静默空。"""
    _write_year(
        tmp_path,
        2019,
        [{"ts_code": "000300.SH", "trade_date": "20190102"}],
        columns=("ts_code", "trade_date"),
    )
    loader = IndexValuationLoader(root=tmp_path)
    with pytest.raises(ValuationDataError) as exc:
        loader("000300.SH", "pb")
    message = str(exc.value)
    assert "index_dailybasic" in message and "pb" in message
