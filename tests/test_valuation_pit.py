# -*- coding: utf-8 -*-
"""REQ-20261216-01 DB1-DB8 + REQ-20261217-02 DB9-DB10：`daily_basic` PIT 读取器测试。

fixture 全部写 tmp_path；真实只读用例（DB2/DB3/DB4）标 @pytest.mark.slow。
不写 D:\\全量数据，不写真实 数据\\factor_value。
"""

from pathlib import Path

import pandas as pd
import pytest

from common import reader

DB_SCHEMA = {
    "ts_code": "string",
    "trade_date": "string",
    "pe_ttm": "float64",
    "pb": "float64",
    "total_mv": "float64",
    "turnover_rate": "float64",
    "turnover_rate_f": "float64",
    "dv_ttm": "float64",
    "circ_mv": "float64",
}

EXPECTED_COLUMNS = [
    "ts_code",
    "trade_date",
    "available_at",
    "pe_ttm",
    "pb",
    "total_mv",
    "turnover_rate",
    "turnover_rate_f",
    "dv_ttm",
    "circ_mv",
]


def _write_db_year(root, year, rows, schema=DB_SCHEMA):
    tdir = Path(root) / "daily_basic"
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


# ============================================================
# DB1：参数校验
# ============================================================
def test_db1_args_validation(tmp_path):
    root = str(tmp_path / "mkt")
    _write_db_year(root, 2026, [])
    # as_of 缺失（无默认值）→ TypeError
    with pytest.raises(TypeError):
        reader.read_daily_basic_pit("000001.SZ")
    for bad in (None, "", "2026123", "202612160", "20261340", "20260230", "2026-12-16", 20261216):
        with pytest.raises(ValueError):
            reader.read_daily_basic_pit("000001.SZ", bad, root=root)
    for bad_code in ("", "   ", None, 123):
        with pytest.raises(ValueError):
            reader.read_daily_basic_pit(bad_code, "20261216", root=root)
    for bad_fields in (["not_a_col"], ["pe_ttm", "close"], [], ("pe_ttm", ""), "pe_ttm"):
        with pytest.raises(ValueError):
            reader.read_daily_basic_pit("000001.SZ", "20261216", bad_fields, root=root)
    with pytest.raises(ValueError, match="白名单"):
        reader.read_daily_basic_pit("000001.SZ", "20261216", ["not_a_col"], root=root)
    for bad_start in ("2026-01-01", "20261340", 20260101, ""):
        with pytest.raises(ValueError):
            reader.read_daily_basic_pit("000001.SZ", "20261216", start_date=bad_start, root=root)
    with pytest.raises(ValueError):
        reader.read_daily_basic_pit("000001.SZ", "20261216", start_date="20261217", root=root)


# ============================================================
# DB2-DB4：真实只读锚点（slow）
# ============================================================
@pytest.mark.slow
def test_db2_real_anchor():
    df = reader.read_daily_basic_pit(
        "000001.SZ",
        "20261216",
        fields=[
            "pe_ttm",
            "pb",
            "total_mv",
            "turnover_rate",
            "turnover_rate_f",
            "dv_ttm",
            "circ_mv",
        ],
    )
    assert list(df.columns) == EXPECTED_COLUMNS
    assert not df.empty
    last = df.iloc[-1]
    assert str(last["trade_date"]) == "20261216"
    assert str(last["available_at"]) == "20261216"
    assert float(last["pe_ttm"]) == pytest.approx(5.2889)
    assert float(last["pb"]) == pytest.approx(0.4824)
    assert float(last["total_mv"]) == pytest.approx(229_960_130_646.0, rel=1e-9)
    assert float(last["turnover_rate"]) == pytest.approx(0.5891)
    # REQ-20261222-01：turnover_rate_f 进白名单；自由流通换手率百分数原值（不换算）
    assert float(last["turnover_rate_f"]) == pytest.approx(1.401)
    # REQ-20261217-02：dv_ttm 进白名单；百分数原值（不换算）
    assert float(last["dv_ttm"]) == pytest.approx(5.1392)
    # REQ-20261223-05：circ_mv 进白名单；万元→元（×10000），实读 @20260105 锚点
    df_jan = reader.read_daily_basic_pit("000001.SZ", "20260105", fields=["circ_mv"])
    assert list(df_jan.columns) == [
        "ts_code",
        "trade_date",
        "available_at",
        "circ_mv",
    ]
    assert str(df_jan.iloc[-1]["trade_date"]) == "20260105"
    assert float(df_jan.iloc[-1]["circ_mv"]) == pytest.approx(223_164_407_510.0, rel=1e-12)
    assert bool((df["trade_date"] <= "20261216").all())
    dates = list(df["trade_date"].astype(str))
    assert dates == sorted(dates)
    assert df["trade_date"].is_unique
    assert bool((df["available_at"] == df["trade_date"]).all())


@pytest.mark.slow
def test_db3_real_weekend_as_of():
    # 2026-12-12 周六 / 2026-12-13 周日（实历核对）；2026-12-14 周一
    prev_last = None
    for as_of in ("20261212", "20261213"):
        df = reader.read_daily_basic_pit("000001.SZ", as_of)
        assert list(df.columns) == EXPECTED_COLUMNS
        assert not df.empty
        last = df.iloc[-1]
        assert str(last["trade_date"]) < as_of  # 周末非交易日，末行必为之前最近交易日
        assert bool((df["available_at"] == df["trade_date"]).all())
        if prev_last is not None:
            assert str(last["trade_date"]) == prev_last
        prev_last = str(last["trade_date"])
    df_mon = reader.read_daily_basic_pit("000001.SZ", "20261214")
    assert str(df_mon.iloc[-1]["trade_date"]) == "20261214"
    assert bool((df_mon["available_at"] == df_mon["trade_date"]).all())


@pytest.mark.slow
def test_db4_real_etf_empty():
    df = reader.read_daily_basic_pit("510300.SH", "20261216")
    assert df.empty
    assert list(df.columns) == EXPECTED_COLUMNS


# ============================================================
# DB5：缺失语义 / 0 负不剔除 / total_mv 元
# ============================================================
def test_db5_missing_semantics_and_units(tmp_path):
    root = str(tmp_path / "mkt")
    _write_db_year(
        root,
        2026,
        [
            _row(
                "000001.SZ",
                "20260105",
                pe_ttm=None,
                pb=0.0,
                total_mv=100.0,
                turnover_rate=0.0,
                turnover_rate_f=0.0,
                circ_mv=50.0,
            ),
            _row(
                "000001.SZ",
                "20260106",
                pe_ttm=-3.0,
                pb=1.5,
                total_mv=None,
                turnover_rate=None,
                turnover_rate_f=None,
                circ_mv=None,
            ),
        ],
    )
    df = reader.read_daily_basic_pit("000001.SZ", "20260131", start_date="20260101", root=root)
    assert list(df.columns) == EXPECTED_COLUMNS
    assert len(df) == 2
    r0, r1 = df.iloc[0], df.iloc[1]
    assert pd.isna(r0["pe_ttm"])  # 缺值保留行位
    assert float(r0["pb"]) == 0.0  # 0 不剔除
    assert float(r0["total_mv"]) == pytest.approx(1_000_000.0)  # 100 万元 → 元
    assert float(r0["turnover_rate"]) == 0.0
    assert float(r0["turnover_rate_f"]) == 0.0  # 0 不剔除
    assert float(r1["pe_ttm"]) == -3.0  # 负值不剔除
    assert pd.isna(r1["total_mv"])
    assert pd.isna(r1["turnover_rate_f"])  # 缺值保留行位
    # REQ-20261223-05：circ_mv 同样 万元→元 ×10000；缺值保留行位
    assert float(r0["circ_mv"]) == pytest.approx(500_000.0)
    assert pd.isna(r1["circ_mv"])
    assert bool((df["available_at"] == df["trade_date"]).all())


# ============================================================
# DB6：fail-loud（缺分区 / 缺列 / 重复主键 / 非法日期）
# ============================================================
def test_db6_fail_loud(tmp_path):
    # 缺 as_of 所在年分区
    r1 = str(tmp_path / "r1")
    _write_db_year(r1, 2025, [_row("000001.SZ", "20250102")])
    with pytest.raises(reader.PITPartitionMissingError, match="2026"):
        reader.read_daily_basic_pit("000001.SZ", "20260430", start_date="20250101", root=r1)

    # 年文件缺列
    r2 = str(tmp_path / "r2")
    schema2 = {k: v for k, v in DB_SCHEMA.items() if k != "pb"}
    _write_db_year(r2, 2026, [_row("000001.SZ", "20260105")], schema=schema2)
    with pytest.raises(reader.PITDataIntegrityError, match="pb"):
        reader.read_daily_basic_pit(
            "000001.SZ", "20260131", fields=["pb"], start_date="20260101", root=r2
        )

    # 重复 (ts_code, trade_date)（在日期区间过滤之前检查）
    r3 = str(tmp_path / "r3")
    _write_db_year(
        r3,
        2026,
        [_row("000001.SZ", "20260105"), _row("000001.SZ", "20260105", pe_ttm=11.0)],
    )
    with pytest.raises(reader.PITDataIntegrityError, match="重复"):
        reader.read_daily_basic_pit("000001.SZ", "20261231", start_date="20260601", root=r3)

    # 非法 trade_date
    r4 = str(tmp_path / "r4")
    _write_db_year(r4, 2026, [_row("000001.SZ", "20261340")])
    with pytest.raises(reader.PITDataIntegrityError, match="trade_date"):
        reader.read_daily_basic_pit("000001.SZ", "20260131", start_date="20260101", root=r4)


# ============================================================
# DB7：未来视图注入不变
# ============================================================
def test_db7_future_injection_invariant(tmp_path):
    root = tmp_path / "mkt"
    rows = [_row("000001.SZ", "20260105"), _row("000001.SZ", "20260106")]
    _write_db_year(str(root), 2026, rows)
    t = "20260106"
    before = reader.read_daily_basic_pit("000001.SZ", t, start_date="20260101", root=str(root))
    assert not before.empty

    _write_db_year(str(root), 2026, [*rows, _row("000001.SZ", "20260107", pe_ttm=99.0)])
    after_same = reader.read_daily_basic_pit("000001.SZ", t, start_date="20260101", root=str(root))
    pd.testing.assert_frame_equal(before, after_same)

    after_next = reader.read_daily_basic_pit(
        "000001.SZ", "20260107", start_date="20260101", root=str(root)
    )
    assert len(after_next) == 3
    assert str(after_next.iloc[-1]["trade_date"]) == "20260107"
    kept = after_next.iloc[:2].reset_index(drop=True)
    pd.testing.assert_frame_equal(before, kept)


# ============================================================
# DB8：start_date 裁剪与缺失年份不误抛
# ============================================================
def test_db8_start_date_clipping(tmp_path):
    root = tmp_path / "mkt"
    rows = [
        _row("000001.SZ", "20260105", pe_ttm=1.0),
        _row("000001.SZ", "20260601", pe_ttm=2.0),
        _row("000001.SZ", "20260630", pe_ttm=3.0),
    ]
    _write_db_year(str(root), 2026, rows)  # 仅 2026 分区

    # start_date=20260601 ⇒ 期望年文件集合仅 {2026}，不因缺 1990–2025 误抛
    df = reader.read_daily_basic_pit("000001.SZ", "20260630", start_date="20260601", root=str(root))
    assert list(df["trade_date"].astype(str)) == ["20260601", "20260630"]
    assert list(df["pe_ttm"].astype(float)) == [2.0, 3.0]

    # start_date=20260101 也只是 2026 单分区
    df2 = reader.read_daily_basic_pit(
        "000001.SZ", "20260630", start_date="20260101", root=str(root)
    )
    assert len(df2) == 3
    assert bool((df2["trade_date"] >= "20260101").all())
    assert bool((df2["trade_date"] <= "20260630").all())


# ============================================================
# DB9（REQ-20261217-02）：as_of 早于分区起点 → 同列空表（OBS-20261217-02 边缘守卫）
# ============================================================
def test_db9_as_of_before_partition_start_returns_empty(tmp_path):
    # 即使 root 下没有任何年文件，as_of < 1990 也不应抛 pd.concat 错
    root = str(tmp_path / "empty_mkt")
    df = reader.read_daily_basic_pit("000001.SZ", "19890101", root=root)
    assert df.empty
    assert list(df.columns) == EXPECTED_COLUMNS
    assert df["total_mv"].dtype == "float64"
    # start_date 显式早于 1990 同样只受分区起点约束
    df2 = reader.read_daily_basic_pit("000001.SZ", "19891231", start_date="19800101", root=root)
    assert df2.empty
    assert list(df2.columns) == EXPECTED_COLUMNS


# ============================================================
# DB10（REQ-20261217-02）：dv_ttm 不换算 + 谓词下推只取该 symbol（多标的隔离）
# ============================================================
def test_db10_dv_ttm_no_conversion_and_pushdown_isolation(tmp_path):
    root = str(tmp_path / "mkt")
    _write_db_year(
        root,
        2026,
        [
            _row("000001.SZ", "20260105", total_mv=100.0, dv_ttm=5.1392),
            _row("000002.SZ", "20260105", total_mv=200.0, dv_ttm=9.99),
            _row("000001.SZ", "20260106", total_mv=110.0, dv_ttm=None),
        ],
    )
    df = reader.read_daily_basic_pit("000001.SZ", "20260131", start_date="20260101", root=root)
    assert list(df["trade_date"].astype(str)) == ["20260105", "20260106"]
    assert float(df.iloc[0]["dv_ttm"]) == pytest.approx(5.1392)  # 原值，不 ×10000
    assert float(df.iloc[0]["total_mv"]) == pytest.approx(1_000_000.0)
    assert pd.isna(df.iloc[1]["dv_ttm"])  # 缺值保留行位
    assert bool((df["ts_code"] == "000001.SZ").all())  # 仅目标标的
