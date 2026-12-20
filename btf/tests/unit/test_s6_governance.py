# -*- coding: utf-8 -*-
"""L1 单测：s6_governance 治理校验工具（REQ-20261220-01 B7-A）。

覆盖 03 §4.2/§4.5：
    - 合成全签认 + expiry 未来 → passed=true、rc=0、violations=[]；
    - approver 占位（待确认）/空白/占位词 → APPROVER_UNSIGNED、rc=1；
    - expiry=null → EXPIRY_MISSING；
    - expiry 过去 → EXPIRY_PASSED（loader 警告 + violation）；
    - 默认文件 passed=false 且 violations 与逐规则独立复算一致（不写死数字）；
    - 两次运行 --out/--json 逐字节一致；
    - --thresholds 白名单外 → rc=2；--as-of 非法 → rc=2。
"""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path

import pytest
from btf.config import thresholds as thr_mod
from btf.config.thresholds import load_thresholds

pytestmark = [pytest.mark.l1]

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
TOOL_PATH = TOOLS_DIR / "s6_governance.py"
DEFAULT_JSON = Path(thr_mod.__file__).resolve().parent / "thresholds.v1.json"
AS_OF = "2026-12-20"


def _load_tool():
    spec = importlib.util.spec_from_file_location("btf_s6_governance_tool", TOOL_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


TOOL = _load_tool()


def _default_payload() -> dict:
    return json.loads(DEFAULT_JSON.read_text(encoding="utf-8"))


def _rule(payload: dict, rule_id: str) -> dict:
    return next(r for r in payload["rules"] if r["id"] == rule_id)


def _signed_payload() -> dict:
    payload = copy.deepcopy(_default_payload())
    for rule in payload["rules"]:
        rule["approver"] = "风控负责人"
        rule["expiry"] = "2027-12-31"
        rule["change_log"][0]["approver"] = "风控负责人"
    return payload


def _unsigned_payload() -> dict:
    """合成未签认变体：从默认 deepcopy 回退 approver 占位 / expiry=null / version=1 / 原 1 条。"""
    payload = copy.deepcopy(_default_payload())
    for rule in payload["rules"]:
        rule["approver"] = "风控负责人（待确认）"
        rule["expiry"] = None
        rule["version"] = 1
        rule["change_log"] = rule["change_log"][:1]
    return payload


def _write_variant(tmp_path: Path, payload: dict, name: str = "thresholds_test.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _patch_config_dir(monkeypatch, tmp_path: Path) -> None:
    (tmp_path / "thresholds.v1.json").write_text(
        DEFAULT_JSON.read_text(encoding="utf-8"), encoding="utf-8"
    )
    monkeypatch.setattr(thr_mod, "_CONFIG_DIR", tmp_path)


def _expected_violations(cfg) -> list[tuple[str, str]]:
    tokens = ("待确认", "待签认", "待定", "pending", "tbd")
    expected: list[tuple[str, str]] = []
    for rule in cfg.rules:
        approver = rule.approver.strip()
        if not approver or any(token in approver.lower() for token in tokens):
            expected.append((rule.id, "APPROVER_UNSIGNED"))
        if rule.expiry is None:
            expected.append((rule.id, "EXPIRY_MISSING"))
        elif rule.expiry < cfg.as_of:
            expected.append((rule.id, "EXPIRY_PASSED"))
    expected.sort()
    return expected


# ═════════════════════════════════════════════════════════════
class TestSignedPasses:
    def test_signed_thresholds_passed_rc0_and_shape(self, tmp_path, monkeypatch):
        _patch_config_dir(monkeypatch, tmp_path)
        path = _write_variant(tmp_path, _signed_payload())
        out = tmp_path / "gov.json"
        rc = TOOL.main(["--thresholds", str(path), "--as-of", AS_OF, "--out", str(out)])
        assert rc == 0
        payload = json.loads(out.read_text(encoding="utf-8"))
        assert set(payload) == {
            "schema_version",
            "as_of",
            "thresholds_source",
            "thresholds_file_sha256",
            "file_version",
            "rules_total",
            "violations",
            "violation_counts",
            "passed",
        }
        assert payload["schema_version"] == "governance.v1"
        assert payload["as_of"] == AS_OF
        assert payload["file_version"] == 2
        assert payload["rules_total"] == 14
        assert payload["thresholds_file_sha256"].startswith("sha256:")
        assert payload["violations"] == []
        assert payload["violation_counts"] == {
            "APPROVER_UNSIGNED": 0,
            "EXPIRY_MISSING": 0,
            "EXPIRY_PASSED": 0,
        }
        assert payload["passed"] is True

    def test_json_stdout_equals_out_file_payload(self, tmp_path, monkeypatch, capsys):
        _patch_config_dir(monkeypatch, tmp_path)
        path = _write_variant(tmp_path, _signed_payload())
        out = tmp_path / "gov.json"
        rc = TOOL.main(["--thresholds", str(path), "--as-of", AS_OF, "--out", str(out), "--json"])
        assert rc == 0
        captured = capsys.readouterr().out
        assert json.loads(captured) == json.loads(out.read_text(encoding="utf-8"))


class TestViolationDetection:
    @pytest.mark.parametrize("approver", ["风控负责人（待确认）", "   ", "待定", "pending", "TBD"])
    def test_approver_unsigned(self, tmp_path, monkeypatch, capsys, approver):
        _patch_config_dir(monkeypatch, tmp_path)
        payload = _signed_payload()
        _rule(payload, "L2_findings_p1")["approver"] = approver
        path = _write_variant(tmp_path, payload)
        rc = TOOL.main(["--thresholds", str(path), "--as-of", AS_OF, "--json"])
        assert rc == 1
        out = json.loads(capsys.readouterr().out)
        assert out["passed"] is False
        hits = [v for v in out["violations"] if v["rule_id"] == "L2_findings_p1"]
        assert [v["code"] for v in hits] == ["APPROVER_UNSIGNED"]
        assert out["violation_counts"]["APPROVER_UNSIGNED"] == 1
        assert out["violation_counts"]["EXPIRY_MISSING"] == 0

    def test_expiry_missing_violation(self, tmp_path, monkeypatch, capsys):
        _patch_config_dir(monkeypatch, tmp_path)
        payload = _signed_payload()
        _rule(payload, "L4_reject_rate_p1")["expiry"] = None
        path = _write_variant(tmp_path, payload)
        rc = TOOL.main(["--thresholds", str(path), "--as-of", AS_OF, "--json"])
        assert rc == 1
        out = json.loads(capsys.readouterr().out)
        hits = [v for v in out["violations"] if v["rule_id"] == "L4_reject_rate_p1"]
        assert [v["code"] for v in hits] == ["EXPIRY_MISSING"]
        assert out["violation_counts"]["EXPIRY_MISSING"] == 1
        assert out["passed"] is False

    def test_expiry_passed_violation(self, tmp_path, monkeypatch, capsys):
        _patch_config_dir(monkeypatch, tmp_path)
        payload = _signed_payload()
        payload["effective_from"] = "2020-01-01"
        for rule in payload["rules"]:
            rule["effective_from"] = "2020-01-01"
        _rule(payload, "L6_drawdown_soft")["expiry"] = "2026-12-01"
        path = _write_variant(tmp_path, payload)
        rc = TOOL.main(["--thresholds", str(path), "--as-of", AS_OF, "--json"])
        assert rc == 1
        out = json.loads(capsys.readouterr().out)
        hits = [v for v in out["violations"] if v["rule_id"] == "L6_drawdown_soft"]
        assert [v["code"] for v in hits] == ["EXPIRY_PASSED"]
        assert out["violation_counts"]["EXPIRY_PASSED"] == 1
        assert out["passed"] is False

    def test_default_file_violations_recomputed_not_hardcoded(self, capsys):
        cfg = load_thresholds(as_of=AS_OF)
        recomputed = TOOL.evaluate_governance(cfg)
        assert recomputed["passed"] is True
        assert recomputed["violations"] == []
        rc = TOOL.main(["--as-of", AS_OF, "--json"])
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["passed"] is True
        assert out["violations"] == []
        assert out["violations"] == recomputed["violations"]
        assert out["violation_counts"] == {
            "APPROVER_UNSIGNED": 0,
            "EXPIRY_MISSING": 0,
            "EXPIRY_PASSED": 0,
        }
        assert _expected_violations(cfg) == []

    def test_unsigned_variant_violations_recomputed_not_hardcoded(
        self, tmp_path, monkeypatch, capsys
    ):
        _patch_config_dir(monkeypatch, tmp_path)
        path = _write_variant(tmp_path, _unsigned_payload(), name="thresholds_unsigned.json")
        cfg = load_thresholds(path, as_of=AS_OF)
        rc = TOOL.main(["--thresholds", str(path), "--as-of", AS_OF, "--json"])
        assert rc == 1
        out = json.loads(capsys.readouterr().out)
        assert out["passed"] is False
        expected = _expected_violations(cfg)
        actual = sorted((v["rule_id"], v["code"]) for v in out["violations"])
        assert actual == expected
        assert len(actual) > 0
        assert sum(out["violation_counts"].values()) == len(out["violations"])
        assert set(out["violation_counts"]) == {
            "APPROVER_UNSIGNED",
            "EXPIRY_MISSING",
            "EXPIRY_PASSED",
        }
        for code in ("APPROVER_UNSIGNED", "EXPIRY_MISSING", "EXPIRY_PASSED"):
            assert out["violation_counts"][code] == sum(1 for _, c in actual if c == code)
        keys = [(v["rule_id"], v["code"]) for v in out["violations"]]
        assert keys == sorted(keys)


class TestDeterminismAndErrors:
    def test_byte_identical_out_and_json_twice(self, tmp_path, monkeypatch, capsys):
        _patch_config_dir(monkeypatch, tmp_path)
        path = _write_variant(tmp_path, _signed_payload())
        out1 = tmp_path / "g1.json"
        out2 = tmp_path / "g2.json"
        assert TOOL.main(["--thresholds", str(path), "--as-of", AS_OF, "--out", str(out1)]) == 0
        assert TOOL.main(["--thresholds", str(path), "--as-of", AS_OF, "--out", str(out2)]) == 0
        assert out1.read_bytes() == out2.read_bytes()
        capsys.readouterr()

        assert TOOL.main(["--thresholds", str(path), "--as-of", AS_OF, "--json"]) == 0
        first = capsys.readouterr().out
        assert TOOL.main(["--thresholds", str(path), "--as-of", AS_OF, "--json"]) == 0
        second = capsys.readouterr().out
        assert first == second

    def test_thresholds_outside_whitelist_rc2(self, tmp_path, capsys):
        path = _write_variant(tmp_path, _signed_payload())
        rc = TOOL.main(["--thresholds", str(path), "--as-of", AS_OF])
        assert rc == 2
        assert "白名单" in capsys.readouterr().err

    def test_invalid_as_of_rc2(self, capsys):
        rc = TOOL.main(["--as-of", "2026/12/20"])
        assert rc == 2
        assert "YYYY-MM-DD" in capsys.readouterr().err

    def test_invalid_thresholds_json_rc2(self, tmp_path, monkeypatch, capsys):
        _patch_config_dir(monkeypatch, tmp_path)
        bad = tmp_path / "thresholds_bad.json"
        bad.write_text("{not-json", encoding="utf-8")
        rc = TOOL.main(["--thresholds", str(bad), "--as-of", AS_OF])
        assert rc == 2
        assert "error" in capsys.readouterr().err


class TestStaticGuards:
    FORBIDDEN = (
        "pandas",
        "scipy",
        "pyarrow",
        "subprocess",
        "socket",
        "urllib",
        "requests",
        "http://",
        "https://",
        "broker",
        "place_order",
        "submit_order",
        "create_order",
    )

    def test_tool_sources_no_forbidden_tokens(self):
        for name in ("s6_governance.py", "s6_live_monitor.py", "s6_kill_switch.py"):
            text = (TOOLS_DIR / name).read_text(encoding="utf-8").lower()
            for token in self.FORBIDDEN:
                assert token not in text, f"{name} 含禁用词 {token!r}"
