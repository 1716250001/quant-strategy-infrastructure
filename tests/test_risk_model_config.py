# -*- coding: utf-8 -*-
"""REQ-20261219-01 D1/B3-A T1：`risk_budget.v1` 配置/加载器 fail-loud 契约。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from risk_model.config import (
    DEFS_KEYS,
    REQUIRED_CHANGE_LOG_KEYS,
    REQUIRED_DEGRADATION_KEYS,
    REQUIRED_PROFILE_KEYS,
    REQUIRED_RELAXATION_KEYS,
    REQUIRED_TOP_KEYS,
    RiskBudgetConfigError,
    RiskBudgetDisabledError,
    load_risk_budget,
)

_PACKAGE_DIR = Path(__file__).resolve().parents[1] / "risk_model"
_DEFAULT_CONFIG = _PACKAGE_DIR / "config" / "risk_budget.v1.json"
_SCHEMA = _PACKAGE_DIR / "schemas" / "risk_budget.v1.schema.json"

_EXPECTED_CAPS = {
    "cap85": {"PC1": 0.85, "PC2": 0.25, "PC3": 0.15, "PC4": 0.10, "PC5": 0.10, "residual": 0.20},
    "cap80": {"PC1": 0.80, "PC2": 0.25, "PC3": 0.15, "PC4": 0.10, "PC5": 0.10, "residual": 0.20},
}


def _default_payload() -> dict:
    return json.loads(_DEFAULT_CONFIG.read_text(encoding="utf-8"))


def _write(path: Path, payload: dict) -> Path:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _expect_error(
    tmp_path: Path,
    payload: dict,
    fragment: str | None = None,
    *,
    as_of: str = "2026-12-20",
    allow_future: bool = False,
) -> RiskBudgetConfigError:
    path = _write(tmp_path / "cfg.json", payload)
    with pytest.raises(RiskBudgetConfigError) as excinfo:
        load_risk_budget(path, as_of=as_of, allow_future=allow_future)
    if fragment is not None:
        assert fragment in str(excinfo.value), str(excinfo.value)
    return excinfo.value


def test_default_config_loads_and_matches_contract():
    cfg = load_risk_budget(as_of="2026-12-20")
    assert cfg.schema_version == "risk_budget.v1"
    assert cfg.file_version == 1
    assert cfg.effective_from == "2026-12-20"
    assert cfg.enabled is False
    assert cfg.degradation() == {"policy": "legacy_haircut", "haircut": 0.8}
    assert cfg.relaxation.enabled is False
    assert cfg.relaxation.approver is None
    assert cfg.relaxation.why is None
    assert cfg.relaxation.change_log[0]["to"] == {"enabled": False}
    assert [p.id for p in cfg.profiles] == ["cap85", "cap80"]
    assert cfg.profiles[0].caps == _EXPECTED_CAPS["cap85"]
    assert cfg.profiles[1].caps == _EXPECTED_CAPS["cap80"]
    assert list(cfg.profiles[0].caps) == ["PC1", "PC2", "PC3", "PC4", "PC5", "residual"]
    for profile in cfg.profiles:
        assert profile.owner == "风控负责人"
        assert profile.approver == "风控负责人（待确认）"
        assert profile.approval_status == "pending_confirmation"
        assert profile.version == 1
        assert profile.expired is False
        assert profile.effective is True
        assert profile.change_log[0]["at"] == "2026-12-20"
    expected_sha = "sha256:" + hashlib.sha256(_DEFAULT_CONFIG.read_bytes()).hexdigest()
    assert cfg.file_sha256 == expected_sha
    assert cfg.source == "default"
    assert cfg.as_of == "2026-12-20"
    assert cfg.warnings == ()

    meta = cfg.meta()
    assert list(meta) == [
        "schema_version",
        "file_version",
        "config_version",
        "file_sha256",
        "source",
        "as_of",
        "enabled",
        "degradation",
        "relaxation",
        "approval_status",
    ]
    assert meta["config_version"] == {"cap85": 1, "cap80": 1}
    assert meta["file_sha256"] == expected_sha
    assert meta["source"] == "default"
    assert meta["as_of"] == "2026-12-20"
    assert meta["enabled"] is False
    assert meta["degradation"] == {"policy": "legacy_haircut", "haircut": 0.8}
    assert meta["relaxation"] == {"enabled": False, "approver": None, "why": None, "version": 1}
    assert meta["approval_status"] == {
        "cap85": "pending_confirmation",
        "cap80": "pending_confirmation",
        "relaxation": "pending_confirmation",
    }


def test_disabled_gate_requires_explicit_enable():
    cfg = load_risk_budget(as_of="2026-12-20")
    with pytest.raises(RiskBudgetDisabledError) as excinfo:
        cfg.profile("cap85")
    assert "RISK_BUDGET_DISABLED" in str(excinfo.value)
    profile = cfg.profile("cap85", explicit_enable=True)
    assert profile.id == "cap85"
    assert profile.approval_status == "pending_confirmation"
    with pytest.raises(RiskBudgetConfigError):
        cfg.profile("not_exist", explicit_enable=True)


def test_enabled_in_config_allows_profile_without_explicit_flag(tmp_path):
    payload = _default_payload()
    payload["enabled"] = True
    cfg = load_risk_budget(_write(tmp_path / "cfg.json", payload), as_of="2026-12-20")
    assert cfg.profile("cap85").id == "cap85"
    assert cfg.meta()["enabled"] is True


def test_schema_file_isomorphic_with_loader_constants():
    schema = json.loads(_SCHEMA.read_text(encoding="utf-8"))
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(REQUIRED_TOP_KEYS)
    assert set(schema["$defs"]) == set(DEFS_KEYS)
    defs = schema["$defs"]
    assert set(defs["profile"]["required"]) == set(REQUIRED_PROFILE_KEYS)
    assert set(defs["relaxation"]["required"]) == set(REQUIRED_RELAXATION_KEYS)
    assert set(defs["degradation"]["required"]) == set(REQUIRED_DEGRADATION_KEYS)
    assert set(defs["change_log_entry"]["required"]) == set(REQUIRED_CHANGE_LOG_KEYS)
    assert set(defs["relaxation_change_log_entry"]["required"]) == set(REQUIRED_CHANGE_LOG_KEYS)
    assert defs["profile"]["additionalProperties"] is False
    assert defs["factor_caps"]["additionalProperties"] is False
    assert list(defs["factor_caps"]["required"]) == ["PC1", "PC2", "PC3", "PC4", "PC5", "residual"]


def test_missing_fields_fail_loud(tmp_path):
    payload = _default_payload()
    del payload["degradation"]
    _expect_error(tmp_path, payload, "缺少必填字段 degradation")

    payload = _default_payload()
    del payload["profiles"][0]["approver"]
    _expect_error(tmp_path, payload, "approver")

    payload = _default_payload()
    del payload["profiles"][0]["caps"]["PC5"]
    _expect_error(tmp_path, payload, "PC5")

    payload = _default_payload()
    del payload["relaxation"]["change_log"][0]["why"]
    _expect_error(tmp_path, payload, "why")


def test_invalid_json_utf8_and_missing_file(tmp_path):
    bad_json = tmp_path / "bad.json"
    bad_json.write_bytes(b"{bad json")
    with pytest.raises(RiskBudgetConfigError, match="非法 JSON"):
        load_risk_budget(bad_json, as_of="2026-12-20")

    bad_utf8 = tmp_path / "bad_utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\x00\x01")
    with pytest.raises(RiskBudgetConfigError, match="UTF-8"):
        load_risk_budget(bad_utf8, as_of="2026-12-20")

    with pytest.raises(RiskBudgetConfigError, match="不可读"):
        load_risk_budget(tmp_path / "missing.json", as_of="2026-12-20")


def test_unknown_fields_fail_loud(tmp_path):
    payload = _default_payload()
    payload["extra_top"] = 1
    _expect_error(tmp_path, payload, "未知字段 extra_top")

    payload = _default_payload()
    payload["profiles"][0]["extra_profile"] = 1
    _expect_error(tmp_path, payload, "未知字段 extra_profile")

    payload = _default_payload()
    payload["profiles"][0]["caps"]["industry"] = 0.1
    _expect_error(tmp_path, payload, "industry")

    payload = _default_payload()
    payload["degradation"]["extra"] = 1
    _expect_error(tmp_path, payload, "未知字段 extra")


def test_duplicate_profile_id_fails_loud(tmp_path):
    payload = _default_payload()
    payload["profiles"].append(json.loads(json.dumps(payload["profiles"][0])))
    _expect_error(tmp_path, payload, "重复")


def test_caps_numeric_finite_and_range(tmp_path):
    cases = [
        ("0.85", "须为数值"),
        (True, "须为数值"),
        (float("nan"), "有限数值"),
        (float("inf"), "有限数值"),
        (0.0, "0 < cap <= 1"),
        (-0.1, "0 < cap <= 1"),
        (1.01, "0 < cap <= 1"),
    ]
    for bad_value, fragment in cases:
        payload = _default_payload()
        payload["profiles"][0]["caps"]["PC1"] = bad_value
        _expect_error(tmp_path, payload, fragment)


def test_sum_caps_must_be_strictly_greater_than_one(tmp_path):
    legacy_090 = {
        "PC1": 0.35,
        "PC2": 0.20,
        "PC3": 0.12,
        "PC4": 0.08,
        "PC5": 0.05,
        "residual": 0.10,
    }
    payload = _default_payload()
    payload["profiles"][0]["caps"] = legacy_090
    err = _expect_error(tmp_path, payload, "sum(caps)")
    assert "> 1.0" in str(err)

    normalized_one = {
        "PC1": 0.5,
        "PC2": 0.25,
        "PC3": 0.125,
        "PC4": 0.0625,
        "PC5": 0.03125,
        "residual": 0.03125,
    }
    payload = _default_payload()
    payload["profiles"][0]["caps"] = normalized_one
    _expect_error(tmp_path, payload, "sum(caps)")


def test_version_and_change_log_at_strictly_ascending(tmp_path):
    payload = _default_payload()
    payload["profiles"][0]["version"] = 2
    _expect_error(tmp_path, payload, "version")

    payload = _default_payload()
    first = payload["profiles"][0]["change_log"][0]
    second = json.loads(json.dumps(first))
    payload["profiles"][0]["change_log"] = [first, second]
    payload["profiles"][0]["version"] = 2
    _expect_error(tmp_path, payload, "严格升序")

    payload = _default_payload()
    first = payload["profiles"][0]["change_log"][0]
    second = json.loads(json.dumps(first))
    second["at"] = "2026-12-19"
    payload["profiles"][0]["change_log"] = [first, second]
    payload["profiles"][0]["version"] = 2
    _expect_error(tmp_path, payload, "严格升序")


def test_expiry_validation_and_expired_semantics(tmp_path):
    payload = _default_payload()
    payload["profiles"][0]["expiry"] = "2026-12-20"
    _expect_error(tmp_path, payload, "expiry")

    payload = _default_payload()
    payload["profiles"][0]["expiry"] = "2026-12-19"
    _expect_error(tmp_path, payload, "expiry")

    payload = _default_payload()
    payload["profiles"][0]["effective_from"] = "2026-12-01"
    payload["profiles"][0]["expiry"] = "2026-12-19"
    path = _write(tmp_path / "expired.json", payload)
    cfg = load_risk_budget(path, as_of="2026-12-20")
    expired = next(p for p in cfg.profiles if p.id == "cap85")
    active = next(p for p in cfg.profiles if p.id == "cap80")
    assert expired.expired is True
    assert expired.effective is False
    assert active.expired is False
    assert active.effective is True
    assert cfg.warnings == ("WARN_EXPIRED:cap85 expiry=2026-12-19 < as_of=2026-12-20",)
    with pytest.raises(RiskBudgetConfigError, match="未生效"):
        cfg.profile("cap85", explicit_enable=True)


def test_approver_missing_or_blank_fails_loud(tmp_path):
    payload = _default_payload()
    payload["profiles"][0]["approver"] = ""
    _expect_error(tmp_path, payload, "approver")

    payload = _default_payload()
    payload["profiles"][0]["approver"] = "   "
    _expect_error(tmp_path, payload, "approver")

    payload = _default_payload()
    payload["profiles"][0]["change_log"][0]["approver"] = None
    _expect_error(tmp_path, payload, "approver")

    payload = _default_payload()
    payload["profiles"][0]["owner"] = ""
    _expect_error(tmp_path, payload, "owner")


def test_degradation_policy_and_haircut_fixed(tmp_path):
    payload = _default_payload()
    payload["degradation"]["policy"] = "none"
    _expect_error(tmp_path, payload, "degradation.policy")

    payload = _default_payload()
    payload["degradation"]["haircut"] = 0.7
    _expect_error(tmp_path, payload, "degradation.haircut")

    payload = _default_payload()
    payload["degradation"]["haircut"] = "0.8"
    _expect_error(tmp_path, payload, "degradation.haircut")


def test_effective_from_future_and_allow_future(tmp_path):
    payload = _default_payload()
    _expect_error(tmp_path, payload, "晚于 as_of", as_of="2026-12-19")
    path = _write(tmp_path / "cfg.json", payload)
    cfg = load_risk_budget(path, as_of="2026-12-19", allow_future=True)
    assert cfg.as_of == "2026-12-19"
    profile = next(p for p in cfg.profiles if p.id == "cap85")
    assert profile.effective is False
    with pytest.raises(RiskBudgetConfigError, match="未生效"):
        cfg.profile("cap85", explicit_enable=True)

    payload = _default_payload()
    payload["profiles"][0]["effective_from"] = "2027-01-01"
    _expect_error(tmp_path, payload, "晚于 as_of", as_of="2026-12-20")


def test_relaxation_requires_confirmed_approval_when_enabled(tmp_path):
    payload = _default_payload()
    payload["relaxation"]["enabled"] = True
    _expect_error(tmp_path, payload, "relaxation.approver")

    payload = _default_payload()
    payload["relaxation"]["enabled"] = True
    payload["relaxation"]["approver"] = "风控负责人（待确认）"
    payload["relaxation"]["why"] = "单测"
    _expect_error(tmp_path, payload, "待确认")

    payload = _default_payload()
    payload["relaxation"]["enabled"] = True
    payload["relaxation"]["approver"] = "风控负责人"
    _expect_error(tmp_path, payload, "relaxation.why")

    payload = _default_payload()
    payload["relaxation"]["enabled"] = True
    payload["relaxation"]["approver"] = "风控负责人"
    payload["relaxation"]["why"] = "单测 fixture：放松阶梯顺序验证"
    cfg = load_risk_budget(_write(tmp_path / "relax.json", payload), as_of="2026-12-20")
    assert cfg.relaxation.enabled is True
    assert cfg.relaxation.approval_status == "confirmed"
    assert cfg.meta()["approval_status"]["relaxation"] == "confirmed"


def test_as_of_required_and_validated(tmp_path):
    with pytest.raises(RiskBudgetConfigError, match="as_of"):
        load_risk_budget(as_of="2026/12/20")
    path = _write(tmp_path / "cfg.json", _default_payload())
    cfg = load_risk_budget(path, as_of="2026-12-20")
    assert cfg.source.endswith("cfg.json")
