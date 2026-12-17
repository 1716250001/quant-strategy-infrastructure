# -*- coding: utf-8 -*-
"""推断层 30 条自检单测（#17–#25 正/负/边界；T2/T4/T5）。"""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import ClassVar

import pytest
from btf.analytics import selfcheck as sc

pytestmark = [pytest.mark.l1]

AS_OF = "2026-12-17"
EVIDENCE_FILES = [
    "waiver.json",
    "walkforward_report.json",
    "optimize_report.json",
    "nested_cv.json",
]


def _junit() -> list[dict]:
    cases = []
    for item in sc.SELFCHECK_ITEMS:
        for spec in item["required_tests"]:
            mod, fn = spec.split("::", 1)
            cases.append({"classname": mod, "name": fn, "status": "passed"})
    return cases


def _n(narrow: int = 12, broad: int = 20) -> dict:
    used = max(narrow, broad)
    return {
        "narrow": narrow,
        "broad": broad,
        "used": used if used > 0 else None,
        "records_total": 3,
        "records_for_strategy": 2,
        "available": used > 0,
    }


def _snapshots(n_eff: int = 60) -> list[dict]:
    """构造有效日收益序列（排除首日 0）；正漂移高夏普，满足 PSR/DSR 高值。"""
    rets = [0.0] + [0.004 if i % 2 == 0 else -0.001 for i in range(n_eff)]
    rows = []
    tv = 1_000_000.0
    peak = tv
    day = date(2026, 1, 5)
    for i, r in enumerate(rets):
        if i > 0:
            tv *= 1.0 + r
        peak = max(peak, tv)
        rows.append(
            {
                "date": (day + timedelta(days=i)).strftime("%Y%m%d"),
                "total_value": tv,
                "daily_return": r,
                "cumulative_return": tv / 1_000_000.0 - 1.0,
                "drawdown": tv / peak - 1.0,
            }
        )
    return rows


def _metrics(**overrides) -> dict:
    m = {
        "sharpe_ratio": 1.0,
        "win_rate": 0.5,
        "profit_loss_ratio": 1.5,
        "max_drawdown": -0.1,
    }
    m.update(overrides)
    return m


def _wf(folds: list[dict], n_folds: int | None = None) -> dict:
    data = {"folds": [{"test_metrics": f} for f in folds]}
    if n_folds is not None:
        data["n_folds"] = n_folds
    return {"ok": True, "error": "", "data": data}


def _waiver(item_id: int, *, signed_at: str = "2026-12-01") -> dict:
    return {
        "file": f"item-{item_id}-risk.json",
        "ok": True,
        "error": "",
        "data": {
            "schema_version": "signoff.v1",
            "item_id": item_id,
            "role": "risk",
            "owner": "风控-张三",
            "signed_at": signed_at,
            "decision": "WAIVED",
            "reason": "已记录原因与补救措施",
            "evidence_path": "waiver.json",
        },
    }


def _payload(
    *, snapshots=None, metrics=None, n=None, evidence=None, signoffs=(), as_of=AS_OF, config=None
):
    cfg = {
        "run": {"strategy": "m:C", "strategy_paths": ["x"], "price_view": "nominal"},
        "execution": {"cost_model": "tiered_v1"},
        "analysis": {"annualization_factor": 252, "risk_free_rate": 0.0},
    }
    if config:
        cfg.update(config)
    return {
        "run_id": "r1",
        "as_of": as_of,
        "manifest": {"config_effective": cfg},
        "metrics": _metrics() if metrics is None else metrics,
        "snapshots": _snapshots() if snapshots is None else snapshots,
        "fills": [],
        "trades": [],
        "events": [],
        "n": _n() if n is None else n,
        "ledger_error": None,
        "junit": _junit(),
        "junit_errors": [],
        "evidence": evidence or {},
        "evidence_files": list(EVIDENCE_FILES),
        "signoffs": list(signoffs),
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


def _eval(item_id, **kwargs):
    return _item(sc.evaluate(_payload(**kwargs)), item_id)


class TestNItems:
    def test_n_used_is_max_of_narrow_and_broad(self):
        item = _eval(17)
        assert item["status"] == "PASS"
        assert item["metrics"]["used"] == 20
        assert item["metrics"]["narrow_definition"]

    def test_inconsistent_used_fails_n_unavailable(self):
        n = _n(12, 20)
        n["used"] = 12
        item = _eval(17, n=n)
        assert item["status"] == "FAIL" and item["reason_code"] == "n_unavailable"

    def test_n_unavailable_never_defaults_to_one(self):
        n = {
            "narrow": 0,
            "broad": 0,
            "used": None,
            "records_total": 0,
            "records_for_strategy": 0,
            "available": False,
        }
        for item_id in (17, 18, 19, 25):
            item = _eval(item_id, n=n)
            assert item["status"] == "FAIL", item_id
            assert item["reason_code"] == "n_unavailable", item_id

    def test_item16_ledger_states(self):
        n = _n(12, 20)
        shifted = dict(n, records_for_strategy=0, available=False, used=None)
        # #16 同时需要台账记录；用 ledger 指标判断
        payload = _payload(n=shifted)
        item16 = _item(sc.evaluate(payload), 16)
        assert item16["reason_code"] == "ledger_missing"
        payload = _payload()
        payload["ledger_error"] = "第 1 行：坏行"
        item16 = _item(sc.evaluate(payload), 16)
        assert item16["reason_code"] == "invalid_ledger"
        assert _eval(16)["status"] == "PASS"


class TestPsrDsr:
    def test_psr_dsr_thresholds_and_waiver_boundaries(self, monkeypatch):
        def constant(value):
            def _fn(*args, **kwargs):
                return value

            return _fn

        # 边界 =0.95 ⇒ PASS（两者同时满足）
        monkeypatch.setattr(sc.inference, "probabilistic_sharpe", constant(0.95))
        monkeypatch.setattr(sc.inference, "deflated_sharpe", constant(0.95))
        item = _eval(18)
        assert item["status"] == "PASS"
        assert item["metrics"]["psr_zero"] == 0.95 and item["metrics"]["dsr"] == 0.95
        assert item["metrics"]["n_used"] == 20
        assert item["metrics"]["rf_unadjusted"] is True

        # PSR=0.9499 不达标 ⇒ FAIL threshold_exceeded（无签字）
        monkeypatch.setattr(sc.inference, "probabilistic_sharpe", constant(0.9499))
        item = _eval(18)
        assert item["status"] == "FAIL" and item["reason_code"] == "threshold_exceeded"

        # DSR=0.9499 不达标 ⇒ FAIL
        monkeypatch.setattr(sc.inference, "probabilistic_sharpe", constant(0.95))
        monkeypatch.setattr(sc.inference, "deflated_sharpe", constant(0.9499))
        item = _eval(18)
        assert item["status"] == "FAIL" and item["reason_code"] == "threshold_exceeded"

        # 有效 risk WAIVED ⇒ WAIVED，数值如实披露
        item = _eval(18, signoffs=[_waiver(18)])
        assert item["status"] == "WAIVED"
        assert item["metrics"]["dsr"] == pytest.approx(0.9499)
        assert item["signoff"]["role"] == "risk"

        # 过期签字不豁免 ⇒ FAIL signoff_expired
        item = _eval(18, signoffs=[_waiver(18, signed_at="2025-01-01")])
        assert item["status"] == "FAIL" and item["reason_code"] == "signoff_expired"

    def test_real_psr_dsr_computed_from_snapshots(self):
        item = _eval(18)
        assert item["metrics"]["n_periods"] == 60
        assert 0.0 < item["metrics"]["psr_zero"] <= 1.0
        assert 0.0 <= item["metrics"]["dsr"] <= 1.0
        assert item["metrics"]["sr_annual"] == pytest.approx(
            item["metrics"]["sr_period"] * math.sqrt(252)
        )


class TestZeroSkillBound:
    def test_zero_skill_bound_positive_and_negative(self, monkeypatch):
        monkeypatch.setattr(sc.inference, "sharpe_moments", lambda r: (len(r), 0.10, 0.0, 3.0))
        monkeypatch.setattr(sc.inference, "expected_max_sharpe", lambda **kwargs: 0.05)
        item = _eval(19)
        assert item["status"] == "PASS"
        assert item["metrics"]["sr_period"] == pytest.approx(0.10)
        assert item["metrics"]["e_max_sr_period"] == pytest.approx(0.05)
        assert item["metrics"]["e_max_sr_annual"] == pytest.approx(0.05 * math.sqrt(252))

        monkeypatch.setattr(sc.inference, "expected_max_sharpe", lambda **kwargs: 0.20)
        item = _eval(19)
        assert item["status"] == "FAIL" and item["reason_code"] == "threshold_exceeded"

        item = _eval(19, signoffs=[_waiver(19)])
        assert item["status"] == "WAIVED"

        n = {
            "narrow": 0,
            "broad": 0,
            "used": None,
            "records_total": 0,
            "records_for_strategy": 0,
            "available": False,
        }
        assert _eval(19, n=n)["reason_code"] == "n_unavailable"


class TestIsOos:
    def test_is_oos_missing_evidence_and_helpers(self):
        base = _metrics()
        # 正例：OOS 与 IS 完全一致
        item = _eval(20, evidence={"walkforward_report.json": _wf([base, base])})
        assert item["status"] == "PASS"
        assert item["metrics"]["n_folds"] == 2
        assert item["metrics"]["abs_diff"] == pytest.approx(0.0)

        # 边界：abs_diff == 1.0 ⇒ FAIL（严格 <1.0）
        oos = dict(base, sharpe_ratio=2.0)
        item = _eval(20, evidence={"walkforward_report.json": _wf([oos, oos])})
        assert item["status"] == "FAIL" and item["reason_code"] == "threshold_exceeded"
        assert item["metrics"]["abs_diff"] == pytest.approx(1.0)

        # 0.999 ⇒ PASS（同号且辅助指标一致）
        oos = dict(base, sharpe_ratio=1.999)
        item = _eval(20, evidence={"walkforward_report.json": _wf([oos, oos])})
        assert item["status"] == "PASS"

        # win_rate 差 0.11 ⇒ FAIL
        oos = dict(base, win_rate=0.61)
        item = _eval(20, evidence={"walkforward_report.json": _wf([oos, oos])})
        assert item["status"] == "FAIL" and item["metrics"]["aux"]["win_rate"]["pass"] is False

        # 盈亏比 2.1 倍 ⇒ FAIL；2.0 倍边界 PASS
        oos = dict(base, profit_loss_ratio=3.15)
        assert _eval(20, evidence={"walkforward_report.json": _wf([oos, oos])})["status"] == "FAIL"
        oos = dict(base, profit_loss_ratio=3.0)
        assert _eval(20, evidence={"walkforward_report.json": _wf([oos, oos])})["status"] == "PASS"

        # 回撤差 0.11 ⇒ FAIL
        oos = dict(base, max_drawdown=-0.21)
        assert _eval(20, evidence={"walkforward_report.json": _wf([oos, oos])})["status"] == "FAIL"

        # 缺 WF 证据 ⇒ FAIL missing_evidence（即使有签字也不得豁免）
        item = _eval(20, signoffs=[_waiver(20)])
        assert item["status"] == "FAIL" and item["reason_code"] == "missing_evidence"

        # 有效折 <2 ⇒ FAIL missing_evidence
        item = _eval(20, evidence={"walkforward_report.json": _wf([base])})
        assert item["status"] == "FAIL" and item["reason_code"] == "missing_evidence"

        # n_folds 与 folds 长度不一致 ⇒ FAIL missing_evidence
        item = _eval(20, evidence={"walkforward_report.json": _wf([base, base], n_folds=3)})
        assert item["status"] == "FAIL" and item["reason_code"] == "missing_evidence"

        # 不达标 + 有效签字 ⇒ WAIVED
        inverted = dict(base, sharpe_ratio=-2.0)
        item = _eval(
            20,
            evidence={"walkforward_report.json": _wf([inverted, inverted])},
            signoffs=[_waiver(20)],
        )
        assert item["status"] == "WAIVED"

    def test_walkforward_direction_consistency(self):
        base = _metrics()
        good = [
            dict(base, sharpe_ratio=0.5),
            dict(base, sharpe_ratio=1.0),
            dict(base, sharpe_ratio=1.5),
        ]
        item = _eval(24, evidence={"walkforward_report.json": _wf(good)})
        assert item["status"] == "PASS"
        assert item["metrics"]["direction"] == 1
        assert item["metrics"]["fold_sharpes"] == [0.5, 1.0, 1.5]

        bad = [
            dict(base, sharpe_ratio=0.5),
            dict(base, sharpe_ratio=1.0),
            dict(base, sharpe_ratio=-0.2),
        ]
        item = _eval(24, evidence={"walkforward_report.json": _wf(bad)})
        assert item["status"] == "FAIL"
        assert item["reason_code"] == "direction_inconsistent"
        # 有效签字 ⇒ WAIVED
        item = _eval(24, evidence={"walkforward_report.json": _wf(bad)}, signoffs=[_waiver(24)])
        assert item["status"] == "WAIVED"
        # 缺证据 ⇒ FAIL missing_evidence（不得豁免）
        item = _eval(24, signoffs=[_waiver(24)])
        assert item["status"] == "FAIL" and item["reason_code"] == "missing_evidence"
        # 均值为 0 ⇒ 方向不可判 FAIL
        zeros = [dict(base, sharpe_ratio=0.0), dict(base, sharpe_ratio=0.0)]
        item = _eval(24, evidence={"walkforward_report.json": _wf(zeros)})
        assert item["reason_code"] == "direction_inconsistent"


class TestPerturbation:
    @staticmethod
    def _opt(**pert_overrides):
        pert = {
            "deltas": [-0.1, 0.1],
            "points": [{"delta": 0.1, "objective": 0.9}],
            "n_points": 1,
            "sensitive": False,
            "relative_degradation": 0.05,
            "coverage": {
                "all_numeric_params_covered": True,
                "params_tested": ["fast", "slow"],
                "params_total": 2,
            },
        }
        pert.update(pert_overrides)
        return {"ok": True, "error": "", "data": {"n_trials": 12, "perturbation": pert}}

    def test_perturbation_states_and_coverage(self):
        item = _eval(21, evidence={"optimize_report.json": self._opt()})
        assert item["status"] == "PASS"
        assert item["metrics"]["sensitive"] is False
        assert item["metrics"]["n_points"] == 1

        # sensitive=true 且无签字 ⇒ FAIL sensitive_parameter；有签字 ⇒ WAIVED
        item = _eval(21, evidence={"optimize_report.json": self._opt(sensitive=True)})
        assert item["status"] == "FAIL" and item["reason_code"] == "sensitive_parameter"
        item = _eval(
            21,
            evidence={"optimize_report.json": self._opt(sensitive=True)},
            signoffs=[_waiver(21)],
        )
        assert item["status"] == "WAIVED"

        # 覆盖不全（缺省 false）⇒ FAIL missing_coverage；有签字 ⇒ WAIVED
        opt = self._opt()
        opt["data"]["perturbation"].pop("coverage")
        item = _eval(21, evidence={"optimize_report.json": opt})
        assert item["status"] == "FAIL" and item["reason_code"] == "missing_coverage"
        item = _eval(21, evidence={"optimize_report.json": opt}, signoffs=[_waiver(21)])
        assert item["status"] == "WAIVED"

        # δ 不含 0.1 ⇒ FAIL missing_evidence
        item = _eval(21, evidence={"optimize_report.json": self._opt(deltas=[0.05])})
        assert item["reason_code"] == "missing_evidence"

        # sensitive 为 null ⇒ FAIL insufficient_data
        item = _eval(21, evidence={"optimize_report.json": self._opt(sensitive=None)})
        assert item["reason_code"] == "insufficient_data"

        # 缺 optimize 证据 ⇒ FAIL missing_evidence
        item = _eval(21)
        assert item["status"] == "FAIL" and item["reason_code"] == "missing_evidence"


class TestMonthlyShare:
    _BASE: ClassVar[dict] = {
        "n_months": 12,
        "n_positive_months": 5,
        "top5_months": [0.1] * 5,
        "top5_sum": 0.5,
        "total_return": 1.0,
        "top5_share": 0.5,
    }

    def test_monthly_top5_share_states(self, monkeypatch):
        monkeypatch.setattr(sc, "_monthly_top5_metrics", lambda snaps: dict(self._BASE))
        item = _eval(22)
        assert item["status"] == "PASS"

        monkeypatch.setattr(
            sc, "_monthly_top5_metrics", lambda snaps: dict(self._BASE, top5_share=0.5001)
        )
        item = _eval(22)
        assert item["status"] == "FAIL" and item["reason_code"] == "threshold_exceeded"
        item = _eval(22, signoffs=[_waiver(22)])
        assert item["status"] == "WAIVED"

        monkeypatch.setattr(
            sc,
            "_monthly_top5_metrics",
            lambda snaps: dict(self._BASE, total_return=-0.1, top5_share=-5.0),
        )
        item = _eval(22)
        assert item["reason_code"] == "non_positive_total_return"

        monkeypatch.setattr(
            sc,
            "_monthly_top5_metrics",
            lambda snaps: dict(self._BASE, n_positive_months=4),
        )
        item = _eval(22)
        assert item["reason_code"] == "insufficient_positive_months"

        monkeypatch.setattr(sc, "_monthly_top5_metrics", lambda snaps: {"n_months": 0})
        item = _eval(22)
        assert item["reason_code"] == "missing_evidence"

    def test_monthly_metrics_real_computation_and_empty_snapshots(self):
        assert _eval(22, snapshots=[])["reason_code"] == "missing_evidence"
        # 两月：1 月 +10%，2 月 -5%
        snaps = [
            {"date": "20260130", "daily_return": 0.0, "drawdown": 0.0},
            {"date": "20260131", "daily_return": 0.10, "drawdown": 0.0},
            {"date": "20260228", "daily_return": -0.05, "drawdown": -0.05},
        ]
        computed = sc._monthly_top5_metrics(snaps)
        assert computed["n_months"] == 2
        assert computed["n_positive_months"] == 1
        assert computed["total_return"] == pytest.approx(1.10 * 0.95 - 1.0)
        assert computed["top5_share"] == pytest.approx(0.10 / (1.10 * 0.95 - 1.0))


class TestDrawdownRecovery:
    def _dds(self, dds):
        return sc._drawdown_recovery_metrics(
            [{"date": f"202601{i + 1:02d}", "drawdown": d} for i, d in enumerate(dds)]
        )

    def test_partial_recovery_and_unrecovered(self):
        m = self._dds([0.0, -0.05, -0.02, 0.0, -0.03, -0.01])
        assert m["longest_underwater_days"] == 2
        assert m["max_recovery_days"] == 3
        assert m["unrecovered_days"] == 3
        assert m["max_drawdown"] == -0.05

    def test_all_recovered(self):
        m = self._dds([0.0, -0.1, 0.0])
        assert m["longest_underwater_days"] == 1
        assert m["max_recovery_days"] == 2
        assert m["unrecovered_days"] == 0

    def test_never_recovered_is_null_not_dropped(self):
        m = self._dds([0.0, -0.1, -0.2])
        assert m["max_recovery_days"] is None
        assert m["longest_underwater_days"] == 2
        assert m["unrecovered_days"] == 3
        assert "max_recovery_days" in m

    def test_no_underwater(self):
        m = self._dds([0.0, 0.0, 0.0])
        assert m["max_recovery_days"] == 0
        assert m["longest_underwater_days"] == 0
        assert m["unrecovered_days"] == 0

    def test_item23_discloses_all_fields_and_fails_when_insufficient(self):
        item = _eval(23)
        assert item["status"] == "PASS"
        for key in (
            "skew",
            "kurt",
            "max_drawdown",
            "longest_underwater_days",
            "max_recovery_days",
            "unrecovered_days",
        ):
            assert key in item["metrics"], key
        assert _eval(23, snapshots=[])["reason_code"] == "missing_evidence"
        short = _snapshots(2)
        assert _eval(23, snapshots=short)["reason_code"] == "insufficient_data"


class TestNestedCv:
    def _nested(self, performed=True, method="nested walk-forward", n_opt=12):
        return {
            "ok": True,
            "error": "",
            "data": {
                "schema_version": "nested_cv.v1",
                "performed": performed,
                "method": method,
                "reason": "声明",
                "n_trials_optimize": n_opt,
            },
        }

    def _opt(self, n_trials=12):
        return {
            "ok": True,
            "error": "",
            "data": {
                "n_trials": n_trials,
                "perturbation": {
                    "deltas": [0.1],
                    "points": [1],
                    "n_points": 1,
                    "sensitive": False,
                    "relative_degradation": None,
                    "coverage": {"all_numeric_params_covered": True},
                },
            },
        }

    def test_nested_cv_states_and_understated_n(self):
        item = _eval(
            25,
            evidence={
                "nested_cv.json": self._nested(),
                "optimize_report.json": self._opt(),
            },
        )
        assert item["status"] == "PASS"
        assert item["metrics"]["performed"] is True

        # performed=false 无签字 ⇒ FAIL nested_cv_missing；有签字 ⇒ WAIVED
        ev = {"nested_cv.json": self._nested(performed=False, method="")}
        item = _eval(25, evidence=ev)
        assert item["status"] == "FAIL" and item["reason_code"] == "nested_cv_missing"
        item = _eval(25, evidence=ev, signoffs=[_waiver(25)])
        assert item["status"] == "WAIVED"

        # narrow_N < n_trials_optimize ⇒ n_trials_understated
        item = _eval(25, evidence={"nested_cv.json": self._nested(n_opt=15)})
        assert item["status"] == "FAIL" and item["reason_code"] == "n_trials_understated"

        # used < optimize.n_trials ⇒ n_trials_understated
        item = _eval(
            25,
            n=_n(12, 12),
            evidence={
                "nested_cv.json": self._nested(n_opt=12),
                "optimize_report.json": self._opt(n_trials=25),
            },
        )
        assert item["status"] == "FAIL" and item["reason_code"] == "n_trials_understated"

        # 缺 nested_cv.json ⇒ missing_evidence
        item = _eval(25)
        assert item["status"] == "FAIL" and item["reason_code"] == "missing_evidence"

        # 非法字段（performed 非 bool）⇒ missing_evidence
        bad = self._nested()
        bad["data"]["performed"] = "yes"
        item = _eval(25, evidence={"nested_cv.json": bad})
        assert item["reason_code"] == "missing_evidence"
