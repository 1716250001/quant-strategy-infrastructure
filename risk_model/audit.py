# -*- coding: utf-8 -*-
"""风险预算审计记录/汇总/告警构建（REQ-20261219-01 D1/B3-A）。

契约（03 §4.3，写死）：
  - `check_feasible(shares, caps, tol=TOL_SHARE)` ⇔ 全部 6 因子 `share[k] <= caps[k] + tol`；
  - `RISK_BUDGET_INFEASIBLE` 告警字段与消息模板固定：
    `RISK_BUDGET_INFEASIBLE month=<m> profile=<p> solver_status=<s> iterations=<i> \
breach=<k:+.4f,...按 PC1..PC5,residual 排序> fallback_used=<true|false> \
relaxation_used=<true|false>`；
  - `severity`：`max_iter` → P1，`qp_failed` → P0；`alerts` 按 `(month, code, severity)` 排序；
  - summary 字段名与原型 `s3_opt_budget.json` 对齐（外加 feasible/fallback/relaxation/
    alert_counts 等审计字段）。

字典键序固定（不 sort_keys），无墙钟、无随机。
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from .constants import (
    ALERT_CODE_INFEASIBLE,
    ALERT_SEVERITY_P0,
    ALERT_SEVERITY_P1,
    FACTOR_KEYS,
    SOLVER_CONVERGED,
    SOLVER_MAX_ITER,
    SOLVER_QP_FAILED,
    TOL_SHARE,
)
from .metrics import metrics_from_returns


def check_feasible(
    shares: dict[str, float],
    caps: dict[str, float],
    tol: float = TOL_SHARE,
) -> bool:
    """可行判定：全部 6 因子 `share[k] <= caps[k] + tol`（与 §4.3 公式一致）。"""
    return all(shares[k] <= caps[k] + tol for k in FACTOR_KEYS)


def excess_of(shares: dict[str, float], caps: dict[str, float]) -> dict[str, float]:
    """逐因子超限额 `{factor: share - cap}`（仅保留 share - cap > 0 的项，固定顺序）。"""
    out: dict[str, float] = {}
    for key in FACTOR_KEYS:
        diff = float(shares[key] - caps[key])
        if diff > 0.0:
            out[key] = diff
    return out


def alert_severity(solver_status: str) -> str:
    """不可行告警级别：`max_iter` → P1，`qp_failed` → P0。"""
    if solver_status == SOLVER_QP_FAILED:
        return ALERT_SEVERITY_P0
    if solver_status == SOLVER_MAX_ITER:
        return ALERT_SEVERITY_P1
    raise ValueError(f"无法为 solver_status={solver_status!r} 生成 RISK_BUDGET_INFEASIBLE 告警")


def build_message(
    *,
    month: str,
    profile: str,
    solver_status: str,
    iterations: int,
    shares: dict[str, float],
    caps: dict[str, float],
    fallback_used: bool,
    relaxation_used: bool,
) -> str:
    """固定告警消息模板（见模块 docstring）。"""
    excess = excess_of(shares, caps)
    breach = ",".join(f"{key}:{excess[key]:+.4f}" for key in FACTOR_KEYS if key in excess)
    return (
        f"RISK_BUDGET_INFEASIBLE month={month} profile={profile} "
        f"solver_status={solver_status} iterations={int(iterations)} breach={breach} "
        f"fallback_used={str(bool(fallback_used)).lower()} "
        f"relaxation_used={str(bool(relaxation_used)).lower()}"
    )


def build_alert(
    *,
    month: str,
    profile: str,
    factor_shares: dict[str, float],
    caps: dict[str, float],
    iterations: int,
    solver_status: str,
    fallback_used: bool,
    relaxation_used: bool,
    config_version: int,
    config_sha256: str,
    code: str = ALERT_CODE_INFEASIBLE,
) -> dict[str, Any]:
    """构造一条 `RISK_BUDGET_INFEASIBLE` 告警（字段与键序写死）。"""
    shares = {key: float(factor_shares[key]) for key in FACTOR_KEYS}
    caps_clean = {key: float(caps[key]) for key in FACTOR_KEYS}
    return {
        "code": code,
        "severity": alert_severity(solver_status),
        "month": month,
        "profile": profile,
        "factor_shares": shares,
        "caps": caps_clean,
        "excess": excess_of(shares, caps_clean),
        "iterations": int(iterations),
        "solver_status": solver_status,
        "fallback_used": bool(fallback_used),
        "relaxation_used": bool(relaxation_used),
        "config_version": int(config_version),
        "config_sha256": config_sha256,
        "message": build_message(
            month=month,
            profile=profile,
            solver_status=solver_status,
            iterations=iterations,
            shares=shares,
            caps=caps_clean,
            fallback_used=fallback_used,
            relaxation_used=relaxation_used,
        ),
    }


def sort_alerts(alerts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 `(month, code, severity)` 确定性排序。"""
    return sorted(alerts, key=lambda a: (a["month"], a["code"], a["severity"]))


def count_alerts(alerts: list[dict[str, Any]]) -> dict[str, int]:
    """告警按 code 计数（键序按 code 字典序）。"""
    counts: dict[str, int] = {}
    for alert in alerts:
        code = str(alert["code"])
        counts[code] = counts.get(code, 0) + 1
    return {code: counts[code] for code in sorted(counts)}


def silent_count(monthly: list[dict[str, Any]], alerts: list[dict[str, Any]]) -> int:
    """统计 `feasible=false` 却无对应告警的月份数（必须为 0，防静默降级）。"""
    alert_months = {a["month"] for a in alerts}
    return int(
        sum(1 for row in monthly if row["feasible"] is False and row["month"] not in alert_months)
    )


def build_summary(monthly: list[dict[str, Any]], alerts: list[dict[str, Any]]) -> dict[str, Any]:
    """月度审计记录 → summary（与原型 `s3_opt_budget.json` 字段名对齐 + 审计扩展）。"""
    df = pd.DataFrame(monthly)
    sh = pd.DataFrame([row["applied_shares"] for row in monthly])
    baseline = all(row["feasible"] is None for row in monthly)
    feasible_months = (
        None if baseline else int(sum(1 for row in monthly if row["feasible"] is True))
    )
    fallback_months = int(sum(1 for row in monthly if row["fallback_used"]))
    relaxation_months = int(sum(1 for row in monthly if row["relaxation_used"]))
    if baseline:
        caps_met_months = None
    else:
        caps_met_months = int(
            sum(
                all(
                    row["factor_shares"][key] <= row["caps"][key] + TOL_SHARE for key in FACTOR_KEYS
                )
                for row in monthly
            )
        )
    return {
        "months": len(monthly),
        "feasible_months": feasible_months,
        "fallback_months": fallback_months,
        "relaxation_months": relaxation_months,
        "alert_counts": count_alerts(alerts),
        "avg_iters": float(df["iterations"].mean()),
        "max_iters": int(df["iterations"].max()),
        "converged_months": int(
            sum(1 for row in monthly if row["solver_status"] == SOLVER_CONVERGED)
        ),
        "caps_met_months": caps_met_months,
        "avg_turnover_one_side": float(df["turnover"].mean()),
        "avg_annualized_turnover": float(df["turnover"].mean() * 12.0),
        "avg_ex_ante_vol": float(df["ex_ante_vol"].mean()),
        "avg_max_weight": float(df["max_weight"].mean()),
        "max_constraint_violation": float(df["max_violation"].max()),
        "avg_shares": {col: float(sh[col].mean()) for col in sh.columns},
        "p95_shares": {col: float(sh[col].quantile(0.95)) for col in sh.columns},
        "max_shares": {col: float(sh[col].max()) for col in sh.columns},
        "min_pc1_share": float(sh["PC1"].min()),
        "max_pc1_share": float(sh["PC1"].max()),
        "performance": metrics_from_returns([row["mret"] for row in monthly]),
    }


__all__ = [
    "alert_severity",
    "build_alert",
    "build_message",
    "build_summary",
    "check_feasible",
    "count_alerts",
    "excess_of",
    "silent_count",
    "sort_alerts",
]
