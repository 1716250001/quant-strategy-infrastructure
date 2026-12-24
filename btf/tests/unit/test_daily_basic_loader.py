# -*- coding: utf-8 -*-
"""L1：`DailyBasicLoader`（REQ-20261216-01；daily_basic 估值装载器）单元测试。

全离线：`tmp_path` 写 `daily_basic/YYYY.parquet`（pyarrow），不触主库、不触网。
"""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from btf.data.daily_basic import (
    DAILY_BASIC_FIELDS,
    UNIT_FACTORS,
    DailyBasicDataError,
    DailyBasicLoader,
)
from btf.data.tables_meta import DAILY_BASIC

pytestmark = [pytest.mark.l1]

COLUMNS = (
    "ts_code",
    "trade_date",
    "pe_ttm",
    "pb",
    "total_mv",
    "turnover_rate",
    "turnover_rate_f",
    "dv_ttm",
    "circ_mv",
)


def _write_year(root: Path, year: int, rows: list[dict], columns=COLUMNS) -> None:
    folder = root / "daily_basic"
    folder.mkdir(parents=True, exist_ok=True)
    cols = list(columns)
    data = {c: [r.get(c) for r in rows] for c in cols}
    pq.write_table(pa.table(data), folder / f"{year}.parquet")


def _row(
    code,
    day,
    pe_ttm=10.0,
    pb=1.0,
    total_mv=100.0,
    turnover_rate=1.0,
    turnover_rate_f=2.0,
    dv_ttm=2.0,
    circ_mv=50.0,
):
    return {
        "ts_code": code,
        "trade_date": day,
        "pe_ttm": pe_ttm,
        "pb": pb,
        "total_mv": total_mv,
        "turnover_rate": turnover_rate,
        "turnover_rate_f": turnover_rate_f,
        "dv_ttm": dv_ttm,
        "circ_mv": circ_mv,
    }


def test_constants_and_unit_conversion():
    assert DAILY_BASIC_FIELDS == (
        "pe_ttm",
        "pb",
        "total_mv",
        "turnover_rate",
        "turnover_rate_f",
        "dv_ttm",
        "circ_mv",
    )
    assert UNIT_FACTORS == {c.field: c.factor for c in DAILY_BASIC.conversions}
    assert UNIT_FACTORS["total_mv"] == 10000.0
    # REQ-20261223-05：circ_mv 万元→元（×10000）
    assert UNIT_FACTORS["circ_mv"] == 10000.0
    assert UNIT_FACTORS.get("dv_ttm", 1.0) == 1.0  # REQ-20261217-02：dv_ttm 不换算
    # REQ-20261222-01：turnover_rate_f 不换算（conversions 无新条目，缺省 ×1.0）
    assert "turnover_rate_f" not in UNIT_FACTORS
    assert UNIT_FACTORS.get("turnover_rate_f", 1.0) == 1.0


def test_construction_zero_io_and_cache_hits(tmp_path):
    _write_year(
        tmp_path,
        2025,
        [
            _row("000002.SZ", "20250102", pe_ttm=77.0),  # 干扰行
            _row(
                "000001.SZ",
                "20250103",
                pe_ttm=5.0,
                pb=-1.0,
                total_mv=100.0,
                turnover_rate=0.0,
                circ_mv=60.0,
            ),
            _row(
                "000001.SZ",
                "20250102",
                pe_ttm=None,
                pb=0.5,
                total_mv=200.0,
                turnover_rate=2.0,
                circ_mv=None,
            ),
        ],
    )
    loader = DailyBasicLoader(root=tmp_path)
    assert loader.load_count == 0
    assert loader._store is None

    dates, values = loader("000001.SZ", "pe_ttm")
    assert [d.to_ymd() for d in dates] == ["20250102", "20250103"]
    assert values == (None, 5.0)  # 缺值保留行位
    assert loader.load_count == 1
    assert loader("000001.SZ", "pe_ttm") == (dates, values)
    assert loader.load_count == 1

    # total_mv ×10000 → 元；0/负值不剔除
    _, mv = loader("000001.SZ", "total_mv")
    assert mv == (2_000_000.0, 1_000_000.0)
    _, pb = loader("000001.SZ", "pb")
    assert pb == (0.5, -1.0)
    _, tor = loader("000001.SZ", "turnover_rate")
    assert tor == (2.0, 0.0)
    _, trf = loader("000001.SZ", "turnover_rate_f")  # REQ-20261222-01：原值不换算
    assert trf == (2.0, 2.0)
    _, dv = loader("000001.SZ", "dv_ttm")  # dv_ttm 原值不换算
    assert dv == (2.0, 2.0)
    # REQ-20261223-05：circ_mv ×10000 → 元；缺值保留行位
    _, cmv = loader("000001.SZ", "circ_mv")
    assert cmv == (None, 600_000.0)
    # 无该 symbol 行 → ((), ())
    assert loader("510300.SH", "pe_ttm") == ((), ())


def test_turnover_rate_f_whitelist_missing_and_negative(tmp_path):
    """REQ-20261222-01：turnover_rate_f 白名单可读（×1.0 原值）、缺值→None 保留行位。"""
    _write_year(
        tmp_path,
        2025,
        [
            _row("000001.SZ", "20250102", turnover_rate_f=2.0),
            _row("000001.SZ", "20250103", turnover_rate_f=0.0),
            _row("000001.SZ", "20250106", turnover_rate_f=-1.0),
            _row("000001.SZ", "20250107", turnover_rate_f=None),
        ],
    )
    loader = DailyBasicLoader(root=tmp_path)
    dates, values = loader("000001.SZ", "turnover_rate_f")
    assert [d.to_ymd() for d in dates] == ["20250102", "20250103", "20250106", "20250107"]
    assert values == (2.0, 0.0, -1.0, None)  # 缺值→None 保留行位；0/负值不剔除

    # 年文件缺 turnover_rate_f 列 → DailyBasicDataError（fail-loud）
    root2 = tmp_path / "missing_col"
    cols = tuple(c for c in COLUMNS if c != "turnover_rate_f")
    _write_year(root2, 2025, [_row("000001.SZ", "20250102")], columns=cols)
    with pytest.raises(DailyBasicDataError, match="turnover_rate_f"):
        DailyBasicLoader(root=root2)("000001.SZ", "turnover_rate_f")

    # 未知字段仍 ValueError
    with pytest.raises(ValueError, match="白名单"):
        loader("000001.SZ", "free_turnover_rate")


def test_field_whitelist_and_symbol_validation(tmp_path):
    loader = DailyBasicLoader(root=tmp_path)
    for bad in ("close", "float_mv", "", None):
        with pytest.raises(ValueError, match="白名单"):
            loader("000001.SZ", bad)
    for bad_sym in ("", "   ", None, 123):
        with pytest.raises(ValueError):
            loader(bad_sym, "pe_ttm")


def test_fail_loud_no_year_files(tmp_path):
    loader = DailyBasicLoader(root=tmp_path)
    with pytest.raises(DailyBasicDataError, match="无年文件"):
        loader("000001.SZ", "pe_ttm")


def test_fail_loud_missing_column(tmp_path):
    cols = tuple(c for c in COLUMNS if c != "pb")
    _write_year(tmp_path, 2025, [_row("000001.SZ", "20250102")], columns=cols)
    loader = DailyBasicLoader(root=tmp_path)
    with pytest.raises(DailyBasicDataError, match="pb"):
        loader("000001.SZ", "pb")


def test_fail_loud_duplicate_trade_date(tmp_path):
    _write_year(
        tmp_path,
        2025,
        [_row("000001.SZ", "20250102"), _row("000001.SZ", "20250102", pe_ttm=11.0)],
    )
    loader = DailyBasicLoader(root=tmp_path)
    with pytest.raises(DailyBasicDataError, match="重复"):
        loader("000001.SZ", "pe_ttm")


def test_fail_loud_invalid_trade_date(tmp_path):
    _write_year(tmp_path, 2025, [_row("000001.SZ", "20251340")])
    loader = DailyBasicLoader(root=tmp_path)
    with pytest.raises(DailyBasicDataError, match="trade_date"):
        loader("000001.SZ", "pe_ttm")


def test_predicate_pushdown_by_symbol(tmp_path):
    table = pa.table(
        {
            "ts_code": ["000001.SZ", "000002.SZ"],
            "trade_date": ["20250102", "20250102"],
            "pe_ttm": [5.0, 9.0],
        }
    )

    class _StubStore:
        def __init__(self):
            self.root = Path("stub")
            self.calls = []

        def file_stems(self, table_name, *, years=None):
            assert table_name == "daily_basic"
            return ["2025"]

        def schema_names(self, table_name, *, year=None):
            return list(table.column_names)

        def read_year_where(self, table_name, year, columns, key_values):
            self.calls.append((table_name, year, tuple(columns), tuple(key_values)))
            return table.select(list(columns))

    store = _StubStore()
    loader = DailyBasicLoader(store=store)
    dates, values = loader("000001.SZ", "pe_ttm")
    assert [d.to_ymd() for d in dates] == ["20250102"]
    assert values == (5.0,)
    assert store.calls == [
        ("daily_basic", 2025, ("ts_code", "trade_date", "pe_ttm"), ("000001.SZ",))
    ]
    assert loader.load_count == 1
    loader("000001.SZ", "pe_ttm")
    assert loader.load_count == 1
