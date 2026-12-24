# -*- coding: utf-8 -*-
"""REQ-20261215-01 U1-U11：财务 PIT 读取器 / 读取守卫 / 机读元数据测试。

fixture 全部写 tmp_path；真实只读用例（U2/U3/U5/U8/U10）标 @pytest.mark.slow。
不写 D:\\全量数据，不写真实 数据\\factor_value。
"""

import os

import pandas as pd
import pytest

import config
from common import reader


# ============================================================
# fixture 辅助
# ============================================================
def _write_cal(root, cal=None):
    meta = os.path.join(root, "metadata")
    os.makedirs(meta, exist_ok=True)
    if cal is None:
        days = pd.bdate_range("2020-01-01", "2026-12-31")
        cal = pd.DataFrame(
            {
                "exchange": "SSE",
                "cal_date": days.strftime("%Y%m%d"),
                "is_open": 1,
                "pretrade_date": "",
            }
        )
    cal.to_parquet(os.path.join(meta, "trade_cal.parquet"), index=False)


def _write_year(root, table, year, rows, schema):
    d = os.path.join(root, table)
    os.makedirs(d, exist_ok=True)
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
    df.to_parquet(os.path.join(d, f"{year}.parquet"), index=False)


FINA_SCHEMA = {
    "ts_code": "string",
    "ann_date": "string",
    "end_date": "string",
    "roe": "float64",
}
THREE_SCHEMA = {
    "ts_code": "string",
    "ann_date": "string",
    "end_date": "string",
    "report_type": "string",
    "update_flag": "string",
    "total_revenue": "float64",
}


# ============================================================
# U1：参数校验
# ============================================================
def test_u1_args_validation(tmp_path):
    root = str(tmp_path / "mkt")
    _write_year(root, "fina_indicator", 2025, [], FINA_SCHEMA)
    _write_year(root, "fina_indicator", 2026, [], FINA_SCHEMA)
    _write_cal(root)

    # as_of 缺失（无默认值）
    with pytest.raises((TypeError, ValueError)):
        reader.read_financial_pit("fina_indicator", "000001.SZ")
    for bad in (None, "", "2026043", "202604300", "20261340", "20260230", "2026-04-30", 20260430):
        with pytest.raises(ValueError):
            reader.read_financial_pit("fina_indicator", "000001.SZ", bad, root=root)
    # 非法 table
    with pytest.raises(ValueError):
        reader.read_financial_pit("daily", "000001.SZ", "20260430", root=root)
    # 非法 code
    for bad_code in ("", "   ", None, 123):
        with pytest.raises(ValueError):
            reader.read_financial_pit("fina_indicator", bad_code, "20260430", root=root)
    # lookback_months
    for lm in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            reader.read_financial_pit(
                "fina_indicator", "000001.SZ", "20260430", lookback_months=lm, root=root
            )
    # report_type
    for rt in ("", "  ", None):
        with pytest.raises(ValueError):
            reader.read_financial_pit(
                "fina_indicator", "000001.SZ", "20260430", report_type=rt, root=root
            )
    # fields：未知列 / 非法类型
    with pytest.raises(ValueError, match="not_a_col"):
        reader.read_financial_pit(
            "fina_indicator", "000001.SZ", "20260430", fields=["not_a_col"], root=root
        )
    with pytest.raises(ValueError):
        reader.read_financial_pit(
            "fina_indicator", "000001.SZ", "20260430", fields="roe", root=root
        )


# ============================================================
# U2 / U3：真实只读（跨年可见 + T+0 边界 + as_of 前）
# ============================================================
@pytest.mark.slow
def test_u2_real_cross_year_boundary():
    expect = {
        "20260320": False,
        "20260321": False,
        "20260323": True,
        "20260430": True,
    }
    for as_of, visible in expect.items():
        df = reader.read_financial_pit(
            "fina_indicator",
            "000001.SZ",
            as_of,
            fields=["end_date", "ann_date", "available_at", "roe_waa"],
        )
        assert {"ts_code", "ann_date", "end_date", "available_at"} <= set(df.columns)
        assert df["available_at"].notna().all()
        assert bool((df["available_at"] <= as_of).all())
        ann = df[df["end_date"] == "20251231"]
        if not visible:
            assert ann.empty, f"as_of={as_of} 不应可见 2025 年报"
        else:
            assert len(ann) == 1, f"as_of={as_of} 应可见 2025 年报"
            row = ann.iloc[0]
            assert str(row["ann_date"]) == "20260321"
            assert str(row["available_at"]) == "20260323"
            assert float(row["roe_waa"]) == pytest.approx(9.15)


@pytest.mark.slow
def test_u3_real_as_of_before_annual():
    df = reader.read_financial_pit("fina_indicator", "000001.SZ", "20260115")
    assert (df["end_date"] != "20251231").all()
    assert df["available_at"].notna().all()
    assert bool((df["available_at"] <= "20260115").all())


# ============================================================
# U4：分区缺失 fail-loud
# ============================================================
def test_u4_partition_missing_fail_loud(tmp_path):
    # 仅 2026 分区：as_of=20260430 回看窗口需要 2025/2026 → 缺 2025 必抛
    root1 = str(tmp_path / "r1")
    _write_year(root1, "fina_indicator", 2026, [], FINA_SCHEMA)
    _write_cal(root1)
    with pytest.raises(reader.PITPartitionMissingError, match="2025"):
        reader.read_financial_pit("fina_indicator", "000001.SZ", "20260430", root=root1)

    # 仅 2025 分区：缺 as_of 所在年 2026 → 必抛
    root2 = str(tmp_path / "r2")
    _write_year(root2, "fina_indicator", 2025, [], FINA_SCHEMA)
    _write_cal(root2)
    with pytest.raises(reader.PITPartitionMissingError, match="2026"):
        reader.read_financial_pit("fina_indicator", "000001.SZ", "20260430", root=root2)

    # 缺 trade_cal.parquet → FileNotFoundError（含路径）
    root3 = str(tmp_path / "r3")
    _write_year(root3, "fina_indicator", 2025, [], FINA_SCHEMA)
    _write_year(root3, "fina_indicator", 2026, [], FINA_SCHEMA)
    with pytest.raises(FileNotFoundError, match="trade_cal"):
        reader.read_financial_pit("fina_indicator", "000001.SZ", "20260430", root=root3)

    # trade_cal 无 SSE 开市日 → FileNotFoundError
    root4 = str(tmp_path / "r4")
    _write_year(root4, "fina_indicator", 2025, [], FINA_SCHEMA)
    _write_year(root4, "fina_indicator", 2026, [], FINA_SCHEMA)
    cal = pd.DataFrame(
        {
            "exchange": ["SSE"],
            "cal_date": ["20260101"],
            "is_open": [0],
            "pretrade_date": [""],
        }
    )
    _write_cal(root4, cal)
    with pytest.raises(FileNotFoundError, match="SSE"):
        reader.read_financial_pit("fina_indicator", "000001.SZ", "20260430", root=root4)


# ============================================================
# U5：read_code / read_range 财务表区间守卫
# ============================================================
@pytest.mark.slow
def test_u5_read_code_read_range_guard():
    with pytest.raises(ValueError, match="read_financial_pit"):
        reader.read_code("fina_indicator", "000001.SZ", start_date="20260101", end_date="20260430")
    with pytest.raises(ValueError, match="read_financial_pit"):
        reader.read_range("income", start_date="20260101", end_date="20260430")

    # 显式 date_col="end_date" 维持旧行为，可正常返回
    df = reader.read_code(
        "fina_indicator",
        "000001.SZ",
        columns=["ts_code", "end_date"],
        start_date="20260101",
        end_date="20260430",
        date_col="end_date",
    )
    assert not df.empty
    assert bool(df["end_date"].between("20260101", "20260430").all())

    df2 = reader.read_range(
        "income",
        columns=["ts_code", "end_date"],
        start_date="20260101",
        end_date="20260430",
        date_col="end_date",
    )
    assert not df2.empty
    assert bool(df2["end_date"].between("20260101", "20260430").all())

    # 非财务表不受守卫影响
    d3 = reader.read_code(
        "daily",
        "000001.SZ",
        columns=["ts_code", "trade_date"],
        start_date="20261201",
        end_date="20261205",
    )
    assert isinstance(d3, pd.DataFrame)


# ============================================================
# U6：三表 report_type / update_flag 选取
# ============================================================
@pytest.mark.parametrize("table", ["income", "balancesheet", "cashflow"])
def test_u6_report_type_update_flag_selection(tmp_path, table):
    root = str(tmp_path / table)
    rows = [
        # end_date 20241231：report_type 1/2/6；type=1 同 ann_date update_flag 1/2 → 取 2
        {
            "ts_code": "000001.SZ",
            "ann_date": "20250320",
            "end_date": "20241231",
            "report_type": "1",
            "update_flag": "1",
            "total_revenue": 100.0,
        },
        {
            "ts_code": "000001.SZ",
            "ann_date": "20250320",
            "end_date": "20241231",
            "report_type": "1",
            "update_flag": "2",
            "total_revenue": 200.0,
        },
        {
            "ts_code": "000001.SZ",
            "ann_date": "20250320",
            "end_date": "20241231",
            "report_type": "2",
            "update_flag": "2",
            "total_revenue": 300.0,
        },
        {
            "ts_code": "000001.SZ",
            "ann_date": "20250320",
            "end_date": "20241231",
            "report_type": "6",
            "update_flag": "1",
            "total_revenue": 400.0,
        },
        # end_date 20240630：同 ann_date update_flag 0/1 → 取 1
        {
            "ts_code": "000001.SZ",
            "ann_date": "20240720",
            "end_date": "20240630",
            "report_type": "1",
            "update_flag": "0",
            "total_revenue": 10.0,
        },
        {
            "ts_code": "000001.SZ",
            "ann_date": "20240720",
            "end_date": "20240630",
            "report_type": "1",
            "update_flag": "1",
            "total_revenue": 20.0,
        },
        # end_date 20240331：ann_date 更新者优先（即使 update_flag 更小）
        {
            "ts_code": "000001.SZ",
            "ann_date": "20240420",
            "end_date": "20240331",
            "report_type": "1",
            "update_flag": "1",
            "total_revenue": 1.0,
        },
        {
            "ts_code": "000001.SZ",
            "ann_date": "20240425",
            "end_date": "20240331",
            "report_type": "1",
            "update_flag": "0",
            "total_revenue": 2.0,
        },
    ]
    _write_year(root, table, 2024, rows, THREE_SCHEMA)
    _write_year(root, table, 2025, [], THREE_SCHEMA)
    _write_cal(root)

    df = reader.read_financial_pit(
        table, "000001.SZ", "20250630", fields=["total_revenue"], root=root
    )
    assert list(df.columns) == [
        "ts_code",
        "ann_date",
        "end_date",
        "report_type",
        "update_flag",
        "available_at",
        "total_revenue",
    ]
    assert len(df) == 3
    by_end = {str(r.end_date): r for r in df.itertuples(index=False)}
    assert by_end["20241231"].total_revenue == pytest.approx(200.0)
    assert str(by_end["20241231"].update_flag) == "2"
    assert by_end["20240630"].total_revenue == pytest.approx(20.0)
    assert str(by_end["20240630"].update_flag) == "1"
    assert by_end["20240331"].total_revenue == pytest.approx(2.0)
    assert str(by_end["20240331"].ann_date) == "20240425"
    assert set(df["report_type"].astype(str)) == {"1"}

    df2 = reader.read_financial_pit(
        table,
        "000001.SZ",
        "20250630",
        fields=["total_revenue"],
        report_type="2",
        root=root,
    )
    assert len(df2) == 1
    assert str(df2.iloc[0]["end_date"]) == "20241231"
    assert df2.iloc[0]["total_revenue"] == pytest.approx(300.0)


# ============================================================
# U7：fina_indicator 同键重复 fail-loud
# ============================================================
def test_u7_fina_indicator_duplicate_key_fail_loud(tmp_path):
    root = str(tmp_path / "dup")
    rows = [
        {"ts_code": "000001.SZ", "ann_date": "20250710", "end_date": "20250630", "roe": 1.0},
        {"ts_code": "000001.SZ", "ann_date": "20250711", "end_date": "20250630", "roe": 2.0},
    ]
    _write_year(root, "fina_indicator", 2025, rows, FINA_SCHEMA)
    _write_cal(root)
    with pytest.raises(reader.PITDataIntegrityError) as ei:
        reader.read_financial_pit(
            "fina_indicator",
            "000001.SZ",
            "20250731",
            fields=["roe"],
            lookback_months=1,
            root=root,
        )
    assert issubclass(reader.PITDataIntegrityError, ValueError)
    msg = str(ei.value)
    assert "2" in msg
    assert "000001.SZ" in msg
    assert "20250630" in msg


# ============================================================
# U8：真实只读负滞后例外 3 行
# ============================================================
@pytest.mark.slow
def test_u8_real_negative_lag_exceptions():
    # fina_indicator / 603400.SH / 20260630
    d0 = reader.read_financial_pit("fina_indicator", "603400.SH", "20260701")
    assert "20260630" not in set(d0["end_date"].astype(str))
    d1 = reader.read_financial_pit(
        "fina_indicator", "603400.SH", "20260701", include_exceptions=True
    )
    r = d1[d1["end_date"] == "20260630"]
    assert len(r) == 1
    row = r.iloc[0]
    assert bool(row["is_negative_lag"]) is True
    assert bool(row["pit_ok"]) is False
    assert str(row["exception_id"]) == "NEG_LAG_603400.SH_20260630"
    assert list(d1.columns[-3:]) == ["pit_ok", "is_negative_lag", "exception_id"]

    # income / balancesheet / 920185.BJ / 20120930
    for table in ("income", "balancesheet"):
        dn = reader.read_financial_pit(table, "920185.BJ", "20130115")
        ann = dn[dn["end_date"] == "20120930"]
        assert len(ann) >= 1
        assert "20120119" not in set(ann["ann_date"].astype(str))
        assert "20121219" in set(ann["ann_date"].astype(str))

        dx = reader.read_financial_pit(table, "920185.BJ", "20130115", include_exceptions=True)
        ax = dx[dx["end_date"] == "20120930"]
        neg = ax[ax["ann_date"] == "20120119"]
        assert len(neg) == 1
        assert bool(neg.iloc[0]["is_negative_lag"]) is True
        assert bool(neg.iloc[0]["pit_ok"]) is False
        assert str(neg.iloc[0]["exception_id"]) == "NEG_LAG_920185.BJ_20120930"
        # 追加异常行不得挤掉同报告期正常行
        assert "20121219" in set(ax["ann_date"].astype(str))


# ============================================================
# U9：元数据机读真源（T6）
# ============================================================
def test_u9_pit_metadata_machine_readable():
    assert config.FINANCIAL_PIT_TABLES == (
        "income",
        "balancesheet",
        "cashflow",
        "fina_indicator",
    )
    assert config.FINANCIAL_PIT_PARTITION_START == {
        "income": 1990,
        "balancesheet": 1990,
        "cashflow": 2001,
        "fina_indicator": 1990,
    }
    assert config.AS_OF_SEMANTICS == "decision_time"
    assert config.AVAILABLE_AT_RULE == "ann_date+1_trading_day"
    assert config.DEFAULT_LOOKBACK_MONTHS == 15
    for t in ("income", "balancesheet", "cashflow"):
        assert config.PIT_DEDUPE[t]["key"] == ["ts_code", "end_date", "report_type"]
        assert config.PIT_DEDUPE[t]["latest_by"] == ["ann_date", "update_flag"]
        assert config.PIT_DEDUPE[t]["default_report_type"] == "1"
        assert (
            config.REVISION_POLICY[t]
            == "multi_version_by_report_type_and_update_flag_latest_by_ann_date"
        )
    assert config.PIT_DEDUPE["fina_indicator"] == {
        "key": ["ts_code", "end_date"],
        "latest_by": [],
        "default_report_type": None,
    }
    assert (
        config.REVISION_POLICY["fina_indicator"]
        == "single_version_first_written_revisions_unrecoverable"
    )

    expected_exc = [
        ("income", "920185.BJ", "20120930", "20120119", -255, "NEG_LAG_920185.BJ_20120930"),
        (
            "balancesheet",
            "920185.BJ",
            "20120930",
            "20120119",
            -255,
            "NEG_LAG_920185.BJ_20120930",
        ),
        (
            "fina_indicator",
            "603400.SH",
            "20260630",
            "20260422",
            -69,
            "NEG_LAG_603400.SH_20260630",
        ),
    ]
    got = [
        (
            e["table"],
            e["ts_code"],
            e["end_date"],
            e["ann_date"],
            e["lag_days"],
            e["exception_id"],
        )
        for e in config.NEGATIVE_LAG_EXCEPTIONS
    ]
    assert got == expected_exc
    for e in config.NEGATIVE_LAG_EXCEPTIONS:
        assert set(e) == {
            "table",
            "ts_code",
            "end_date",
            "ann_date",
            "lag_days",
            "exception_id",
            "reason",
            "status",
        }
        assert e["status"] == "known_exception"
        assert e["reason"] == "源端公告日早于报告期（错位待复核）"


# ============================================================
# U10：lookback_months 3 vs 15（真实只读）
# ============================================================
@pytest.mark.slow
def test_u10_lookback_window():
    short = reader.read_financial_pit("fina_indicator", "000001.SZ", "20260430", lookback_months=3)
    assert (short["end_date"] != "20251231").all()
    long = reader.read_financial_pit("fina_indicator", "000001.SZ", "20260430", lookback_months=15)
    assert bool((long["end_date"] == "20251231").any())


# ============================================================
# U11：未登记负滞后告警 + 空 ann_date fail-loud（fixture）
# ============================================================
def test_u11_unregistered_neg_lag_and_empty_ann_date(tmp_path, capsys):
    root = str(tmp_path / "mkt")
    rows = [
        # 未登记负滞后：ann_date 20240110 < end_date 20240630（lag -172）
        {"ts_code": "999999.SZ", "ann_date": "20240110", "end_date": "20240630", "roe": 1.0},
        # 空 ann_date：pit_ok=False，不得用 end_date 兜底
        {"ts_code": "999999.SZ", "ann_date": "", "end_date": "20240930", "roe": 2.0},
        # 正常行：默认应返回
        {"ts_code": "999999.SZ", "ann_date": "20250120", "end_date": "20241231", "roe": 3.0},
    ]
    _write_year(root, "fina_indicator", 2023, [], FINA_SCHEMA)
    _write_year(root, "fina_indicator", 2024, rows, FINA_SCHEMA)
    _write_year(root, "fina_indicator", 2025, [], FINA_SCHEMA)
    _write_cal(root)

    df = reader.read_financial_pit(
        "fina_indicator", "999999.SZ", "20250131", fields=["roe"], root=root
    )
    err = capsys.readouterr().err
    assert "[common.reader]" in err
    assert "unregistered negative lag" in err
    assert "ann_date" in err
    assert df["end_date"].astype(str).tolist() == ["20241231"]
    assert float(df.iloc[0]["roe"]) == pytest.approx(3.0)

    dfx = reader.read_financial_pit(
        "fina_indicator",
        "999999.SZ",
        "20250131",
        fields=["roe"],
        include_exceptions=True,
        root=root,
    )
    err2 = capsys.readouterr().err
    assert "[common.reader]" in err2
    assert set(dfx["end_date"].astype(str)) == {"20240630", "20241231"}
    neg = dfx[dfx["end_date"] == "20240630"].iloc[0]
    assert bool(neg["pit_ok"]) is False
    assert bool(neg["is_negative_lag"]) is True
    assert str(neg["exception_id"]) == "NEG_LAG_999999.SZ_20240630"
    # 空 ann_date 行 available_at 为空，不返回但仍告警计数
    assert "20240930" not in set(dfx["end_date"].astype(str))


# ============================================================
# OBS-20261216-01：异常行按 report_type 过滤时不静默剔除（stderr 告警）
# ============================================================
def test_obs01_exception_rows_other_report_type_warn(tmp_path, capsys):
    root = str(tmp_path / "mkt")
    rows = [
        # 负滞后异常行，但口径为 report_type='2'（请求默认 '1'）→ 被过滤且告警
        {
            "ts_code": "999999.SZ",
            "ann_date": "20240110",
            "end_date": "20240630",
            "report_type": "2",
            "update_flag": "0",
            "total_revenue": 1.0,
        },
        # 正常 '1' 口径行（应返回）
        {
            "ts_code": "999999.SZ",
            "ann_date": "20250120",
            "end_date": "20241231",
            "report_type": "1",
            "update_flag": "0",
            "total_revenue": 3.0,
        },
    ]
    _write_year(root, "income", 2023, [], THREE_SCHEMA)
    _write_year(root, "income", 2024, rows, THREE_SCHEMA)
    _write_year(root, "income", 2025, [], THREE_SCHEMA)
    _write_cal(root)
    capsys.readouterr()

    dfx = reader.read_financial_pit(
        "income",
        "999999.SZ",
        "20250131",
        fields=["total_revenue"],
        include_exceptions=True,
        root=root,
    )
    err = capsys.readouterr().err
    assert "report_type=1" in err
    assert "1 行" in err
    assert "不静默剔除" in err
    assert "999999.SZ" in err
    assert "20240630" in err
    assert "'2'" in err
    # 被过滤的 '2' 口径异常行不得进入返回集
    assert dfx["end_date"].astype(str).tolist() == ["20241231"]


def test_obs01_exception_row_same_report_type_no_warn(tmp_path, capsys):
    root = str(tmp_path / "mkt")
    rows = [
        {
            "ts_code": "999999.SZ",
            "ann_date": "20240110",
            "end_date": "20240630",
            "report_type": "1",
            "update_flag": "0",
            "total_revenue": 1.0,
        },
        {
            "ts_code": "999999.SZ",
            "ann_date": "20250120",
            "end_date": "20241231",
            "report_type": "1",
            "update_flag": "0",
            "total_revenue": 3.0,
        },
    ]
    _write_year(root, "income", 2023, [], THREE_SCHEMA)
    _write_year(root, "income", 2024, rows, THREE_SCHEMA)
    _write_year(root, "income", 2025, [], THREE_SCHEMA)
    _write_cal(root)
    capsys.readouterr()

    dfx = reader.read_financial_pit(
        "income",
        "999999.SZ",
        "20250131",
        fields=["total_revenue"],
        include_exceptions=True,
        root=root,
    )
    err = capsys.readouterr().err
    assert "不静默剔除" not in err
    assert "report_type" not in err
    assert set(dfx["end_date"].astype(str)) == {"20240630", "20241231"}
    neg = dfx[dfx["end_date"] == "20240630"].iloc[0]
    assert bool(neg["pit_ok"]) is False
