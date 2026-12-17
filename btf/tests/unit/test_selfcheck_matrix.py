# -*- coding: utf-8 -*-
"""回测 30 条自检矩阵与契约单测（T1/T2/T3/T13：矩阵完整性、汇总/退出码、确定性、--as-of）。"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from btf.analytics import selfcheck as sc

pytestmark = [pytest.mark.l1]

BTF_TESTS = Path(__file__).resolve().parents[1]
CODE_ROOT = Path(__file__).resolve().parents[3]


def _module_functions(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
        elif isinstance(node, ast.ClassDef):
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    names.add(child.name)
    return names


def _available_test_names() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for py in sorted(BTF_TESTS.rglob("test_*.py")):
        rel = py.relative_to(BTF_TESTS).with_suffix("")
        out["tests." + ".".join(rel.parts)] = _module_functions(py)
    root_tests = CODE_ROOT / "tests"
    if root_tests.is_dir():
        for py in sorted(root_tests.glob("test_*.py")):
            out[f"tests.{py.stem}"] = _module_functions(py)
    return out


def _payload(as_of: str = "2026-12-17") -> dict:
    return {
        "run_id": "r1",
        "as_of": as_of,
        "manifest": {"config_effective": {"run": {"strategy": "m:C", "strategy_paths": ["x"]}}},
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
        "evidence": {},
        "evidence_files": [],
        "signoffs": [],
        "sources": {"btf/x.py": "x = 1\n"},
        "scan": {"scanned_files": 1, "strategy_source_missing": False},
        "whitelist": {
            "source": "tools/selfcheck_whitelist.json",
            "ok": True,
            "data": {"schema_version": "selfcheck_whitelist.v1", "entries": []},
            "error": "",
        },
    }


class TestMatrixIntegrity:
    def test_exactly_30_items_with_contiguous_ids(self):
        items = sc.SELFCHECK_ITEMS
        assert len(items) == 30
        assert [it["id"] for it in items] == list(range(1, 31))

    def test_group_counts_5_10_10_5(self):
        counts: dict[str, int] = {}
        for it in sc.SELFCHECK_ITEMS:
            counts[it["group"]] = counts.get(it["group"], 0) + 1
            assert sc._GROUP_OF[it["id"]] == it["group"]
        assert counts == {"syntax": 5, "logic_data": 10, "inference": 10, "reality": 5}

    def test_required_fields_valid(self):
        for it in sc.SELFCHECK_ITEMS:
            assert isinstance(it["title"], str) and it["title"].strip()
            assert isinstance(it["threshold"], str) and it["threshold"].strip()
            assert isinstance(it["owner"], str) and it["owner"].strip()
            modes = it["modes"]
            assert modes and len(set(modes)) == len(modes)
            assert all(m in sc.VALID_MODES for m in modes)
            assert list(modes) == sorted(modes)
            assert isinstance(it["evidence"], list) and it["evidence"]
            assert isinstance(it["required_tests"], list)
            if "T" in modes:
                assert it["required_tests"], f"#{it['id']} T 项须有 required_tests"
            assert all(r in sc.SIGNOFF_ROLES for r in it["required_signoff_roles"])
            assert it["required_decision"] in (None, "WAIVED", "NOT_APPLICABLE")
            assert isinstance(it["evidence_files"], list)

    def test_required_tests_format_and_existence(self):
        available = _available_test_names()
        for it in sc.SELFCHECK_ITEMS:
            for spec in it["required_tests"]:
                assert "::" in spec, spec
                mod, fn = spec.split("::", 1)
                assert mod in available, f"#{it['id']} 测试模块不存在：{mod}"
                assert fn in available[mod], f"#{it['id']} 测试函数不存在：{spec}"


class TestSummaryAndExitCode:
    def test_summary_counts_and_exit_code_mapping(self):
        rows = [
            {"status": "PASS"},
            {"status": "PASS"},
            {"status": "WAIVED"},
            {"status": "NOT_APPLICABLE"},
            {"status": "FAIL"},
        ]
        counts = sc.summary_counts(rows)
        assert counts == {"total": 5, "pass": 2, "fail": 1, "waived": 1, "not_applicable": 1}
        assert sc.exit_code({"summary": counts, "errors": []}) == 1
        ok_counts = sc.summary_counts(rows[:4])
        assert sc.exit_code({"summary": ok_counts, "errors": []}) == 0
        assert sc.exit_code({"summary": ok_counts, "errors": ["bad signoff"]}) == 1

    def test_evaluate_always_returns_30_rows_and_summary_matches(self):
        report = sc.evaluate(_payload())
        assert report["schema_version"] == "selfcheck.v1"
        assert len(report["items"]) == 30
        assert [it["item_id"] for it in report["items"]] == list(range(1, 31))
        for it in report["items"]:
            assert it["status"] in sc.VALID_STATUSES
            if it["status"] != "PASS":
                assert it["reason"], f"#{it['item_id']} 非 PASS 必须有 reason"
        counts = sc.summary_counts(report["items"])
        assert report["summary"] == counts
        assert counts["total"] == 30

    def test_empty_run_fails_many_items_no_silent_pass(self):
        report = sc.evaluate(_payload())
        assert report["summary"]["fail"] > 0
        assert sc.exit_code(report) == 1

    def test_format_summary_lists_30_rows(self):
        report = sc.evaluate(_payload())
        text = sc.format_summary(report, "out.json")
        lines = text.splitlines()
        assert len(lines) >= 32
        assert lines[0].startswith("#01 ")
        assert lines[29].startswith("#30 ")
        assert "SUMMARY total=30" in lines[30]
        assert lines[31] == "report: out.json"


class TestDeterminismAndAsOf:
    def test_same_input_same_json_bytes(self):
        payload = _payload()
        a = sc.evaluate(payload)
        b = sc.evaluate(payload)
        assert json.dumps(a, ensure_ascii=False, sort_keys=True) == json.dumps(
            b, ensure_ascii=False, sort_keys=True
        )

    def test_as_of_changes_only_as_of_field_without_signoffs(self):
        a = sc.evaluate(_payload("2026-12-17"))
        b = sc.evaluate(_payload("2026-12-18"))
        assert a["as_of"] == "2026-12-17" and b["as_of"] == "2026-12-18"
        assert [(it["item_id"], it["status"]) for it in a["items"]] == [
            (it["item_id"], it["status"]) for it in b["items"]
        ]

    @pytest.mark.parametrize("value", ["2026-12-17", "2026-01-01"])
    def test_parse_as_of_valid(self, value):
        assert sc.parse_as_of(value) == value

    @pytest.mark.parametrize("value", ["2026/12/17", "20261217", "2026-13-01", "", None, 20261217])
    def test_parse_as_of_invalid(self, value):
        with pytest.raises(ValueError):
            sc.parse_as_of(value)

    def test_payload_missing_as_of_raises(self):
        payload = _payload()
        payload.pop("as_of")
        with pytest.raises(ValueError):
            sc.evaluate(payload)
