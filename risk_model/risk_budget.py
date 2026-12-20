# -*- coding: utf-8 -*-
"""风险预算约束优化器、确定性降级/放松阶梯、parity/degrade 套件（D1/B3-A）。

原型来源映射（`数据\\研究缓存\\_build\\`，只读参考，不修改）：
  - `run_variant` 惩罚迭代/月度统计 ← `s3_opt_budget.py` L116-L216；
  - stored_gmv_con 汇总 ← `s3_opt_budget.py` L223-L244；
  - 约束 QP 调用参数 ← `s3_opt_budget.py` L130-L136/L158-L165、`s3_qp.py`。

契约（03 §4.3/§4.4/§4.5/§4.6）：
  - baseline（`profile_id=None`）：一次无预算 QP（不传 `x_init`），`iters=1`，
    `solver_status="converged"`、`weights_source="legacy_baseline"`；
  - penalized：`Σ_eff = Σ_LW + Σ μ_k B_kB_k' + μ_res diag(resid)`，
    初值 μ=0，breach 判据 `share[k] > caps[k] + 5e-4`，更新 `μ[k]=max(2μ[k], 0.25)`，
    `MAX_ITER=15`；QP 传入 `S_eff*252.0`、`lam_risk=1.0`、`lam_cost=0.0`、
    `max_iter=2000`、`tol=1e-5`、`sum_mode="eq"`、penalized 传 `x_init`；
  - 默认不可行降级 `legacy_haircut`：回退 legacy gmv_con 基线解 × 0.8
    （haircut 只缩放 L、不改份额），`fallback_used=true` + `RISK_BUDGET_INFEASIBLE`
    告警（P1/P0）+ 全审计字段；`prototype_keep` 仅 parity 工程复算档；
  - 放松阶梯默认关闭；开启须已确认审批，固定顺序 R1(cap +0.05 封顶 0.95) →
    R2(max_turnover 0.30) → R3(w_max 0.06)，每步重置 μ=0 重跑至多 15 次并记审计；
  - 纯函数化、无全局状态、无墙钟/随机；同输入同参逐字节确定。
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from . import qp
from .audit import build_alert, build_summary, check_feasible, silent_count, sort_alerts
from .config import RiskBudgetConfig, RiskBudgetProfile
from .constants import (
    ALLOWED_FALLBACK_POLICIES,
    CAP_RELAX_MAX,
    CAP_RELAX_STEP,
    DEFAULT_REFERENCE_JSON,
    DEFAULT_S3_DIR,
    FACTOR_KEYS,
    FALLBACK_LEGACY_HAIRCUT,
    FALLBACK_PROTOTYPE_KEEP,
    IND_DEV,
    K_PCA,
    LEGACY_HAIRCUT,
    LEVERAGE_MAX,
    LOOKBACK,
    MAX_ITER,
    MU_FLOOR,
    MU_GROWTH,
    QP_MAX_ITER,
    QP_TOL,
    SOLVER_CONVERGED,
    SOLVER_MAX_ITER,
    SOLVER_QP_FAILED,
    STYLE_DEV,
    TOL_SHARE,
    TURNOVER_MAX,
    TURNOVER_RELAX_ABS,
    W_MAX,
    W_MAX_RELAX_ABS,
    WEIGHTS_LEGACY_BASELINE,
    WEIGHTS_LEGACY_HAIRCUT_FALLBACK,
    WEIGHTS_PROTOTYPE_LAST_ITERATE,
    WEIGHTS_RISK_BUDGET,
    WEIGHTS_RISK_BUDGET_RELAXED,
)
from .data import MarketData
from .estimators import factor_model, lw_mu_cov, shares_of, style_matrix, winsorize
from .metrics import metrics_from_returns


class RiskBudgetSolverError(RuntimeError):
    """QP 求解失败（非有限/异常）且无法降级时 fail-loud 抛出。"""


# ── 内部工具 ────────────────────────────────────────────
def _is_valid_solution(sol: Any, n_assets: int) -> bool:
    if not isinstance(sol, dict):
        return False
    if "w" not in sol:
        return False
    try:
        w = np.asarray(sol["w"], dtype=float)
        mv = float(sol.get("max_violation", 0.0))
    except (TypeError, ValueError):
        return False
    if w.shape != (n_assets,):
        return False
    if not np.all(np.isfinite(w)):
        return False
    return math.isfinite(mv)


def _solve_legacy_baseline(
    *,
    s_bl: np.ndarray,
    w_prev: np.ndarray,
    b: np.ndarray,
    industry_id: np.ndarray,
    style_z: np.ndarray,
    solver: Callable[..., dict],
    n_assets: int,
) -> tuple[np.ndarray, float]:
    """legacy 无预算基线解（`s3_opt_budget.py` L130-L137 同参；失败 → RiskBudgetSolverError）。"""
    try:
        sol = solver(
            s_bl * 252.0,
            mu=None,
            lam_risk=1.0,
            lam_cost=0.0,
            w_prev=w_prev,
            w_bench=b,
            industry_id=industry_id,
            style_Z=style_z,
            w_max=W_MAX,
            max_industry_dev=IND_DEV,
            max_style_dev=STYLE_DEV,
            max_turnover=TURNOVER_MAX,
            max_leverage=LEVERAGE_MAX,
            sum_mode="eq",
            max_iter=QP_MAX_ITER,
            tol=QP_TOL,
        )
    except Exception as exc:
        raise RiskBudgetSolverError(f"legacy baseline QP 抛出异常：{exc}") from exc
    if not _is_valid_solution(sol, n_assets):
        raise RiskBudgetSolverError("legacy baseline QP 返回非有限解（qp_failed）")
    w = np.clip(sol["w"], 0.0, None)
    viol = float(sol.get("max_violation", 0.0))
    return w, viol


def _run_penalized_attempt(
    *,
    s_bl: np.ndarray,
    b_loadings: np.ndarray,
    resid: np.ndarray,
    caps: dict[str, float],
    w_prev: np.ndarray,
    b: np.ndarray,
    industry_id: np.ndarray,
    style_z: np.ndarray,
    w_max: float,
    max_turnover: float,
    solver: Callable[..., dict],
    n_assets: int,
) -> dict[str, Any]:
    """单轮逐因子方差惩罚迭代（复刻 `s3_opt_budget.py` L141-L174）。"""
    mu = {key: 0.0 for key in caps}
    converged = False
    shares: dict[str, float] | None = None
    w = w_prev.copy()
    viol = 0.0
    iters = 0
    solver_status = SOLVER_MAX_ITER
    for it in range(1, MAX_ITER + 1):
        iters = it
        s_eff = s_bl.copy()
        for k in range(K_PCA):
            key = f"PC{k + 1}"
            if mu.get(key, 0.0) > 0:
                bk = b_loadings[:, k]
                s_eff = s_eff + mu[key] * np.outer(bk, bk)
        if mu.get("residual", 0.0) > 0:
            s_eff = s_eff + mu["residual"] * np.diag(resid)
        try:
            sol = solver(
                s_eff * 252.0,
                mu=None,
                lam_risk=1.0,
                lam_cost=0.0,
                w_prev=w_prev,
                w_bench=b,
                industry_id=industry_id,
                style_Z=style_z,
                w_max=w_max,
                max_industry_dev=IND_DEV,
                max_style_dev=STYLE_DEV,
                max_turnover=max_turnover,
                max_leverage=LEVERAGE_MAX,
                sum_mode="eq",
                x_init=np.concatenate([w_prev, np.abs(w_prev - w_prev)]),
                max_iter=QP_MAX_ITER,
                tol=QP_TOL,
            )
        except Exception:
            solver_status = SOLVER_QP_FAILED
            break
        if not _is_valid_solution(sol, n_assets):
            solver_status = SOLVER_QP_FAILED
            break
        w = np.clip(sol["w"], 0.0, None)
        shares = shares_of(w, b_loadings, resid)
        viol = max(viol, float(sol.get("max_violation", 0.0)))
        breach = [key for key in caps if shares[key] > caps[key] + TOL_SHARE]
        if not breach:
            converged = True
            solver_status = SOLVER_CONVERGED
            break
        for key in breach:
            mu[key] = max(mu[key] * MU_GROWTH, MU_FLOOR)
    if shares is None:
        shares = shares_of(w, b_loadings, resid)
    feasible = bool(
        converged and solver_status == SOLVER_CONVERGED and check_feasible(shares, caps, TOL_SHARE)
    )
    return {
        "feasible": feasible,
        "solver_status": solver_status,
        "iterations": int(iters),
        "w": w,
        "shares": shares,
        "max_violation": float(viol),
    }


def _relaxation_steps_spec(
    profile_caps: dict[str, float],
    first_shares: dict[str, float],
) -> tuple[dict[str, float], list[tuple[str, dict[str, Any], dict[str, float], float, float]]]:
    """构造固定顺序 R1→R2→R3 的放松参数（只放宽 breach 因子 cap 一次）。"""
    breached = [key for key in profile_caps if first_shares[key] > profile_caps[key] + TOL_SHARE]
    caps_step = dict(profile_caps)
    changed: dict[str, float] = {}
    for key in breached:
        new_cap = min(CAP_RELAX_MAX, caps_step[key] + CAP_RELAX_STEP)
        if new_cap != caps_step[key]:
            caps_step[key] = new_cap
            changed[key] = new_cap
    specs = [
        ("R1_relax_cap", {"caps": changed}, dict(caps_step), TURNOVER_MAX, W_MAX),
        (
            "R2_relax_turnover",
            {"max_turnover": TURNOVER_RELAX_ABS},
            dict(caps_step),
            TURNOVER_RELAX_ABS,
            W_MAX,
        ),
        (
            "R3_relax_single_weight",
            {"w_max": W_MAX_RELAX_ABS},
            dict(caps_step),
            TURNOVER_RELAX_ABS,
            W_MAX_RELAX_ABS,
        ),
    ]
    return caps_step, specs


# ── 核心：单变体全路径 ─────────────────────────────────
def run_variant(
    market: MarketData,
    *,
    config: RiskBudgetConfig,
    profile_id: str | None,
    fallback_policy: str = FALLBACK_LEGACY_HAIRCUT,
    explicit_enable: bool = False,
    variant_name: str | None = None,
    solver: Callable[..., dict] | None = None,
) -> dict[str, Any]:
    """跑单个变体（baseline / 风险预算档）并返回 summary/monthly/alerts/weights。

    `profile_id=None` 为 legacy 无预算基线（`baseline_self`）；否则经
    `config.profile(profile_id, explicit_enable=...)` 门禁取 profile。
    `fallback_policy` 仅允许 `"legacy_haircut"`（默认降级）或 `"prototype_keep"`
    （仅 parity 工程复算档）。`solver` 为可选注入点（默认 `qp.solve_constrained_portfolio`）。
    """
    if fallback_policy not in ALLOWED_FALLBACK_POLICIES:
        raise ValueError(
            f"fallback_policy 仅允许 {ALLOWED_FALLBACK_POLICIES}，得 {fallback_policy!r}"
        )
    solver_fn = qp.solve_constrained_portfolio if solver is None else solver
    n_assets = len(market.symbols)
    b = np.ones(n_assets) / n_assets
    date_pos = {d: i for i, d in enumerate(market.dates)}
    profile: RiskBudgetProfile | None = None
    profile_caps: dict[str, float] | None = None
    if profile_id is None:
        name = variant_name or "baseline_self"
        config_version = int(config.file_version)
        approval_status: str | None = None
        relaxation_enabled = False
    else:
        profile = config.profile(
            profile_id,
            require_effective=True,
            explicit_enable=explicit_enable,
        )
        profile_caps = profile.caps_ordered()
        name = variant_name or profile.id
        config_version = int(profile.version)
        approval_status = profile.approval_status
        relaxation_enabled = bool(config.relaxation.enabled)

    w_prev = b.copy()
    monthly: list[dict[str, Any]] = []
    alerts: list[dict[str, Any]] = []
    weights: list[np.ndarray] = []
    mon_rets: list[float] = []

    for i, d in enumerate(market.w_dates):
        pos = date_pos[d]
        x_win = winsorize(market.ret.iloc[pos - LOOKBACK + 1 : pos + 1].to_numpy())
        s_bl, _ = lw_mu_cov(x_win)
        b_loadings, resid = factor_model(x_win)
        mv_row = market.mv.loc[d].to_numpy()
        z_style = style_matrix(x_win, market.ret, pos, mv_row)

        if profile is None:
            w_final, month_max_viol = _solve_legacy_baseline(
                s_bl=s_bl,
                w_prev=w_prev,
                b=b,
                industry_id=market.industry_id,
                style_z=z_style,
                solver=solver_fn,
                n_assets=n_assets,
            )
            factor_shares = shares_of(w_final, b_loadings, resid)
            caps_record: dict[str, float] | None = None
            feasible_record: bool | None = None
            fallback_used = False
            relaxation_used = False
            haircut_after = 1.0
            iterations = 1
            solver_status = SOLVER_CONVERGED
            weights_source = WEIGHTS_LEGACY_BASELINE
            relaxation_steps: list[dict[str, Any]] = []
        else:
            assert profile_caps is not None
            cur = _run_penalized_attempt(
                s_bl=s_bl,
                b_loadings=b_loadings,
                resid=resid,
                caps=profile_caps,
                w_prev=w_prev,
                b=b,
                industry_id=market.industry_id,
                style_z=z_style,
                w_max=W_MAX,
                max_turnover=TURNOVER_MAX,
                solver=solver_fn,
                n_assets=n_assets,
            )
            month_max_viol = cur["max_violation"]
            feasible = cur["feasible"]
            relaxation_used = False
            relaxation_steps = []
            caps_record = dict(profile_caps)
            weights_source = WEIGHTS_RISK_BUDGET if feasible else ""
            fallback_used = False
            if not feasible and relaxation_enabled:
                relaxation_used = True
                _caps_step, specs = _relaxation_steps_spec(profile_caps, cur["shares"])
                for step_name, changed, caps_i, turnover_i, wmax_i in specs:
                    att = _run_penalized_attempt(
                        s_bl=s_bl,
                        b_loadings=b_loadings,
                        resid=resid,
                        caps=caps_i,
                        w_prev=w_prev,
                        b=b,
                        industry_id=market.industry_id,
                        style_z=z_style,
                        w_max=wmax_i,
                        max_turnover=turnover_i,
                        solver=solver_fn,
                        n_assets=n_assets,
                    )
                    month_max_viol = max(month_max_viol, att["max_violation"])
                    relaxation_steps.append(
                        {
                            "step": step_name,
                            "changed": changed,
                            "iterations": int(att["iterations"]),
                            "feasible": bool(att["feasible"]),
                            "solver_status": att["solver_status"],
                            "factor_shares": att["shares"],
                        }
                    )
                    cur = att
                    caps_record = dict(caps_i)
                    if att["feasible"]:
                        feasible = True
                        weights_source = WEIGHTS_RISK_BUDGET_RELAXED
                        break
            factor_shares = cur["shares"]
            iterations = int(cur["iterations"])
            solver_status = cur["solver_status"]
            haircut_after = 1.0
            if feasible:
                w_final = cur["w"]
            else:
                if fallback_policy == FALLBACK_PROTOTYPE_KEEP:
                    w_final = cur["w"]
                    weights_source = WEIGHTS_PROTOTYPE_LAST_ITERATE
                else:
                    w_legacy, leg_viol = _solve_legacy_baseline(
                        s_bl=s_bl,
                        w_prev=w_prev,
                        b=b,
                        industry_id=market.industry_id,
                        style_z=z_style,
                        solver=solver_fn,
                        n_assets=n_assets,
                    )
                    month_max_viol = max(month_max_viol, leg_viol)
                    w_final = LEGACY_HAIRCUT * w_legacy
                    weights_source = WEIGHTS_LEGACY_HAIRCUT_FALLBACK
                    fallback_used = True
                    haircut_after = LEGACY_HAIRCUT
                alerts.append(
                    build_alert(
                        month=d,
                        profile=profile_id,
                        factor_shares=factor_shares,
                        caps=caps_record,
                        iterations=iterations,
                        solver_status=solver_status,
                        fallback_used=fallback_used,
                        relaxation_used=relaxation_used,
                        config_version=config_version,
                        config_sha256=config.file_sha256,
                    )
                )
            feasible_record = bool(feasible)

        applied_shares = shares_of(w_final, b_loadings, resid)
        turnover = float(0.5 * np.abs(w_final - w_prev).sum())
        pos_next = (
            date_pos[market.w_dates[i + 1]]
            if i + 1 < len(market.w_dates)
            else len(market.dates) - 1
        )
        sub = market.ret.iloc[pos + 1 : pos_next + 1]
        mret = float(np.prod(1.0 + sub.to_numpy() @ w_final) - 1.0)
        ex_vol = float(math.sqrt(max(float(w_final @ (s_bl * 252.0) @ w_final), 0.0)))
        monthly.append(
            {
                "month": d,
                "variant": name,
                "profile": profile_id,
                "factor_shares": factor_shares,
                "caps": None if caps_record is None else dict(caps_record),
                "feasible": feasible_record,
                "fallback_used": bool(fallback_used),
                "relaxation_used": bool(relaxation_used),
                "haircut_before": 1.0,
                "haircut_after": float(haircut_after),
                "iterations": int(iterations),
                "solver_status": solver_status,
                "config_version": int(config_version),
                "config_sha256": config.file_sha256,
                "weights_source": weights_source,
                "applied_shares": applied_shares,
                "relaxation_steps": relaxation_steps,
                "turnover": turnover,
                "mret": mret,
                "ex_ante_vol": ex_vol,
                "max_weight": float(w_final.max()),
                "sum_w": float(w_final.sum()),
                "max_violation": float(month_max_viol),
            }
        )
        mon_rets.append(mret)
        weights.append(w_final)
        w_prev = w_final

    alerts = sort_alerts(alerts)
    scount = silent_count(monthly, alerts)
    summary = build_summary(monthly, alerts)
    return {
        "variant": name,
        "profile": profile_id,
        "config_version": int(config_version),
        "config_sha256": config.file_sha256,
        "approval_status": approval_status,
        "summary": summary,
        "monthly": monthly,
        "alerts": alerts,
        "silent_count": scount,
        "weights": weights,
    }


def build_stored_gmv_con(market: MarketData) -> dict[str, Any]:
    """既有 `gmv_con` 权重直接复算（原型 `s3_opt_budget.py` L223-L244 逐行等价）。"""
    n_assets = len(market.symbols)
    b = np.ones(n_assets) / n_assets
    date_pos = {d: i for i, d in enumerate(market.dates)}
    w_pivot = market.w_pivot
    stored_rets: list[float] = []
    stored_sh: list[dict[str, float]] = []
    for i, d in enumerate(market.w_dates):
        pos = date_pos[d]
        x_win = winsorize(market.ret.iloc[pos - LOOKBACK + 1 : pos + 1].to_numpy())
        b_loadings, resid = factor_model(x_win)
        w = w_pivot.loc[d].to_numpy()
        stored_sh.append(shares_of(w, b_loadings, resid))
        pos_next = (
            date_pos[market.w_dates[i + 1]]
            if i + 1 < len(market.w_dates)
            else len(market.dates) - 1
        )
        sub = market.ret.iloc[pos + 1 : pos_next + 1]
        stored_rets.append(float(np.prod(1.0 + sub.to_numpy() @ w) - 1.0))
    shdf = pd.DataFrame(stored_sh)
    return {
        "performance": metrics_from_returns(stored_rets),
        "avg_shares": {col: float(shdf[col].mean()) for col in shdf.columns},
        "avg_turnover_one_side": float(
            np.mean(
                [
                    0.5
                    * np.abs(
                        w_pivot.loc[market.w_dates[i]].to_numpy()
                        - (w_pivot.loc[market.w_dates[i - 1]].to_numpy() if i else b)
                    ).sum()
                    for i in range(len(market.w_dates))
                ]
            )
        ),
    }


# ── parity 对照 ─────────────────────────────────────────
def _flatten(prefix: str, value: Any, out: dict[str, Any]) -> None:
    if isinstance(value, dict):
        for key, val in value.items():
            _flatten(f"{prefix}.{key}" if prefix else key, val, out)
    else:
        out[prefix] = value


def _compare_metric(variant: str, metric: str, computed: Any, reference: Any) -> dict[str, Any]:
    if reference is None or isinstance(reference, (bool, str)):
        passed = computed == reference
        diff: float | int | None = 0.0 if passed else None
    elif isinstance(reference, int):
        passed = (
            isinstance(computed, int) and not isinstance(computed, bool) and computed == reference
        )
        if passed:
            diff = 0.0
        elif isinstance(computed, (int, float)) and not isinstance(computed, bool):
            diff = abs(float(computed) - float(reference))
        else:
            diff = None
    else:
        try:
            diff_val: float | None = abs(float(computed) - float(reference))
        except (TypeError, ValueError):
            diff_val = None
        if diff_val is None:
            passed = False
            diff = None
        else:
            tol = 1e-6 if metric.endswith("max_constraint_violation") else 1e-9
            passed = diff_val <= tol
            diff = diff_val
    return {
        "variant": variant,
        "metric": metric,
        "computed": computed,
        "reference": reference,
        "diff": diff,
        "pass": bool(passed),
    }


def build_parity_check(
    variants: dict[str, dict[str, Any]],
    stored: dict[str, Any],
    reference_path: str | Path = DEFAULT_REFERENCE_JSON,
) -> dict[str, Any]:
    """对照 `s3_opt_budget.json` 逐字段生成 `parity_check`（拒绝漂移/超差）。"""
    ref_file = Path(reference_path)
    raw = ref_file.read_bytes()
    reference = json.loads(raw.decode("utf-8"))
    computed_by_variant: dict[str, Any] = {
        name: payload["summary"] for name, payload in variants.items()
    }
    computed_by_variant["stored_gmv_con"] = stored
    items: list[dict[str, Any]] = []
    ref_variants = reference.get("variants", {})
    for name, ref_summary in ref_variants.items():
        ref_flat: dict[str, Any] = {}
        _flatten("", ref_summary, ref_flat)
        comp_flat: dict[str, Any] = {}
        _flatten("", computed_by_variant.get(name, {}), comp_flat)
        for metric, ref_val in ref_flat.items():
            items.append(_compare_metric(name, metric, comp_flat.get(metric), ref_val))
    ref_stored = reference.get("stored_gmv_con", {})
    ref_flat_s: dict[str, Any] = {}
    _flatten("", ref_stored, ref_flat_s)
    comp_flat_s: dict[str, Any] = {}
    _flatten("", computed_by_variant["stored_gmv_con"], comp_flat_s)
    for metric, ref_val in ref_flat_s.items():
        items.append(_compare_metric("stored_gmv_con", metric, comp_flat_s.get(metric), ref_val))
    return {
        "reference_files": {ref_file.name: "sha256:" + hashlib.sha256(raw).hexdigest()},
        "tolerance": {
            "counts": "exact",
            "bool_str_null": "exact",
            "float_abs": 1e-9,
            "max_constraint_violation_abs": 1e-6,
        },
        "items": items,
        "all_pass": all(item["pass"] for item in items),
    }


# ── 输出（确定性 JSON/CSV） ──────────────────────────────
DISCLOSURE_DEGRADE = (
    "工程验收用降级语义验证；performance 为混合口径（可行月风险预算权重 + 不可行月 "
    "legacy 0.8 haircut 权重），非策略候选/非业绩/非可上线净值"
)

PARITY_MONTHLY_COLUMNS = [
    "variant",
    "month",
    "turnover",
    "mret",
    "ex_ante_vol",
    "max_weight",
    "sum_w",
    "iters",
    "converged",
    "max_violation",
    "feasible",
    "fallback_used",
    "relaxation_used",
    "haircut_before",
    "haircut_after",
    "solver_status",
    "weights_source",
    *[f"share_{key}" for key in FACTOR_KEYS],
]

DEGRADE_MONTHLY_COLUMNS = [
    "variant",
    "month",
    "feasible",
    "fallback_used",
    "relaxation_used",
    "haircut_before",
    "haircut_after",
    "iterations",
    "solver_status",
    "weights_source",
    "config_version",
    "config_sha256",
    *[f"share_{key}" for key in FACTOR_KEYS],
    *[f"applied_{key}" for key in FACTOR_KEYS],
    "turnover",
    "mret",
    "ex_ante_vol",
    "max_weight",
    "sum_w",
    "max_violation",
]


def _write_json_bytes(path: Path, payload: dict[str, Any]) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    path.write_bytes((text + "\n").encode("utf-8"))


def _format_csv_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return format(value, ".12g")
    return str(value)


def _write_csv_rows(path: Path, header: list[str], rows: list[list[Any]]) -> None:
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow([_format_csv_value(v) for v in row])
    path.write_bytes(buf.getvalue().encode("utf-8"))


def _is_forbidden_out_dir(out_dir: str | Path) -> bool:
    resolved = Path(out_dir).resolve()
    return resolved == Path(DEFAULT_S3_DIR).resolve() or resolved.name == "s3_risk_model"


def _parity_row(row: dict[str, Any]) -> list[Any]:
    return [
        row["variant"],
        row["month"],
        row["turnover"],
        row["mret"],
        row["ex_ante_vol"],
        row["max_weight"],
        row["sum_w"],
        row["iterations"],
        row["solver_status"] == SOLVER_CONVERGED,
        row["max_violation"],
        row["feasible"],
        row["fallback_used"],
        row["relaxation_used"],
        row["haircut_before"],
        row["haircut_after"],
        row["solver_status"],
        row["weights_source"],
        *[row["factor_shares"][key] for key in FACTOR_KEYS],
    ]


def _degrade_row(row: dict[str, Any]) -> list[Any]:
    return [
        row["variant"],
        row["month"],
        row["feasible"],
        row["fallback_used"],
        row["relaxation_used"],
        row["haircut_before"],
        row["haircut_after"],
        row["iterations"],
        row["solver_status"],
        row["weights_source"],
        row["config_version"],
        row["config_sha256"],
        *[row["factor_shares"][key] for key in FACTOR_KEYS],
        *[row["applied_shares"][key] for key in FACTOR_KEYS],
        row["turnover"],
        row["mret"],
        row["ex_ante_vol"],
        row["max_weight"],
        row["sum_w"],
        row["max_violation"],
    ]


def _normalize_profiles(profiles: Sequence[str] | None) -> list[str]:
    raw = list(profiles) if profiles is not None else ["cap85", "cap80"]
    deduped: list[str] = []
    for pid in raw:
        if pid not in deduped:
            deduped.append(pid)
    if not deduped:
        raise ValueError("profiles 不得为空")
    return deduped


def run_b3a_suite(
    *,
    suite: str,
    config: RiskBudgetConfig,
    market: MarketData,
    out_dir: str | Path,
    profiles: Sequence[str] | None = None,
    explicit_enable: bool = False,
    reference_path: str | Path = DEFAULT_REFERENCE_JSON,
) -> dict[str, Any]:
    """执行 `run-b3a` 的 parity / degrade 套件并写出 2 个确定性产物文件。

    库入口默认 `explicit_enable=False`（与 `run_variant`/`config.profile` 一致，
    `enabled=false` 时须显式 opt-in；CLI `_cmd_run_b3a` 已显式传 `True`）。
    返回 `{ok, suite, out_dir, files, all_pass, parity_check|degradation_check}`。
    """
    if suite not in ("parity", "degrade"):
        raise ValueError(f"suite 仅允许 parity/degrade，得 {suite!r}")
    if _is_forbidden_out_dir(out_dir):
        raise ValueError(f"--out-dir 不得指向 s3_risk_model 根（防覆盖既有证据）：{out_dir}")
    profile_ids = _normalize_profiles(profiles)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    if suite == "parity":
        baseline = run_variant(
            market,
            config=config,
            profile_id=None,
            fallback_policy=FALLBACK_PROTOTYPE_KEEP,
            explicit_enable=explicit_enable,
            variant_name="baseline_self",
        )
        results = [baseline]
        for pid in profile_ids:
            results.append(
                run_variant(
                    market,
                    config=config,
                    profile_id=pid,
                    fallback_policy=FALLBACK_PROTOTYPE_KEEP,
                    explicit_enable=explicit_enable,
                )
            )
        variants_payload: dict[str, dict[str, Any]] = {}
        for res in results:
            variants_payload[res["variant"]] = {
                "profile": res["profile"],
                "summary": res["summary"],
                "audit": {
                    "config_version": res["config_version"],
                    "config_sha256": res["config_sha256"],
                    "approval_status": res["approval_status"],
                    "alerts_count": len(res["alerts"]),
                    "silent_count": res["silent_count"],
                    "alerts": res["alerts"],
                },
            }
        stored = build_stored_gmv_con(market)
        parity_check = build_parity_check(variants_payload, stored, reference_path)
        meta = config.meta()
        meta["enabled_in_config"] = config.enabled
        meta["evidence_policy"] = FALLBACK_PROTOTYPE_KEEP
        meta["fallback_policy"] = FALLBACK_PROTOTYPE_KEEP
        meta["explicit_enable"] = bool(explicit_enable)
        payload: dict[str, Any] = {
            "schema": "b3a.parity.v1",
            "meta": meta,
            "variants": variants_payload,
            "stored_gmv_con": stored,
            "parity_check": parity_check,
        }
        json_path = out / "b3a_parity.json"
        csv_path = out / "b3a_parity_monthly.csv"
        _write_json_bytes(json_path, payload)
        rows = [_parity_row(row) for res in results for row in res["monthly"]]
        _write_csv_rows(csv_path, PARITY_MONTHLY_COLUMNS, rows)
        all_pass = bool(parity_check["all_pass"])
        return {
            "ok": all_pass,
            "suite": "parity",
            "out_dir": str(out),
            "files": [str(json_path), str(csv_path)],
            "all_pass": all_pass,
            "parity_check": parity_check,
        }

    results = []
    for pid in profile_ids:
        results.append(
            run_variant(
                market,
                config=config,
                profile_id=pid,
                fallback_policy=FALLBACK_LEGACY_HAIRCUT,
                explicit_enable=explicit_enable,
            )
        )
    variants_payload = {}
    for res in results:
        variants_payload[res["variant"]] = {
            "summary": res["summary"],
            "alerts": res["alerts"],
            "monthly": res["monthly"],
        }
    infeasible_months = int(
        sum(sum(1 for row in res["monthly"] if row["feasible"] is False) for res in results)
    )
    fallback_months = int(
        sum(sum(1 for row in res["monthly"] if row["fallback_used"]) for res in results)
    )
    alerts_count = int(sum(len(res["alerts"]) for res in results))
    silent_total = int(sum(res["silent_count"] for res in results))
    all_pass = bool(
        infeasible_months == fallback_months
        and alerts_count == infeasible_months
        and silent_total == 0
    )
    degradation_check = {
        "infeasible_months": infeasible_months,
        "fallback_months": fallback_months,
        "alerts_count": alerts_count,
        "silent_count": silent_total,
        "all_pass": all_pass,
    }
    meta = config.meta()
    meta["enabled_in_config"] = config.enabled
    meta["evidence_policy"] = FALLBACK_LEGACY_HAIRCUT
    meta["fallback_policy"] = FALLBACK_LEGACY_HAIRCUT
    meta["relaxation_enabled"] = bool(config.relaxation.enabled)
    meta["explicit_enable"] = bool(explicit_enable)
    payload = {
        "schema": "b3a.degrade.v1",
        "meta": meta,
        "variants": variants_payload,
        "degradation_check": degradation_check,
        "disclosure": DISCLOSURE_DEGRADE,
    }
    json_path = out / "b3a_degrade.json"
    csv_path = out / "b3a_degrade_monthly.csv"
    _write_json_bytes(json_path, payload)
    rows = [_degrade_row(row) for res in results for row in res["monthly"]]
    _write_csv_rows(csv_path, DEGRADE_MONTHLY_COLUMNS, rows)
    return {
        "ok": all_pass,
        "suite": "degrade",
        "out_dir": str(out),
        "files": [str(json_path), str(csv_path)],
        "all_pass": all_pass,
        "degradation_check": degradation_check,
    }


__all__ = [
    "DEGRADE_MONTHLY_COLUMNS",
    "DISCLOSURE_DEGRADE",
    "PARITY_MONTHLY_COLUMNS",
    "RiskBudgetSolverError",
    "build_parity_check",
    "build_stored_gmv_con",
    "run_b3a_suite",
    "run_variant",
]
