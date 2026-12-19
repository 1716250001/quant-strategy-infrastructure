# -*- coding: utf-8 -*-
"""L1 单测：TCA 汇总 / 拒单机会成本 / 容量证据统计（**REQ-20261218-02 D4 / B5-2**）。

覆盖（03 §3.5 B5-2 / §五.2 T5）：
    - `tca_summary`：显性费用/执行（`price−ref_price`）/延迟（`ref_price−pre_close`）/
      合计 bps；分层（方向/年度/标的/算法/时间片）；尾部（p50/p90/p95/p99/max）；
      负成本占比；缺 ref_price / 缺 forward → None + 披露（不臆造）；旧产物缺
      TCA 维度键 → 覆盖度 N/A；确定性（同输入两次结果相同、纯 JSON）；
    - `opportunity_cost`：h=1/5/20 口径（entry=T+1 开盘、exit=入场后第 h 交易日
      收盘、buy +1 / sell −1）；距 run 末不足 h 日 → null + truncated=true；
      缺 bar / 无 forward_prices → null + reason；确定性；
    - `capacity_stats`：POV 分布（max/分位）、30% 红线利用、可承受名义额倍数、
      VPP 压力测试；缺成交量 → 披露计数；
    - 报告闭环：`assemble_tca` 仅 algo 非默认（twap/pov）返回数据，旧/默认
      next_open 返回 None；`ReportBuilder(tca=...)` 渲染 TCA 章节且披露 N/A。
"""

from __future__ import annotations

import json
from typing import ClassVar

import pytest
from btf.analytics.tca import capacity_stats, opportunity_cost, tca_summary
from btf.domain.orders import Order, OrderSide, OrderType, RejectCode, Rejection
from btf.domain.types import TradingDate

pytestmark = [pytest.mark.l1]

D = TradingDate.from_ymd

#: 机会成本夹具日历/前向 bar（模块级只读）
_OPP_CAL = ["20240102", "20240103", "20240104", "20240105", "20240108", "20240109"]
_OPP_BARS = {
    ("A", "20240103"): {"open": 10.0, "close": 10.2},
    ("A", "20240104"): {"open": 10.1, "close": 10.5},
    ("A", "20240105"): {"open": 10.2, "close": 10.8},
    ("A", "20240108"): {"open": 10.3, "close": 11.0},
    ("A", "20240109"): {"open": 11.0, "close": 11.5},
}
_REPORT_METRICS = {
    "final_nav": 1_010_000.0,
    "total_return": 0.01,
    "annualized_return": 0.5,
    "sharpe_ratio": 1.2,
    "max_drawdown": -0.02,
    "n_fills": 1.0,
    "total_turnover": 2_000.0,
    "total_fees": 5.0,
    "turnover_annualized": 0.2,
    "fee_ratio": 0.0025,
}


def _fill(
    symbol="000001.SZ",
    side="buy",
    qty=100,
    price=10.0,
    ref=10.0,
    fee_total=5.0,
    day="20240102",
    *,
    commission=None,
    stamp=0.0,
    transfer=0.0,
    **extra,
) -> dict:
    return {
        "fill_id": "F00000001",
        "order_id": "O00000001",
        "symbol": symbol,
        "side": side,
        "qty": qty,
        "price": price,
        "ref_price": ref,
        "fee": {
            "commission": fee_total if commission is None else commission,
            "stamp_duty": stamp,
            "transfer_fee": transfer,
            "total": fee_total,
        },
        "fill_date": day,
        "fill_time": "open",
        **extra,
    }


class TestTcaSummary:
    def test_core_components_and_bps(self):
        """买 100@10.5 ref 10，fee 5；forward 昨收 10.2 → 执行+5000bp/费用+500bp/延迟-3000bp."""
        fills = [_fill(qty=100, price=10.5, ref=10.0, fee_total=5.0)]
        out = tca_summary(fills, forward={("000001.SZ", "20240102"): 10.2})
        notional = 1050.0
        assert out["schema_version"] == "tca.v1"
        assert out["n_fills"] == 1 and out["notional"] == pytest.approx(notional)
        assert out["fees"]["total"] == pytest.approx(5.0)
        assert out["fees"]["bps"] == pytest.approx(5.0 / notional * 1e4)
        # 执行成本 = 100×(10.5−10.0)=50
        assert out["execution"]["cost"] == pytest.approx(50.0)
        assert out["execution"]["bps"] == pytest.approx(50.0 / notional * 1e4)
        # 延迟成本 = 100×(ref 10.0 − pre_close 10.2)=−20
        assert out["delay"]["cost"] == pytest.approx(-20.0)
        assert out["delay"]["bps"] == pytest.approx(-20.0 / notional * 1e4)
        assert out["total"]["cost"] == pytest.approx(5.0 + 50.0 - 20.0)
        assert out["total"]["bps"] == pytest.approx(35.0 / notional * 1e4)
        assert out["total"]["complete"] is True

    def test_sell_sign_flips(self):
        fills = [_fill(side="sell", qty=200, price=9.5, ref=10.0, fee_total=15.0, day="20240103")]
        out = tca_summary(fills, forward={("000001.SZ", "20240103"): 9.8})
        # 卖出执行成本 = −1×(9.5−10.0)×200 = +100（高价卖? 9.5<10 → 不利 +100）
        assert out["execution"]["cost"] == pytest.approx(100.0)
        # 延迟 = −1×(10.0−9.8)×200 = −40（下跌使卖出相对信号日有利）
        assert out["delay"]["cost"] == pytest.approx(-40.0)
        assert out["total"]["cost"] == pytest.approx(15.0 + 100.0 - 40.0)

    def test_missing_ref_or_forward_is_none_not_fabricated(self):
        fills = [
            _fill(qty=100, price=10.5, ref=None, fee_total=5.0),
            _fill(qty=100, price=10.2, ref=10.0, fee_total=5.0),
        ]
        out = tca_summary(fills)
        # 缺 forward → 延迟全部不可得
        assert out["delay"]["cost"] is None and out["delay"]["bps"] is None
        assert out["delay"]["n_missing"] == 2 and out["delay"]["complete"] is False
        # 缺 ref_price → 执行分项不可得（部分可得量仍披露）
        assert out["execution"]["cost"] is None and out["execution"]["bps"] is None
        assert out["execution"]["n_missing"] == 1
        assert out["execution"]["n_available"] == 1
        assert out["execution"]["cost_available"] == pytest.approx(20.0)
        assert out["total"]["cost"] is None and out["total"]["bps"] is None
        # 费用始终可得
        assert out["fees"]["total"] == pytest.approx(10.0)

    def test_tail_quantiles_and_negative_share(self):
        # 5 笔：执行成本 bps 依次 −100, 0, 100, 200, 300（ref 均为 10；price 调整）
        # 简便：qty=1000，price 分别为 9.9,10.0,10.1,10.2,10.3 → 执行成本 −100..300 元 / notional ~10_000 → ~ −100..300 bp
        fills = []
        for i, px in enumerate([9.9, 10.0, 10.1, 10.2, 10.3]):
            fills.append(_fill(qty=1000, price=px, ref=10.0, fee_total=1.0, day=f"2024010{i + 1}"))
        out = tca_summary(fills)
        tail = out["tail"]["execution_bps"]
        assert tail["n"] == 5
        # 每笔 bps = sign*(px−10)*1000 / (px*1000) × 1e4 = (px−10)/px × 1e4
        vals = sorted((px - 10.0) / px * 1e4 for px in [9.9, 10.0, 10.1, 10.2, 10.3])
        assert tail["p50"] == pytest.approx(vals[2], rel=1e-9)
        assert tail["max"] == pytest.approx(vals[-1], rel=1e-9)
        assert tail["p90"] == pytest.approx(vals[3] + 0.6 * (vals[4] - vals[3]), rel=1e-9)
        assert out["negative_share"]["fee_bps"] == 0.0
        assert out["negative_share"]["execution_bps"] == pytest.approx(1 / 5)  # 仅 9.9 那笔为负
        assert out["negative_share"]["total_bps"] is None  # 延迟不可得 ⇒ 合计不可得

    def test_stratification_sides_years_symbols_algos_buckets(self):
        fills = [
            _fill(
                symbol="A",
                side="buy",
                qty=100,
                price=10.0,
                fee_total=1.0,
                day="20240102",
                algo="twap",
                time_bucket="09:30-10:30",
            ),
            _fill(
                symbol="A",
                side="sell",
                qty=100,
                price=11.0,
                fee_total=2.0,
                day="20250103",
                algo="twap",
                time_bucket="13:00-14:00",
            ),
            _fill(
                symbol="B",
                side="buy",
                qty=200,
                price=20.0,
                fee_total=3.0,
                day="20240104",
                algo="pov",
                time_bucket="10:30-11:30",
            ),
        ]
        out = tca_summary(fills)
        assert [g["key"] for g in out["by_side"]] == ["buy", "sell"]
        assert [g["key"] for g in out["by_year"]] == ["2024", "2025"]
        assert [g["key"] for g in out["by_symbol"]] == ["B", "A"]  # 按成交额降序
        assert [g["key"] for g in out["by_algo"]] == ["pov", "twap"]
        assert [g["key"] for g in out["by_time_bucket"]] == [
            "09:30-10:30",
            "10:30-11:30",
            "13:00-14:00",
        ]
        side_buy = out["by_side"][0]
        assert side_buy["n"] == 2
        assert side_buy["notional"] == pytest.approx(100 * 10.0 + 200 * 20.0)
        assert side_buy["fees"]["total"] == pytest.approx(4.0)

    def test_old_artifact_missing_tca_keys_coverage_na(self):
        fills = [
            {
                "symbol": "A",
                "side": "buy",
                "qty": 100,
                "price": 10.0,
                "ref_price": 10.0,
                "fee": {"total": 0.0, "commission": 0.0, "stamp_duty": 0.0, "transfer_fee": 0.0},
                "fill_date": "20240102",
            }
        ]
        out = tca_summary(fills)
        assert out["coverage"]["algo"] == {"N/A": 1}
        assert out["coverage"]["venue"] == {"N/A": 1}
        assert out["coverage"]["time_bucket"] == {"N/A": 1}
        assert out["coverage"]["active_passive"] == {"N/A": 1}
        assert out["by_algo"][0]["key"] == "N/A"

    def test_rejections_summary(self):
        rejs = [
            {
                "code": "limit_up",
                "reason": None,
                "order": {
                    "order_id": "O1",
                    "symbol": "A",
                    "side": "buy",
                    "qty": 100,
                    "created_at": "20240102",
                },
            },
            {
                "code": "limit_up",
                "reason": None,
                "order": {
                    "order_id": "O2",
                    "symbol": "A",
                    "side": "buy",
                    "qty": 300,
                    "created_at": "20240102",
                },
            },
            {
                "code": "volume_cap",
                "reason": None,
                "order": {
                    "order_id": "O3",
                    "symbol": "B",
                    "side": "sell",
                    "qty": 200,
                    "created_at": "20240102",
                },
            },
        ]
        out = tca_summary([], rejs)
        assert out["rejections"]["n"] == 3
        assert out["rejections"]["qty_total"] == 600
        by = {b["code"]: b for b in out["rejections"]["by_code"]}
        assert by["limit_up"] == {"code": "limit_up", "n": 2, "qty": 400}
        assert by["volume_cap"]["n"] == 1

    def test_deterministic_and_json_serializable(self):
        fills = [
            _fill(
                qty=100,
                price=10.5,
                ref=10.0,
                fee_total=5.0,
                day="20240102",
                algo="twap",
                time_bucket="09:30-10:30",
            ),
            _fill(
                qty=200,
                price=10.2,
                ref=10.0,
                fee_total=6.0,
                day="20240103",
                side="sell",
                algo="twap",
                time_bucket="10:30-11:30",
            ),
        ]
        a = tca_summary(
            fills, forward={("000001.SZ", "20240102"): 10.1, ("000001.SZ", "20240103"): 10.1}
        )
        b = tca_summary(
            fills, forward={("000001.SZ", "20240102"): 10.1, ("000001.SZ", "20240103"): 10.1}
        )
        assert json.dumps(a, sort_keys=True, ensure_ascii=False) == json.dumps(
            b, sort_keys=True, ensure_ascii=False
        )


class TestOpportunityCost:
    CAL: ClassVar[list[str]] = _OPP_CAL
    BARS: ClassVar[dict] = _OPP_BARS

    def _rej(self, side="buy", qty=100, created="20240102", symbol="A", code=RejectCode.VOLUME_CAP):
        o = Order(
            order_id="O1",
            symbol=symbol,
            side=OrderSide.BUY if side == "buy" else OrderSide.SELL,
            order_type=OrderType.MARKET,
            qty=qty,
            limit_price=None,
            created_at=D(created),
        )
        return (o, Rejection(code=code, message="x"))

    def test_h1_h5_h20_and_truncation(self):
        fp = {"bars": self.BARS, "calendar": self.CAL, "run_end": "20240109"}
        out = opportunity_cost([self._rej()], fp)
        assert out["schema_version"] == "opportunity_cost.v1"
        o = out["orders"][0]
        assert o["entry_date"] == "20240103"
        assert o["entry_open"] == pytest.approx(10.0)
        h1 = o["horizons"]["1"]
        # h=1 → 入场日收盘 10.2
        assert h1["exit_date"] == "20240103" and h1["ret"] == pytest.approx(0.02)
        assert h1["opp_cost"] == pytest.approx(100 * 10.0 * 0.02)
        assert h1["truncated"] is False
        h5 = o["horizons"]["5"]
        # 入场后第 5 交易日：索引 1+5-1=5 → 20240109 收盘 11.5
        assert h5["exit_date"] == "20240109"
        assert h5["ret"] == pytest.approx(0.15)
        assert h5["opp_cost"] == pytest.approx(150.0)
        # h=20 距 run 末不足 → null + truncated
        h20 = o["horizons"]["20"]
        assert h20["opp_cost"] is None and h20["exit_date"] is None
        assert h20["truncated"] is True and h20["reason"] == "insufficient_horizon"
        assert o["truncated"] is True and out["truncated"] is True
        agg = out["horizons"]
        assert agg["1"]["n_valid"] == 1 and agg["1"]["n_truncated"] == 0
        assert agg["20"]["n_valid"] == 0 and agg["20"]["n_truncated"] == 1
        assert agg["20"]["total_opp_cost"] is None  # 不臆造

    def test_sell_sign_and_missing_exit_bar(self):
        fp = {"bars": self.BARS, "calendar": self.CAL, "run_end": "20240109"}
        out = opportunity_cost([self._rej(side="sell")], fp)
        h1 = out["orders"][0]["horizons"]["1"]
        # 卖出 sign=−1：价格上涨 2% → 机会成本为负（避免上涨损失? 卖早了 → 负成本）
        assert h1["opp_cost"] == pytest.approx(-100 * 10.0 * 0.02)
        # 缺 exit bar（h=5 有；构造 symbol 无 bar 的订单 → 缺 entry bar）
        out2 = opportunity_cost([self._rej(symbol="ZZZ")], fp)
        o2 = out2["orders"][0]
        assert o2["entry_date"] == "20240103" and o2["entry_open"] is None
        assert o2["horizons"]["1"]["opp_cost"] is None
        assert o2["horizons"]["1"]["reason"] == "missing_entry_bar"
        assert o2["truncated"] is False

    def test_run_end_truncates_earlier_than_calendar(self):
        fp = {"bars": self.BARS, "calendar": self.CAL, "run_end": "20240105"}
        out = opportunity_cost([self._rej()], fp, horizons=(1, 5))
        o = out["orders"][0]
        assert o["horizons"]["1"]["opp_cost"] is not None
        # h=5 → 20240109 > run_end 20240105 → null + truncated
        assert o["horizons"]["5"]["opp_cost"] is None
        assert o["horizons"]["5"]["truncated"] is True

    def test_no_forward_prices_all_null_truncated(self):
        out = opportunity_cost([self._rej()], None)
        assert out["truncated"] is True
        o = out["orders"][0]
        for h in ("1", "5", "20"):
            assert o["horizons"][h]["opp_cost"] is None
            assert o["horizons"][h]["truncated"] is True
            assert o["horizons"][h]["reason"] == "no_forward_prices"
        assert out["horizons"]["1"]["n_null"] == 1

    def test_empty_rejections(self):
        fp = {"bars": self.BARS, "calendar": self.CAL, "run_end": "20240109"}
        out = opportunity_cost([], fp)
        assert out["orders"] == [] and out["truncated"] is False
        assert out["horizons"]["1"]["n_orders"] == 0

    def test_deterministic(self):
        fp = {"bars": self.BARS, "calendar": self.CAL, "run_end": "20240109"}
        r = [self._rej(), self._rej(side="sell", qty=200, created="20240104")]
        a = opportunity_cost(r, fp)
        b = opportunity_cost(r, fp)
        assert json.dumps(a, sort_keys=True, ensure_ascii=False) == json.dumps(
            b, sort_keys=True, ensure_ascii=False
        )


class TestCapacityStats:
    def test_pov_distribution_and_headroom(self):
        fills = [
            _fill(symbol="A", qty=100, price=10.0, day="20240102"),  # vol 10_000 股 → 1%
            _fill(symbol="A", qty=500, price=10.0, day="20240103"),  # vol 10_000 → 5%
            _fill(symbol="B", qty=3000, price=20.0, day="20240102"),  # vol 10_000 → 30%
        ]
        volumes = {
            ("A", "20240102"): 10_000.0,
            ("A", "20240103"): 10_000.0,
            ("B", "20240102"): 10_000.0,
        }
        out = capacity_stats(fills, volumes)
        assert out["n_fills"] == 3 and out["n_with_volume"] == 3
        assert out["n_missing_volume"] == 0
        assert out["max_pov"] == pytest.approx(0.30)
        assert out["redline"] == pytest.approx(0.30)
        assert out["redline_utilization"] == pytest.approx(1.0)
        assert out["n_over_redline"] == 0
        assert out["n_over_5pct"] == 1
        dist = out["pov_distribution"]
        assert dist["n"] == 3 and dist["p50"] == pytest.approx(0.05)
        assert dist["max"] == pytest.approx(0.30)
        assert out["headroom"]["scale_to_redline"] == pytest.approx(1.0)
        assert out["headroom"]["max_order_notional_at_redline"] == pytest.approx(
            0.30 * 10_000 * 20.0
        )
        stress = {round(s["cap"], 2): s for s in out["vpp_stress"]}
        assert stress[0.05]["n_fills_exceed"] == 1  # 30% > 5%
        assert stress[0.30]["n_fills_exceed"] == 0

    def test_missing_volume_disclosed_no_fabrication(self):
        fills = [
            _fill(symbol="A", qty=100, price=10.0, day="20240102"),
            _fill(symbol="B", qty=200, price=10.0, day="20240102"),
        ]
        out = capacity_stats(fills, {("A", "20240102"): 10_000.0})
        assert out["n_fills"] == 2 and out["n_with_volume"] == 1
        assert out["n_missing_volume"] == 1
        assert out["max_pov"] == pytest.approx(0.01)

    def test_empty_fills(self):
        out = capacity_stats([], {})
        assert out["n_fills"] == 0 and out["max_pov"] is None
        assert out["redline_utilization"] is None
        assert out["headroom"]["scale_to_redline"] is None
        assert out["vpp_stress"][0]["share_fills_exceed"] is None


class TestReportTcaBlock:
    METRICS: ClassVar[dict] = _REPORT_METRICS

    def _bundle(self, algo: str | None, fills=None):
        from btf.experiment.manifest import RunManifest
        from btf.experiment.store import RunBundle, SnapshotRecord

        cfg: dict = {
            "run": {"period": {"start": "2015-01-05", "end": "2015-01-09"}},
            "data": {"feed": "memory"},
        }
        if algo is not None:
            if algo == "twap":
                cfg["execution"] = {"algo": "twap", "algo_params": {"n_slices": 4}}
            elif algo == "pov":
                cfg["execution"] = {"algo": "pov", "algo_params": {"rate": 0.10}}
            else:
                cfg["execution"] = {"algo": algo}
        snaps = [
            SnapshotRecord(
                date="20150105",
                cash=10_000.0,
                market_value=990_000.0,
                total_value=1_000_000.0,
                daily_return=0.0,
                cumulative_return=0.0,
                drawdown=0.0,
                weights={"000001.SZ": 0.99, "@CASH": 0.01},
                positions_qty={"000001.SZ": 99000},
            ),
            SnapshotRecord(
                date="20150106",
                cash=10_000.0,
                market_value=1_000_000.0,
                total_value=1_010_000.0,
                daily_return=0.01,
                cumulative_return=0.01,
                drawdown=0.0,
                weights={"000001.SZ": 0.99, "@CASH": 0.01},
                positions_qty={"000001.SZ": 99000},
            ),
        ]
        default_fill = {
            "fill_id": "F1",
            "order_id": "O1",
            "symbol": "000001.SZ",
            "side": "buy",
            "qty": 200,
            "price": 10.0,
            "ref_price": 10.0,
            "fee": {"commission": 5.0, "stamp_duty": 0.0, "transfer_fee": 0.0, "total": 5.0},
            "fill_date": "20150105",
            "algo": "twap",
            "venue": "N/A",
            "time_bucket": "09:30-10:30",
            "active_passive": "N/A",
            "requested_qty": 200,
            "shrink_applied": False,
        }
        return RunBundle(
            manifest=RunManifest.skeleton(
                cfg, run_id="test_run_000000", rules_version="v7.7@sha256:ab12"
            ),
            metrics=dict(self.METRICS),
            snapshots=snaps,
            trades=[],
            fills=fills if fills is not None else [default_fill],
            rejections=[],
        )

    def test_assemble_tca_only_non_default_algo(self):
        from btf.app.services import assemble_tca

        assert assemble_tca(self._bundle(None)) is None
        assert assemble_tca(self._bundle("next_open")) is None
        data = assemble_tca(self._bundle("twap"))
        assert data is not None
        assert data["algo"] == "twap"
        assert data["summary"]["n_fills"] == 1
        assert any("无 L2" in d for d in data["disclosures"])
        data_pov = assemble_tca(
            self._bundle(
                "pov",
                fills=[
                    {
                        "order_id": "O1",
                        "symbol": "A",
                        "side": "buy",
                        "qty": 200,
                        "price": 10.0,
                        "ref_price": 10.0,
                        "fee": {"total": 0.0},
                        "fill_date": "20240102",
                        "algo": "pov",
                        "venue": "N/A",
                        "time_bucket": "09:30-10:30",
                        "active_passive": "N/A",
                    }
                ],
            )
        )
        assert data_pov is not None
        assert data_pov["effective_pov_rate"] == pytest.approx(0.10)

    def test_report_renders_tca_section_discloses_na(self):
        from btf.viz.report import ReportBuilder

        b = self._bundle("twap")
        assert ReportBuilder(b).build().count("TCA（交易成本分析）") == 0
        from btf.app.services import assemble_tca

        html = ReportBuilder(b, tca=assemble_tca(b)).build()
        assert "TCA（交易成本分析）" in html
        assert "TCA 概览（execution.algo=twap）" in html
        assert "N/A（不可得）" in html
        assert "延迟成本" in html
        assert "TCA 尾部" in html
        assert "TCA 负成本占比" in html
        assert "无 L2 盘口" in html
        # 同输入幂等
        html2 = ReportBuilder(b, tca=assemble_tca(b)).build()
        assert html == html2
