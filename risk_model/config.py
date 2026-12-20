# -*- coding: utf-8 -*-
"""`risk_budget.v1` 配置加载器与治理校验（REQ-20261219-01 D1/B3-A）。

契约（03 §4.1，写死）：
  - 默认资源：包内 `risk_model/config/risk_budget.v1.json`
    （schema 文档：`risk_model/schemas/risk_budget.v1.schema.json`，Draft 2020-12，
    加载器用 stdlib 显式校验同构约束，**不 import jsonschema**）；
  - 治理字段模式对齐 `btf/config/thresholds.v1`（只对齐字段模式，独立文件/独立
    schema/独立加载器，不改 `thresholds.v1`/`thresholds.py`/`s6_monitor.py`）；
  - fail-loud：文件缺失/非法 UTF-8/非法 JSON/schema 不符（缺必填、未知字段、类型错、
    enum/const 错）/`schema_version` 错/`file_version` 非正整数/顶层或 profile
    `effective_from` 非法或晚于 `as_of`（`allow_future=True` 放行）/`id` 重复/
    `caps` 键集必须恰为 PC1-PC5+residual/非数（`bool` 拒）/非有限/`<=0`/`>1`/
    `sum(caps) <= 1.0`/`version != len(change_log)`/`change_log.at` 非严格升序/
    `expiry <= effective_from`/`approver` 缺失或空串/`degradation` 非法/
    `relaxation.enabled=true` 且 `approver` 为空或含「待确认」占位或 `why` 为空
    → 聚合为 `RiskBudgetConfigError`（消息含字段路径）；
  - 过期语义：`expiry < as_of` ⇒ 加载成功但该 profile `expired=true, effective=false`，
    `warnings` 含 `WARN_EXPIRED:<id>`；`config.profile(id)` 对过期档抛
    `RiskBudgetConfigError`（不静默生效）；
  - opt-in：`enabled=false` 时调用风险预算档必须显式 `explicit_enable=True`
    （CLI `--enable-risk-budget`），否则抛 `RiskBudgetDisabledError`
    （消息前缀 `RISK_BUDGET_DISABLED`）；
  - 确定性：读取原始字节计算 `file_sha256`（`sha256:<hex>`），无墙钟、无环境变量。

原型来源：`数据\\研究缓存\\_build\\s3_opt_budget.py` L45-L49（CAPS 样例值）。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .constants import (
    APPROVER_PENDING_MARK,
    DEFAULT_CONFIG_FILENAME,
    DEGRADATION_HAIRCUT,
    DEGRADATION_POLICY_LEGACY_HAIRCUT,
    FACTOR_KEYS,
    RISK_BUDGET_SCHEMA_VERSION,
)

_DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "config" / DEFAULT_CONFIG_FILENAME
_DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

# ── schema / 加载器同构常量（单测断言与 schema required / $defs 一致） ──
REQUIRED_TOP_KEYS = (
    "schema_version",
    "file_version",
    "effective_from",
    "enabled",
    "degradation",
    "relaxation",
    "profiles",
)
REQUIRED_DEGRADATION_KEYS = ("policy", "haircut")
REQUIRED_RELAXATION_KEYS = ("enabled", "approver", "why", "version", "change_log")
REQUIRED_PROFILE_KEYS = (
    "id",
    "description",
    "caps",
    "owner",
    "who",
    "why",
    "approver",
    "effective_from",
    "expiry",
    "version",
    "change_log",
)
REQUIRED_CHANGE_LOG_KEYS = ("at", "by", "approver", "from", "to", "why")
DEFS_KEYS = (
    "date",
    "nullable_date",
    "factor_caps",
    "change_log_entry",
    "relaxation_change_log_entry",
    "profile",
    "relaxation",
    "degradation",
)

TOP_KEYS = REQUIRED_TOP_KEYS
DEGRADATION_KEYS = REQUIRED_DEGRADATION_KEYS
RELAXATION_KEYS = REQUIRED_RELAXATION_KEYS
PROFILE_KEYS = REQUIRED_PROFILE_KEYS
CHANGE_LOG_KEYS = REQUIRED_CHANGE_LOG_KEYS


class RiskBudgetConfigError(Exception):
    """`risk_budget.v1` 配置/校验错误（fail-loud；聚合多条问题，消息含字段路径）。"""

    def __init__(self, problems: str | list[str]):
        if isinstance(problems, str):
            self.problems = [problems]
        else:
            self.problems = [str(p) for p in problems]
        super().__init__("; ".join(self.problems))


class RiskBudgetDisabledError(Exception):
    """`risk_budget.enabled=false` 且未显式 opt-in 时拒绝调用风险预算档。"""


@dataclass(frozen=True)
class RiskBudgetProfile:
    """单个风险预算 profile（逐因子 cap + 治理字段 + as_of 求值的过期/生效状态）。"""

    id: str
    description: str
    caps: dict[str, float]
    owner: str
    who: str
    why: str
    approver: str
    effective_from: str
    expiry: str | None
    version: int
    change_log: tuple[dict[str, Any], ...]
    expired: bool
    effective: bool
    approval_status: str

    def caps_ordered(self) -> dict[str, float]:
        """按 PC1..PC5,residual 固定顺序返回 caps 副本。"""
        return {k: float(self.caps[k]) for k in FACTOR_KEYS}


@dataclass(frozen=True)
class RelaxationConfig:
    """放松阶梯治理块（默认 enabled=false；开启须已确认审批）。"""

    enabled: bool
    approver: str | None
    why: str | None
    version: int
    change_log: tuple[dict[str, Any], ...]
    approval_status: str


@dataclass(frozen=True)
class RiskBudgetConfig:
    """`risk_budget.v1` 加载结果（不可变；`meta()` 写入全部产物与报告）。"""

    schema_version: str
    file_version: int
    effective_from: str
    enabled: bool
    degradation_policy: str
    degradation_haircut: float
    relaxation: RelaxationConfig
    profiles: tuple[RiskBudgetProfile, ...]
    file_sha256: str
    source: str
    as_of: str
    warnings: tuple[str, ...] = ()

    def profile(
        self,
        profile_id: str,
        require_effective: bool = True,
        *,
        explicit_enable: bool = False,
    ) -> RiskBudgetProfile:
        """取 profile；过期/未生效/不存在/未 opt-in 均 fail-loud。"""
        target = next((p for p in self.profiles if p.id == profile_id), None)
        if target is None:
            ids = ", ".join(p.id for p in self.profiles)
            raise RiskBudgetConfigError([f"profile {profile_id!r} 不存在（可选：{ids}）"])
        if require_effective and not target.effective:
            raise RiskBudgetConfigError(
                [
                    f"profile {profile_id!r} 未生效（expired={target.expired}, "
                    f"effective_from={target.effective_from}, expiry={target.expiry}, as_of={self.as_of}）"
                ]
            )
        if not self.enabled and not explicit_enable:
            raise RiskBudgetDisabledError(
                "RISK_BUDGET_DISABLED: risk_budget.enabled=false（调用风险预算档须显式 "
                "explicit_enable=True / --enable-risk-budget）"
            )
        return target

    def degradation(self) -> dict[str, Any]:
        """降级块（固定 `legacy_haircut` + 0.8）。"""
        return {"policy": self.degradation_policy, "haircut": self.degradation_haircut}

    def meta(self) -> dict[str, Any]:
        """配置元信息（写入全部产物与报告；确定性键序）。"""
        return {
            "schema_version": self.schema_version,
            "file_version": self.file_version,
            "config_version": {p.id: p.version for p in self.profiles},
            "file_sha256": self.file_sha256,
            "source": self.source,
            "as_of": self.as_of,
            "enabled": self.enabled,
            "degradation": self.degradation(),
            "relaxation": {
                "enabled": self.relaxation.enabled,
                "approver": self.relaxation.approver,
                "why": self.relaxation.why,
                "version": self.relaxation.version,
            },
            "approval_status": {
                **{p.id: p.approval_status for p in self.profiles},
                "relaxation": self.relaxation.approval_status,
            },
        }


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and value.strip() != ""


def _check_date_shape(value: Any) -> bool:
    return isinstance(value, str) and _DATE_PATTERN.fullmatch(value) is not None


def _parse_date(value: Any, field: str, problems: list[str]) -> str | None:
    """校验 YYYY-MM-DD 且为真实日期；失败记问题并返回 None。"""
    if not _check_date_shape(value):
        problems.append(f"{field}: 日期须为 YYYY-MM-DD，得 {value!r}")
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        problems.append(f"{field}: 日期非法 {value!r}（须 YYYY-MM-DD）")
        return None
    return parsed.isoformat()


def _norm_as_of(value: Any) -> str:
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value.isoformat()
    if not _check_date_shape(value):
        raise RiskBudgetConfigError([f"as_of: 日期须为 YYYY-MM-DD，得 {value!r}"])
    try:
        date.fromisoformat(value)
    except ValueError:
        raise RiskBudgetConfigError([f"as_of: 日期非法 {value!r}（须 YYYY-MM-DD）"]) from None
    return value


def _check_object(
    obj: Any,
    where: str,
    required: tuple[str, ...],
    allowed: tuple[str, ...],
    problems: list[str],
) -> bool:
    if not isinstance(obj, dict):
        problems.append(f"{where}: 须为 JSON 对象")
        return False
    for key in required:
        if key not in obj:
            problems.append(f"{where}: 缺少必填字段 {key}")
    for key in obj:
        if key not in allowed:
            problems.append(f"{where}: 未知字段 {key}")
    return True


def _check_change_log(
    entries: Any,
    *,
    where: str,
    owner_label: str,
    approver_allow_null: bool,
    problems: list[str],
) -> None:
    if not isinstance(entries, list):
        problems.append(f"{where}: 须为数组")
        return
    if len(entries) == 0:
        problems.append(f"{where}: 须为非空数组")
        return
    prev_at: str | None = None
    for j, entry in enumerate(entries):
        epath = f"{where}[{j}]"
        if not _check_object(entry, epath, REQUIRED_CHANGE_LOG_KEYS, CHANGE_LOG_KEYS, problems):
            continue
        if "at" in entry:
            at = _parse_date(entry["at"], f"{epath}.at", problems)
            if at is not None:
                if prev_at is not None and not (at > prev_at):
                    problems.append(
                        f"{where}: {owner_label} change_log.at 须严格升序"
                        f"（{prev_at!r} → {at!r} 非严格升序）"
                    )
                prev_at = at
        if "by" in entry and not _is_nonempty_str(entry["by"]):
            problems.append(f"{epath}.by: 须为非空字符串")
        if "why" in entry and not _is_nonempty_str(entry["why"]):
            problems.append(f"{epath}.why: 须为非空字符串")
        if "approver" in entry:
            ap = entry["approver"]
            if approver_allow_null:
                if ap is not None and not _is_nonempty_str(ap):
                    problems.append(f"{epath}.approver: 须为非空字符串或 null")
            elif not _is_nonempty_str(ap):
                problems.append(f"{epath}.approver: 须为非空字符串")


def _schema_problems(payload: Any) -> list[str]:
    """按 `risk_budget.v1.schema.json` 同构约束做结构校验（不 import jsonschema）。"""
    problems: list[str] = []
    if not _check_object(payload, "<顶层>", REQUIRED_TOP_KEYS, TOP_KEYS, problems):
        return problems

    if "schema_version" in payload and payload["schema_version"] != RISK_BUDGET_SCHEMA_VERSION:
        problems.append(
            f"schema_version: 须为 {RISK_BUDGET_SCHEMA_VERSION!r}，得 {payload['schema_version']!r}"
        )
    if "file_version" in payload and not (
        _is_int(payload["file_version"]) and payload["file_version"] >= 1
    ):
        problems.append(f"file_version: 须为正整数，得 {payload['file_version']!r}")
    if "effective_from" in payload and not _check_date_shape(payload["effective_from"]):
        problems.append(f"effective_from: 须为 YYYY-MM-DD，得 {payload['effective_from']!r}")
    if "enabled" in payload and not isinstance(payload["enabled"], bool):
        problems.append(f"enabled: 须为布尔值，得 {payload['enabled']!r}")

    if "degradation" in payload:
        deg = payload["degradation"]
        if _check_object(deg, "degradation", REQUIRED_DEGRADATION_KEYS, DEGRADATION_KEYS, problems):
            if "policy" in deg and deg["policy"] != DEGRADATION_POLICY_LEGACY_HAIRCUT:
                problems.append(
                    f"degradation.policy: 仅允许 {DEGRADATION_POLICY_LEGACY_HAIRCUT!r}，"
                    f"得 {deg['policy']!r}"
                )
            if "haircut" in deg:
                hc = deg["haircut"]
                if not (
                    _is_number(hc) and math.isfinite(float(hc)) and float(hc) == DEGRADATION_HAIRCUT
                ):
                    problems.append(
                        f"degradation.haircut: 仅允许 {DEGRADATION_HAIRCUT}（不可配其它值），得 {hc!r}"
                    )

    if "relaxation" in payload:
        rel = payload["relaxation"]
        if _check_object(rel, "relaxation", REQUIRED_RELAXATION_KEYS, RELAXATION_KEYS, problems):
            if "enabled" in rel and not isinstance(rel["enabled"], bool):
                problems.append(f"relaxation.enabled: 须为布尔值，得 {rel['enabled']!r}")
            if "approver" in rel:
                ap = rel["approver"]
                if ap is not None and not _is_nonempty_str(ap):
                    problems.append(f"relaxation.approver: 须为非空字符串或 null，得 {ap!r}")
            if "why" in rel:
                wy = rel["why"]
                if wy is not None and not _is_nonempty_str(wy):
                    problems.append(f"relaxation.why: 须为非空字符串或 null，得 {wy!r}")
            if "version" in rel and not (_is_int(rel["version"]) and rel["version"] >= 1):
                problems.append(f"relaxation.version: 须为正整数，得 {rel['version']!r}")
            if "change_log" in rel:
                _check_change_log(
                    rel["change_log"],
                    where="relaxation.change_log",
                    owner_label="relaxation",
                    approver_allow_null=True,
                    problems=problems,
                )

    if "profiles" in payload:
        profiles = payload["profiles"]
        if not isinstance(profiles, list):
            problems.append("profiles: 须为数组")
        elif len(profiles) == 0:
            problems.append("profiles: 须为非空数组")
        else:
            for i, item in enumerate(profiles):
                base = f"profiles[{i}]"
                if not _check_object(item, base, REQUIRED_PROFILE_KEYS, PROFILE_KEYS, problems):
                    continue
                if "id" in item and not _is_nonempty_str(item["id"]):
                    problems.append(f"{base}.id: 须为非空字符串，得 {item['id']!r}")
                if "description" in item and not _is_nonempty_str(item["description"]):
                    problems.append(f"{base}.description: 须为非空字符串")
                if "caps" in item:
                    caps = item["caps"]
                    if _check_object(caps, f"{base}.caps", FACTOR_KEYS, FACTOR_KEYS, problems):
                        for key in FACTOR_KEYS:
                            if key not in caps:
                                continue
                            val = caps[key]
                            cpath = f"{base}.caps.{key}"
                            if not _is_number(val):
                                problems.append(f"{cpath}: 须为数值（bool 拒），得 {val!r}")
                            elif not math.isfinite(float(val)):
                                problems.append(
                                    f"{cpath}: 须为有限数值（拒 NaN/Infinity），得 {val!r}"
                                )
                            elif not (0.0 < float(val) <= 1.0):
                                problems.append(f"{cpath}: 须满足 0 < cap <= 1，得 {val!r}")
                for field in ("owner", "who", "why", "approver"):
                    if field in item and not _is_nonempty_str(item[field]):
                        problems.append(f"{base}.{field}: 须为非空字符串")
                if "effective_from" in item and not _check_date_shape(item["effective_from"]):
                    problems.append(
                        f"{base}.effective_from: 须为 YYYY-MM-DD，得 {item['effective_from']!r}"
                    )
                if "expiry" in item:
                    exp = item["expiry"]
                    if exp is not None and not _check_date_shape(exp):
                        problems.append(f"{base}.expiry: 须为 null 或 YYYY-MM-DD，得 {exp!r}")
                if "version" in item and not (_is_int(item["version"]) and item["version"] >= 1):
                    problems.append(f"{base}.version: 须为正整数，得 {item['version']!r}")
                if "change_log" in item:
                    _check_change_log(
                        item["change_log"],
                        where=f"{base}.change_log",
                        owner_label=str(item.get("id", base)),
                        approver_allow_null=False,
                        problems=problems,
                    )
    return problems


def _parse_payload(
    payload: Any,
    *,
    raw: bytes,
    source: str,
    as_of: str,
    allow_future: bool,
) -> RiskBudgetConfig:
    schema_probs = _schema_problems(payload)
    if schema_probs:
        raise RiskBudgetConfigError(schema_probs)

    problems: list[str] = []
    top_eff = _parse_date(payload["effective_from"], "effective_from", problems)
    if top_eff is not None and top_eff > as_of and not allow_future:
        problems.append(
            f"effective_from: {top_eff} 晚于 as_of={as_of}"
            "（未来生效配置；确需加载请 allow_future=True）"
        )

    warnings: list[str] = []
    profiles: list[RiskBudgetProfile] = []
    seen_ids: set[str] = set()
    for i, item in enumerate(payload["profiles"]):
        base = f"profiles[{i}]"
        pid = item["id"]
        if pid in seen_ids:
            problems.append(f"{base}.id: profile id 重复 {pid!r}")
        seen_ids.add(pid)
        eff = _parse_date(item["effective_from"], f"{base}.effective_from", problems)
        if eff is not None and eff > as_of and not allow_future:
            problems.append(
                f"{base}.effective_from: {pid} effective_from={eff} 晚于 as_of={as_of}"
                "（未来生效；确需加载请 allow_future=True）"
            )
        expiry: str | None = None
        if item["expiry"] is not None:
            expiry = _parse_date(item["expiry"], f"{base}.expiry", problems)
            if expiry is not None and eff is not None and expiry <= eff:
                problems.append(f"{base}.expiry: {pid} expiry={expiry} 不得 ≤ effective_from={eff}")
        caps = {key: float(item["caps"][key]) for key in FACTOR_KEYS}
        caps_sum = sum(caps.values())
        if not (caps_sum > 1.0):
            problems.append(
                f"{base}.caps: sum(caps)={caps_sum!r} 须严格 > 1.0"
                "（拒绝 0.90 预算和与归一化 sum=1.0）"
            )
        change_log = item["change_log"]
        if item["version"] != len(change_log):
            problems.append(
                f"{base}.version: {pid} version={item['version']} != "
                f"len(change_log)={len(change_log)}"
            )
        expired = expiry is not None and expiry < as_of
        effective = eff is not None and eff <= as_of and not expired
        if expired:
            warnings.append(f"WARN_EXPIRED:{pid} expiry={expiry} < as_of={as_of}")
        approval_status = (
            "pending_confirmation" if APPROVER_PENDING_MARK in item["approver"] else "confirmed"
        )
        profiles.append(
            RiskBudgetProfile(
                id=pid,
                description=item["description"],
                caps=caps,
                owner=item["owner"],
                who=item["who"],
                why=item["why"],
                approver=item["approver"],
                effective_from=eff or item["effective_from"],
                expiry=expiry,
                version=item["version"],
                change_log=tuple(dict(entry) for entry in change_log),
                expired=expired,
                effective=effective,
                approval_status=approval_status,
            )
        )

    rel = payload["relaxation"]
    rel_enabled = bool(rel["enabled"])
    rel_approver = rel["approver"]
    rel_why = rel["why"]
    if rel_enabled:
        if not isinstance(rel_approver, str) or rel_approver.strip() == "":
            problems.append("relaxation.approver: enabled=true 时须为已确认审批人（非空）")
        elif APPROVER_PENDING_MARK in rel_approver:
            problems.append(
                "relaxation.approver: enabled=true 时不得含「待确认」占位（未审批不得开启放松）"
            )
        if not isinstance(rel_why, str) or rel_why.strip() == "":
            problems.append("relaxation.why: enabled=true 时须为非空")
    rel_change_log = rel["change_log"]
    if rel["version"] != len(rel_change_log):
        problems.append(
            f"relaxation.version: version={rel['version']} != len(change_log)={len(rel_change_log)}"
        )
    rel_approval_status = (
        "pending_confirmation"
        if rel_approver is None or APPROVER_PENDING_MARK in str(rel_approver)
        else "confirmed"
    )

    if problems:
        raise RiskBudgetConfigError(problems)

    file_sha256 = "sha256:" + hashlib.sha256(raw).hexdigest()
    relaxation = RelaxationConfig(
        enabled=rel_enabled,
        approver=rel_approver,
        why=rel_why,
        version=rel["version"],
        change_log=tuple(dict(entry) for entry in rel_change_log),
        approval_status=rel_approval_status,
    )
    return RiskBudgetConfig(
        schema_version=RISK_BUDGET_SCHEMA_VERSION,
        file_version=int(payload["file_version"]),
        effective_from=top_eff or payload["effective_from"],
        enabled=bool(payload["enabled"]),
        degradation_policy=str(payload["degradation"]["policy"]),
        degradation_haircut=float(payload["degradation"]["haircut"]),
        relaxation=relaxation,
        profiles=tuple(profiles),
        file_sha256=file_sha256,
        source=source,
        as_of=as_of,
        warnings=tuple(warnings),
    )


def load_risk_budget(
    path: str | Path | None = None,
    *,
    as_of: str | date,
    allow_future: bool = False,
) -> RiskBudgetConfig:
    """加载并校验 `risk_budget.v1`（`as_of` 必填，禁止缺省取墙钟）。"""
    as_of_norm = _norm_as_of(as_of)
    if path is None:
        resolved = _DEFAULT_CONFIG_PATH
        source = "default"
    else:
        resolved = Path(path)
        source = str(resolved)
    try:
        raw = resolved.read_bytes()
    except OSError as exc:
        raise RiskBudgetConfigError([f"risk_budget 文件不可读：{resolved}（{exc}）"]) from None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RiskBudgetConfigError([f"risk_budget 非法 UTF-8（source={source}）：{exc}"]) from None
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RiskBudgetConfigError([f"risk_budget 非法 JSON（source={source}）：{exc}"]) from None
    return _parse_payload(
        payload,
        raw=raw,
        source=source,
        as_of=as_of_norm,
        allow_future=allow_future,
    )


__all__ = [
    "DEFS_KEYS",
    "DEGRADATION_KEYS",
    "PROFILE_KEYS",
    "RELAXATION_KEYS",
    "REQUIRED_CHANGE_LOG_KEYS",
    "REQUIRED_DEGRADATION_KEYS",
    "REQUIRED_PROFILE_KEYS",
    "REQUIRED_RELAXATION_KEYS",
    "REQUIRED_TOP_KEYS",
    "RelaxationConfig",
    "RiskBudgetConfig",
    "RiskBudgetConfigError",
    "RiskBudgetDisabledError",
    "RiskBudgetProfile",
    "load_risk_budget",
]
