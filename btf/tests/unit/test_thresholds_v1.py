# -*- coding: utf-8 -*-
"""L1 单测：thresholds.v1 加载/校验/过期/白名单（REQ-20261218-02 D2 / B6-1）。

覆盖 03 §12.3 全部 fail-loud 契约与 §12.6 清单：
    - 默认包内加载（14 规则、file_sha256 稳定、source="default"）；
    - schema 非法（坏 JSON / 缺字段 / 多字段 / 坏 enum / schema_version 错）；
    - 未来生效 → ConfigError（allow_future=True 放行）；
    - 过期 → expired=true / effective=false / WARN_EXPIRED 且不参与告警；
    - version != len(change_log)、change_log.at 非严格升序 → ConfigError；
    - 路径白名单（显式 path / 环境变量 BTF_THRESHOLDS_PATH 越界 → ConfigError）；
    - L5_single_weight_p1 缺失 / 非独立硬上限 / 超 [0.10, 0.25] → ConfigError；
    - enabled=false → 标记不生效；meta() 可序列化。
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
from pathlib import Path

import pytest
from btf.config import thresholds as thr_mod
from btf.config.loader import from_env, load_config
from btf.config.thresholds import load_thresholds
from btf.config.validation import ConfigError

pytestmark = [pytest.mark.l1]

AS_OF = "2026-12-18"
DEFAULT_JSON = Path(thr_mod.__file__).resolve().parent / "thresholds.v1.json"
EXPECTED_IDS = (
    "L2_findings_p1",
    "L4_reject_rate_p1",
    "L4_reject_rate_p0",
    "L4_fill_rate_p2",
    "L5_single_weight_p1",
    "L5_gross_p1",
    "L6_daily_loss_p1",
    "L6_daily_loss_p0",
    "L6_drawdown_soft",
    "L6_drawdown_hard",
    "L6_rolling_sharpe_neg_ratio_p2",
    "L6_total_cost_high",
    "L6_psr_low",
    "L6_dsr_low",
)


def _default_payload() -> dict:
    return json.loads(DEFAULT_JSON.read_text(encoding="utf-8"))


def _write_variant(tmp_path: Path, payload: dict | str, name: str = "thresholds_test.json") -> Path:
    path = tmp_path / name
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _rule(payload: dict, rule_id: str) -> dict:
    return next(r for r in payload["rules"] if r["id"] == rule_id)


def _load_variant(
    monkeypatch, tmp_path: Path, payload: dict | str, *, as_of: str = AS_OF, **kwargs
):
    """把 _CONFIG_DIR 指向 tmp（白名单内）后加载变体配置。"""
    monkeypatch.setattr(thr_mod, "_CONFIG_DIR", tmp_path)
    path = _write_variant(tmp_path, payload)
    return load_thresholds(path, as_of=as_of, **kwargs)


# ═════════════════════════════════════════════════════════════
class TestDefaultLoad:
    def test_default_14_rules_and_source(self):
        cfg = load_thresholds(as_of=AS_OF)
        assert cfg.schema_version == "thresholds.v1"
        assert cfg.file_version == 2
        assert cfg.effective_from == "2026-12-18"
        assert cfg.source == "default"
        assert cfg.as_of == AS_OF
        assert cfg.warnings == ()
        assert tuple(r.id for r in cfg.rules) == EXPECTED_IDS
        assert len(cfg.rules) == 14
        expected_sha = "sha256:" + hashlib.sha256(DEFAULT_JSON.read_bytes()).hexdigest()
        assert cfg.file_sha256 == expected_sha
        assert cfg.file_sha256.startswith("sha256:") and len(cfg.file_sha256) == 71

    def test_effective_values_14_keys(self):
        cfg = load_thresholds(as_of=AS_OF)
        values = cfg.effective_values()
        assert set(values) == set(EXPECTED_IDS)
        assert values["L5_single_weight_p1"] == pytest.approx(0.20)
        assert values["L2_findings_p1"] == 0
        assert values["L4_reject_rate_p1"] == pytest.approx(0.05)
        assert values["L4_reject_rate_p0"] == pytest.approx(0.10)
        assert values["L4_fill_rate_p2"] == pytest.approx(0.80)
        assert values["L5_gross_p1"] == pytest.approx(1.05)
        assert values["L6_daily_loss_p1"] == pytest.approx(-0.03)
        assert values["L6_daily_loss_p0"] == pytest.approx(-0.05)
        assert values["L6_drawdown_soft"] == pytest.approx(-0.08)
        assert values["L6_drawdown_hard"] == pytest.approx(-0.15)
        assert values["L6_rolling_sharpe_neg_ratio_p2"] == pytest.approx(0.30)
        assert values["L6_total_cost_high"] == pytest.approx(0.05)
        assert values["L6_psr_low"] == pytest.approx(0.95)
        assert values["L6_dsr_low"] == pytest.approx(0.95)

    def test_l5_hard_limit_flagged_and_governance_fields(self):
        cfg = load_thresholds(as_of=AS_OF)
        l5 = cfg.rule("L5_single_weight_p1")
        assert l5.independent_hard_limit is True
        assert l5.threshold == pytest.approx(0.20)
        assert l5.source == "hard_limit"
        assert l5.expired is False and l5.effective is True
        assert l5.owner and l5.approver and l5.who and l5.why
        assert l5.version == 2 and len(l5.change_log) == 2
        entry = l5.change_log[0]
        assert set(entry) == {"at", "by", "approver", "from", "to", "why"}
        assert entry["approver"] == "风控负责人（待确认）"
        assert entry["from"] is None and entry["to"] == pytest.approx(0.20)
        latest = l5.change_log[1]
        assert set(latest) == {"at", "by", "approver", "from", "to", "why"}
        assert latest["at"] == "2026-12-20"
        assert latest["approver"] == "用户授权（2026-12-20）"
        assert latest["from"] == pytest.approx(0.20) and latest["to"] == pytest.approx(0.20)
        other = cfg.rule("L5_gross_p1")
        assert other.source == "thresholds.v1"
        assert other.independent_hard_limit is False

    def test_meta_shape_and_deterministic(self):
        cfg = load_thresholds(as_of=AS_OF)
        meta = cfg.meta()
        assert set(meta) == {"schema_version", "file_version", "file_sha256", "source", "rules"}
        assert meta["schema_version"] == "thresholds.v1"
        assert meta["file_version"] == 2
        assert meta["file_sha256"] == cfg.file_sha256
        assert meta["source"] == "default"
        assert set(meta["rules"]) == set(EXPECTED_IDS)
        expected_keys = {
            "value",
            "source",
            "severity",
            "action",
            "strategy_value",
            "hard_limit",
            "effective",
            "wide_policy_warning",
            "expired",
            "owner",
            "approver",
            "expiry",
        }
        for rule_id, entry in meta["rules"].items():
            assert set(entry) == expected_keys, rule_id
            assert entry["owner"] == "风控负责人"
            assert entry["approver"] == "用户授权（2026-12-20）"
            assert entry["expiry"] == "2027-03-31"
            assert entry["expired"] is False
            assert entry["wide_policy_warning"] is False
            assert entry["strategy_value"] is None
        l5_meta = meta["rules"]["L5_single_weight_p1"]
        assert l5_meta["value"] == pytest.approx(0.20)
        assert l5_meta["hard_limit"] == pytest.approx(0.20)
        assert l5_meta["source"] == "hard_limit"
        assert l5_meta["effective"] is True
        assert meta["rules"]["L2_findings_p1"]["hard_limit"] is None
        assert meta["rules"]["L2_findings_p1"]["effective"] is True
        # 可序列化 + 幂等
        assert json.loads(json.dumps(meta)) == meta
        assert cfg.meta() == meta
        assert load_thresholds(as_of=AS_OF) == cfg

    def test_default_path_explicit_allowed(self):
        cfg = load_thresholds(DEFAULT_JSON, as_of=AS_OF)
        assert cfg.source == str(DEFAULT_JSON.resolve())
        assert len(cfg.rules) == 14


# ═════════════════════════════════════════════════════════════
class TestPathWhitelist:
    def test_explicit_tmp_path_rejected(self, tmp_path):
        path = _write_variant(tmp_path, _default_payload())
        with pytest.raises(ConfigError, match="白名单"):
            load_thresholds(path, as_of=AS_OF)

    def test_env_path_outside_rejected(self, tmp_path, monkeypatch):
        path = _write_variant(tmp_path, _default_payload())
        monkeypatch.setenv(thr_mod.ENV_PATH, str(path))
        with pytest.raises(ConfigError, match="白名单"):
            load_thresholds(as_of=AS_OF)

    def test_env_path_inside_allowed(self, tmp_path, monkeypatch):
        monkeypatch.setattr(thr_mod, "_CONFIG_DIR", tmp_path)
        payload = _default_payload()
        payload["rules"][0]["why"] += "（env 覆盖）"
        path = _write_variant(tmp_path, payload, name="thresholds_env.json")
        monkeypatch.setenv(thr_mod.ENV_PATH, str(path))
        cfg = load_thresholds(as_of=AS_OF)
        assert cfg.source == str(path.resolve())
        assert cfg.file_sha256 == "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()

    def test_env_path_is_exempt_from_config_layers(self):
        """N-6 回归：BTF_THRESHOLDS_PATH 属路径层专用，不得被 from_env 合并进配置。"""
        env = {"BTF_THRESHOLDS_PATH": str(DEFAULT_JSON)}
        assert from_env(env) == {}
        assert "thresholds_path" not in load_config(environ=env)

    def test_wrong_filename_inside_dir_rejected(self, tmp_path, monkeypatch):
        monkeypatch.setattr(thr_mod, "_CONFIG_DIR", tmp_path)
        path = _write_variant(tmp_path, _default_payload(), name="other.json")
        with pytest.raises(ConfigError, match="thresholds\\*\\.json"):
            load_thresholds(path, as_of=AS_OF)


# ═════════════════════════════════════════════════════════════
class TestFailLoud:
    def test_bad_json(self, monkeypatch, tmp_path):
        with pytest.raises(ConfigError, match="JSON 解析失败"):
            _load_variant(monkeypatch, tmp_path, "{not-json")

    def test_missing_file(self, monkeypatch, tmp_path):
        monkeypatch.setattr(thr_mod, "_CONFIG_DIR", tmp_path)
        with pytest.raises(ConfigError, match="不可读"):
            load_thresholds(tmp_path / "thresholds_missing.json", as_of=AS_OF)

    def test_missing_required_field(self, monkeypatch, tmp_path):
        payload = _default_payload()
        del _rule(payload, "L2_findings_p1")["owner"]
        with pytest.raises(ConfigError, match="owner"):
            _load_variant(monkeypatch, tmp_path, payload)

    def test_unknown_field_rejected(self, monkeypatch, tmp_path):
        payload = _default_payload()
        payload["rules"][0]["unexpected"] = 1
        with pytest.raises(ConfigError, match=r"unexpected|Additional properties"):
            _load_variant(monkeypatch, tmp_path, payload)
        payload2 = _default_payload()
        payload2["extra_top"] = True
        with pytest.raises(ConfigError):
            _load_variant(monkeypatch, tmp_path, payload2)

    def test_bad_enum(self, monkeypatch, tmp_path):
        payload = _default_payload()
        _rule(payload, "L2_findings_p1")["severity"] = "PX"
        with pytest.raises(ConfigError, match="severity"):
            _load_variant(monkeypatch, tmp_path, payload)
        payload2 = _default_payload()
        _rule(payload2, "L2_findings_p1")["comparator"] = "ne"
        with pytest.raises(ConfigError, match="comparator"):
            _load_variant(monkeypatch, tmp_path, payload2)

    def test_schema_version_wrong(self, monkeypatch, tmp_path):
        payload = _default_payload()
        payload["schema_version"] = "thresholds.v2"
        with pytest.raises(ConfigError):
            _load_variant(monkeypatch, tmp_path, payload)

    def test_duplicate_rule_id(self, monkeypatch, tmp_path):
        payload = _default_payload()
        dup = copy.deepcopy(_rule(payload, "L2_findings_p1"))
        payload["rules"].append(dup)
        with pytest.raises(ConfigError, match="重复"):
            _load_variant(monkeypatch, tmp_path, payload)

    def test_version_mismatch_change_log(self, monkeypatch, tmp_path):
        payload = _default_payload()
        _rule(payload, "L2_findings_p1")["version"] = 3
        with pytest.raises(ConfigError, match="version=3 != len\\(change_log\\)=2"):
            _load_variant(monkeypatch, tmp_path, payload)

    def test_change_log_at_not_strictly_ascending(self, monkeypatch, tmp_path):
        payload = _default_payload()
        rule = _rule(payload, "L2_findings_p1")
        entry = dict(rule["change_log"][0])
        rule["change_log"] = [
            {**entry, "at": "2026-12-18"},
            {**entry, "at": "2026-01-01", "from": 0, "to": 0},
        ]
        rule["version"] = 2
        with pytest.raises(ConfigError, match="严格升序"):
            _load_variant(monkeypatch, tmp_path, payload)
        # 相等 at 同样非严格升序
        rule["change_log"] = [{**entry, "at": "2026-12-18"}, {**entry, "at": "2026-12-18"}]
        with pytest.raises(ConfigError, match="严格升序"):
            _load_variant(monkeypatch, tmp_path, payload)

    def test_future_effective_from(self, monkeypatch, tmp_path):
        payload = _default_payload()
        payload["effective_from"] = "2027-01-01"
        with pytest.raises(ConfigError, match="晚于 as_of"):
            _load_variant(monkeypatch, tmp_path, payload)
        cfg = _load_variant(monkeypatch, tmp_path, payload, allow_future=True)
        assert cfg.effective_from == "2027-01-01"

    def test_future_rule_effective_from(self, monkeypatch, tmp_path):
        payload = _default_payload()
        _rule(payload, "L2_findings_p1")["effective_from"] = "2027-01-01"
        with pytest.raises(ConfigError, match="晚于 as_of"):
            _load_variant(monkeypatch, tmp_path, payload)
        cfg = _load_variant(monkeypatch, tmp_path, payload, allow_future=True)
        assert cfg.rule("L2_findings_p1").effective is False

    def test_expiry_not_after_effective_from(self, monkeypatch, tmp_path):
        payload = _default_payload()
        rule = _rule(payload, "L2_findings_p1")
        rule["effective_from"] = "2026-01-01"
        rule["expiry"] = "2026-01-01"
        with pytest.raises(ConfigError, match="不得 ≤"):
            _load_variant(monkeypatch, tmp_path, payload)
        rule["expiry"] = "2025-12-31"
        with pytest.raises(ConfigError, match="不得 ≤"):
            _load_variant(monkeypatch, tmp_path, payload)

    def test_l5_missing(self, monkeypatch, tmp_path):
        payload = _default_payload()
        payload["rules"] = [r for r in payload["rules"] if r["id"] != "L5_single_weight_p1"]
        with pytest.raises(ConfigError, match="缺少独立硬上限规则"):
            _load_variant(monkeypatch, tmp_path, payload)

    def test_l5_not_independent_hard_limit(self, monkeypatch, tmp_path):
        payload = _default_payload()
        del _rule(payload, "L5_single_weight_p1")["independent_hard_limit"]
        with pytest.raises(ConfigError, match="independent_hard_limit"):
            _load_variant(monkeypatch, tmp_path, payload)

    @pytest.mark.parametrize("bad", [0.30, 0.09, 0.26, -0.01])
    def test_l5_threshold_out_of_range(self, monkeypatch, tmp_path, bad):
        payload = _default_payload()
        rule = _rule(payload, "L5_single_weight_p1")
        rule["threshold"] = bad
        rule["change_log"][0]["to"] = bad
        with pytest.raises(ConfigError, match=r"\[0\.1, 0\.25\]"):
            _load_variant(monkeypatch, tmp_path, payload)

    @pytest.mark.parametrize("good", [0.10, 0.25])
    def test_l5_threshold_bounds_allowed(self, monkeypatch, tmp_path, good):
        payload = _default_payload()
        rule = _rule(payload, "L5_single_weight_p1")
        rule["threshold"] = good
        rule["change_log"][0]["to"] = good
        cfg = _load_variant(monkeypatch, tmp_path, payload)
        assert cfg.rule("L5_single_weight_p1").threshold == pytest.approx(good)

    def test_invalid_as_of(self):
        with pytest.raises(ConfigError, match=r"YYYY-MM-DD|日期"):
            load_thresholds(as_of="2026/12/18")


# ═════════════════════════════════════════════════════════════
class TestExpiryAndEnabled:
    def test_expired_rule_warns_and_is_ineffective(self, monkeypatch, tmp_path, caplog):
        payload = _default_payload()
        payload["effective_from"] = "2020-01-01"
        for item in payload["rules"]:
            item["effective_from"] = "2020-01-01"
        rule = _rule(payload, "L2_findings_p1")
        rule["expiry"] = "2026-12-01"
        with caplog.at_level(logging.WARNING, logger="btf.config.thresholds"):
            cfg = _load_variant(monkeypatch, tmp_path, payload, as_of=AS_OF)
        target = cfg.rule("L2_findings_p1")
        assert target.expired is True
        assert target.effective is False
        assert any("WARN_EXPIRED" in w and "L2_findings_p1" in w for w in cfg.warnings)
        assert any("WARN_EXPIRED" in rec.message for rec in caplog.records)
        meta_rule = cfg.meta()["rules"]["L2_findings_p1"]
        assert meta_rule["expired"] is True and meta_rule["effective"] is False
        # 其余规则不受影响
        assert cfg.rule("L4_reject_rate_p1").expired is False
        assert cfg.rule("L4_reject_rate_p1").effective is True
        # 到期日前（as_of 更早）→ 未过期、生效
        cfg_before = _load_variant(monkeypatch, tmp_path, payload, as_of="2026-11-30")
        assert cfg_before.rule("L2_findings_p1").expired is False
        assert cfg_before.rule("L2_findings_p1").effective is True
        assert cfg_before.warnings == ()

    def test_enabled_false_marks_ineffective(self, monkeypatch, tmp_path):
        payload = _default_payload()
        _rule(payload, "L4_reject_rate_p1")["enabled"] = False
        cfg = _load_variant(monkeypatch, tmp_path, payload)
        rule = cfg.rule("L4_reject_rate_p1")
        assert rule.enabled is False and rule.effective is False and rule.expired is False
        assert cfg.meta()["rules"]["L4_reject_rate_p1"]["effective"] is False
