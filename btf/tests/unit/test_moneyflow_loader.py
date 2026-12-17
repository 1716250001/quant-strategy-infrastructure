# -*- coding: utf-8 -*-
"""L1：`MoneyflowLoader`（REQ-20261217-02；moneyflow 资金流装载器）单元测试。

全离线：`tmp_path` 写 `moneyflow/YYYY.parquet`（pyarrow），不触主库、不触网。
"""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from btf.data.moneyflow import (
    MONEYFLOW_FIELDS,
    UNIT_FACTORS,
    MoneyflowDataError,
    MoneyflowLoader,
)
from btf.data.tables_meta import MONEYFLOW

pytestmark = [pytest.mark.l1]

COLUMNS = ("ts_code", "trade_date", *MONEYFLOW_FIELDS)


def _write_year(root: Path, year: int, rows: list[dict], columns=COLUMNS) -> None:
    folder = root / "moneyflow"
    folder.mkdir(parents=True, exist_ok=True)
    cols = list(columns)
    data = {c: [r.get(c) for r in rows] for c in cols}
    pq.write_table(pa.table(data), folder / f"{year}.parquet")


def _row(code, day, vol=1.0, amount=2.0, **overrides):
    base = {
        "ts_code": code,
        "trade_date": day,
        "buy_sm_vol": vol,
        "buy_sm_amount": amount,
        "sell_sm_vol": vol,
        "sell_sm_amount": amount,
        "buy_md_vol": vol,
        "buy_md_amount": amount,
        "sell_md_vol": vol,
        "sell_md_amount": amount,
        "buy_lg_vol": vol,
        "buy_lg_amount": amount,
        "sell_lg_vol": vol,
        "sell_lg_amount": amount,
        "buy_elg_vol": vol,
        "buy_elg_amount": amount,
        "sell_elg_vol": vol,
        "sell_elg_amount": amount,
        "net_mf_vol": vol,
        "net_mf_amount": amount,
    }
    base.update(overrides)
    return base


def test_constants_and_unit_conversion():
    assert len(MONEYFLOW_FIELDS) == 18
    assert MONEYFLOW_FIELDS[-2:] == ("net_mf_vol", "net_mf_amount")
    assert UNIT_FACTORS == {c.field: c.factor for c in MONEYFLOW.conversions}
    assert set(UNIT_FACTORS) == set(MONEYFLOW_FIELDS)
    assert UNIT_FACTORS["buy_sm_vol"] == 100.0
    assert UNIT_FACTORS["buy_sm_amount"] == 10000.0
    assert UNIT_FACTORS["net_mf_vol"] == 100.0
    assert UNIT_FACTORS["net_mf_amount"] == 10000.0


def test_construction_zero_io_and_cache_hits(tmp_path):
    _write_year(
        tmp_path,
        2025,
        [
            _row("000002.SZ", "20250102", amount=77.0),  # 干扰行
            _row("000001.SZ", "20250103", vol=-3.0, amount=-4.5),
            _row("000001.SZ", "20250102", amount=None, net_mf_vol=None),
        ],
    )
    loader = MoneyflowLoader(root=tmp_path)
    assert loader.load_count == 0
    assert loader._store is None

    dates, values = loader("000001.SZ", "net_mf_amount")
    assert [d.to_ymd() for d in dates] == ["20250102", "20250103"]
    assert values == (None, -45000.0)  # 缺值保留行位；万元→元 ×10000；负值不剔除
    assert loader.load_count == 1
    assert loader("000001.SZ", "net_mf_amount") == (dates, values)
    assert loader.load_count == 1
    assert loader._store is not None

    # vol 手→股 ×100；0 不剔除
    _, v = loader("000001.SZ", "net_mf_vol")
    assert v == (None, -300.0)
    _, a = loader("000001.SZ", "buy_sm_amount")
    assert a == (None, -45000.0)  # 缺值保留行位（amount=None 写入全 amount 列）
    # 无该 symbol 行 → ((), ())
    assert loader("510300.SH", "net_mf_amount") == ((), ())


def test_field_whitelist_and_symbol_validation(tmp_path):
    loader = MoneyflowLoader(root=tmp_path)
    for bad in ("close", "buy_sm_ratio", "", None):
        with pytest.raises(ValueError, match="白名单"):
            loader("000001.SZ", bad)
    for bad_sym in ("", "   ", None, 123):
        with pytest.raises(ValueError):
            loader(bad_sym, "net_mf_amount")


def test_fail_loud_no_year_files(tmp_path):
    loader = MoneyflowLoader(root=tmp_path)
    with pytest.raises(MoneyflowDataError, match="无年文件"):
        loader("000001.SZ", "net_mf_amount")


def test_fail_loud_missing_column(tmp_path):
    cols = tuple(c for c in COLUMNS if c != "net_mf_amount")
    _write_year(tmp_path, 2025, [_row("000001.SZ", "20250102")], columns=cols)
    loader = MoneyflowLoader(root=tmp_path)
    with pytest.raises(MoneyflowDataError, match="net_mf_amount"):
        loader("000001.SZ", "net_mf_amount")


def test_fail_loud_duplicate_trade_date(tmp_path):
    _write_year(
        tmp_path,
        2025,
        [_row("000001.SZ", "20250102"), _row("000001.SZ", "20250102", amount=11.0)],
    )
    loader = MoneyflowLoader(root=tmp_path)
    with pytest.raises(MoneyflowDataError, match="重复"):
        loader("000001.SZ", "net_mf_amount")


def test_fail_loud_invalid_trade_date(tmp_path):
    _write_year(tmp_path, 2025, [_row("000001.SZ", "20251340")])
    loader = MoneyflowLoader(root=tmp_path)
    with pytest.raises(MoneyflowDataError, match="trade_date"):
        loader("000001.SZ", "net_mf_amount")


def test_predicate_pushdown_by_symbol(tmp_path):
    table = pa.table(
        {
            "ts_code": ["000001.SZ", "000002.SZ"],
            "trade_date": ["20250102", "20250102"],
            "net_mf_amount": [5.0, 9.0],
        }
    )

    class _StubStore:
        def __init__(self):
            self.root = Path("stub")
            self.calls = []
            self.schema_calls = 0

        def file_stems(self, table_name, *, years=None):
            assert table_name == "moneyflow"
            return ["2025"]

        def schema_names(self, table_name, *, year=None):
            self.schema_calls += 1
            return list(table.column_names)

        def read_year_where(self, table_name, year, columns, key_values):
            self.calls.append((table_name, year, tuple(columns), tuple(key_values)))
            return table.select(list(columns))

    store = _StubStore()
    loader = MoneyflowLoader(store=store)
    dates, values = loader("000001.SZ", "net_mf_amount")
    assert [d.to_ymd() for d in dates] == ["20250102"]
    assert values == (50000.0,)
    assert store.calls == [
        ("moneyflow", 2025, ("ts_code", "trade_date", "net_mf_amount"), ("000001.SZ",))
    ]
    # OBS-20261217-02：正常路径不再前置 schema_names（省一次文件打开）
    assert store.schema_calls == 0
    assert loader.load_count == 1
    loader("000001.SZ", "net_mf_amount")
    assert loader.load_count == 1
