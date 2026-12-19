# -*- coding: utf-8 -*-
"""监控阈值配置加载器（thresholds.v1；REQ-20261218-02 D2 / B6-1）。

契约（03 §3.3 + §12.2/§12.3）：
    - 默认资源：包内 `btf/config/thresholds.v1.json`（git 版本化；schema 见
      `btf/schemas/thresholds.v1.schema.json`，jsonschema 校验）；
    - 路径覆盖白名单：显式 `path` 或环境变量 `BTF_THRESHOLDS_PATH` 解析后必须
      位于 `btf/btf/config/` 下且文件名匹配 `thresholds*.json`，否则 ConfigError；
    - fail-loud（`btf.config.validation.ConfigError`）：文件缺失/非法 JSON/schema
      不符/未知字段/`schema_version` 错/id 重复/`version != len(change_log)`/
      `change_log.at` 非严格升序/`expiry <= effective_from`/`effective_from` 晚于
      `as_of`（`allow_future=True` 放行）/`L5_single_weight_p1` 缺失或非独立硬上限
      或阈值超出 [0.10, 0.25]；
    - 过期语义：`expiry < as_of` ⇒ 加载成功但该规则 `expired=true`、`effective=false`、
      进入 `warnings`（`WARN_EXPIRED`，并 logger.warning），不参与告警评估
      （不静默继续生效）；
    - 独立硬上限：`L5_single_weight_p1` 标 `source="hard_limit"`（不读策略
      `risk.rules.max_weight`）；策略侧取更严由监控工具在 `thresholds_meta` 计算。

确定性：读取文件原始字节计算 `file_sha256`（`sha256:<hex>`），不写墙钟；
`as_of` 缺省取运行当日 ISO 日期（测试须显式注入）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from btf.config.paths import PACKAGE_ROOT
from btf.config.validation import ConfigError

logger = logging.getLogger(__name__)

#: 契约版本（= schema_version 常量）
SCHEMA_VERSION = "thresholds.v1"
#: 默认阈值文件名（包内资源）
DEFAULT_FILENAME = "thresholds.v1.json"
#: 环境变量覆盖名（白名单同 path）
ENV_PATH = "BTF_THRESHOLDS_PATH"
#: 独立硬上限规则 id（必在、threshold ∈ [HARD_LIMIT_MIN, HARD_LIMIT_MAX]）
HARD_LIMIT_RULE_ID = "L5_single_weight_p1"
HARD_LIMIT_MIN = 0.10
HARD_LIMIT_MAX = 0.25

#: 包内允许的阈值配置目录（显式 path/环境变量覆盖须落此目录下；测试可注入）
_CONFIG_DIR = Path(__file__).resolve().parent
#: 阈值 schema（只读包内资源）
_SCHEMA_PATH = PACKAGE_ROOT / "schemas" / "thresholds.v1.schema.json"


@dataclass(frozen=True)
class ThresholdRule:
    """单条阈值规则（含治理字段与 as_of 求值的过期/生效状态）。"""

    id: str
    layer: str
    metric: str
    comparator: str
    threshold: float
    severity: str
    action: str
    enabled: bool
    owner: str
    who: str
    why: str
    approver: str
    effective_from: str
    expiry: str | None
    version: int
    change_log: tuple[dict[str, Any], ...]
    data_gaps: str | None
    independent_hard_limit: bool
    expired: bool
    effective: bool

    @property
    def source(self) -> str:
        """规则阈值来源：独立硬上限条 → `"hard_limit"`；其余 → `"thresholds.v1"`。"""
        return "hard_limit" if self.independent_hard_limit else SCHEMA_VERSION


@dataclass(frozen=True)
class ThresholdsConfig:
    """加载结果（不可变；`effective_values()` / `meta()` 供 s6_monitor 序列化）。"""

    schema_version: str
    file_version: int
    effective_from: str
    file_sha256: str
    source: str
    as_of: str
    rules: tuple[ThresholdRule, ...]
    warnings: tuple[str, ...] = ()

    def rule(self, rule_id: str) -> ThresholdRule:
        for rule in self.rules:
            if rule.id == rule_id:
                return rule
        raise KeyError(f"阈值规则不存在：{rule_id}")

    def effective_values(self) -> dict[str, float]:
        """全部规则阈值数值 dict（键=rule id；兼容旧 monitor `thresholds` 读取）。"""
        return {rule.id: float(rule.threshold) for rule in self.rules}

    def meta(self) -> dict[str, Any]:
        """`thresholds_meta` 基础骨架（monitor 侧补 `strategy_value`/`wide_policy_warning`）。

        rules[id] 字段：`value/source/severity/action/strategy_value/hard_limit/
        effective/wide_policy_warning/expired/owner/approver/expiry`；
        独立硬上限的 `effective` 为数值（监控侧以 `min(hard_limit, strategy_value)` 覆写），
        其余规则为 bool（是否生效）。
        """
        rules_meta: dict[str, dict[str, Any]] = {}
        for rule in self.rules:
            hard_limit = float(rule.threshold) if rule.independent_hard_limit else None
            rules_meta[rule.id] = {
                "value": float(rule.threshold),
                "source": rule.source,
                "severity": rule.severity,
                "action": rule.action,
                "strategy_value": None,
                "hard_limit": hard_limit,
                "effective": bool(rule.effective),
                "wide_policy_warning": False,
                "expired": bool(rule.expired),
                "owner": rule.owner,
                "approver": rule.approver,
                "expiry": rule.expiry,
            }
        return {
            "schema_version": self.schema_version,
            "file_version": self.file_version,
            "file_sha256": self.file_sha256,
            "source": self.source,
            "rules": rules_meta,
        }


def _norm_date(value: Any, *, field: str) -> str:
    """`str | date` → `YYYY-MM-DD`（非法格式即 ConfigError）。"""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str) or len(value) != 10:
        raise ConfigError([f"{field}: 日期须为 YYYY-MM-DD，得 {value!r}"])
    try:
        date.fromisoformat(value)
    except ValueError:
        raise ConfigError([f"{field}: 日期非法 {value!r}（须 YYYY-MM-DD）"]) from None
    return value


def _resolve_path(path: str | Path | None) -> tuple[Path, str]:
    """定位阈值配置（白名单：显式/环境变量路径须在 btf/btf/config/ 下 thresholds*.json）。"""
    if path is not None:
        candidate: Path | str = path
        explicit = True
    else:
        env_val = os.environ.get(ENV_PATH)
        if env_val:
            candidate = env_val
            explicit = True
        else:
            return (_CONFIG_DIR / DEFAULT_FILENAME).resolve(), "default"
    assert explicit
    raw_path = Path(candidate)
    try:
        resolved = raw_path.resolve()
    except OSError as exc:
        raise ConfigError([f"thresholds 路径非法：{candidate!r}（{exc}）"]) from None
    config_dir = _CONFIG_DIR.resolve()
    try:
        rel = resolved.relative_to(config_dir)
    except ValueError:
        raise ConfigError(
            [
                f"thresholds 路径白名单：{resolved} 不在 {config_dir} 下"
                f"（仅允许该目录内 thresholds*.json）"
            ]
        ) from None
    if (
        len(rel.parts) != 1
        or not resolved.name.startswith("thresholds")
        or resolved.suffix != ".json"
    ):
        raise ConfigError(
            [
                f"thresholds 路径白名单：{resolved.name!r} 须匹配 thresholds*.json"
                f" 且直接位于 {config_dir} 下"
            ]
        )
    return resolved, str(resolved)


def _schema_problems(payload: Any) -> list[str]:
    """schema 校验（Draft202012Validator；违例全量聚合为可读列表）。"""
    schema = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(payload), key=lambda e: [str(p) for p in e.absolute_path])
    problems: list[str] = []
    for err in errors:
        where = ".".join(str(p) for p in err.absolute_path) or "<顶层>"
        problems.append(f"{where}: {err.message}")
    return problems


def _parse_thresholds(
    raw: bytes, *, source: str, as_of: str, allow_future: bool
) -> ThresholdsConfig:
    """字节流 → ThresholdsConfig（schema + 语义两级 fail-loud）。"""
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError([f"thresholds JSON 解析失败（source={source}）：{exc}"]) from None
    problems = _schema_problems(payload)
    if problems:
        raise ConfigError([f"thresholds schema 校验失败（source={source}）", *problems])

    assert isinstance(payload, Mapping)
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise ConfigError(
            [f"schema_version 须为 {SCHEMA_VERSION!r}，得 {payload.get('schema_version')!r}"]
        )
    top_effective = _norm_date(payload["effective_from"], field="effective_from")
    if top_effective > as_of and not allow_future:
        raise ConfigError(
            [
                f"effective_from={top_effective} 晚于 as_of={as_of}"
                "（未来生效配置；确需加载请 allow_future=True）"
            ]
        )
    file_version = int(payload["file_version"])
    if file_version < 1:
        raise ConfigError([f"file_version 须 ≥1，得 {file_version}"])

    rules: list[ThresholdRule] = []
    seen: set[str] = set()
    warnings: list[str] = []
    rule_problems: list[str] = []
    for idx, item in enumerate(payload["rules"]):
        rule_id = str(item["id"])
        if rule_id in seen:
            rule_problems.append(f"rules[{idx}].id: 规则 id 重复 {rule_id!r}")
            continue
        seen.add(rule_id)
        eff_from = _norm_date(item["effective_from"], field=f"{rule_id}.effective_from")
        if eff_from > as_of and not allow_future:
            rule_problems.append(
                f"rules[{idx}].effective_from: {rule_id} effective_from={eff_from} "
                f"晚于 as_of={as_of}（未来生效；确需加载请 allow_future=True）"
            )
        expiry_raw = item.get("expiry")
        expiry: str | None = None
        if expiry_raw is not None:
            expiry = _norm_date(expiry_raw, field=f"{rule_id}.expiry")
            if expiry <= eff_from:
                rule_problems.append(
                    f"rules[{idx}].expiry: {rule_id} expiry={expiry} 不得 ≤ effective_from={eff_from}"
                )
        version = int(item["version"])
        change_log = [dict(entry) for entry in item["change_log"]]
        if version != len(change_log):
            rule_problems.append(
                f"rules[{idx}].version: {rule_id} version={version} != len(change_log)="
                f"{len(change_log)}"
            )
        ats = [str(entry["at"]) for entry in change_log]
        for i in range(1, len(ats)):
            if not ats[i] > ats[i - 1]:
                rule_problems.append(
                    f"rules[{idx}].change_log: {rule_id} change_log.at 须严格升序"
                    f"（{ats[i - 1]!r} → {ats[i]!r} 非升序）"
                )
                break
        threshold = float(item["threshold"])
        if not isinstance(item["threshold"], (int, float)) or isinstance(item["threshold"], bool):
            rule_problems.append(f"rules[{idx}].threshold: {rule_id} 须为数值")
        expired = expiry is not None and expiry < as_of
        enabled = bool(item["enabled"])
        effective = enabled and not expired and as_of >= eff_from
        if expired:
            warnings.append(
                f"WARN_EXPIRED: {rule_id} expiry={expiry} < as_of={as_of}（不参与告警评估）"
            )
        rules.append(
            ThresholdRule(
                id=rule_id,
                layer=str(item["layer"]),
                metric=str(item["metric"]),
                comparator=str(item["comparator"]),
                threshold=threshold,
                severity=str(item["severity"]),
                action=str(item["action"]),
                enabled=enabled,
                owner=str(item["owner"]),
                who=str(item["who"]),
                why=str(item["why"]),
                approver=str(item["approver"]),
                effective_from=eff_from,
                expiry=expiry,
                version=version,
                change_log=tuple(change_log),
                data_gaps=item.get("data_gaps"),
                independent_hard_limit=bool(item.get("independent_hard_limit", False)),
                expired=expired,
                effective=effective,
            )
        )

    # 独立硬上限校验（L5_single_weight_p1 必须在、必须独立、阈值限于 [0.10, 0.25]）
    l5 = next((r for r in rules if r.id == HARD_LIMIT_RULE_ID), None)
    if l5 is None:
        rule_problems.append(f"缺少独立硬上限规则 {HARD_LIMIT_RULE_ID}")
    else:
        if not l5.independent_hard_limit:
            rule_problems.append(
                f"{HARD_LIMIT_RULE_ID}: 须声明 independent_hard_limit=true（独立硬上限，"
                "不读策略 risk.rules.max_weight）"
            )
        if not (HARD_LIMIT_MIN <= l5.threshold <= HARD_LIMIT_MAX):
            rule_problems.append(
                f"{HARD_LIMIT_RULE_ID}: threshold={l5.threshold} 超出允许区间 "
                f"[{HARD_LIMIT_MIN}, {HARD_LIMIT_MAX}]"
            )
    if rule_problems:
        raise ConfigError(rule_problems)

    file_sha256 = "sha256:" + hashlib.sha256(raw).hexdigest()
    return ThresholdsConfig(
        schema_version=SCHEMA_VERSION,
        file_version=file_version,
        effective_from=top_effective,
        file_sha256=file_sha256,
        source=source,
        as_of=as_of,
        rules=tuple(rules),
        warnings=tuple(warnings),
    )


def load_thresholds(
    path: str | Path | None = None,
    *,
    as_of: str | date | None = None,
    allow_future: bool = False,
) -> ThresholdsConfig:
    """加载并校验 `thresholds.v1`（默认包内资源；见模块 docstring 的白名单与 fail-loud 契约）。"""
    as_of_str = _norm_date(date.today() if as_of is None else as_of, field="as_of")
    resolved, source = _resolve_path(path)
    try:
        raw = resolved.read_bytes()
    except OSError as exc:
        raise ConfigError([f"thresholds 文件不可读：{resolved}（{exc}）"]) from None
    config = _parse_thresholds(raw, source=source, as_of=as_of_str, allow_future=allow_future)
    for warning in config.warnings:
        logger.warning("%s", warning)
    return config


__all__ = [
    "DEFAULT_FILENAME",
    "ENV_PATH",
    "HARD_LIMIT_MAX",
    "HARD_LIMIT_MIN",
    "HARD_LIMIT_RULE_ID",
    "SCHEMA_VERSION",
    "ThresholdRule",
    "ThresholdsConfig",
    "load_thresholds",
]
