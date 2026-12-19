# -*- coding: utf-8 -*-
"""L1 单测：执行时点现金缩量（**REQ-20261218-02 D1 / B4**）。

覆盖（T4）：
    - 刚好一手（含滑点后实际成交价口径）；
    - 差 0.01 元边界（不足 1 手 → 拒 insufficient_cash + reason）；
    - 最低佣金（费用模型含最低佣金 → 费用后现金约束的最大整手）；
    - 多单同批（逐单扣减 + 同批回款顺序语义不变）；
    - VPP 一致（VPP 受限量作为缩量上限；vpp_stats 只记 VPP 部分）；
    - 开关回退（`cash_shrink=False` → 旧行为整单拒，消息逐字兼容）；
    - 审计字段（requested_qty/shrink_applied/shrink_reason/cash_before/cash_after）；
    - 现金守恒 / 费用口径 / 成交价不变量；卖出零改动。
"""

from __future__ import annotations

import pytest
from btf.domain.orders import Fee, Fill, Order, OrderSide, OrderType, RejectCode
from btf.domain.types import TradingDate
from btf.execution.cost import FlatRateCostModel, PctSlippage, ZeroCostModel
from btf.execution.handler import NextOpenHandler
from btf.portfolio.portfolio import Portfolio

from tests.fixtures.scenarios import (
    D1,
    D2,
    D3,
    Scenario,
    make_bar,
    make_state,
    t_plus1_scenario,
)

pytestmark = [pytest.mark.l1]

SYM = "000001.SZ"


def _buy(symbol: str = SYM, qty: int = 100, oid: str = "O1") -> Order:
    return Order(
        order_id=oid,
        symbol=symbol,
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        qty=qty,
        limit_price=None,
        created_at=D1,
    )


def _sell(symbol: str = SYM, qty: int = 100, oid: str = "O2") -> Order:
    return Order(
        order_id=oid,
        symbol=symbol,
        side=OrderSide.SELL,
        order_type=OrderType.MARKET,
        qty=qty,
        limit_price=None,
        created_at=D1,
    )


def _section(sc: Scenario, day: TradingDate) -> dict:
    for d, section in sc.feed.bars(None, day, day):
        assert d == day
        return dict(section)
    raise AssertionError(f"{day} 无截面")


def _execute(sc: Scenario, handler: NextOpenHandler, pf: Portfolio, orders, day=D1):
    return handler.execute(orders, day, _section(sc, day), sc.feed.trading_states(day), pf)


def _conserved(fill: Fill, cash_before: float, cash_after: float) -> bool:
    return abs(cash_after - (cash_before - fill.price * fill.qty - fill.fee.total)) < 1e-6


# ═════════════════════════════════════════════════════════════
class TestShrinkBoundaries:
    def test_exact_one_lot_affordable(self):
        """刚好一手：现金 1000，委托 200 股 @10 → 缩量成交 100 股，现金归零。"""
        sc = t_plus1_scenario()
        pf = Portfolio(cash=1_000.0)
        h = NextOpenHandler(
            cost_model=ZeroCostModel(), cash_shrink=True, instruments=sc.instruments
        )
        fills, rejs = _execute(sc, h, pf, [_buy(qty=200)])
        assert not rejs and len(fills) == 1
        f = fills[0]
        assert f.qty == 100 and f.requested_qty == 200
        assert f.shrink_applied is True and f.shrink_reason == "insufficient_cash"
        assert f.price == pytest.approx(10.0)
        assert f.cash_before == pytest.approx(1_000.0)
        assert f.cash_after == pytest.approx(0.0)
        assert pf.cash == pytest.approx(0.0)
        assert _conserved(f, f.cash_before, f.cash_after)

    def test_uses_slippage_adjusted_price(self):
        """缩量按**实际成交价**（滑点后）求最大整手：pct 1% → 10.1，1000 元只能买 0 手。"""
        sc = t_plus1_scenario()
        pf = Portfolio(cash=1_000.0)
        h = NextOpenHandler(
            cost_model=ZeroCostModel(),
            slippage_model=PctSlippage(pct=0.01),
            cash_shrink=True,
            instruments=sc.instruments,
        )
        fills, rejs = _execute(sc, h, pf, [_buy(qty=200)])
        assert not fills and len(rejs) == 1
        rej = rejs[0][1]
        assert rej.code is RejectCode.INSUFFICIENT_CASH
        assert rej.reason == "below_lot_after_cash_shrink"
        assert rej.affordable_qty == 0

    def test_short_by_one_cent_rejects(self):
        """差 0.01 元：1005.00 < 100 股 @10 需 1005.01 → 拒（不足一手）。"""
        sc = t_plus1_scenario()
        cost = FlatRateCostModel()
        pf = Portfolio(cash=1_005.00)
        h = NextOpenHandler(cost_model=cost, cash_shrink=True, instruments=sc.instruments)
        fills, rejs = _execute(sc, h, pf, [_buy(qty=200)])
        assert not fills and len(rejs) == 1
        order, rej = rejs[0]
        assert order.qty == 200
        assert rej.code is RejectCode.INSUFFICIENT_CASH
        assert rej.reason == "below_lot_after_cash_shrink"
        assert rej.requested_qty == 200
        assert rej.affordable_qty == 0
        assert rej.cash_before == pytest.approx(1_005.00)
        assert "缩量后不足一手" in rej.message
        assert pf.cash == pytest.approx(1_005.00)  # 拒单不动现金

    def test_exact_cent_enough_fills(self):
        """加 0.01 元（=1005.01）刚好 1 手可行 → 缩量成交 100 股，现金 0。"""
        sc = t_plus1_scenario()
        pf = Portfolio(cash=1_005.01)
        h = NextOpenHandler(
            cost_model=FlatRateCostModel(), cash_shrink=True, instruments=sc.instruments
        )
        fills, rejs = _execute(sc, h, pf, [_buy(qty=200)])
        assert not rejs and len(fills) == 1
        f = fills[0]
        assert f.qty == 100 and f.requested_qty == 200 and f.shrink_applied is True
        # 费用含最低佣金 5 元 + 过户费 0.01 → total 5.01
        assert f.fee.commission == 5.0
        assert f.fee.total == pytest.approx(5.01)
        assert f.cash_after == pytest.approx(0.0, abs=1e-6)
        assert _conserved(f, f.cash_before, f.cash_after)

    def test_min_commission_and_partial_lots(self):
        """最低佣金口径：2500 元 / 300 股 @10 → 只够 200 股（3005.03 > 2500）。"""
        sc = t_plus1_scenario()
        pf = Portfolio(cash=2_500.0)
        h = NextOpenHandler(
            cost_model=FlatRateCostModel(), cash_shrink=True, instruments=sc.instruments
        )
        fills, rejs = _execute(sc, h, pf, [_buy(qty=300)])
        assert not rejs and len(fills) == 1
        f = fills[0]
        assert f.qty == 200 and f.requested_qty == 300
        assert f.shrink_applied is True and f.shrink_reason == "insufficient_cash"
        assert f.fee.total == pytest.approx(5.02)  # 2000×2.5e-4=0.5 → 最低 5 元；过户 0.02
        assert f.cash_after == pytest.approx(2_500.0 - 2_000.0 - 5.02)
        assert _conserved(f, f.cash_before, f.cash_after)

    def test_multi_orders_same_batch(self):
        """多单同批：逐单扣减——第一单缩量后余 494.99，第二单不足一手拒。"""
        sc = t_plus1_scenario()
        pf = Portfolio(cash=1_500.0)
        h = NextOpenHandler(
            cost_model=FlatRateCostModel(), cash_shrink=True, instruments=sc.instruments
        )
        fills, rejs = _execute(sc, h, pf, [_buy(qty=200, oid="O1"), _buy(qty=100, oid="O2")])
        assert len(fills) == 1 and fills[0].order_id == "O1"
        assert fills[0].qty == 100 and fills[0].cash_after == pytest.approx(494.99)
        assert len(rejs) == 1
        order, rej = rejs[0]
        assert order.order_id == "O2"
        assert rej.code is RejectCode.INSUFFICIENT_CASH
        assert rej.reason == "below_lot_after_cash_shrink"
        assert rej.requested_qty == 100 and rej.affordable_qty == 0
        assert rej.cash_before == pytest.approx(494.99)
        assert pf.cash == pytest.approx(494.99)
        assert pf.cash >= -1e-9

    def test_buy_with_enough_cash_no_shrink_audit_fields(self):
        """足够现金：不缩量，审计字段仍齐全（shrink_applied=False）。"""
        sc = t_plus1_scenario()
        pf = Portfolio(cash=10_000.0)
        h = NextOpenHandler(
            cost_model=FlatRateCostModel(), cash_shrink=True, instruments=sc.instruments
        )
        fills, rejs = _execute(sc, h, pf, [_buy(qty=100)])
        assert not rejs and len(fills) == 1
        f = fills[0]
        assert f.qty == 100 and f.requested_qty == 100
        assert f.shrink_applied is False and f.shrink_reason is None
        assert f.cash_before == pytest.approx(10_000.0)
        assert f.cash_after == pytest.approx(10_000.0 - 1_000.0 - 5.01)
        assert _conserved(f, f.cash_before, f.cash_after)


# ═════════════════════════════════════════════════════════════
class TestVppConsistency:
    def _tiny_volume_scenario(self) -> Scenario:
        """D2 成交量 10_000 → VPP 5% 上限 500 股。"""
        bars = [
            make_bar(SYM, D1, o=10.0, h=10.1, lo=9.9, c=10.0, pre=10.0, vol=1_000_000.0),
            make_bar(SYM, D2, o=10.0, h=10.1, lo=9.9, c=10.0, pre=10.0, vol=10_000.0),
            make_bar(SYM, D3, o=10.0, h=10.1, lo=9.9, c=10.0, pre=10.0, vol=1_000_000.0),
        ]
        states = {(d.to_ymd(), SYM): make_state(SYM, d, pre=10.0) for d in (D1, D2, D3)}
        sc = t_plus1_scenario()
        instruments = {SYM: sc.instruments[SYM]}
        from btf.data.memory import MemoryFeed

        feed = MemoryFeed(bars, states, instruments, dates=[D1, D2, D3])
        return Scenario(feed, instruments)

    def test_vpp_cap_is_upper_bound_for_shrink(self):
        """VPP 一致：受限量 500 股为缩量上限；现金只够 200 股；vpp_stats 只记 VPP 部分。"""
        sc = self._tiny_volume_scenario()
        pf = Portfolio(cash=3_000.0)
        h = NextOpenHandler(
            cost_model=FlatRateCostModel(),
            volume_participation=0.05,
            cash_shrink=True,
            instruments=sc.instruments,
        )
        fills, rejs = _execute(sc, h, pf, [_buy(qty=1000)], day=D2)
        assert not rejs and len(fills) == 1
        f = fills[0]
        assert f.requested_qty == 500  # VPP 受限后（缩量前）
        assert f.qty == 200  # 费用后现金可买最大整手（2005.02 ≤ 3000 < 3005.03）
        assert f.shrink_applied is True
        assert f.fee.total == pytest.approx(5.02)
        assert h.vpp_stats == {"partial_fills": 1, "unfilled_qty": 500}
        assert _conserved(f, f.cash_before, f.cash_after)

    def test_vpp_only_no_shrink(self):
        """VPP 受限但现金充足：不缩量（shrink_applied=False），requested_qty=成交数量。"""
        sc = self._tiny_volume_scenario()
        pf = Portfolio(cash=100_000.0)
        h = NextOpenHandler(
            cost_model=FlatRateCostModel(),
            volume_participation=0.05,
            instruments=sc.instruments,
        )
        fills, rejs = _execute(sc, h, pf, [_buy(qty=1000)], day=D2)
        assert not rejs and len(fills) == 1
        f = fills[0]
        assert f.qty == 500 and f.requested_qty == 500
        assert f.shrink_applied is False and f.shrink_reason is None
        assert h.vpp_stats == {"partial_fills": 1, "unfilled_qty": 500}


# ═════════════════════════════════════════════════════════════
class TestSwitchFallback:
    def test_direct_handler_default_is_legacy(self):
        """不经 runtime 的直接构造缺省旧行为（黄金集参考计算/确定性夹具零回归）；
        runtime 按 `execution.cash_shrink`（缺省 True）显式传入（见 disclosure_wiring）。"""
        sc = t_plus1_scenario()
        pf = Portfolio(cash=1_000.0)
        h = NextOpenHandler(cost_model=ZeroCostModel(), instruments=sc.instruments)
        fills, rejs = _execute(sc, h, pf, [_buy(qty=200)])
        assert not fills and len(rejs) == 1
        assert rejs[0][1].code is RejectCode.INSUFFICIENT_CASH
        assert rejs[0][1].reason == "cash_shrink_disabled"
        assert pf.cash == pytest.approx(1_000.0)

    def test_enabled_shrinks(self):
        sc = t_plus1_scenario()
        pf = Portfolio(cash=1_000.0)
        h = NextOpenHandler(
            cost_model=ZeroCostModel(), cash_shrink=True, instruments=sc.instruments
        )
        fills, rejs = _execute(sc, h, pf, [_buy(qty=200)])
        assert len(fills) == 1 and fills[0].qty == 100 and not rejs

    def test_disabled_reproduces_legacy_reject(self):
        """开关回退：cash_shrink=False → 旧行为整单拒（消息/代码逐字兼容）。"""
        sc = t_plus1_scenario()
        pf = Portfolio(cash=1_000.0)
        h = NextOpenHandler(
            cost_model=ZeroCostModel(), cash_shrink=False, instruments=sc.instruments
        )
        fills, rejs = _execute(sc, h, pf, [_buy(qty=200)])
        assert not fills and len(rejs) == 1
        order, rej = rejs[0]
        assert order.qty == 200
        assert rej.code is RejectCode.INSUFFICIENT_CASH
        assert rej.message == "现金不足：需 2000.00 > 可用 1000.00"
        assert rej.reason == "cash_shrink_disabled"
        assert rej.requested_qty == 200
        assert rej.affordable_qty == 100  # 仅审计信息，不改变行为
        assert rej.cash_before == pytest.approx(1_000.0)
        assert pf.cash == pytest.approx(1_000.0)


# ═════════════════════════════════════════════════════════════
class TestSellUntouched:
    def test_sell_audit_fields_and_no_shrink(self):
        """卖出零改动：不参与缩量；cash_before/after 照常记录（含同日回款）。"""
        sc = t_plus1_scenario()
        pf = Portfolio(cash=1_000.0)
        pf.apply_fill(
            Fill(
                fill_id="F0",
                order_id="O0",
                symbol=SYM,
                side=OrderSide.BUY,
                qty=100,
                price=10.0,
                fee=Fee.zero(),
                fill_date=D1,
                fill_timing="open",
            )
        )
        pf.advance_day()
        h = NextOpenHandler(cost_model=ZeroCostModel(), instruments=sc.instruments)
        fills, rejs = _execute(sc, h, pf, [_sell(qty=100)], day=D2)
        assert not rejs and len(fills) == 1
        f = fills[0]
        assert f.side is OrderSide.SELL and f.qty == 100
        assert f.requested_qty == 100
        assert f.shrink_applied is False and f.shrink_reason is None
        assert f.cash_before == pytest.approx(0.0)
        assert f.cash_after == pytest.approx(1_010.0)  # D2 开盘价 10.1 × 100
        # 卖先买后：回款当日可用于后续买单（B4-4 不变量，只补确认测试）
        fills2, rejs2 = _execute(sc, h, pf, [_buy(qty=100, oid="O3")], day=D2)
        assert not rejs2 and len(fills2) == 1
        assert fills2[0].qty == 100 and fills2[0].shrink_applied is False
