# -*- coding: utf-8 -*-
"""D2-NF2 单测：非正/无效涨跌停价统一守卫（REQ-20261218-01）。

覆盖：
  - `valid_limit_price` / `valid_limit_prices`：有限且 >0 才有效（None/NaN/±inf/≤0 → False）；
  - `StateSynthesizer`：`stk_limit` 非正/非有限值置 None 无效化、计数（同一行只计一次）+
    样本 ≤3 + `degraded_notes()` 披露 + `strict_limits=True` 抛 ValueError + 全正样本行为不变；
  - `NextOpenHandler._check`：`limit_up_price=0`/`limit_down_price=0` 不再误拒
    LIMIT_UP/LIMIT_DOWN；正限价照常拒单；None 不误拒；
  - `quality._check_cc5_limit`：非正限价行剔除（不计冲突/不计 ok_rows）并输出
    `CC-5-NP` 非阻断告警；正常全正限价冲突仍可检出。
只使用 `tmp_path` 合成 fixture，不依赖真实库。
"""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from btf.data.quality import run_checks
from btf.data.state import StateSynthesizer
from btf.domain.market import Bar, TradingState, valid_limit_price, valid_limit_prices
from btf.domain.orders import Order, OrderSide, OrderType, RejectCode
from btf.domain.types import TradingDate
from btf.execution.handler import NextOpenHandler
from btf.portfolio.portfolio import Portfolio

pytestmark = [pytest.mark.l1]

D1 = TradingDate.from_ymd("20240102")
D2 = TradingDate.from_ymd("20240103")
SYM = "600000.SH"


def _write_parquet(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist(rows), path)


# ═════════════════════════════════════════════════════════════
# valid_limit_price(s)
# ═════════════════════════════════════════════════════════════
@pytest.mark.parametrize("value", [11.0, 0.01, 9.0, 99999.99, 1])
def test_valid_limit_price_positive_true(value):
    assert valid_limit_price(value) is True


@pytest.mark.parametrize(
    "value",
    [None, 0.0, 0, -0.01, -1.0, float("nan"), float("inf"), float("-inf"), "abc"],
)
def test_valid_limit_price_invalid_false(value):
    assert valid_limit_price(value) is False


@pytest.mark.parametrize(
    ("up", "down", "want"),
    [
        (11.0, 9.0, True),
        (0.0, 9.0, False),
        (11.0, 0.0, False),
        (None, 9.0, False),
        (11.0, None, False),
        (float("nan"), 9.0, False),
        (11.0, float("inf"), False),
        (-1.0, -1.0, False),
    ],
)
def test_valid_limit_prices_pair(up, down, want):
    assert valid_limit_prices(up, down) is want


# ═════════════════════════════════════════════════════════════
# StateSynthesizer 非正限价无效化 / 计数 / strict
# ═════════════════════════════════════════════════════════════
@pytest.fixture()
def limit_root(tmp_path: Path) -> Path:
    """合成主库：1 只全正正常票 + 6 只不同形态非正限价行 + daily 收盘。"""
    root = tmp_path / "market"
    _write_parquet(
        root / "stk_limit" / "2024.parquet",
        [
            {"ts_code": SYM, "trade_date": "20240102", "up_limit": 11.0, "down_limit": 9.0},
            {"ts_code": SYM, "trade_date": "20240103", "up_limit": 11.0, "down_limit": 9.0},
            {"ts_code": "000001.SZ", "trade_date": "20240102", "up_limit": 0.0, "down_limit": 0.0},
            {"ts_code": "000002.SZ", "trade_date": "20240102", "up_limit": 12.0, "down_limit": 0.0},
            {"ts_code": "000003.SZ", "trade_date": "20240102", "up_limit": 0.0, "down_limit": 8.0},
            {
                "ts_code": "000004.SZ",
                "trade_date": "20240102",
                "up_limit": -1.0,
                "down_limit": -1.0,
            },
            {
                "ts_code": "000005.SZ",
                "trade_date": "20240102",
                "up_limit": float("nan"),
                "down_limit": 9.0,
            },
            {
                "ts_code": "000006.SZ",
                "trade_date": "20240102",
                "up_limit": float("inf"),
                "down_limit": 9.0,
            },
        ],
    )
    _write_parquet(
        root / "daily" / "2024.parquet",
        [
            {
                "ts_code": SYM,
                "trade_date": "20240102",
                "open": 10.0,
                "high": 11.0,
                "low": 10.0,
                "close": 11.0,
                "pre_close": 10.0,
                "vol": 1000.0,
                "amount": 10000.0,
            },
            {
                "ts_code": SYM,
                "trade_date": "20240103",
                "open": 10.0,
                "high": 10.5,
                "low": 9.8,
                "close": 10.0,
                "pre_close": 11.0,
                "vol": 1000.0,
                "amount": 10000.0,
            },
        ],
    )
    return root


class TestStateNonpositiveLimits:
    def test_invalidated_counted_and_disclosed(self, limit_root: Path):
        synth = StateSynthesizer(limit_root)
        states = synth.states(D1, with_touch_flags=False)
        # 正常全正票：原值保留
        assert states[SYM].limit_up_price == 11.0
        assert states[SYM].limit_down_price == 9.0
        # 双侧 0 / 负值 / NaN / inf → 对应侧置 None
        assert states["000001.SZ"].limit_up_price is None
        assert states["000001.SZ"].limit_down_price is None
        assert states["000002.SZ"].limit_up_price == 12.0
        assert states["000002.SZ"].limit_down_price is None
        assert states["000003.SZ"].limit_up_price is None
        assert states["000003.SZ"].limit_down_price == 8.0
        assert states["000004.SZ"].limit_up_price is None
        assert states["000004.SZ"].limit_down_price is None
        assert states["000005.SZ"].limit_up_price is None
        assert states["000005.SZ"].limit_down_price == 9.0
        assert states["000006.SZ"].limit_up_price is None
        assert states["000006.SZ"].limit_down_price == 9.0
        # 计数：每行一次（6 行）；样本 ≤3
        assert synth.limit_nonpositive_count == 6
        assert len(synth.limit_nonpositive_samples) == 3
        for sample in synth.limit_nonpositive_samples:
            assert "up=" in sample and "down=" in sample
        notes = synth.degraded_notes()
        assert any("非正" in n and "6 行" in n for n in notes), notes

    def test_counted_once_across_repeated_and_subset_queries(self, limit_root: Path):
        synth = StateSynthesizer(limit_root)
        synth.states(D1, with_touch_flags=False)
        synth.states(D1, with_touch_flags=False)  # 缓存命中
        synth.states(D1, symbols=["000001.SZ"], with_touch_flags=False)  # 子集口径
        synth.states(D2, with_touch_flags=False)
        assert synth.limit_nonpositive_count == 6
        assert len(synth.limit_nonpositive_samples) == 3

    def test_limits_path_also_sanitized(self, limit_root: Path):
        synth = StateSynthesizer(limit_root)
        table = synth._limits(2024, ["000001.SZ", "000002.SZ"])
        assert table[("000001.SZ", "20240102")] == (None, None)
        assert table[("000002.SZ", "20240102")] == (12.0, None)
        assert synth.limit_nonpositive_count == 6  # 与 _limit_day 同源不重复计

    def test_strict_limits_raises_fail_loud(self, limit_root: Path):
        synth = StateSynthesizer(limit_root, strict_limits=True)
        with pytest.raises(ValueError, match="非正/无效限价"):
            synth.states(D1, with_touch_flags=False)

    def test_all_positive_baseline_unchanged(self, limit_root: Path):
        """全正样本：states 输出与基线逐字段一致（含触板标记）。"""
        synth = StateSynthesizer(limit_root)
        day1 = synth.states(D1, symbols=[SYM])
        st1 = day1[SYM]
        assert st1 == TradingState(
            symbol=SYM,
            date=D1,
            limit_up_price=11.0,
            limit_down_price=9.0,
            is_suspended=False,
            is_st=False,
            is_delisted=False,
            is_limit_up=True,
            is_limit_down=False,
        )
        st2 = synth.states(D2, symbols=[SYM])[SYM]
        assert st2.limit_up_price == 11.0 and st2.limit_down_price == 9.0
        assert st2.is_limit_up is False and st2.is_limit_down is False


# ═════════════════════════════════════════════════════════════
# NextOpenHandler >0 guard
# ═════════════════════════════════════════════════════════════
def _order(side: OrderSide, oid: str = "O00000001", qty: int = 100) -> Order:
    return Order(
        order_id=oid,
        symbol=SYM,
        side=side,
        order_type=OrderType.MARKET,
        qty=qty,
        limit_price=None,
        created_at=D1,
    )


def _bar(open_price: float = 10.0) -> Bar:
    return Bar(
        symbol=SYM,
        date=D1,
        open=open_price,
        high=open_price,
        low=open_price,
        close=open_price,
        volume=10000.0,
        amount=open_price * 10000.0,
        pre_close=open_price,
    )


def _state(up: float | None, down: float | None) -> TradingState:
    return TradingState(
        symbol=SYM,
        date=D1,
        limit_up_price=up,
        limit_down_price=down,
        is_suspended=False,
        is_st=False,
        is_delisted=False,
        is_limit_up=False,
        is_limit_down=False,
    )


class TestNextOpenLimitGuard:
    def test_buy_zero_up_limit_not_rejected(self):
        handler = NextOpenHandler()
        pf = Portfolio(cash=100_000.0)
        fills, rejs = handler.execute(
            [_order(OrderSide.BUY)], D1, {SYM: _bar(10.0)}, {SYM: _state(0.0, 0.0)}, pf
        )
        assert not rejs and len(fills) == 1

    def test_sell_zero_down_limit_not_rejected(self):
        handler = NextOpenHandler()
        pf = Portfolio(cash=100_000.0)
        fills, _ = handler.execute(
            [_order(OrderSide.BUY, oid="O00000001")],
            D1,
            {SYM: _bar(10.0)},
            {SYM: _state(11.0, 9.0)},
            pf,
        )
        assert fills and pf.position(SYM).qty == 100
        pf.advance_day()
        day2_state = TradingState(
            symbol=SYM,
            date=D2,
            limit_up_price=11.0,
            limit_down_price=0.0,
            is_suspended=False,
            is_st=False,
            is_delisted=False,
            is_limit_up=False,
            is_limit_down=False,
        )
        sell = Order(
            order_id="O00000002",
            symbol=SYM,
            side=OrderSide.SELL,
            order_type=OrderType.MARKET,
            qty=100,
            limit_price=None,
            created_at=D2,
        )
        bar2 = Bar(
            symbol=SYM,
            date=D2,
            open=10.0,
            high=10.0,
            low=10.0,
            close=10.0,
            volume=10000.0,
            amount=100000.0,
            pre_close=10.0,
        )
        fills2, rejs2 = handler.execute([sell], D2, {SYM: bar2}, {SYM: day2_state}, pf)
        assert not rejs2 and len(fills2) == 1

    def test_positive_limits_still_reject_buy_limit_up(self):
        handler = NextOpenHandler()
        pf = Portfolio(cash=100_000.0)
        _, rejs = handler.execute(
            [_order(OrderSide.BUY)], D1, {SYM: _bar(11.0)}, {SYM: _state(11.0, 9.0)}, pf
        )
        assert rejs and rejs[0][1].code is RejectCode.LIMIT_UP

    def test_positive_limits_still_reject_sell_limit_down(self):
        handler = NextOpenHandler()
        pf = Portfolio(cash=100_000.0)
        handler.execute(
            [_order(OrderSide.BUY, oid="O00000001")],
            D1,
            {SYM: _bar(10.0)},
            {SYM: _state(11.0, 9.0)},
            pf,
        )
        pf.advance_day()
        sell = Order(
            order_id="O00000002",
            symbol=SYM,
            side=OrderSide.SELL,
            order_type=OrderType.MARKET,
            qty=100,
            limit_price=None,
            created_at=D2,
        )
        bar2 = Bar(
            symbol=SYM,
            date=D2,
            open=9.0,
            high=9.0,
            low=9.0,
            close=9.0,
            volume=10000.0,
            amount=90000.0,
            pre_close=10.0,
        )
        day2_state = TradingState(
            symbol=SYM,
            date=D2,
            limit_up_price=11.0,
            limit_down_price=9.0,
            is_suspended=False,
            is_st=False,
            is_delisted=False,
            is_limit_up=False,
            is_limit_down=False,
        )
        _, rejs = handler.execute([sell], D2, {SYM: bar2}, {SYM: day2_state}, pf)
        assert rejs and rejs[0][1].code is RejectCode.LIMIT_DOWN

    def test_none_limits_not_rejected(self):
        handler = NextOpenHandler()
        pf = Portfolio(cash=100_000.0)
        fills, rejs = handler.execute(
            [_order(OrderSide.BUY)], D1, {SYM: _bar(10.0)}, {SYM: _state(None, None)}, pf
        )
        assert not rejs and len(fills) == 1


# ═════════════════════════════════════════════════════════════
# quality._check_cc5_limit 非正剔除 + CC-5-NP
# ═════════════════════════════════════════════════════════════
_Q_DAYS = ["20240102", "20240103", "20240104"]


def _quality_root(tmp_path: Path, limit_rows: list[dict], closes: list[float]) -> Path:
    root = tmp_path / "market"
    (root / "metadata").mkdir(parents=True)
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "exchange": "SSE",
                    "cal_date": d,
                    "is_open": 1,
                    "pretrade_date": _Q_DAYS[max(0, i - 1)],
                }
                for i, d in enumerate(_Q_DAYS)
            ]
        ),
        root / "metadata" / "trade_cal.parquet",
    )
    pq.write_table(
        pa.Table.from_pylist(
            [{"ts_code": SYM, "name": "浦发银行", "list_date": "19991110", "delist_date": None}]
        ),
        root / "metadata" / "stock_basic.parquet",
    )
    daily_rows = []
    pre = 10.0
    for d, close in zip(_Q_DAYS, closes, strict=True):
        daily_rows.append(
            {
                "ts_code": SYM,
                "trade_date": d,
                "open": close,
                "high": close,
                "low": close,
                "close": close,
                "pre_close": pre,
                "vol": 1000.0,
                "amount": close * 1000.0,
            }
        )
        pre = close
    _write_parquet(root / "daily" / "2024.parquet", daily_rows)
    _write_parquet(root / "stk_limit" / "2024.parquet", limit_rows)
    _write_parquet(
        root / "adj_factor" / "2024.parquet",
        [{"ts_code": SYM, "trade_date": d, "adj_factor": 1.0} for d in _Q_DAYS],
    )
    return root


class TestCc5NonpositiveLimits:
    def test_nonpositive_excluded_and_alerted(self, tmp_path: Path):
        root = _quality_root(
            tmp_path,
            [
                {"ts_code": SYM, "trade_date": "20240102", "up_limit": 11.0, "down_limit": 9.0},
                {"ts_code": SYM, "trade_date": "20240103", "up_limit": 0.0, "down_limit": 0.0},
                {"ts_code": SYM, "trade_date": "20240104", "up_limit": 0.0, "down_limit": 9.0},
            ],
            [10.0, 10.5, 10.0],
        )
        rep = run_checks(root, _Q_DAYS[0], _Q_DAYS[-1], symbols={SYM}, st_symbols=set())
        cc5 = next(r for r in rep.rules if r.rule == "CC-5")
        assert cc5.ok, f"非正限价不应触发 CC-5 阻断冲突：{[f.detail for f in cc5.findings]}"
        np_findings = [f for f in cc5.findings if f.rule == "CC-5-NP"]
        assert len(np_findings) == 1
        assert np_findings[0].n_rows == 2
        assert 1 <= len(np_findings[0].samples) <= 3
        assert not [f for f in cc5.findings if f.rule == "CC-5"]
        assert cc5.checked_rows > 0
        assert rep.ok, rep.summary_line()
        assert "含非阻断 2 行" in rep.summary_line()

    def test_valid_positive_limits_conflict_still_detected(self, tmp_path: Path):
        root = _quality_root(
            tmp_path,
            [
                {"ts_code": SYM, "trade_date": d, "up_limit": 9.0, "down_limit": 8.0}
                for d in _Q_DAYS
            ],
            [10.0, 10.0, 10.0],
        )
        rep = run_checks(root, _Q_DAYS[0], _Q_DAYS[-1], symbols={SYM}, st_symbols=set())
        cc5 = next(r for r in rep.rules if r.rule == "CC-5")
        assert not cc5.ok
        assert any(f.rule == "CC-5" for f in cc5.findings)
        assert not any(f.rule == "CC-5-NP" for f in cc5.findings)
