# -*- coding: utf-8 -*-
"""#14 覆盖率对账证据单测（coverage_report.json schema 正/负例 + junit 映射）。"""

from __future__ import annotations

import pytest
from btf.analytics import selfcheck as sc

pytestmark = [pytest.mark.l1]

RUN_ID = "r_coverage"


def _junit_coverage() -> list[dict]:
    item14 = next(it for it in sc.SELFCHECK_ITEMS if it["id"] == 14)
    cases = []
    for spec in item14["required_tests"]:
        mod, fn = spec.split("::", 1)
        cases.append({"classname": mod, "name": fn, "status": "passed"})
    return cases


def _coverage(**overrides) -> dict:
    data = {
        "schema_version": "coverage.v1",
        "run_id": RUN_ID,
        "universe": "all_a_share",
        "n_listed_total": 5000,
        "n_delisted_included": 120,
        "n_delisted_missing": 0,
        "reconciled": True,
        "method": "stock_basic+delist_audit+trade_cal",
        "as_of": "2026-12-17",
    }
    data.update(overrides)
    return {"ok": True, "error": "", "data": data}


def _payload(*, junit=None, evidence=None):
    return {
        "run_id": RUN_ID,
        "as_of": "2026-12-17",
        "manifest": {
            "config_effective": {
                "run": {"strategy": "m:C", "strategy_paths": ["x"], "price_view": "nominal"}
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
        "junit": _junit_coverage() if junit is None else junit,
        "junit_errors": [],
        "evidence": evidence if evidence is not None else {"coverage_report.json": _coverage()},
        "evidence_files": ["coverage_report.json"],
        "signoffs": [],
        "sources": {"btf/x.py": "X = 1\n"},
        "scan": {"scanned_files": 1, "strategy_source_missing": False},
        "whitelist": {
            "source": "tools/selfcheck_whitelist.json",
            "ok": True,
            "data": {"schema_version": "selfcheck_whitelist.v1", "entries": []},
            "error": "",
        },
    }


def _item14(report):
    return report["items"][13]


def test_coverage_report_valid_passes():
    item = _item14(sc.evaluate(_payload()))
    assert item["status"] == "PASS"
    assert item["metrics"]["reconciled"] is True
    assert item["metrics"]["n_delisted_missing"] == 0


@pytest.mark.parametrize(
    "overrides",
    [
        {"reconciled": False},
        {"n_delisted_missing": 3},
        {"run_id": "other_run"},
        {"universe": ""},
        {"n_listed_total": -1},
        {"method": ""},
        {"as_of": "2026/12/17"},
    ],
)
def test_coverage_report_invalid_field_fails(overrides):
    item = _item14(sc.evaluate(_payload(evidence={"coverage_report.json": _coverage(**overrides)})))
    assert item["status"] == "FAIL"
    assert item["reason_code"] == "invalid_evidence"


def test_coverage_report_schema_version_mismatch_fails():
    bad = _coverage()
    bad["data"]["schema_version"] = "coverage.v0"
    item = _item14(sc.evaluate(_payload(evidence={"coverage_report.json": bad})))
    assert item["status"] == "FAIL" and item["reason_code"] == "invalid_evidence"


def test_coverage_report_missing_fails_missing_evidence():
    item = _item14(sc.evaluate(_payload(evidence={})))
    assert item["status"] == "FAIL" and item["reason_code"] == "missing_evidence"


def test_junit_missing_or_failed_fails():
    item = _item14(sc.evaluate(_payload(junit=[])))
    assert item["status"] == "FAIL" and item["reason_code"] == "missing_evidence"
    failed = _junit_coverage()
    failed[0]["status"] = "failed"
    item = _item14(sc.evaluate(_payload(junit=failed)))
    assert item["status"] == "FAIL" and item["reason_code"] == "test_failed"
