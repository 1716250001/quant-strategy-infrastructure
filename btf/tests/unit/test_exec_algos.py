# -*- coding: utf-8 -*-
"""L1 单测：执行算法首期 TWAP/POV + 默认 next_open 零回归（**REQ-20261218-02 D4 / B5-1**）。

覆盖（03 §3.5 B5-1 / §五.2 T5）：
    - 时间片网格：`SESSION_BUCKETS` 常量、N=1..8 等时切分、跨午休（11:30–13:00）
      不落片、集合竞价（09:15–09:25 / 14:57–15:00）排除、N=4 == 常量；
    - TWAP：跨片切分、默认 N=4/可配 1–8、末片余量归并、整手向下、末片不足一手
      并入前片并披露（`twap_stats["tail_merged"]`）、涨跌停/停牌/整手/VPP/卖单
      语义沿用 `_check`、T+1 多片卖出、切片费用现金缩量（现金守恒）；
    - POV：`pov = min(qty, floor_lot(vol×rate))`、rate 缺省 0.10、硬上限 0.30
      （>0.30 → `AlgoConfigError`/装配期 `ConfigError`）、cap 不足一手 → 拒
      `VOLUME_CAP`、触发记录 `pov_stats`、与 VPP 取更严 `min(rate, vpp)` 并披露；
    - 默认 `next_open` 零回归：单笔成交、新增 TCA 字段值、不切片、无 VPP 约束、
      显式 `next_open` 与缺省构造逐位一致；
    - runtime 装配：`execution.algo` 缺省写入 `config_effective`、twap/pov 跑通
      并落 `fills.jsonl`、TCA 章节仅 algo 非默认注入、非法参数装配期 ConfigError。
"""

from __future__ import annotations

import json

import pytest
from btf import registry
from btf.domain.contracts import CONTRACT_VERSION
from btf.domain.orders import Order, OrderSide, OrderType, RejectCode
from btf.domain.types import AssetClass, Instrument
from btf.execution.algos import (
    AUCTION_WINDOWS,
    CONTINUOUS_SESSIONS,
    LUNCH_BREAK,
    POV_RATE_DEFAULT,
    POV_RATE_HARD_CAP,
    SESSION_BUCKETS,
    AlgoConfigError,
    pov_day_cap,
    pov_effective_rate,
    session_slices,
    split_qty,
    twap_plan,
    validate_algo,
)
from btf.execution.cost import FlatRateCostModel, ZeroCostModel
from btf.execution.handler import NextOpenHandler
from btf.portfolio.portfolio import Portfolio, Position

from tests.fixtures.scenarios import D1, make_bar, make_state

pytestmark = [pytest.mark.l1]

SYM = "000001.SZ"
FEED_NAME = "exec_algos_feed"


def _order(side: OrderSide = OrderSide.BUY, qty: int = 1000, oid: str = "O1", day=D1) -> Order:
    return Order(
        order_id=oid,
        symbol=SYM,
        side=side,
        order_type=OrderType.MARKET,
        qty=qty,
        limit_price=None,
        created_at=day,
    )


def _inst():
    return {SYM: Instrument(symbol=SYM, asset_class=AssetClass.STOCK, board="main", lot_size=100)}


def _data(volume: float = 1_000_000.0, open_px: float = 10.0):
    return {SYM: make_bar(SYM, D1, open_px, open_px, open_px, open_px, open_px, vol=volume)}


def _states(
    pre: float = 10.0,
    *,
    suspended: bool = False,
    delisted: bool = False,
):
    return {SYM: make_state(SYM, D1, pre=pre, suspended=suspended, delisted=delisted)}


def _pf(cash: float = 10_000_000.0) -> Portfolio:
    return Portfolio(cash=cash)


def _pf_with_stock(qty: int = 1000) -> Portfolio:
    pos = Position(symbol=SYM)
    pos.buy(10.0, qty, 0.0)
    pos.available_qty = qty
    return Portfolio(cash=0.0, positions={SYM: pos})


def _run(handler: NextOpenHandler, orders, pf: Portfolio, data=None, states=None):
    return handler.execute(
        orders,
        D1,
        data if data is not None else _data(),
        states if states is not None else _states(),
        pf,
    )


# ═════════════════════════════════════════════════════════════
class TestSessionGrid:
    def test_session_buckets_constant(self):
        assert SESSION_BUCKETS == (
            ("09:30", "10:30"),
            ("10:30", "11:30"),
            ("13:00", "14:00"),
            ("14:00", "15:00"),
        )

    def test_n4_equals_session_buckets(self):
        grid = session_slices(4)
        assert tuple((s, e) for (_label, s, e) in grid) == SESSION_BUCKETS
        assert tuple(label for (label, _s, _e) in grid) == (
            "09:30-10:30",
            "10:30-11:30",
            "13:00-14:00",
            "14:00-15:00",
        )

    @pytest.mark.parametrize("n", list(range(1, 9)))
    def test_slices_never_in_lunch_or_auction(self, n):
        grid = session_slices(n)
        assert len(grid) == n

        def mins(hhmm: str) -> int:
            h, m = hhmm.split(":")
            return int(h) * 60 + int(m)

        lunch_lo, lunch_hi = mins(LUNCH_BREAK[0]), mins(LUNCH_BREAK[1])
        auc = [(mins(s), mins(e)) for s, e in AUCTION_WINDOWS]
        for label, s, e in grid:
            assert label == f"{s}-{e}"
            st, en = mins(s), mins(e)
            assert en > st
            # 起点不早于 09:30（不落 09:15–09:25 开盘集合竞价）
            assert st >= mins("09:30")
            # 切片内部不落午休（N=1 全日单片仅以 09:30-15:00 标签跨两段，实际只覆盖连续竞价）
            if n > 1:
                assert not (st < lunch_hi and en > lunch_lo), (n, s, e)
            # 切片起/止边界不落 14:57–15:00 收盘集合竞价内部（15:00 为日终端点）
            for a0, a1 in auc:
                assert not (a0 < st < a1), (n, s)
                assert not (a0 < en < a1), (n, e)
            # 边界必须落在 5 分钟整点（仅连续竞价网格点）
            assert st % 5 == 0 and en % 5 == 0

    def test_cross_lunch_morning_and_afternoon(self):
        grid2 = session_slices(2)
        assert tuple((s, e) for (_l, s, e) in grid2) == (
            ("09:30", "11:30"),
            ("13:00", "15:00"),
        )
        grid8 = session_slices(8)
        assert len(grid8) == 8
        assert grid8[0][:3] == ("09:30-10:00", "09:30", "10:00")
        assert grid8[4][:3] == ("13:00-13:30", "13:00", "13:30")
        assert grid8[-1][:3] == ("14:30-15:00", "14:30", "15:00")

    def test_continuous_sessions_cover_two_halves(self):
        assert CONTINUOUS_SESSIONS == (("09:30", "11:30"), ("13:00", "15:00"))

    @pytest.mark.parametrize("bad", [0, 9, -1, 2.5, True, "4"])
    def test_invalid_n_rejected(self, bad):
        with pytest.raises(AlgoConfigError):
            session_slices(bad)  # type: ignore[arg-type]


class TestSplitQty:
    def test_twap_default_remainder_to_last(self):
        assert split_qty(1000, 4, 100) == ([200, 200, 200, 400], False)
        assert split_qty(500, 4, 100) == ([100, 100, 100, 200], False)
        assert split_qty(800, 4, 100) == ([200, 200, 200, 200], False)

    def test_floor_lot_per_slice(self):
        alloc, merged = split_qty(810, 4, 100)
        assert alloc == [200, 200, 200, 210] and merged is False
        assert sum(alloc) == 810

    def test_below_n_lots_merges_to_single(self):
        alloc, merged = split_qty(300, 4, 100)
        assert alloc == [300] and merged is True
        alloc2, merged2 = split_qty(50, 4, 100)
        assert alloc2 == [50] and merged2 is True

    def test_sell_integer_shares(self):
        alloc, merged = split_qty(350, 4, 1)
        assert alloc == [87, 87, 87, 89] and merged is False
        assert sum(alloc) == 350

    def test_non_positive_or_single_slice(self):
        assert split_qty(0, 4, 100) == ([], False)
        assert split_qty(1000, 1, 100) == ([1000], False)

    def test_twap_plan_labels(self):
        pairs, merged = twap_plan(1000, 4, 100)
        assert pairs == [
            ("09:30-10:30", 200),
            ("10:30-11:30", 200),
            ("13:00-14:00", 200),
            ("14:00-15:00", 400),
        ]
        assert merged is False
        single, merged2 = twap_plan(300, 4, 100)
        assert single == [("14:00-15:00", 300)] and merged2 is True


class TestAlgoValidation:
    def test_defaults(self):
        assert validate_algo("next_open", None) == {}
        assert validate_algo("next_open", {}) == {}
        assert validate_algo("twap", None) == {"n_slices": 4}
        assert validate_algo("pov", None) == {"rate": POV_RATE_DEFAULT}
        assert POV_RATE_DEFAULT == 0.10 and POV_RATE_HARD_CAP == 0.30

    def test_pov_hard_cap_boundary(self):
        assert validate_algo("pov", {"rate": 0.30}) == {"rate": 0.30}
        for bad in (0.3000001, 0.31, 1.0, 0.0, -0.1, "0.1", True):
            with pytest.raises(AlgoConfigError):
                validate_algo("pov", {"rate": bad})

    @pytest.mark.parametrize(
        ("algo", "params"),
        [
            ("vwap", None),
            ("", None),
            (None, None),
            ("next_open", {"n_slices": 4}),
            ("next_open", {"rate": 0.1}),
            ("twap", {"n_slices": 0}),
            ("twap", {"n_slices": 9}),
            ("twap", {"n_slices": "4"}),
            ("twap", {"foo": 1}),
            ("pov", {"rate": 0.1, "foo": 1}),
            ("pov", "not-a-dict"),
            ("twap", [1, 2]),
        ],
    )
    def test_invalid_config_rejected(self, algo, params):
        with pytest.raises(AlgoConfigError):
            validate_algo(algo, params)

    def test_pov_effective_rate_min(self):
        assert pov_effective_rate(0.10, None) == 0.10
        assert pov_effective_rate(0.10, 0.05) == 0.05
        assert pov_effective_rate(0.02, 0.05) == 0.02
        assert pov_day_cap(1_000_000, 0.10, 100, is_buy=True) == 100_000
        assert pov_day_cap(500, 0.10, 100, is_buy=True) == 0  # 50 股 → 不足一手
        assert pov_day_cap(500, 0.10, 100, is_buy=False) == 50


# ═════════════════════════════════════════════════════════════
class TestTwapExecution:
    def test_four_slices_across_session(self):
        pf = _pf()
        h = NextOpenHandler(
            cost_model=ZeroCostModel(),
            instruments=_inst(),
            algo="twap",
            algo_params={"n_slices": 4},
        )
        fills, rejs = _run(h, [_order(qty=1000)], pf)
        assert not rejs and len(fills) == 4
        assert [f.qty for f in fills] == [200, 200, 200, 400]
        assert [f.time_bucket for f in fills] == [
            "09:30-10:30",
            "10:30-11:30",
            "13:00-14:00",
            "14:00-15:00",
        ]
        assert all(f.algo == "twap" for f in fills)
        assert all(f.venue == "N/A" and f.active_passive == "N/A" for f in fills)
        assert all(
            f.price == pytest.approx(10.0) and f.ref_price == pytest.approx(10.0) for f in fills
        )
        assert [f.fill_id for f in fills] == [f"F{i:08d}" for i in range(1, 5)]
        assert [f.requested_qty for f in fills] == [200, 200, 200, 400]
        assert sum(f.qty for f in fills) == 1000
        assert pf.cash == pytest.approx(10_000_000.0 - 10_000.0)
        assert h.twap_stats == {"tail_merged": 0}
        assert h.pov_stats == {"pov_cap_triggered": 0, "pov_capped_qty": 0}

    def test_n2_cross_lunch_only_two_halves(self):
        pf = _pf()
        h = NextOpenHandler(
            cost_model=ZeroCostModel(),
            instruments=_inst(),
            algo="twap",
            algo_params={"n_slices": 2},
        )
        fills, rejs = _run(h, [_order(qty=400)], pf)
        assert not rejs
        assert [(f.time_bucket, f.qty) for f in fills] == [
            ("09:30-11:30", 200),
            ("13:00-15:00", 200),
        ]

    def test_small_order_merges_tail_and_discloses(self):
        """300 股 < 4 手 → 坍缩单片（末片标签），twap_stats.tail_merged 披露。"""
        pf = _pf()
        h = NextOpenHandler(
            cost_model=ZeroCostModel(),
            instruments=_inst(),
            algo="twap",
            algo_params={"n_slices": 4},
        )
        fills, rejs = _run(h, [_order(qty=300)], pf)
        assert not rejs and len(fills) == 1
        assert fills[0].qty == 300 and fills[0].time_bucket == "14:00-15:00"
        assert h.twap_stats["tail_merged"] == 1

    def test_vpp_caps_mother_then_slices(self):
        """TWAP 继承 VPP：母单先受 VPP 5% 限（10_000×0.10=1000），再切片。"""
        pf = _pf()
        h = NextOpenHandler(
            cost_model=ZeroCostModel(),
            instruments=_inst(),
            volume_participation=0.10,
            algo="twap",
            algo_params={"n_slices": 4},
        )
        fills, rejs = _run(h, [_order(qty=5000)], pf, data=_data(volume=10_000.0))
        assert not rejs
        assert sum(f.qty for f in fills) == 1000
        assert [f.qty for f in fills] == [200, 200, 200, 400]
        assert h.vpp_stats == {"partial_fills": 1, "unfilled_qty": 4000}

    def test_limit_up_suspended_lot_reuse_check(self):
        # 涨停买入拒（open=11.0 涨停价 10×1.1）
        data = {SYM: make_bar(SYM, D1, 11.0, 11.0, 11.0, 11.0, 10.0)}
        pf = _pf()
        h = NextOpenHandler(cost_model=ZeroCostModel(), instruments=_inst(), algo="twap")
        fills, rejs = _run(h, [_order(qty=1000)], pf, data=data, states=_states(pre=10.0))
        assert not fills and len(rejs) == 1
        assert rejs[0][1].code is RejectCode.LIMIT_UP
        # 停牌拒
        pf2 = _pf()
        fills2, rejs2 = _run(h, [_order(qty=1000)], pf2, states=_states(suspended=True))
        assert not fills2 and rejs2[0][1].code is RejectCode.SUSPENDED
        # 非整手拒
        pf3 = _pf()
        fills3, rejs3 = _run(h, [_order(qty=150)], pf3)
        assert not fills3 and rejs3[0][1].code is RejectCode.LOT_SIZE

    def test_multi_slice_sell_from_available(self):
        pf = _pf_with_stock(1000)
        h = NextOpenHandler(cost_model=ZeroCostModel(), instruments=_inst(), algo="twap")
        fills, rejs = _run(h, [_order(side=OrderSide.SELL, qty=1000)], pf)
        assert not rejs and len(fills) == 4
        # 卖出按整数股等分（无整手向下约束）→ 1000/4 = 250 × 4
        assert [f.qty for f in fills] == [250, 250, 250, 250]
        assert pf.positions == {} and pf.cash == pytest.approx(10_000.0)

    def test_sell_insufficient_t_plus_1_rejects(self):
        pf = _pf_with_stock(300)
        h = NextOpenHandler(cost_model=ZeroCostModel(), instruments=_inst(), algo="twap")
        fills, rejs = _run(h, [_order(side=OrderSide.SELL, qty=500)], pf)
        assert not fills and rejs[0][1].code is RejectCode.T_PLUS_1

    def test_cash_shrink_accounts_slice_fees(self):
        """切片各自计费（最低佣金 × 4）：现金仅够 300 股而非 400 股（单片口径会误判够）。"""
        pf = _pf(cash=4_010.0)
        h = NextOpenHandler(
            cost_model=FlatRateCostModel(),
            instruments=_inst(),
            cash_shrink=True,
            algo="twap",
            algo_params={"n_slices": 4},
        )
        fills, rejs = _run(h, [_order(qty=400)], pf)
        assert not rejs
        assert sum(f.qty for f in fills) == 300
        assert len(fills) == 1 and fills[0].qty == 300  # 300 股不足 4 手整手 → 单片
        assert fills[0].shrink_applied is True
        assert fills[0].shrink_reason == "insufficient_cash"
        assert fills[0].requested_qty == 400
        assert pf.cash >= 0.0
        assert h.twap_stats["tail_merged"] == 1

    def test_cash_shrink_below_lot_rejects(self):
        pf = _pf(cash=1_005.00)
        h = NextOpenHandler(
            cost_model=FlatRateCostModel(),
            instruments=_inst(),
            cash_shrink=True,
            algo="twap",
            algo_params={"n_slices": 4},
        )
        fills, rejs = _run(h, [_order(qty=400)], pf)
        assert not fills and len(rejs) == 1
        rej = rejs[0][1]
        assert rej.code is RejectCode.INSUFFICIENT_CASH
        assert rej.reason == "below_lot_after_cash_shrink"


class TestPovExecution:
    def test_default_rate_caps_daily_volume(self):
        pf = _pf()
        h = NextOpenHandler(cost_model=ZeroCostModel(), instruments=_inst(), algo="pov")
        fills, rejs = _run(h, [_order(qty=5000)], pf, data=_data(volume=10_000.0))
        assert not rejs and len(fills) == 4
        # cap = 10_000×0.10 = 1000 → 4 片 [200,200,200,400]
        assert [f.qty for f in fills] == [200, 200, 200, 400]
        assert sum(f.qty for f in fills) == 1000
        assert all(f.algo == "pov" for f in fills)
        assert [f.time_bucket for f in fills] == [
            "09:30-10:30",
            "10:30-11:30",
            "13:00-14:00",
            "14:00-15:00",
        ]
        assert h.pov_stats == {"pov_cap_triggered": 1, "pov_capped_qty": 4000}
        assert h.vpp_stats == {"partial_fills": 1, "unfilled_qty": 4000}
        assert h.effective_rate == pytest.approx(0.10)

    def test_rate_030_hard_boundary_ok(self):
        pf = _pf()
        h = NextOpenHandler(
            cost_model=ZeroCostModel(),
            instruments=_inst(),
            algo="pov",
            algo_params={"rate": 0.30},
        )
        fills, rejs = _run(h, [_order(qty=5000)], pf, data=_data(volume=10_000.0))
        assert not rejs
        assert sum(f.qty for f in fills) == 3000  # ≤ 30% × 10_000
        assert h.pov_stats["pov_cap_triggered"] == 1
        assert h.pov_stats["pov_capped_qty"] == 2000

    def test_rate_over_030_rejected_at_construction(self):
        with pytest.raises(AlgoConfigError):
            NextOpenHandler(
                cost_model=ZeroCostModel(),
                instruments=_inst(),
                algo="pov",
                algo_params={"rate": 0.31},
            )

    def test_vpp_consistent_stricter_min_and_disclosed(self):
        pf = _pf()
        h = NextOpenHandler(
            cost_model=ZeroCostModel(),
            instruments=_inst(),
            volume_participation=0.05,
            algo="pov",
            algo_params={"rate": 0.20},
        )
        assert h.effective_rate == pytest.approx(0.05)
        fills, rejs = _run(h, [_order(qty=2000)], pf, data=_data(volume=10_000.0))
        assert not rejs
        assert sum(f.qty for f in fills) == 500  # 取更严 min(0.20, 0.05)=0.05 → 500
        assert h.pov_stats == {"pov_cap_triggered": 1, "pov_capped_qty": 1500}
        assert h.vpp_stats == {"partial_fills": 1, "unfilled_qty": 1500}

    def test_cap_below_one_lot_rejects_volume_cap(self):
        pf = _pf()
        h = NextOpenHandler(cost_model=ZeroCostModel(), instruments=_inst(), algo="pov")
        fills, rejs = _run(h, [_order(qty=1000)], pf, data=_data(volume=500.0))
        assert not fills and len(rejs) == 1
        rej = rejs[0][1]
        assert rej.code is RejectCode.VOLUME_CAP
        assert "POV 上限不足一手" in rej.message
        assert pf.cash == pytest.approx(10_000_000.0)
        assert h.pov_stats == {"pov_cap_triggered": 0, "pov_capped_qty": 0}

    def test_pov_sell_capped_integer_shares(self):
        pf = _pf_with_stock(1000)
        h = NextOpenHandler(
            cost_model=ZeroCostModel(),
            instruments=_inst(),
            algo="pov",
            algo_params={"rate": 0.10},
        )
        fills, rejs = _run(
            h, [_order(side=OrderSide.SELL, qty=1000)], pf, data=_data(volume=5_000.0)
        )
        assert not rejs
        assert sum(f.qty for f in fills) == 500
        # 卖出按整数股等分：500/4 = 125 × 4
        assert [f.qty for f in fills] == [125, 125, 125, 125]
        assert pf.positions[SYM].qty == 500
        assert h.pov_stats == {"pov_cap_triggered": 1, "pov_capped_qty": 500}

    def test_no_trigger_when_order_below_cap(self):
        pf = _pf()
        h = NextOpenHandler(cost_model=ZeroCostModel(), instruments=_inst(), algo="pov")
        fills, rejs = _run(h, [_order(qty=800)], pf, data=_data(volume=10_000.0))
        assert not rejs
        assert sum(f.qty for f in fills) == 800
        assert h.pov_stats == {"pov_cap_triggered": 0, "pov_capped_qty": 0}
        assert h.vpp_stats == {"partial_fills": 0, "unfilled_qty": 0}


class TestNextOpenZeroRegression:
    def test_default_and_explicit_next_open_identical(self):
        pf_a, pf_b = _pf(), _pf()
        h_default = NextOpenHandler(cost_model=ZeroCostModel(), instruments=_inst())
        h_explicit = NextOpenHandler(
            cost_model=ZeroCostModel(),
            instruments=_inst(),
            algo="next_open",
            algo_params=None,
        )
        fa, ra = _run(h_default, [_order(qty=1000)], pf_a)
        fb, rb = _run(h_explicit, [_order(qty=1000)], pf_b)
        assert not ra and not rb
        assert fa == fb
        assert len(fa) == 1
        f = fa[0]
        assert f.qty == 1000 and f.price == pytest.approx(10.0)
        assert f.algo == "next_open"
        assert f.venue == "N/A"
        assert f.time_bucket == "open"
        assert f.active_passive == "N/A"
        assert f.requested_qty == 1000
        assert h_default.pov_stats == {"pov_cap_triggered": 0, "pov_capped_qty": 0}
        assert h_default.twap_stats == {"tail_merged": 0}

    def test_next_open_vpp_single_fill_semantics_unchanged(self):
        pf = _pf()
        h = NextOpenHandler(
            cost_model=ZeroCostModel(),
            instruments=_inst(),
            volume_participation=0.10,
        )
        fills, rejs = _run(h, [_order(qty=5000)], pf, data=_data(volume=10_000.0))
        assert not rejs and len(fills) == 1
        assert fills[0].qty == 1000 and fills[0].time_bucket == "open"
        assert h.vpp_stats == {"partial_fills": 1, "unfilled_qty": 4000}

    def test_next_open_rejects_algo_params(self):
        with pytest.raises(AlgoConfigError):
            NextOpenHandler(
                cost_model=ZeroCostModel(),
                instruments=_inst(),
                algo="next_open",
                algo_params={"n_slices": 4},
            )


# ═════════════════════════════════════════════════════════════
# runtime 装配 / 端到端（TWAP、POV、默认 next_open 与 ConfigError）
# ═════════════════════════════════════════════════════════════
@pytest.fixture()
def _feed_registered():
    from tests.fixtures.scenarios import t_plus1_scenario

    feed = t_plus1_scenario().feed

    def _factory(**_params):
        return feed

    _factory.contract_version = CONTRACT_VERSION
    if FEED_NAME not in registry.available(registry.DATA_FEED):
        registry.register(registry.DATA_FEED, FEED_NAME, _factory)
    return feed


def _runtime_cfg(execution: dict | None = None) -> dict:
    cfg = {
        "schema_version": "backtest.v1",
        "run": {
            "strategy": "tests.fixtures.buyhold:ConfigBuyHold",
            "params": {"symbol": "000001.SZ", "weight": 0.9},
            "universe": {"source": "explicit", "symbols": ["000001.SZ"]},
            "period": {"start": "2015-01-05", "end": "2015-01-09"},
            "initial_cash": 1_000_000,
        },
        "data": {"feed": FEED_NAME},
        "risk": {"rules": [], "allow_empty_chain": True},
    }
    if execution is not None:
        cfg["execution"] = execution
    return cfg


def _read_jsonl(path) -> list[dict]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


class TestRuntimeAlgoWiring:
    def test_default_algo_next_open_recorded_and_no_tca_block(self, _feed_registered, tmp_path):
        from btf.app.services import build_report_file
        from btf.experiment.store import LocalRunStore
        from btf.runtime import BTFRuntime

        store = LocalRunStore(tmp_path)
        rt = BTFRuntime().load_config(_runtime_cfg()).build()
        assert rt.algo == "next_open" and rt.algo_params == {}
        assert rt.config["execution"]["algo"] == "next_open"
        run_id = rt.run(store=store).run_id
        mf = json.loads((store.run_dir(run_id) / "manifest.json").read_text(encoding="utf-8"))
        assert mf["config_effective"]["execution"]["algo"] == "next_open"
        fills = _read_jsonl(store.run_dir(run_id) / "fills.jsonl")
        assert fills and all(f["algo"] == "next_open" for f in fills)
        assert all(f["time_bucket"] == "open" for f in fills)
        html_path = build_report_file(
            run_id, out=tmp_path / "report_default.html", out_dir=tmp_path
        )
        html = html_path.read_text(encoding="utf-8")
        assert "TCA（交易成本分析）" not in html

    def test_twap_runtime_run_and_tca_section(self, _feed_registered, tmp_path):
        from btf.app.services import build_report_file
        from btf.experiment.store import LocalRunStore
        from btf.runtime import BTFRuntime

        store = LocalRunStore(tmp_path)
        rt = (
            BTFRuntime()
            .load_config(
                _runtime_cfg(
                    {
                        "algo": "twap",
                        "algo_params": {"n_slices": 4},
                        "handler_params": {},
                    }
                )
            )
            .build()
        )
        assert rt.algo == "twap" and rt.algo_params == {"n_slices": 4}
        assert rt.handler.algo == "twap"
        run_id = rt.run(store=store).run_id
        mf = json.loads((store.run_dir(run_id) / "manifest.json").read_text(encoding="utf-8"))
        exec_eff = mf["config_effective"]["execution"]
        assert exec_eff["algo"] == "twap"
        assert exec_eff["algo_params"] == {"n_slices": 4}
        fills = _read_jsonl(store.run_dir(run_id) / "fills.jsonl")
        assert len(fills) == 4
        assert all(f["algo"] == "twap" for f in fills)
        assert [f["time_bucket"] for f in fills] == [
            "09:30-10:30",
            "10:30-11:30",
            "13:00-14:00",
            "14:00-15:00",
        ]
        assert sum(f["qty"] for f in fills) == 90_000
        html_path = build_report_file(run_id, out=tmp_path / "report_twap.html", out_dir=tmp_path)
        html = html_path.read_text(encoding="utf-8")
        assert "TCA（交易成本分析）" in html
        assert "execution.algo=twap" in html
        assert "N/A（不可得）" in html
        assert "无 L2 盘口" in html

    def test_pov_runtime_run_effective_rate_and_vpp_conflict(self, _feed_registered, tmp_path):
        from btf.app.services import build_report_file
        from btf.experiment.store import LocalRunStore
        from btf.runtime import BTFRuntime

        store = LocalRunStore(tmp_path)
        rt = (
            BTFRuntime()
            .load_config(
                _runtime_cfg(
                    {
                        "algo": "pov",
                        "algo_params": {"rate": 0.10},
                        "handler_params": {"volume_participation": 0.05},
                    }
                )
            )
            .build()
        )
        assert rt.handler.effective_rate == pytest.approx(0.05)
        run_id = rt.run(store=store).run_id
        fills = _read_jsonl(store.run_dir(run_id) / "fills.jsonl")
        assert fills and all(f["algo"] == "pov" for f in fills)
        # 日成交量 1_000_000 × min(0.10, 0.05)=0.05 → 日 cap 50_000 < 委托 90_000
        assert sum(f["qty"] for f in fills) == 50_000
        mf = json.loads((store.run_dir(run_id) / "manifest.json").read_text(encoding="utf-8"))
        assert mf["config_effective"]["execution"]["algo"] == "pov"
        html_path = build_report_file(run_id, out=tmp_path / "report_pov.html", out_dir=tmp_path)
        html = html_path.read_text(encoding="utf-8")
        assert "TCA（交易成本分析）" in html
        assert "取更严 min(rate=0.1, vpp=0.05) = 0.05" in html

    @pytest.mark.parametrize(
        "execution",
        [
            {"algo": "pov", "algo_params": {"rate": 0.31}},
            {"algo": "pov", "algo_params": {"rate": 0.3000001}},
            {"algo": "twap", "algo_params": {"n_slices": 9}},
            {"algo": "twap", "algo_params": {"n_slices": 0}},
            {"algo": "vwap"},
            {"algo": "next_open", "algo_params": {"n_slices": 4}},
        ],
    )
    def test_invalid_algo_config_raises_config_error(self, _feed_registered, execution):
        from btf.config.validation import ConfigError
        from btf.runtime import BTFRuntime

        with pytest.raises(ConfigError, match="execution\\.algo"):
            BTFRuntime().load_config(_runtime_cfg(execution)).build()

    def test_algo_changes_config_hash(self, _feed_registered):
        from btf.experiment.manifest import RunManifest
        from btf.runtime import BTFRuntime

        rt_n = BTFRuntime().load_config(_runtime_cfg()).build()
        rt_t = (
            BTFRuntime()
            .load_config(_runtime_cfg({"algo": "twap", "algo_params": {"n_slices": 4}}))
            .build()
        )
        h_n = RunManifest.skeleton(rt_n.config).config_hash
        h_t = RunManifest.skeleton(rt_t.config).config_hash
        assert h_n != h_t


def test_algos_module_has_no_wall_clock_or_random():
    import inspect

    import btf.execution.algos as mod

    src = inspect.getsource(mod)
    for banned in ("import random", "import time", "datetime.now", "time.time"):
        assert banned not in src
