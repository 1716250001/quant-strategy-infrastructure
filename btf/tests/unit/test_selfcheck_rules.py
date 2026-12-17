# -*- coding: utf-8 -*-
"""第一/二组规则类自检单测（#2 新股披露、#4 配置披露、#11 双时间戳、#12 off-by-one 夹具）。"""

from __future__ import annotations

import pytest
from btf.analytics import selfcheck as sc

pytestmark = [pytest.mark.l1]

AS_OF = "2026-12-17"


def _junit_for(*item_ids: int) -> list[dict]:
    cases = []
    for item in sc.SELFCHECK_ITEMS:
        if item["id"] in item_ids:
            for spec in item["required_tests"]:
                mod, fn = spec.split("::", 1)
                cases.append({"classname": mod, "name": fn, "status": "passed"})
    return cases


def _payload(*, junit=None, events=None, fills=None, execution=None, signoffs=None):
    return {
        "run_id": "r1",
        "as_of": AS_OF,
        "manifest": {
            "config_effective": {
                "run": {"strategy": "m:C", "strategy_paths": ["x"], "price_view": "nominal"},
                "execution": execution or {"cost_model": "tiered_v1"},
            }
        },
        "metrics": {},
        "snapshots": [],
        "fills": fills or [],
        "trades": [],
        "events": events or [],
        "n": {
            "narrow": 0,
            "broad": 0,
            "used": None,
            "records_total": 0,
            "records_for_strategy": 0,
            "available": False,
        },
        "ledger_error": None,
        "junit": junit if junit is not None else [],
        "junit_errors": [],
        "evidence": {},
        "evidence_files": ["waiver_cost.json"],
        "signoffs": signoffs or [],
        "sources": {"btf/x.py": "X = 1\n"},
        "scan": {"scanned_files": 1, "strategy_source_missing": False},
        "whitelist": {
            "source": "tools/selfcheck_whitelist.json",
            "ok": True,
            "data": {"schema_version": "selfcheck_whitelist.v1", "entries": []},
            "error": "",
        },
    }


def _item(report, item_id):
    return next(it for it in report["items"] if it["item_id"] == item_id)


def _cost_waiver():
    return {
        "file": "item-4-risk.json",
        "ok": True,
        "error": "",
        "data": {
            "schema_version": "signoff.v1",
            "item_id": 4,
            "role": "risk",
            "owner": "风控-张三",
            "signed_at": "2026-12-01",
            "decision": "WAIVED",
            "reason": "分项级仅 flat_rate 可分别置零；买卖价差未建模；跨夜利率现金账户 N/A",
            "evidence_path": "waiver_cost.json",
        },
    }


class TestNewStockDisclosure:
    def test_new_stock_disclosure(self):
        item = _item(sc.evaluate(_payload(junit=_junit_for(2))), 2)
        assert item["status"] == "PASS"
        assert item["metrics"]["new_stock_rule"] == "universe_filter+quality_cc2_disclosure_only"

    def test_new_stock_test_missing_or_failed_fails(self):
        item = _item(sc.evaluate(_payload(junit=[])), 2)
        assert item["status"] == "FAIL" and item["reason_code"] == "missing_evidence"
        failed = _junit_for(2)
        failed[0]["status"] = "failed"
        item = _item(sc.evaluate(_payload(junit=failed)), 2)
        assert item["status"] == "FAIL" and item["reason_code"] == "test_failed"
        skipped = _junit_for(2)
        skipped[0]["status"] = "skipped"
        assert _item(sc.evaluate(_payload(junit=skipped)), 2)["reason_code"] == "test_failed"


class TestDoubleTimestamp:
    def _events(self, created="20150105"):
        return [
            {
                "kind": "order_submitted",
                "payload": {
                    "order": {"order_id": "O1", "created_at": created, "symbol": "000001.SZ"}
                },
            }
        ]

    def test_timestamp_order_pass(self):
        payload = _payload(
            junit=_junit_for(11),
            events=self._events("20150105"),
            fills=[{"order_id": "O1", "fill_date": "20150106"}],
        )
        item = _item(sc.evaluate(payload), 11)
        assert item["status"] == "PASS"
        assert item["metrics"]["n_timestamp_checked"] == 1
        assert item["metrics"]["decision_field"] == "created_at"
        assert item["metrics"]["execution_field"] == "fill_date"

    def test_equal_dates_violation_fails(self):
        payload = _payload(
            junit=_junit_for(11),
            events=self._events("20150106"),
            fills=[{"order_id": "O1", "fill_date": "20150106"}],
        )
        item = _item(sc.evaluate(payload), 11)
        assert item["status"] == "FAIL"
        assert item["reason_code"] == "timestamp_order_violation"
        assert item["metrics"]["n_violations"] == 1

    def test_no_fills_passes_on_test_evidence_with_disclosure(self):
        payload = _payload(junit=_junit_for(11))
        item = _item(sc.evaluate(payload), 11)
        assert item["status"] == "PASS"
        assert item["metrics"]["n_fills"] == 0
        assert item["metrics"]["n_unjoinable"] == 0

    def test_missing_test_evidence_fails(self):
        item = _item(sc.evaluate(_payload(junit=[])), 11)
        assert item["reason_code"] == "missing_evidence"

    def test_fills_without_events_fails_missing_evidence(self):
        """R1-1 反例①：fills 非空但 events 为空 ⇒ 不得静默 PASS。"""
        payload = _payload(
            junit=_junit_for(11),
            events=[],
            fills=[{"order_id": "O1", "fill_date": "20150106"}],
        )
        item = _item(sc.evaluate(payload), 11)
        assert item["status"] == "FAIL"
        assert item["reason_code"] == "missing_evidence"
        assert item["metrics"]["n_timestamp_checked"] == 0
        assert item["metrics"]["n_unjoinable"] == 1
        assert item["metrics"]["n_fills"] == 1
        assert "checked=0/unjoinable=1/n_fills=1" in item["reason"]

    def test_partially_unjoinable_fills_fails_missing_evidence(self):
        """R1-1 反例②：fills=2 笔但 events 仅有 1 个 order ⇒ unjoinable=1 FAIL。"""
        payload = _payload(
            junit=_junit_for(11),
            events=self._events("20150105"),
            fills=[
                {"order_id": "O1", "fill_date": "20150106"},
                {"order_id": "O2", "fill_date": "20150106"},
            ],
        )
        item = _item(sc.evaluate(payload), 11)
        assert item["status"] == "FAIL"
        assert item["reason_code"] == "missing_evidence"
        assert item["metrics"]["n_timestamp_checked"] == 1
        assert item["metrics"]["n_unjoinable"] == 1
        assert item["metrics"]["n_fills"] == 2
        assert "unjoinable=1/n_fills=2" in item["reason"]

    def test_fill_missing_order_fields_counts_as_unjoinable(self):
        payload = _payload(
            junit=_junit_for(11),
            events=self._events("20150105"),
            fills=[{"fill_date": "20150106"}],
        )
        item = _item(sc.evaluate(payload), 11)
        assert item["status"] == "FAIL"
        assert item["reason_code"] == "missing_evidence"
        assert item["metrics"]["n_unjoinable"] == 1


class TestOffByOneFixture:
    def test_strategy_off_by_one_fixture(self):
        """策略级夹具：T 日信号只能看见 T 之前的历史（改 T 日值不改变 T 日信号）。"""
        closes = [10.0, 10.2, 10.1, 10.4, 10.3, 10.6]

        def signal_before(t):
            # 只使用 [0, t) 的历史收益均值（不含 t 日）
            hist = closes[:t]
            returns = [hist[i] / hist[i - 1] - 1.0 for i in range(1, len(hist))]
            return sum(returns) / len(returns) if returns else 0.0

        base = [signal_before(t) for t in range(1, len(closes))]
        mutated = list(closes)
        mutated[3] = 99.0  # 篡改 T=3 当日值
        closes_backup = closes[:]
        closes[:] = mutated
        after = [signal_before(t) for t in range(1, len(closes))]
        closes[:] = closes_backup
        # t<=3 的信号不受当日值改变影响（t=4 起依赖 t=3 的过去值可变化）
        assert base[:3] == after[:3]
        assert base[3] != after[3]  # 仅之后信号变化（说明夹具对 off-by-one 敏感）

        item = _item(sc.evaluate(_payload(junit=_junit_for(12))), 12)
        assert item["status"] == "PASS"
        assert item["metrics"]["strategy_level_alignment"] == "fixture_test"
        item = _item(sc.evaluate(_payload(junit=[])), 12)
        assert item["reason_code"] == "missing_evidence"


class TestCostDisclosure:
    def test_zero_cost_model_fails(self):
        payload = _payload(
            junit=_junit_for(4),
            execution={"cost_model": "zero"},
            signoffs=[_cost_waiver()],
        )
        item = _item(sc.evaluate(payload), 4)
        assert item["status"] == "FAIL" and item["reason_code"] == "cost_model_zero"

    def test_tiered_with_risk_waiver_is_waived_and_discloses(self):
        payload = _payload(junit=_junit_for(4), signoffs=[_cost_waiver()])
        item = _item(sc.evaluate(payload), 4)
        assert item["status"] == "WAIVED"
        assert item["metrics"]["cost_model"] == "tiered_v1"
        assert item["metrics"]["spread_model"] == "not_modeled"
        assert item["metrics"]["overnight_rate"] == "not_applicable_cash"
        assert "flat_rate" in item["metrics"]["component_switchable"]

    def test_tiered_without_signoff_fails_missing_signoff(self):
        payload = _payload(junit=_junit_for(4))
        item = _item(sc.evaluate(payload), 4)
        assert item["status"] == "FAIL" and item["reason_code"] == "missing_signoff"

    def test_waiver_reason_must_cover_component_spread_overnight(self):
        bad = _cost_waiver()
        bad["data"]["reason"] = "随便写个理由"
        payload = _payload(junit=_junit_for(4), signoffs=[bad])
        item = _item(sc.evaluate(payload), 4)
        assert item["status"] == "FAIL" and item["reason_code"] == "invalid_signoff"

    @pytest.mark.parametrize(
        "reason",
        [
            "仅分项级可分别置零",
            "仅买卖价差未建模",
            "仅跨夜利率现金账户不适用",
        ],
    )
    def test_waiver_reason_missing_any_of_three_fails(self, reason):
        """R1-2：只写一项口径不足以 WAIVED，须同时覆盖分项/价差/跨夜三项。"""
        bad = _cost_waiver()
        bad["data"]["reason"] = reason
        payload = _payload(junit=_junit_for(4), signoffs=[bad])
        item = _item(sc.evaluate(payload), 4)
        assert item["status"] == "FAIL"
        assert item["reason_code"] == "invalid_signoff"
        assert "须同时覆盖三项口径" in item["reason"]

    def test_waiver_reason_with_all_three_terms_waives(self):
        good = _cost_waiver()
        good["data"]["reason"] = (
            "分项级仅 flat_rate 可分别置零；买卖价差未建模；跨夜利率现金账户 N/A"
        )
        payload = _payload(junit=_junit_for(4), signoffs=[good])
        item = _item(sc.evaluate(payload), 4)
        assert item["status"] == "WAIVED"
        assert item["signoff"]["decision"] == "WAIVED"
