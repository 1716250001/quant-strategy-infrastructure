# -*- coding: utf-8 -*-
"""L2 集成：限价单 fail-closed（**REQ-20261218-02 D1 / B1-4**）。

覆盖 T1 的限价单半边：
    1. **显式订单入口**（`ctx.submit_order` 提交 `OrderType.LIMIT`）→ 撮合
       `_check` 首查即拒 `LIMIT_UNSUPPORTED`，**不静默按开盘价成交**；
    2. **rebalancer 入口**（恒 `MARKET`）零变化——正控：同日/次日目标单仍成交；
    3. 拒单进入 `OrderRejectedEvent`（事件流）与 `rejections.jsonl` 落盘；
    4. 报告「假设与披露」订单类型行 + 拒单分布可见 `limit_unsupported`；
    5. 新 run manifest 生效字段（B1-1）与 `execution.cash_shrink`（B4-1）留痕。
"""

from __future__ import annotations

import json

import pytest
from btf import registry
from btf.app.services import assemble_assumptions
from btf.domain.contracts import CONTRACT_VERSION
from btf.domain.events import OrderRejectedEvent
from btf.domain.orders import Order, OrderSide, OrderType, RejectCode
from btf.domain.types import TradingDate
from btf.engine.events_log import EventLogReader
from btf.experiment.store import LocalRunStore
from btf.runtime import BTFRuntime
from btf.strategy.base import StrategyBase
from btf.strategy.context import StrategyContext
from btf.strategy.rebalance import TargetPortfolio
from btf.viz.report import ReportBuilder

from tests.fixtures.scenarios import D1, D2, t_plus1_scenario

pytestmark = [pytest.mark.l2]

FEED_NAME = "b1_4_limit_reject_feed"
SYM = "000001.SZ"
STRATEGY_SPEC = f"{__name__}:LimitOrderStrategy"


class LimitOrderStrategy(StrategyBase):
    """D1 收盘提交显式 LIMIT 买单（应被拒）；D2 收盘提交目标组合（MARKET 应成交）。"""

    contract_version = CONTRACT_VERSION

    def __init__(self, symbol: str = SYM, limit_price: float = 9.5):
        self.symbol = symbol
        self.limit_price = limit_price
        self._limit_sent = False
        self._target_sent = False

    def on_close(self, ctx: StrategyContext, date: TradingDate) -> None:
        if date == D1 and not self._limit_sent:
            ctx.submit_order(
                Order(
                    order_id="",
                    symbol=self.symbol,
                    side=OrderSide.BUY,
                    order_type=OrderType.LIMIT,
                    qty=100,
                    limit_price=self.limit_price,
                    created_at=date,
                )
            )
            self._limit_sent = True
        elif date == D2 and not self._target_sent:
            ctx.submit_target(TargetPortfolio(date, {self.symbol: 0.5}))
            self._target_sent = True


@pytest.fixture()
def feed_registered():
    feed = t_plus1_scenario().feed

    def _factory(**_params):
        return feed

    _factory.contract_version = CONTRACT_VERSION
    if FEED_NAME not in registry.available(registry.DATA_FEED):
        registry.register(registry.DATA_FEED, FEED_NAME, _factory)
    return feed


def _cfg() -> dict:
    return {
        "schema_version": "backtest.v1",
        "run": {
            "strategy": STRATEGY_SPEC,
            "universe": {"source": "explicit", "symbols": [SYM]},
            "period": {"start": "2015-01-05", "end": "2015-01-09"},
            "initial_cash": 1_000_000,
        },
        "data": {"feed": FEED_NAME},
        "risk": {"rules": [{"name": "cash_check"}]},
    }


def test_limit_order_fail_closed_end_to_end(feed_registered, tmp_path):
    store = LocalRunStore(tmp_path)
    rt = BTFRuntime().load_config(_cfg()).build()
    result = rt.run(store=store)
    run_id = result.run_id

    # ① 显式 LIMIT 单入委托流但被拒，未产生任何 fill
    limit_orders = [o for o in result.orders if o.order_type is OrderType.LIMIT]
    assert len(limit_orders) == 1
    lo = limit_orders[0]
    assert lo.limit_price == pytest.approx(9.5) and lo.side is OrderSide.BUY
    assert not any(f.order_id == lo.order_id for f in result.fills)
    rej = [(o, r) for o, r in result.rejections if o.order_id == lo.order_id]
    assert len(rej) == 1
    assert rej[0][1].code is RejectCode.LIMIT_UNSUPPORTED
    assert rej[0][1].message == "限价单未实现：仅支持 MARKET（拒单而非按开盘价成交）"

    # ② rebalancer 路径零变化（正控）：MARKET 目标单正常成交，且无 MARKET 被误拒
    market_fills = [f for f in result.fills if f.side is OrderSide.BUY]
    assert market_fills, "rebalancer 生成的 MARKET 单应正常成交"
    assert all(f.qty > 0 for f in market_fills)
    assert [r.code for _o, r in result.rejections] == [RejectCode.LIMIT_UNSUPPORTED]

    # ③ 落盘：rejections.jsonl 审计 code/order_type；事件流含 OrderRejectedEvent
    rows = [
        json.loads(line)
        for line in (store.run_dir(run_id) / "rejections.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    limit_rows = [r for r in rows if r.get("code") == "limit_unsupported"]
    assert len(limit_rows) == 1
    assert limit_rows[0]["order"]["order_type"] == "limit"
    assert limit_rows[0]["order"]["limit_price"] == 9.5
    assert limit_rows[0]["order"]["qty"] == 100
    assert "message" in limit_rows[0]
    events = list(EventLogReader(store.events_path(run_id)).events())
    rejected_events = [
        e
        for e in events
        if isinstance(e, OrderRejectedEvent) and e.reason.code is RejectCode.LIMIT_UNSUPPORTED
    ]
    assert len(rejected_events) == 1
    assert rejected_events[0].order.symbol == SYM

    # ④ 报告披露：S0 订单类型行 + 拒单分布
    bundle = store.load(run_id)
    html = ReportBuilder(bundle, assemble_assumptions(store, bundle)).build()
    assert "订单类型" in html
    assert "LIMIT 一律拒单（limit_unsupported）" in html
    assert "拒单分布" in html
    assert "limit_unsupported" in html

    # ⑤ 新 run manifest 生效字段（B1-1/B4-1）
    mf = json.loads((store.run_dir(run_id) / "manifest.json").read_text(encoding="utf-8"))
    assert mf["analysis"] == {"annualization_factor": 252, "risk_free_rate": 0.0}
    assert mf["delisted_settlement"] == "carry"
    assert mf["config_effective"]["analysis"] == mf["analysis"]
    assert mf["config_effective"]["run"]["delisted_settlement"] == "carry"
    assert mf["config_effective"]["execution"]["cash_shrink"] is True
    assert "S0 口径与成本披露" in html
