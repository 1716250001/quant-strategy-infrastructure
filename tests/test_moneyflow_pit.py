# -*- coding: utf-8 -*-
"""REQ-20261217-02 MF1-MF9：`moneyflow` PIT 读取器（`read_moneyflow_pit`）测试。

fixture 全部写 tmp_path；真实只读用例（MF2/MF3/MF4）标 @pytest.mark.slow。
不写 D:\\全量数据。
"""

from pathlib import Path

import pandas as pd
import pytest

from common import reader
from config import (
    MONEYFLOW_AMOUNT_FACTOR,
    MONEYFLOW_PARTITION_START,
    MONEYFLOW_PIT_FIELDS,
    MONEYFLOW_START_DATE,
    MONEYFLOW_VOL_FACTOR,
)

MF_SCHEMA = {
    "ts_code": "string",
    "trade_date": "string",
    **{f: "float64" for f in MONEYFLOW_PIT_FIELDS},
}

EXPECTED_COLUMNS = [
    "ts_code",
    "trade_date",
    "available_at",
    *MONEYFLOW_PIT_FIELDS,
]


def _write_mf_year(root, year, rows, schema=MF_SCHEMA):
    tdir = Path(root) / "moneyflow"
    tdir.mkdir(parents=True, exist_ok=True)
    cols = list(schema)
    if rows:
        df = pd.DataFrame(rows)
        for c in cols:
            if c not in df.columns:
                df[c] = pd.NA
        df = df[cols]
        for c, dt in schema.items():
            df[c] = df[c].astype(dt)
    else:
        df = pd.DataFrame({c: pd.Series(dtype=dt) for c, dt in schema.items()})
    df.to_parquet(tdir / f"{year}.parquet", index=False)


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


# ============================================================
# MF1：参数校验
# ============================================================
def test_mf1_args_validation(tmp_path):
    root = str(tmp_path / "mkt")
    _write_mf_year(root, 2026, [])
    with pytest.raises(TypeError):
        reader.read_moneyflow_pit("000001.SZ")
    for bad in (None, "", "2026123", "202612160", "20261340", "20260230", "2026-12-16", 20261216):
        with pytest.raises(ValueError):
            reader.read_moneyflow_pit("000001.SZ", bad, root=root)
    for bad_code in ("", "   ", None, 123):
        with pytest.raises(ValueError):
            reader.read_moneyflow_pit(bad_code, "20261216", root=root)
    for bad_fields in (["not_a_col"], ["net_mf_amount", "close"], [], ("net_mf_amount", ""), "x"):
        with pytest.raises(ValueError):
            reader.read_moneyflow_pit("000001.SZ", "20261216", bad_fields, root=root)
    with pytest.raises(ValueError, match="白名单"):
        reader.read_moneyflow_pit("000001.SZ", "20261216", ["not_a_col"], root=root)
    # 重复字段去重保序
    df = None
    _write_mf_year(root, 2026, [_row("000001.SZ", "20260105")])
    df = reader.read_moneyflow_pit(
        "000001.SZ",
        "20260131",
        fields=["net_mf_amount", "net_mf_amount"],
        start_date="20260101",
        root=root,
    )
    assert list(df.columns) == ["ts_code", "trade_date", "available_at", "net_mf_amount"]
    for bad_start in ("2026-01-01", "20261340", 20260101, ""):
        with pytest.raises(ValueError):
            reader.read_moneyflow_pit("000001.SZ", "20261216", start_date=bad_start, root=root)
    with pytest.raises(ValueError):
        reader.read_moneyflow_pit("000001.SZ", "20261216", start_date="20261217", root=root)


# ============================================================
# MF2-MF4：真实只读锚点（slow）
# ============================================================
@pytest.mark.slow
def test_mf2_real_anchor():
    df = reader.read_moneyflow_pit("000001.SZ", "20261216")
    assert list(df.columns) == EXPECTED_COLUMNS
    assert len(df) == 4045
    last = df.iloc[-1]
    assert str(last["trade_date"]) == "20261216"
    assert str(last["available_at"]) == "20261216"
    # 单位：vol 手→股（×100）、amount 万元→元（×10000）
    assert float(last["buy_sm_vol"]) == pytest.approx(260176 * 100.0)
    assert float(last["buy_sm_amount"]) == pytest.approx(30931.29 * 10000.0)
    assert float(last["buy_sm_vol"]) == pytest.approx(26017600.0)
    assert float(last["buy_sm_amount"]) == pytest.approx(309312900.0)
    assert float(last["net_mf_vol"]) == pytest.approx(-30916 * 100.0)
    assert float(last["net_mf_amount"]) == pytest.approx(-3577.02 * 10000.0)
    assert bool((df["trade_date"] <= "20261216").all())
    dates = list(df["trade_date"].astype(str))
    assert dates == sorted(dates)
    assert df["trade_date"].is_unique
    assert bool((df["available_at"] == df["trade_date"]).all())


@pytest.mark.slow
def test_mf3_real_edge_and_weekend():
    # as_of 早于分区起点（2008）→ 同列空表
    df0 = reader.read_moneyflow_pit("000001.SZ", "20070105")
    assert df0.empty
    assert list(df0.columns) == EXPECTED_COLUMNS
    # 表起点当日 20080102：首行不晚于 as_of
    df1 = reader.read_moneyflow_pit("000001.SZ", "20080102", fields=["net_mf_amount"])
    assert list(df1.columns) == ["ts_code", "trade_date", "available_at", "net_mf_amount"]
    assert bool((df1["trade_date"] <= "20080102").all())
    # 周末 as_of：末行为之前最近交易日
    df = reader.read_moneyflow_pit("000001.SZ", "20261213", fields=["net_mf_amount"])
    assert not df.empty
    assert str(df.iloc[-1]["trade_date"]) < "20261213"


@pytest.mark.slow
def test_mf4_real_etf_empty():
    df = reader.read_moneyflow_pit("510300.SH", "20261216", fields=["net_mf_amount"])
    assert df.empty
    assert list(df.columns) == ["ts_code", "trade_date", "available_at", "net_mf_amount"]


# ============================================================
# MF5：缺失语义 / 0 负不剔除 / 单位换算 / 单字段选择
# ============================================================
def test_mf5_missing_semantics_and_units(tmp_path):
    root = str(tmp_path / "mkt")
    _write_mf_year(
        root,
        2026,
        [
            _row(
                "000001.SZ",
                "20260105",
                vol=0.0,
                amount=0.0,
                net_mf_vol=None,
            ),
            _row(
                "000001.SZ",
                "20260106",
                vol=-3.0,
                amount=-4.5,
            ),
            _row("000002.SZ", "20260105", vol=99.0, amount=88.0),
        ],
    )
    df = reader.read_moneyflow_pit(
        "000001.SZ",
        "20260131",
        fields=["buy_sm_vol", "net_mf_amount", "net_mf_vol"],
        start_date="20260101",
        root=root,
    )
    assert list(df.columns) == [
        "ts_code",
        "trade_date",
        "available_at",
        "buy_sm_vol",
        "net_mf_amount",
        "net_mf_vol",
    ]
    assert len(df) == 2
    r0, r1 = df.iloc[0], df.iloc[1]
    assert float(r0["buy_sm_vol"]) == 0.0  # 0 不剔除、×100 仍 0
    assert float(r0["net_mf_amount"]) == 0.0
    assert pd.isna(r0["net_mf_vol"])  # 缺值保留行位
    assert float(r1["buy_sm_vol"]) == pytest.approx(-3.0 * MONEYFLOW_VOL_FACTOR)  # 负值不剔除
    assert float(r1["net_mf_amount"]) == pytest.approx(-4.5 * MONEYFLOW_AMOUNT_FACTOR)
    assert MONEYFLOW_VOL_FACTOR == 100.0
    assert MONEYFLOW_AMOUNT_FACTOR == 10000.0
    assert MONEYFLOW_PARTITION_START == 2008
    assert MONEYFLOW_START_DATE == "20080102"
    assert bool((df["available_at"] == df["trade_date"]).all())


# ============================================================
# MF6：fail-loud（缺分区 / 缺列 / 重复主键 / 非法日期）
# ============================================================
def test_mf6_fail_loud(tmp_path):
    r1 = str(tmp_path / "r1")
    _write_mf_year(r1, 2025, [_row("000001.SZ", "20250102")])
    with pytest.raises(reader.PITPartitionMissingError, match="2026"):
        reader.read_moneyflow_pit("000001.SZ", "20260430", start_date="20250101", root=r1)

    r2 = str(tmp_path / "r2")
    schema2 = {k: v for k, v in MF_SCHEMA.items() if k != "net_mf_amount"}
    _write_mf_year(r2, 2026, [_row("000001.SZ", "20260105")], schema=schema2)
    with pytest.raises(reader.PITDataIntegrityError, match="net_mf_amount"):
        reader.read_moneyflow_pit(
            "000001.SZ", "20260131", ["net_mf_amount"], start_date="20260101", root=r2
        )

    r3 = str(tmp_path / "r3")
    _write_mf_year(
        r3,
        2026,
        [_row("000001.SZ", "20260105"), _row("000001.SZ", "20260105", amount=9.0)],
    )
    with pytest.raises(reader.PITDataIntegrityError, match="重复"):
        reader.read_moneyflow_pit("000001.SZ", "20261231", start_date="20260601", root=r3)

    r4 = str(tmp_path / "r4")
    _write_mf_year(r4, 2026, [_row("000001.SZ", "20261340")])
    with pytest.raises(reader.PITDataIntegrityError, match="trade_date"):
        reader.read_moneyflow_pit("000001.SZ", "20260131", start_date="20260101", root=r4)


# ============================================================
# MF7：未来视图注入不变
# ============================================================
def test_mf7_future_injection_invariant(tmp_path):
    root = tmp_path / "mkt"
    rows = [_row("000001.SZ", "20260105"), _row("000001.SZ", "20260106")]
    _write_mf_year(str(root), 2026, rows)
    t = "20260106"
    before = reader.read_moneyflow_pit(
        "000001.SZ", t, fields=["net_mf_amount"], start_date="20260101", root=str(root)
    )
    assert not before.empty
    _write_mf_year(str(root), 2026, [*rows, _row("000001.SZ", "20260107", amount=99.0)])
    after_same = reader.read_moneyflow_pit(
        "000001.SZ", t, fields=["net_mf_amount"], start_date="20260101", root=str(root)
    )
    pd.testing.assert_frame_equal(before, after_same)
    after_next = reader.read_moneyflow_pit(
        "000001.SZ", "20260107", fields=["net_mf_amount"], start_date="20260101", root=str(root)
    )
    assert len(after_next) == 3
    kept = after_next.iloc[:2].reset_index(drop=True)
    pd.testing.assert_frame_equal(before, kept)


# ============================================================
# MF8：start_date 裁剪与缺失年份不误抛
# ============================================================
def test_mf8_start_date_clipping(tmp_path):
    root = tmp_path / "mkt"
    rows = [
        _row("000001.SZ", "20260105", amount=1.0),
        _row("000001.SZ", "20260601", amount=2.0),
        _row("000001.SZ", "20260630", amount=3.0),
    ]
    _write_mf_year(str(root), 2026, rows)
    df = reader.read_moneyflow_pit(
        "000001.SZ", "20260630", fields=["net_mf_amount"], start_date="20260601", root=str(root)
    )
    assert list(df["trade_date"].astype(str)) == ["20260601", "20260630"]
    assert list(df["net_mf_amount"].astype(float)) == [20000.0, 30000.0]


# ============================================================
# MF9：as_of 早于分区起点 → 同列空表（fixture 无任何文件也不抛）
# ============================================================
def test_mf9_as_of_before_partition_start_returns_empty(tmp_path):
    root = str(tmp_path / "empty_mkt")
    df = reader.read_moneyflow_pit("000001.SZ", "20070105", root=root)
    assert df.empty
    assert list(df.columns) == EXPECTED_COLUMNS
    assert df["net_mf_amount"].dtype == "float64"
    df2 = reader.read_moneyflow_pit("000001.SZ", "20071231", start_date="20000101", root=root)
    assert df2.empty
    assert list(df2.columns) == EXPECTED_COLUMNS
