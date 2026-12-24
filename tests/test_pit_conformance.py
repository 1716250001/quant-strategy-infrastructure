# -*- coding: utf-8 -*-
"""REQ-20261216-01 CF1-CF7 + REQ-20261217-02 CF8：btf loader 与 common.reader 跨实现对拍。

离线用例（CF1/CF2）无 IO；真实只读用例（CF3-CF8）标 @pytest.mark.slow。
不写 D:\\全量数据，不写真实 数据\\factor_value。
"""

import sys
from pathlib import Path

import pandas as pd
import pytest

import config
from common import factor_value as fv
from common import reader

_BTF_ROOT = str(Path(__file__).resolve().parents[1] / "btf")
if _BTF_ROOT not in sys.path:
    sys.path.insert(0, _BTF_ROOT)

from btf.data import daily_basic as btf_db  # noqa: E402
from btf.data import fundamentals_pit as btf_fp  # noqa: E402
from btf.data import industry as btf_ind  # noqa: E402
from btf.data import margin as btf_mg  # noqa: E402
from btf.data import moneyflow as btf_mf  # noqa: E402
from btf.data.tables_meta import DAILY_BASIC as BTF_DAILY_BASIC  # noqa: E402
from btf.data.tables_meta import MARGIN as BTF_MARGIN  # noqa: E402
from btf.data.tables_meta import MONEYFLOW as BTF_MONEYFLOW  # noqa: E402
from btf.domain.types import TradingDate as BtfTradingDate  # noqa: E402

INCOME_EXPECTED_FIELDS = {
    "revenue",
    "total_revenue",
    "operate_profit",
    "total_profit",
    "n_income",
    "n_income_attr_p",
    "ebit",
    "ebitda",
}
FINA_EXPECTED_FIELDS = {
    "roe",
    "roe_yearly",
    "roe_waa",
    "roe_dt",
    "bps",
    "or_yoy",
    "tr_yoy",
    "netprofit_yoy",
    "debt_to_assets",
}


# ============================================================
# CF1 / CF2：离线常量对拍
# ============================================================
def test_cf1_negative_lag_constants_bidirectional():
    cfg_set = {
        (e["table"], e["ts_code"], e["end_date"], e["ann_date"])
        for e in config.NEGATIVE_LAG_EXCEPTIONS
    }
    assert len(cfg_set) == 3
    assert btf_fp.KNOWN_NEGATIVE_LAG_EXCEPTIONS == cfg_set


def test_cf2_constants_and_unit_conversion():
    assert set(btf_fp.FUNDAMENTAL_FIELDS.values()) <= {"income", "fina_indicator"}
    for field, table in btf_fp.FUNDAMENTAL_FIELDS.items():
        if table == "income":
            assert field in INCOME_EXPECTED_FIELDS, field
        else:
            assert field in FINA_EXPECTED_FIELDS, field
    assert btf_db.DAILY_BASIC_FIELDS == config.DAILY_BASIC_PIT_FIELDS
    assert btf_ind.INDUSTRY_PIT_LEVEL == config.INDUSTRY_PIT_LEVEL
    assert btf_ind.INDUSTRY_PIT_SWITCH_DATE == config.INDUSTRY_PIT_SWITCH_DATE
    assert btf_ind.INDUSTRY_PIT_SW2014_OUT_MAX == config.INDUSTRY_PIT_SW2014_OUT_MAX
    conversions = {c.field: c.factor for c in BTF_DAILY_BASIC.conversions}
    assert conversions.get("total_mv") == 10000.0
    assert btf_db.UNIT_FACTORS == conversions
    assert config.DAILY_BASIC_TOTAL_MV_FACTOR == 10000.0
    # REQ-20261217-02：dv_ttm 已在两侧白名单（且无换算 = ×1.0）
    assert "dv_ttm" in config.DAILY_BASIC_PIT_FIELDS
    assert btf_db.UNIT_FACTORS.get("dv_ttm", 1.0) == 1.0
    # REQ-20261222-01（W1）：turnover_rate_f 已在两侧白名单（且无换算 = ×1.0）
    assert "turnover_rate_f" in config.DAILY_BASIC_PIT_FIELDS
    assert btf_db.UNIT_FACTORS.get("turnover_rate_f", 1.0) == 1.0
    assert "turnover_rate_f" not in conversions
    # REQ-20261223-05（U3-E）：circ_mv 两侧白名单（7 元组同序）+ 换算 ×10000
    assert config.DAILY_BASIC_PIT_FIELDS == (
        "pe_ttm",
        "pb",
        "total_mv",
        "turnover_rate",
        "turnover_rate_f",
        "dv_ttm",
        "circ_mv",
    )
    assert "circ_mv" in btf_db.DAILY_BASIC_FIELDS
    assert btf_db.UNIT_FACTORS.get("circ_mv") == 10000.0
    assert conversions.get("circ_mv") == 10000.0
    # REQ-20261223-05（U3-E）：margin_detail 两侧白名单 / 起点 / 分区起点 / 无换算
    assert btf_mg.MARGIN_FIELDS == config.MARGIN_PIT_FIELDS
    assert len(config.MARGIN_PIT_FIELDS) == 8
    assert BTF_MARGIN.start == config.MARGIN_START_DATE
    assert config.MARGIN_START_DATE == "20120104"
    assert config.MARGIN_PARTITION_START == 2012
    mg_conv = {c.field: c.factor for c in BTF_MARGIN.conversions}
    assert mg_conv == {}
    assert btf_mg.UNIT_FACTORS == mg_conv
    # REQ-20261217-02：moneyflow 两侧白名单 / 起点 / 换算 双源对拍
    assert btf_mf.MONEYFLOW_FIELDS == config.MONEYFLOW_PIT_FIELDS
    assert BTF_MONEYFLOW.start == config.MONEYFLOW_START_DATE
    assert config.MONEYFLOW_START_DATE == "20080102"
    assert config.MONEYFLOW_PARTITION_START == 2008
    mf_conv = {c.field: c.factor for c in BTF_MONEYFLOW.conversions}
    assert set(mf_conv) == set(config.MONEYFLOW_PIT_FIELDS)
    assert btf_mf.UNIT_FACTORS == mf_conv
    for f in config.MONEYFLOW_PIT_FIELDS:
        expect = (
            config.MONEYFLOW_VOL_FACTOR if f.endswith("_vol") else config.MONEYFLOW_AMOUNT_FACTOR
        )
        assert mf_conv[f] == expect, f
    assert config.MONEYFLOW_VOL_FACTOR == 100.0
    assert config.MONEYFLOW_AMOUNT_FACTOR == 10000.0
    # OBS-20261217-03：REVENUE_YOY_* 单源（common.factor_value == config.tables）
    assert fv.REVENUE_YOY_FACTOR_NAME == config.REVENUE_YOY_FACTOR_NAME
    assert fv.REVENUE_YOY_FACTOR_VERSION_DEFAULT == config.REVENUE_YOY_FACTOR_VERSION_DEFAULT
    assert fv.REVENUE_YOY_SOURCE_FIELD == config.REVENUE_YOY_SOURCE_FIELD
    assert fv.REVENUE_YOY_FACTOR_VERSION_RE.match(config.REVENUE_YOY_FACTOR_VERSION_DEFAULT)
    assert not fv.REVENUE_YOY_FACTOR_VERSION_RE.match("revenue_yoy.v1x")
    # REQ-20261221-01（U13）：factor_value 通用契约 registry 双源对拍
    assert config.AVAILABLE_AT_RULES == ("ann_date+1_trading_day", "trade_date_eod")
    assert config.AVAILABLE_AT_RULE == config.AVAILABLE_AT_RULES[0]
    assert config.FACTOR_NAME_PATTERN == r"^[a-z][a-z0-9_]*$"
    assert config.FACTOR_VERSION_TEMPLATE == r"^{factor_name}\.v\d+$"
    assert fv.FACTOR_REGISTRY == config.FACTOR_REGISTRY
    assert fv.AVAILABLE_AT_RULES == config.AVAILABLE_AT_RULES
    assert set(config.FACTOR_REGISTRY) == {fv.ROE_FACTOR_NAME, fv.REVENUE_YOY_FACTOR_NAME}
    roe_entry = config.FACTOR_REGISTRY[fv.ROE_FACTOR_NAME]
    assert roe_entry["default_version"] == fv.ROE_FACTOR_VERSION_DEFAULT
    assert roe_entry["available_at_rule"] == config.AVAILABLE_AT_RULE
    assert roe_entry["source_tables"] == ("fina_indicator",)
    rev_entry = config.FACTOR_REGISTRY[fv.REVENUE_YOY_FACTOR_NAME]
    assert rev_entry["default_version"] == fv.REVENUE_YOY_FACTOR_VERSION_DEFAULT
    assert rev_entry["available_at_rule"] == config.AVAILABLE_AT_RULE
    assert rev_entry["source_tables"] == ("income",)
    for name, entry in config.FACTOR_REGISTRY.items():
        assert entry["default_version"].startswith(f"{name}.v")
        assert entry["available_at_rule"] in config.AVAILABLE_AT_RULES
        assert set(entry["source_tables"]) <= set(config.REVISION_POLICY)
    # REQ-20261221-01：REVISION_POLICY 扩 4 表（既有 4 条零改动）
    assert config.REVISION_POLICY["daily_basic"] == "single_snapshot_latest_only"
    assert config.REVISION_POLICY["moneyflow"] == "single_snapshot_latest_only"
    assert config.REVISION_POLICY["forecast"] == "multi_version_by_update_flag_latest_by_ann_date"
    assert config.REVISION_POLICY["express"] == "multi_version_by_update_flag_latest_by_ann_date"


# ============================================================
# CF3：四界点财务 PIT 对拍
# ============================================================
@pytest.mark.slow
def test_cf3_fundamental_loader_matches_common_reader():
    root = config.MARKET_DATA_DIR
    loader = btf_fp.FundamentalPitLoader(root=Path(root))
    lookback = (2026 - config.FINANCIAL_PIT_PARTITION_START["income"] + 1) * 12
    for end in ("20260320", "20260321", "20260323", "20260430"):
        pts = loader("000001.SZ", ["revenue"], end)
        btf_map = {
            p.end_date.to_ymd(): (
                p.available_at,
                None if p.values["revenue"] is None else float(p.values["revenue"]),
            )
            for p in pts
        }
        df = reader.read_financial_pit(
            "income",
            "000001.SZ",
            end,
            fields=["revenue"],
            lookback_months=lookback,
            root=root,
        )
        common_map = {
            str(r["end_date"]): (
                str(r["available_at"]),
                None if pd.isna(r["revenue"]) else float(r["revenue"]),
            )
            for _, r in df.iterrows()
        }
        assert btf_map == common_map, f"income mismatch @ {end}"
        # fina_indicator
        fpts = loader("000001.SZ", ["roe_yearly"], end)
        fbtf = {
            p.end_date.to_ymd(): (
                p.available_at,
                None if p.values["roe_yearly"] is None else float(p.values["roe_yearly"]),
            )
            for p in fpts
        }
        fdf = reader.read_financial_pit(
            "fina_indicator",
            "000001.SZ",
            end,
            fields=["roe_yearly"],
            lookback_months=lookback,
            root=root,
        )
        fcommon = {
            str(r["end_date"]): (
                str(r["available_at"]),
                None if pd.isna(r["roe_yearly"]) else float(r["roe_yearly"]),
            )
            for _, r in fdf.iterrows()
        }
        assert fbtf == fcommon, f"fina_indicator mismatch @ {end}"
        # 2025 年报可见性边界
        if end in ("20260320", "20260321"):
            assert "20251231" not in btf_map
            assert "20251231" not in fbtf
        else:
            assert btf_map["20251231"][0] == "20260323"
            assert fbtf["20251231"][0] == "20260323"


# ============================================================
# CF4：3 行负滞后
# ============================================================
@pytest.mark.slow
def test_cf4_real_negative_lag_rows():
    loader = btf_fp.FundamentalPitLoader(root=Path(config.MARKET_DATA_DIR))
    pts = loader("920185.BJ", ["revenue"], "20231231")
    by_end = {p.end_date.to_ymd(): p for p in pts}
    # 已登记负滞后行（ann_date=20120119）被排除；正常行（20121219）仍可见
    assert "20120930" in by_end
    assert by_end["20120930"].available_at == "20121220"
    assert by_end["20120930"].values["revenue"] == pytest.approx(558_529_700.0)

    fpts = loader("603400.SH", ["roe_yearly"], "20261231")
    assert all(p.end_date.to_ymd() != "20260630" for p in fpts)


# ============================================================
# CF5：revenue_yoy 抽样对拍 + 真实产物（缺失 skip 待 M3）
# ============================================================
@pytest.mark.slow
def test_cf5_real_revenue_yoy_sampling_and_product():
    root = config.MARKET_DATA_DIR
    loader = btf_fp.FundamentalPitLoader(root=Path(root))
    pts = loader("000001.SZ", ["revenue"], "20260430")
    by_end = {p.end_date.to_ymd(): p for p in pts}
    rev25 = float(by_end["20251231"].values["revenue"])
    rev24 = float(by_end["20241231"].values["revenue"])
    yoy = (rev25 - rev24) / abs(rev24) * 100.0
    assert yoy == pytest.approx(-10.3977640683, abs=1e-9)

    or_df = reader.read_financial_pit(
        "fina_indicator", "000001.SZ", "20260430", fields=["or_yoy"], root=root
    )
    or_row = or_df[or_df["end_date"] == "20251231"].iloc[0]
    assert abs(float(or_row["or_yoy"]) - yoy) <= 0.0001  # 仅披露对照，不混用

    prod = (
        Path(config.FACTOR_VALUE_DIR) / "factor_name=revenue_yoy" / "factor_version=revenue_yoy.v1"
    )
    if not (prod / "_manifest.json").exists():
        pytest.skip("真实 revenue_yoy.v1 产物缺失（待 M3 总控落盘）")
    df = fv.load_factor_value(
        "revenue_yoy",
        "revenue_yoy.v1",
        "20260323",
        symbols=["000001.SZ"],
        latest_per_sym=False,
    )
    row25 = df[df["value_dt"] == "20251231"].iloc[0]
    assert float(row25["value"]) == yoy  # 逐位相等
    assert str(row25["available_at"]) == "20260323"


# ============================================================
# CF6：行业 btf loader vs common.reader
# ============================================================
@pytest.mark.slow
def test_cf6_industry_loader_matches_reader():
    root = config.MARKET_DATA_DIR
    loader = btf_ind.IndustryLoader(root=Path(root))
    cases = (
        ("000001.SZ", "20140220"),
        ("000001.SZ", "20140221"),
        ("000005.SZ", "20100630"),
        ("000005.SZ", "20180629"),
        ("000005.SZ", "20220630"),
        ("000005.SZ", "20240425"),
        ("000059.SZ", "20201231"),
        ("000059.SZ", "20220104"),
    )
    for sym, end in cases:
        match = reader.read_industry_pit(sym, end, root=root)
        name = loader(sym, BtfTradingDate.from_ymd(end))
        if match is None:
            assert name is None, (sym, end)
        else:
            assert name == match.industry_name, (sym, end)


# ============================================================
# CF7：daily_basic btf loader vs common.reader
# ============================================================
@pytest.mark.slow
def test_cf7_daily_basic_loader_matches_reader():
    root = config.MARKET_DATA_DIR
    loader = btf_db.DailyBasicLoader(root=Path(root))
    fields = ["pe_ttm", "pb", "total_mv", "turnover_rate", "turnover_rate_f", "dv_ttm"]
    df = reader.read_daily_basic_pit("000001.SZ", "20261216", fields=fields, root=root)
    last = df.iloc[-1]
    assert str(last["trade_date"]) == "20261216"
    # REQ-20261222-01：turnover_rate_f 真实锚点（自由流通换手率百分数原值）
    assert float(last["turnover_rate_f"]) == pytest.approx(1.401)
    for field in fields:
        dates, values = loader("000001.SZ", field)
        idx = {d.to_ymd(): i for i, d in enumerate(dates)}["20261216"]
        assert values[idx] == pytest.approx(float(last[field]), rel=1e-12)

    # ETF：btf (( ), ()) vs common 空 DataFrame
    assert loader("510300.SH", "pe_ttm") == ((), ())
    df_etf = reader.read_daily_basic_pit("510300.SH", "20261216", fields=fields, root=root)
    assert df_etf.empty

    # pe_ttm 空值点两侧均 None/NaN（行位保留）：000002.SZ @20261216
    df2 = reader.read_daily_basic_pit("000002.SZ", "20261216", fields=["pe_ttm", "pb"], root=root)
    rows = df2[df2["trade_date"] == "20261216"]
    assert len(rows) == 1
    assert pd.isna(rows.iloc[0]["pe_ttm"])
    assert pd.notna(rows.iloc[0]["pb"])
    d2, v2 = loader("000002.SZ", "pe_ttm")
    i2 = {d.to_ymd(): i for i, d in enumerate(d2)}["20261216"]
    assert v2[i2] is None

    # REQ-20261222-01：turnover_rate_f 缺值点两侧均 None/NaN（行位保留）：
    # 000001.SZ @20260831/@20260904
    d_trf, v_trf = loader("000001.SZ", "turnover_rate_f")
    idx_trf = {d.to_ymd(): i for i, d in enumerate(d_trf)}
    df_trf = reader.read_daily_basic_pit(
        "000001.SZ", "20261216", fields=["turnover_rate_f"], root=root
    )
    for miss in ("20260831", "20260904"):
        assert v_trf[idx_trf[miss]] is None
        rows_m = df_trf[df_trf["trade_date"] == miss]
        assert len(rows_m) == 1
        assert pd.isna(rows_m.iloc[0]["turnover_rate_f"])

    # turnover_rate_f 全序列（截至 20261216）dates 相等 + 值逐点 parity（None↔NaN）
    upto = [i for i, d in enumerate(d_trf) if d.to_ymd() <= "20261216"]
    assert [d_trf[i].to_ymd() for i in upto] == [str(x) for x in df_trf["trade_date"]]
    for i, rv in zip(upto, df_trf["turnover_rate_f"], strict=True):
        if pd.isna(rv):
            assert v_trf[i] is None
        else:
            assert v_trf[i] == pytest.approx(float(rv), rel=1e-12)


# ============================================================
# CF8（REQ-20261217-02）：moneyflow btf loader vs common.reader
# ============================================================
@pytest.mark.slow
def test_cf8_moneyflow_loader_matches_reader():
    root = config.MARKET_DATA_DIR
    loader = btf_mf.MoneyflowLoader(root=Path(root))
    # 动态 as_of = loader 序列最后日期（REQ-20261223-05 CF8；不硬编码最大日期）
    dates_ref, _ = loader("000001.SZ", "net_mf_amount")
    assert dates_ref
    as_of = dates_ref[-1].to_ymd()
    fields = ["buy_sm_vol", "buy_sm_amount", "net_mf_vol", "net_mf_amount"]
    df = reader.read_moneyflow_pit("000001.SZ", as_of, fields=fields, root=root)
    last = df.iloc[-1]
    assert str(last["trade_date"]) == as_of
    for field in fields:
        dates, values = loader("000001.SZ", field)
        idx = {d.to_ymd(): i for i, d in enumerate(dates)}[as_of]
        assert values[idx] == pytest.approx(float(last[field]), rel=1e-12)

    # 全序列逐点对拍（日期 + 值；NaN 两侧 None）：000001.SZ net_mf_amount
    dates, values = loader("000001.SZ", "net_mf_amount")
    full = reader.read_moneyflow_pit("000001.SZ", as_of, fields=["net_mf_amount"], root=root)
    assert [d.to_ymd() for d in dates] == [str(x) for x in full["trade_date"]]
    for v, rv in zip(values, full["net_mf_amount"], strict=True):
        if pd.isna(rv):
            assert v is None
        else:
            assert v == pytest.approx(float(rv), rel=1e-12)

    # ETF：btf ((), ()) vs common 空 DataFrame
    assert loader("510300.SH", "net_mf_amount") == ((), ())
    assert reader.read_moneyflow_pit("510300.SH", as_of, fields=["net_mf_amount"], root=root).empty

    # 缺值点两侧均 None/NaN（行位保留）：600774.SH @20100104 net_mf_amount
    d3, v3 = loader("600774.SH", "net_mf_amount")
    i3 = {d.to_ymd(): i for i, d in enumerate(d3)}["20100104"]
    assert v3[i3] is None
    df3 = reader.read_moneyflow_pit("600774.SH", "20100131", fields=["net_mf_amount"], root=root)
    rows3 = df3[df3["trade_date"] == "20100104"]
    assert len(rows3) == 1
    assert pd.isna(rows3.iloc[0]["net_mf_amount"])


# ============================================================
# CF9（REQ-20261223-05）：margin_detail btf loader vs common.reader
# ============================================================
@pytest.mark.slow
def test_cf9_margin_loader_matches_reader():
    root = config.MARKET_DATA_DIR
    loader = btf_mg.MarginLoader(root=Path(root))
    fields = list(config.MARGIN_PIT_FIELDS)
    # 动态 as_of = loader 序列最后日期（不硬编码最大日期）
    dates_ref, _ = loader("000001.SZ", "rqye")
    assert dates_ref
    as_of = dates_ref[-1].to_ymd()
    df = reader.read_margin_pit("000001.SZ", as_of, fields=fields, root=root)
    assert [d.to_ymd() for d in dates_ref] == [str(x) for x in df["trade_date"]]
    assert str(df.iloc[-1]["trade_date"]) == as_of
    for field in fields:
        dates, values = loader("000001.SZ", field)
        assert [d.to_ymd() for d in dates] == [d.to_ymd() for d in dates_ref]
        for v, rv in zip(values, df[field], strict=True):
            if pd.isna(rv):
                assert v is None
            else:
                assert v == pytest.approx(float(rv), rel=1e-12)
    # 锚点 20261222（如落在序列内）：rqye / rzye 原值
    idx = {d.to_ymd(): i for i, d in enumerate(dates_ref)}
    if "20261222" in idx:
        _, v_rq = loader("000001.SZ", "rqye")
        _, v_rz = loader("000001.SZ", "rzye")
        i22 = idx["20261222"]
        assert v_rq[i22] == pytest.approx(229_346_009.0)
        assert v_rz[i22] == pytest.approx(4_199_992_899.0)

    # ETF：510050.SH 两侧非空且一致（最后日期逐字段对拍）
    for field in fields:
        d_etf, v_etf = loader("510050.SH", field)
        assert d_etf
        last_day = d_etf[-1].to_ymd()
        df_etf = reader.read_margin_pit("510050.SH", last_day, fields=[field], root=root)
        assert str(df_etf.iloc[-1]["trade_date"]) == last_day
        if pd.isna(df_etf.iloc[-1][field]):
            assert v_etf[-1] is None
        else:
            assert v_etf[-1] == pytest.approx(float(df_etf.iloc[-1][field]), rel=1e-12)

    # 无该 symbol：两侧均空
    assert loader("000000.SZ", "rqye") == ((), ())
    assert reader.read_margin_pit("000000.SZ", as_of, fields=["rqye"], root=root).empty
