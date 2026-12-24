# -*- coding: utf-8 -*-
"""签字与第 4 组证据校验单测（T9：schema/过期/穿越/重复/三方组合/只读）。"""

from __future__ import annotations

import inspect
import os

import pytest
from btf.analytics import selfcheck as sc

pytestmark = [pytest.mark.l1]

AS_OF = "2026-12-17"


def _evidence_files():
    return [
        "na_5_margin.json",
        "na_8_rating_esg.json",
        "na_15_identifier.json",
        "capacity.json",
        "tca.json",
        "exit.json",
        "paper_live.json",
        "dsr.json",
    ]


def _sign(data, filename="s.json", ok=True, error=""):
    return {"file": filename, "ok": ok, "data": data, "error": error}


def _signoff(
    item_id,
    role,
    decision,
    *,
    owner="张三",
    signed_at="2026-12-01",
    expires_at=None,
    reason="书面理由",
    evidence_path="capacity.json",
):
    data = {
        "schema_version": "signoff.v1",
        "item_id": item_id,
        "role": role,
        "owner": owner,
        "signed_at": signed_at,
        "decision": decision,
        "reason": reason,
        "evidence_path": evidence_path,
    }
    if expires_at is not None:
        data["expires_at"] = expires_at
    return data


def _ev(name_schema, **fields):
    return {"ok": True, "error": "", "data": {"schema_version": name_schema, **fields}}


def _reality_evidence():
    return {
        "capacity_curve.json": _ev(
            "reality.capacity.v1",
            completed=True,
            reason="",
            daily_turnover_cap=1e8,
            max_impact_cost=0.002,
            participation_cap=0.05,
            decay_curve=[0.05, 0.03, 0.01],
        ),
        "tca_calibration.json": _ev(
            "reality.tca.v1",
            completed=True,
            reason="",
            benchmark_source="broker_fill_sample",
            buckets=[{"bucket": "small", "bps": 4.2}],
            cost_model_calibrated=True,
            sample_period="2026Q1",
        ),
        "exit_policy.json": _ev(
            "reality.exit.v1",
            completed=True,
            reason="",
            triggers={
                "consecutive_loss_days": 20,
                "cumulative_drawdown": -0.15,
                "sharpe_decay": 0.5,
                "market_regime_change": "vol_regime",
            },
        ),
        "paper_live.json": _ev(
            "reality.paper_live.v1",
            completed=True,
            reason="",
            paper={"start": "2026-01-01", "end": "2026-03-01"},
            small_live={"start": "2026-03-02", "end": "2026-05-01"},
            oos_consistent=True,
        ),
        "dsr_limitations.json": _ev(
            "reality.dsr.v1",
            completed=True,
            reason="",
            acknowledged=True,
            limitations=["N 估计不确定", "i.i.d. 假设可能不成立"],
        ),
    }


def _payload(*, signoffs=(), evidence=None, evidence_files=None, as_of=AS_OF):
    return {
        "run_id": "r1",
        "as_of": as_of,
        "manifest": {
            "config_effective": {
                "run": {"strategy": "m:C", "strategy_paths": ["x"], "price_view": "nominal"},
                "execution": {"cost_model": "tiered_v1"},
            }
        },
        "metrics": {},
        "snapshots": [],
        "fills": [],
        "trades": [],
        "events": [],
        "n": {
            "narrow": 0,
            "broad": 0,
            "used": None,
            "records_total": 0,
            "records_for_strategy": 0,
            "available": False,
        },
        "ledger_error": None,
        "junit": [],
        "junit_errors": [],
        "evidence": evidence or {},
        "evidence_files": evidence_files if evidence_files is not None else _evidence_files(),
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


class TestValidateSignoff:
    def test_valid_waived_record(self):
        res = sc.validate_signoff_record(
            _signoff(18, "risk", "WAIVED"), as_of=AS_OF, evidence_files=set(_evidence_files())
        )
        assert res["ok"] is True and res["reason_code"] is None
        assert res["summary"]["expires_at"] == "2027-05-30"  # 默认 signed_at+180 天

    def test_pass_allows_empty_reason(self):
        res = sc.validate_signoff_record(
            _signoff(26, "risk", "PASS", reason=""),
            as_of=AS_OF,
            evidence_files=set(_evidence_files()),
        )
        assert res["ok"] is True

    @pytest.mark.parametrize(
        "mutate,code",
        [
            (lambda d: d.update(schema_version="signoff.v0"), "invalid_signoff"),
            (lambda d: d.update(item_id=0), "invalid_signoff"),
            (lambda d: d.update(item_id=31), "invalid_signoff"),
            (lambda d: d.update(role="pm"), "invalid_signoff"),
            (lambda d: d.update(owner=""), "invalid_signoff"),
            (lambda d: d.update(decision="MAYBE"), "invalid_signoff"),
            (lambda d: d.update(signed_at="2026/12/01"), "invalid_signoff"),
            (lambda d: d.update(signed_at="2026-12-20"), "signoff_future_dated"),
            (
                lambda d: d.update(signed_at="2025-01-01", expires_at="2026-01-01"),
                "signoff_expired",
            ),
            (lambda d: d.update(decision="WAIVED", reason=""), "invalid_signoff"),
            (lambda d: d.update(decision="NOT_APPLICABLE", reason=" "), "invalid_signoff"),
            (lambda d: d.pop("evidence_path"), "invalid_evidence_path"),
            (lambda d: d.update(evidence_path="/etc/passwd"), "invalid_evidence_path"),
            (lambda d: d.update(evidence_path="../outside.json"), "invalid_evidence_path"),
            (lambda d: d.update(evidence_path="C" + ":/x.json"), "invalid_evidence_path"),
            (lambda d: d.update(evidence_path="missing.json"), "invalid_evidence_path"),
            (lambda d: d.update(expires_at="2026-11-01"), "invalid_signoff"),
        ],
    )
    def test_invalid_records_rejected(self, mutate, code):
        data = _signoff(18, "risk", "WAIVED", evidence_path="capacity.json")
        mutate(data)
        res = sc.validate_signoff_record(data, as_of=AS_OF, evidence_files=set(_evidence_files()))
        assert res["ok"] is False
        assert res["reason_code"] == code, res

    def test_not_object_rejected(self):
        res = sc.validate_signoff_record([], as_of=AS_OF, evidence_files=set())
        assert res["ok"] is False and res["reason_code"] == "invalid_signoff"

    # ── OBS-20261217-10：evidence_root resolve containment ──
    def test_obs10_legit_relative_path_passes(self, tmp_path):
        root = tmp_path / "evidence"
        root.mkdir()
        (root / "capacity.json").write_text("{}", encoding="utf-8")
        res = sc.validate_signoff_record(
            _signoff(18, "risk", "WAIVED", evidence_path="capacity.json"),
            as_of=AS_OF,
            evidence_files={"capacity.json"},
            evidence_root=root,
        )
        assert res["ok"] is True and res["reason_code"] is None

    @pytest.mark.parametrize("bad", ["../x", "/etc/passwd", "C" + ":/x.json"])
    def test_obs10_dotdot_and_absolute_still_rejected(self, tmp_path, bad):
        root = tmp_path / "evidence"
        root.mkdir()
        res = sc.validate_signoff_record(
            _signoff(18, "risk", "WAIVED", evidence_path=bad),
            as_of=AS_OF,
            evidence_files={"x", "x.json"},
            evidence_root=root,
        )
        assert res["ok"] is False
        assert res["reason_code"] == "invalid_evidence_path"

    def test_obs10_symlink_escape_rejected(self, tmp_path):
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "evil.json").write_text("{}", encoding="utf-8")
        root = tmp_path / "evidence"
        root.mkdir()
        try:
            os.symlink(outside / "evil.json", root / "evil.json")
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"当前环境不支持符号链接：{exc}")
        res = sc.validate_signoff_record(
            _signoff(18, "risk", "WAIVED", evidence_path="evil.json"),
            as_of=AS_OF,
            evidence_files={"evil.json"},
            evidence_root=root,
        )
        assert res["ok"] is False
        assert res["reason_code"] == "invalid_evidence_path"
        assert "越出" in res["message"]


class TestSignoffEvaluation:
    def test_duplicate_item_role_fails(self):
        payload = _payload(
            signoffs=[
                _sign(
                    _signoff(15, "risk", "NOT_APPLICABLE", evidence_path="na_15_identifier.json"),
                    "a.json",
                ),
                _sign(
                    _signoff(15, "risk", "NOT_APPLICABLE", evidence_path="na_15_identifier.json"),
                    "b.json",
                ),
                _sign(
                    _signoff(
                        15,
                        "strategy_owner",
                        "NOT_APPLICABLE",
                        evidence_path="na_15_identifier.json",
                    ),
                    "c.json",
                ),
            ],
            evidence={
                "na_15_identifier.json": _ev(
                    "na_identifier.v1",
                    cusip_isin_available=False,
                    primary_key="ts_code",
                    reason="无 CUSIP/ISIN 映射",
                )
            },
        )
        item15 = _item(sc.evaluate(payload), 15)
        assert item15["status"] == "FAIL"
        assert item15["reason_code"] == "duplicate_signoff"

    def test_unparseable_signoff_without_item_id_is_global_error(self):
        payload = _payload(signoffs=[_sign(None, "bad.json", ok=False, error="Expecting value")])
        report = sc.evaluate(payload)
        assert len(report["items"]) == 30
        assert any("bad.json" in e for e in report["errors"])
        assert sc.exit_code(report) == 1

    def test_unparseable_signoff_with_item_id_marks_item_invalid(self):
        payload = _payload(
            signoffs=[
                _sign({"item_id": 5}, "bad.json", ok=False, error="bad json"),
                _sign(_signoff(5, "risk", "NOT_APPLICABLE", evidence_path="na_5_margin.json")),
                _sign(
                    _signoff(
                        5, "strategy_owner", "NOT_APPLICABLE", evidence_path="na_5_margin.json"
                    )
                ),
            ],
            evidence={
                "na_5_margin.json": _ev(
                    "na_margin.v1",
                    account_type="cash",
                    leverage=False,
                    margin=False,
                    reason="现金账户无杠杆",
                )
            },
        )
        item5 = _item(sc.evaluate(payload), 5)
        assert item5["status"] == "FAIL" and item5["reason_code"] == "invalid_signoff"

    def test_item5_na_positive(self):
        payload = _payload(
            signoffs=[
                _sign(_signoff(5, "risk", "NOT_APPLICABLE", evidence_path="na_5_margin.json")),
                _sign(
                    _signoff(
                        5, "strategy_owner", "NOT_APPLICABLE", evidence_path="na_5_margin.json"
                    )
                ),
            ],
            evidence={
                "na_5_margin.json": _ev(
                    "na_margin.v1",
                    account_type="cash",
                    leverage=False,
                    margin=False,
                    reason="现金账户无杠杆",
                )
            },
        )
        item5 = _item(sc.evaluate(payload), 5)
        assert item5["status"] == "NOT_APPLICABLE"
        assert isinstance(item5["signoff"], list) and len(item5["signoff"]) == 2

    def test_item5_missing_or_wrong_evidence_fails(self):
        payload = _payload()
        assert _item(sc.evaluate(payload), 5)["reason_code"] == "missing_evidence"
        payload = _payload(
            evidence={
                "na_5_margin.json": _ev(
                    "na_margin.v1", account_type="margin", leverage=False, margin=False, reason="r"
                )
            }
        )
        assert _item(sc.evaluate(payload), 5)["status"] == "FAIL"

    def test_item8_waived_positive_and_missing_signoff(self):
        ev = {
            "na_8_rating_esg.json": _ev(
                "na_rating_esg.v1",
                credit_rating_available=False,
                esg_available=False,
                industry_pit_evidence="test_industry_pit / test_cf6",
                reason="评级/ESG 无本地表",
            )
        }
        payload = _payload(evidence=ev)
        assert _item(sc.evaluate(payload), 8)["status"] == "FAIL"
        payload = _payload(
            evidence=ev,
            signoffs=[
                _sign(_signoff(8, "risk", "WAIVED", evidence_path="na_8_rating_esg.json")),
                _sign(
                    _signoff(8, "strategy_owner", "WAIVED", evidence_path="na_8_rating_esg.json")
                ),
            ],
        )
        # #8 仍缺必需测试证据 → FAIL missing_evidence（优先级高于签字）
        assert _item(sc.evaluate(payload), 8)["reason_code"] == "missing_evidence"

    def test_item15_na_positive(self):
        payload = _payload(
            evidence={
                "na_15_identifier.json": _ev(
                    "na_identifier.v1",
                    cusip_isin_available=False,
                    primary_key="ts_code",
                    reason="无 CUSIP/ISIN",
                )
            },
            signoffs=[
                _sign(
                    _signoff(15, "risk", "NOT_APPLICABLE", evidence_path="na_15_identifier.json")
                ),
                _sign(
                    _signoff(
                        15,
                        "strategy_owner",
                        "NOT_APPLICABLE",
                        evidence_path="na_15_identifier.json",
                    )
                ),
            ],
        )
        assert _item(sc.evaluate(payload), 15)["status"] == "NOT_APPLICABLE"


class TestRealityItems:
    def _three(self, item_id, decision, *, evidence_path="capacity.json", signed_at="2026-12-01"):
        return [
            _sign(
                _signoff(item_id, role, decision, evidence_path=evidence_path, signed_at=signed_at),
                f"{item_id}-{role}.json",
            )
            for role in ("risk", "compliance", "operations")
        ]

    def test_all_pass_completed_true_gives_pass(self):
        payload = _payload(evidence=_reality_evidence(), signoffs=self._three(26, "PASS"))
        item = _item(sc.evaluate(payload), 26)
        assert item["status"] == "PASS"
        assert isinstance(item["signoff"], list) and len(item["signoff"]) == 3

    def test_mixed_pass_waived_gives_waived(self):
        signoffs = self._three(26, "PASS")
        signoffs[0] = _sign(
            _signoff(26, "risk", "WAIVED", evidence_path="capacity.json"), "26-risk.json"
        )
        payload = _payload(evidence=_reality_evidence(), signoffs=signoffs)
        assert _item(sc.evaluate(payload), 26)["status"] == "WAIVED"

    def test_all_na_gives_not_applicable(self):
        payload = _payload(evidence=_reality_evidence(), signoffs=self._three(26, "NOT_APPLICABLE"))
        assert _item(sc.evaluate(payload), 26)["status"] == "NOT_APPLICABLE"

    def test_pass_and_na_mix_fails_inconsistent(self):
        signoffs = self._three(26, "PASS")
        signoffs[2] = _sign(
            _signoff(26, "operations", "NOT_APPLICABLE", evidence_path="capacity.json"),
            "26-operations.json",
        )
        payload = _payload(evidence=_reality_evidence(), signoffs=signoffs)
        item = _item(sc.evaluate(payload), 26)
        assert item["status"] == "FAIL" and item["reason_code"] == "inconsistent_signoff"

    def test_all_pass_but_completed_false_fails_inconsistent_evidence(self):
        ev = _reality_evidence()
        ev["capacity_curve.json"] = _ev(
            "reality.capacity.v1", completed=False, reason="容量测试未做"
        )
        payload = _payload(evidence=ev, signoffs=self._three(26, "PASS"))
        item = _item(sc.evaluate(payload), 26)
        assert item["status"] == "FAIL"
        assert item["reason_code"] == "inconsistent_evidence"

    def test_missing_third_party_fails_missing_signoff(self):
        signoffs = self._three(26, "PASS")[:2]
        payload = _payload(evidence=_reality_evidence(), signoffs=signoffs)
        item = _item(sc.evaluate(payload), 26)
        assert item["status"] == "FAIL"
        assert item["reason_code"] == "missing_signoff"

    def test_expired_signoff_fails(self):
        payload = _payload(
            evidence=_reality_evidence(),
            signoffs=self._three(26, "PASS", signed_at="2025-01-01"),
            as_of=AS_OF,
        )
        item = _item(sc.evaluate(payload), 26)
        assert item["status"] == "FAIL" and item["reason_code"] == "signoff_expired"

    def test_evidence_schema_violations(self):
        bad = _reality_evidence()
        bad["exit_policy.json"] = _ev(
            "reality.exit.v1",
            completed=True,
            reason="",
            triggers={
                "consecutive_loss_days": 20,
                "cumulative_drawdown": -0.1,
                "sharpe_decay": None,
                "market_regime_change": "x",
            },
        )
        payload = _payload(
            evidence=bad, signoffs=self._three(28, "PASS", evidence_path="exit.json")
        )
        item = _item(sc.evaluate(payload), 28)
        assert item["status"] == "FAIL" and item["reason_code"] == "invalid_evidence"

    def test_paper_live_span_must_be_28_days(self):
        bad = _reality_evidence()
        bad["paper_live.json"] = _ev(
            "reality.paper_live.v1",
            completed=True,
            reason="",
            paper={"start": "2026-01-01", "end": "2026-01-20"},
            small_live={"start": "2026-01-21", "end": "2026-03-01"},
            oos_consistent=True,
        )
        payload = _payload(
            evidence=bad, signoffs=self._three(29, "PASS", evidence_path="paper_live.json")
        )
        item = _item(sc.evaluate(payload), 29)
        assert item["status"] == "FAIL" and item["reason_code"] == "invalid_evidence"

    def test_dsr_limitations_auto_metrics_filled(self):
        payload = _payload(
            evidence=_reality_evidence(), signoffs=self._three(30, "PASS", evidence_path="dsr.json")
        )
        item = _item(sc.evaluate(payload), 30)
        assert item["status"] == "PASS"
        assert item["metrics"]["iid_assumed"] is True
        assert "sigma_sr" in item["metrics"] and "narrow" in item["metrics"]


class TestReadOnlyAndNoForgery:
    def test_no_signoff_generation_api_exposed(self):
        public = [name.lower() for name in dir(sc) if not name.startswith("_")]
        for banned in ("write_signoff", "generate_signoff", "issue_signoff"):
            assert not any(banned in name for name in public), banned

    def test_signoff_validation_is_pure(self):
        src = inspect.getsource(sc)
        assert "open(" not in src
        assert ".write_text(" not in src and ".write(" not in src
