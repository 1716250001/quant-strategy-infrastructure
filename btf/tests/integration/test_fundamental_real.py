# -*- coding: utf-8 -*-
"""L4 集成（主库依赖）：REQ-20261216-01 btf 侧真实只读锚点。

只读 `MARKET_DATA_DIR`；主库缺文件时 skip（`requires_mainlib`）。
与 `代码/tests/test_pit_conformance.py` CF3–CF7 的 btf 侧断言同源。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from btf.config.paths import MARKET_DATA_DIR
from btf.data.daily_basic import DailyBasicLoader
from btf.data.fundamentals_pit import FundamentalPitLoader
from btf.data.industry import IndustryLoader
from btf.domain.types import TradingDate

pytestmark = [pytest.mark.l4]

ROOT = Path(MARKET_DATA_DIR)
requires_mainlib = pytest.mark.skipif(
    not (ROOT / "daily").is_dir()
    or not (ROOT / "income").is_dir()
    or not (ROOT / "index_member_hist").is_dir(),
    reason=f"主库不可用: {ROOT}",
)


@requires_mainlib
def test_fundamental_real_boundary():
    loader = FundamentalPitLoader(root=ROOT)
    for end in ("20260320", "20260321"):
        pts = loader("000001.SZ", ["revenue"], end)
        assert all(p.end_date.to_ymd() != "20251231" for p in pts)
    pts = loader("000001.SZ", ["revenue"], "20260323")
    by_end = {p.end_date.to_ymd(): p for p in pts}
    ann = by_end["20251231"]
    assert ann.available_at == "20260323"
    assert ann.values["revenue"] == pytest.approx(131_442_000_000.0)
    assert by_end["20241231"].values["revenue"] == pytest.approx(146_695_000_000.0)

    roe_pts = loader("000001.SZ", ["roe_yearly"], "20260323")
    roe = {p.end_date.to_ymd(): p for p in roe_pts}
    assert roe["20251231"].available_at == "20260323"
    assert roe["20251231"].values["roe_yearly"] == pytest.approx(8.1514)

    # 跨表合并 + revenue_yoy 抽样（与 fina_indicator.or_yoy=-10.3978 仅披露对照）
    both = loader("000001.SZ", ["revenue", "roe_yearly"], "20260430")
    mb = {p.end_date.to_ymd(): p for p in both}
    rev25 = mb["20251231"].values["revenue"]
    rev24 = mb["20241231"].values["revenue"]
    yoy = (rev25 - rev24) / abs(rev24) * 100.0
    assert yoy == pytest.approx(-10.3977640683, abs=1e-9)


@requires_mainlib
def test_daily_basic_real_boundary():
    loader = DailyBasicLoader(root=ROOT)
    dates, pe_vals = loader("000001.SZ", "pe_ttm")
    idx = {d.to_ymd(): i for i, d in enumerate(dates)}["20261216"]
    assert pe_vals[idx] == pytest.approx(5.2889)
    _, pb_vals = loader("000001.SZ", "pb")
    assert pb_vals[idx] == pytest.approx(0.4824)
    _, mv_vals = loader("000001.SZ", "total_mv")
    assert mv_vals[idx] == pytest.approx(229_960_130_646.0, rel=1e-9)
    _, tr_vals = loader("000001.SZ", "turnover_rate")
    assert tr_vals[idx] == pytest.approx(0.5891)
    # 缺值保留行位：000002.SZ 2026 年 pe_ttm 全空，但行位（与 pb）仍在
    d2, v2 = loader("000002.SZ", "pe_ttm")
    idx2 = {d.to_ymd(): i for i, d in enumerate(d2)}["20261216"]
    assert v2[idx2] is None
    d2b, v2b = loader("000002.SZ", "pb")
    assert d2b == d2 and v2b[idx2] is not None
    assert loader("510300.SH", "pe_ttm") == ((), ())


@requires_mainlib
def test_industry_real_boundary():
    loader = IndustryLoader(root=ROOT)
    assert loader("000001.SZ", TradingDate.from_ymd("20140220")) is None
    assert loader("000001.SZ", TradingDate.from_ymd("20140221")) == "银行"
    assert loader("000005.SZ", TradingDate.from_ymd("20100630")) == "房地产"
    assert loader("000005.SZ", TradingDate.from_ymd("20180629")) == "公用事业"
    assert loader("000005.SZ", TradingDate.from_ymd("20220630")) == "环保"
    assert loader("000005.SZ", TradingDate.from_ymd("20240425")) is None
    assert loader("000059.SZ", TradingDate.from_ymd("20201231")) == "化工"
    assert loader("000059.SZ", TradingDate.from_ymd("20220104")) == "石油石化"
    assert loader("920185.BJ", TradingDate.from_ymd("20260630")) is None
    assert loader.overlap_resolved_count == 3  # 000005 两次 + 000059 一次
