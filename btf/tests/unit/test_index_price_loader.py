# -*- coding: utf-8 -*-
"""L1：`IndexPriceLoader` 真装载器（REQ-20261212-02；T1–T9）。

全离线：`tmp_path` 构造 `index_daily` 年文件（pyarrow 写入），不触主库、
不触网。覆盖：跨年合并/升序/仅目标标的（T1）、单位换算（T2）、
按 `symbol` 缓存零 IO（T3）、无年文件/缺列 fail-loud（T4/T5）、
主键重复 fail-loud（T6）、坏行剔除＋计数告警（T7）、vol/amount 空 ⇒ 0（T8）、
非指数代码 `ValueError`（T9）。
"""

from __future__ import annotations

import logging

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from btf.data.core import YearTableStore
from btf.data.index_prices import IndexPriceDataError, IndexPriceLoader

pytestmark = [pytest.mark.l1]

SYMBOL = "000300.SH"
OTHER = "000016.SH"
COLS = (
    "ts_code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "vol",
    "amount",
)


def _row(
    code: str,
    day: str,
    *,
    o=10.0,
    h=10.5,
    lo=9.5,
    c=10.2,
    pre=10.0,
    vol=1234.0,
    amount=5678.0,
) -> dict:
    return {
        "ts_code": code,
        "trade_date": day,
        "open": o,
        "high": h,
        "low": lo,
        "close": c,
        "pre_close": pre,
        "vol": vol,
        "amount": amount,
    }


def _write_year(root, year: int, rows: list[dict], *, columns=COLS) -> None:
    """按主库布局写 `root/index_daily/YYYY.parquet`。"""
    target = root / "index_daily"
    target.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.table({c: [r.get(c) for r in rows] for c in columns}),
        target / f"{year}.parquet",
    )


@pytest.fixture
def two_years(tmp_path):
    """2019/2020 两个年文件（含他标的干扰行）。"""
    _write_year(
        tmp_path,
        2019,
        [
            _row(OTHER, "20190102", c=99.0),  # 干扰行
            _row(SYMBOL, "20190102", o=1.0, h=1.1, lo=0.9, c=1.05, pre=1.0),
            _row(SYMBOL, "20191231", o=1.2, h=1.3, lo=1.1, c=1.25, pre=1.2),
        ],
    )
    _write_year(
        tmp_path,
        2020,
        [
            _row(SYMBOL, "20200102", o=1.3, h=1.4, lo=1.2, c=1.35, pre=1.3),
            _row(OTHER, "20200102", c=88.0),  # 干扰行
            _row(SYMBOL, "20201231", o=1.5, h=1.6, lo=1.4, c=1.55, pre=1.5),
        ],
    )
    return tmp_path


def test_t1_cross_year_merge_sorted_filtered(two_years):
    """T1：跨年合并、升序、仅目标 symbol、字段正确（含 pre_close）。"""
    loader = IndexPriceLoader(root=two_years)
    dates, bars = loader(SYMBOL)
    assert [d.to_ymd() for d in dates] == ["20190102", "20191231", "20200102", "20201231"]
    assert [b.date for b in bars] == list(dates)
    assert all(b.symbol == SYMBOL for b in bars)
    first = bars[0]
    assert (first.open, first.high, first.low, first.close, first.pre_close) == (
        1.0,
        1.1,
        0.9,
        1.05,
        1.0,
    )
    # 他标的独立成序列（干扰行不串味）
    d_other, bars_other = loader(OTHER)
    assert [d.to_ymd() for d in d_other] == ["20190102", "20200102"]
    assert all(b.symbol == OTHER for b in bars_other)
    # 无该 symbol ⇒ 空序列，不抛
    assert loader("000905.SH") == ((), ())


def test_t2_unit_conversion(two_years):
    """T2：`volume == vol×100`（手→股）、`amount == amount×1000`（千元→元）。"""
    _dates, bars = IndexPriceLoader(root=two_years)(SYMBOL)
    assert bars[0].volume == 1234.0 * 100.0
    assert bars[0].amount == 5678.0 * 1000.0


def test_t3_cache_hits_zero_io(two_years):
    """T3：同 symbol 连续 3 次 ⇒ 第 2/3 次零 IO（load_count 不增长）。"""
    store = YearTableStore(root=two_years, max_entries=32)
    loader = IndexPriceLoader(store=store)
    first = loader(SYMBOL)
    loads_after_first = store.load_count
    assert loads_after_first > 0
    assert loader(SYMBOL) is first  # 同一 tuple 对象
    assert loader(SYMBOL) == first
    assert store.load_count == loads_after_first


def test_t4_no_year_files_fail_loud(tmp_path):
    """T4：表目录无年文件 ⇒ `IndexPriceDataError`（含表名与「年文件」）。"""
    loader = IndexPriceLoader(root=tmp_path)
    with pytest.raises(IndexPriceDataError) as exc:
        loader(SYMBOL)
    message = str(exc.value)
    assert "index_daily" in message and "年文件" in message


def test_t5_missing_column_fail_loud(tmp_path):
    """T5：年文件缺 `pre_close` / `vol` ⇒ 抛错（列出缺列与实际列）。"""
    cols = tuple(c for c in COLS if c != "pre_close")
    _write_year(
        tmp_path,
        2019,
        [{"ts_code": SYMBOL, "trade_date": "20190102"}],
        columns=cols,
    )
    with pytest.raises(IndexPriceDataError) as exc:
        IndexPriceLoader(root=tmp_path)(SYMBOL)
    message = str(exc.value)
    assert "pre_close" in message and "2019.parquet" in message and "ts_code" in message

    other = tmp_path / "no_vol"
    cols = tuple(c for c in COLS if c != "vol")
    _write_year(
        other,
        2020,
        [{"ts_code": SYMBOL, "trade_date": "20200102"}],
        columns=cols,
    )
    with pytest.raises(IndexPriceDataError) as exc:
        IndexPriceLoader(root=other)(SYMBOL)
    assert "vol" in str(exc.value)


def test_t6_duplicate_primary_key_fail_loud(tmp_path):
    """T6：同 `(ts_code, trade_date)` 重复 ⇒ 抛错（含 symbol 与日期）。"""
    _write_year(
        tmp_path,
        2019,
        [
            _row(SYMBOL, "20190102"),
            _row(SYMBOL, "20190102", c=10.3),
        ],
    )
    with pytest.raises(IndexPriceDataError) as exc:
        IndexPriceLoader(root=tmp_path)(SYMBOL)
    message = str(exc.value)
    assert SYMBOL in message and "20190102" in message


def test_t7_bad_rows_dropped_and_counted(tmp_path, caplog):
    """T7：`open` / `pre_close` / `high` 空 ⇒ 该 3 行剔除、其余保留，告警计数＝3。"""
    _write_year(
        tmp_path,
        2019,
        [
            _row(SYMBOL, "20190102"),
            _row(SYMBOL, "20190103", o=None),
            _row(SYMBOL, "20190104", pre=None),
            _row(SYMBOL, "20190107", h=None),
            _row(SYMBOL, "20190108"),
        ],
    )
    with caplog.at_level(logging.WARNING, logger="btf.data.index_prices"):
        dates, bars = IndexPriceLoader(root=tmp_path)(SYMBOL)
    assert [d.to_ymd() for d in dates] == ["20190102", "20190108"]
    assert len(bars) == 2
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert SYMBOL in message and "3" in message


def test_t8_vol_amount_null_kept_as_zero(tmp_path):
    """T8：`vol`/`amount` 空 ⇒ 不剔除；`volume == 0.0`、`amount == 0.0`。"""
    _write_year(
        tmp_path,
        2019,
        [_row(SYMBOL, "20190102", vol=None, amount=None)],
    )
    dates, bars = IndexPriceLoader(root=tmp_path)(SYMBOL)
    assert len(dates) == 1
    assert bars[0].volume == 0.0 and bars[0].amount == 0.0


def test_t9_non_index_symbol_rejected(tmp_path):
    """T9：非指数代码 ⇒ `ValueError`（含 `index_daily` 与实际路由表），不读盘。"""
    loader = IndexPriceLoader(root=tmp_path)  # 目录为空：若先读盘会抛 IndexPriceDataError
    for symbol, routed in (
        ("600000.SH", "daily"),
        ("000001.SZ", "daily"),
        ("510300.SH", "fund_daily"),
    ):
        with pytest.raises(ValueError) as exc:
            loader(symbol)
        message = str(exc.value)
        assert "'index_daily'" in message and f"'{routed}'" in message
