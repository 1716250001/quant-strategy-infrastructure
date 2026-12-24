# -*- coding: utf-8 -*-
"""δ 额外对角收缩 + 三套 C3 权重稳定性重算（REQ-20261219-01 D2/B3-B）。

原型来源映射（只读参考，`数据\\研究缓存\\_build\\`）：
  - official ← `s3_risk_wrapup.py` L629-L686（boot_date=20261130、B=100、seed=20261217、
    `rng.integers(0,X.shape[0],size=X.shape[0])` 顺序索引、仅 gmv_con、无 δ、
    `n_feasible_boot` 判据 `max_violation <= 1e-4`）；
  - single-month ← `s3_c3_stability.py` L71-L153（boot_date=20261030、B=150、
    seed=20261217 顺序抽 150×252 索引、M0/M3/M4、`Sfull` 也施加 δ）；
  - cross-month ← `s3_c3_review.py` L88-L221（9 日 OOS 7 年末 + ANCHOR + FORWARD、
    B=100、`seed_d = 20261217 + int(YYYYMMDD)`、同日各方法共用索引、
    `ex_ante_vol` 用未施加 δ 的 `Sfull`）；
  - `last_td` / `ratio_stats` / `stable_pass_verdict` 同 §5.2/§5.3 写死口径。

确定性：随机只经 `np.random.default_rng(预注册种子)` 派生；不含 `elapsed_s`/时间戳；
输出 JSON 由 CLI 以固定键序 `ensure_ascii=False, indent=2` 写出。
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from . import qp
from .constants import (
    ALLOWED_DELTAS,
    C3_ANCHOR,
    C3_B_CROSS_MONTH,
    C3_B_OFFICIAL,
    C3_B_SINGLE_MONTH,
    C3_CROSS_MONTH_JSON,
    C3_CROSS_MONTH_REFERENCE_FILE,
    C3_DISCLOSURE,
    C3_FORWARD,
    C3_METHODS,
    C3_OFFICIAL_ALLOWED_DELTAS,
    C3_OFFICIAL_BOOT_DATE,
    C3_OFFICIAL_DELTA,
    C3_OFFICIAL_MAX_VIOLATION,
    C3_OFFICIAL_REFERENCE_FILE,
    C3_OFFICIAL_V2_ANCHORS,
    C3_OFFICIAL_V2_APPROVAL,
    C3_PASS_RATE_THRESHOLD,
    C3_SCHEMA_CROSS_MONTH,
    C3_SCHEMA_OFFICIAL,
    C3_SCHEMA_OFFICIAL_V2,
    C3_SCHEMA_SINGLE_MONTH,
    C3_SEED,
    C3_SINGLE_MONTH_BOOT_DATE,
    C3_SINGLE_MONTH_JSON,
    C3_SINGLE_MONTH_REFERENCE_FILE,
    C3_TARGET_OOS,
    C3_WINDOW,
    C3_WRAPUP_METRICS_JSON,
    C3_WRAPUP_METRICS_SHA256,
    DEFAULT_MARKET_ROOT,
    IND_DEV,
    LEVERAGE_MAX,
    LOOKBACK,
    STYLE_DEV,
    TURNOVER_MAX,
    W_MAX,
)
from .data import MarketData, load_mv, month_ends
from .estimators import DeltaValueError, apply_delta_shrink, lw_mu_cov, style_matrix, winsorize

# 预注册常量别名（与原型脚本同名，便于单测钉死；值来自 constants.py）
TARGET_OOS = C3_TARGET_OOS
ANCHOR = C3_ANCHOR
FORWARD = C3_FORWARD
SEED = C3_SEED
WINDOW = C3_WINDOW
B_OFFICIAL = C3_B_OFFICIAL
B_SINGLE_MONTH = C3_B_SINGLE_MONTH
B_CROSS_MONTH = C3_B_CROSS_MONTH
PASS_RATE_THRESHOLD = C3_PASS_RATE_THRESHOLD
METHODS = [{"id": mid, "delta": float(delta)} for mid, delta in C3_METHODS]
OFFICIAL_REFERENCE_FILE = C3_OFFICIAL_REFERENCE_FILE
SINGLE_MONTH_REFERENCE_FILE = C3_SINGLE_MONTH_REFERENCE_FILE
CROSS_MONTH_REFERENCE_FILE = C3_CROSS_MONTH_REFERENCE_FILE

OFFICIAL_STATUS = {
    "c3_strict": "FAIL",
    "n_ratio_ge_1": 1,
    "ratio_max": 1.0627430542,
    "five_launch_checks": "3/5",
    "overall_launch_checks_pass": False,
}

# 官方 C3 协议 v2（REQ-20261223-05 U4/B 篇）：δ=0.50 固化后状态；旧 OFFICIAL_STATUS 保留给 legacy。
OFFICIAL_STATUS_V2 = {
    "protocol_version": "c3_official_v2",
    "official_delta": 0.5,
    "c3_strict": "PASS",
    "n_ratio_ge_1": 0,
    "ratio_max": 0.937292560258492,
    "five_launch_checks": "4/5",
    "overall_launch_checks_pass": False,
    "multi_boot_sensitivity": "5/8",
}

_MISSING = object()


def ratio_stats(W: np.ndarray) -> dict[str, Any]:  # noqa: N803
    """bootstrap 权重稳定性统计（§5.2：mean>1e-8 有效资产；ratio>=1.0 计 FAIL）。

    返回 `n_assets/ratio_mean/ratio_median/ratio_p95/ratio_max/share_lt_1/
    n_ratio_ge_1/strict_pass`。常数列 std=0 → ratio=0（PASS）；mean<=1e-8 列被屏蔽；
    ratio 恰为 1.0（含等号）计入 `n_ratio_ge_1` 且严格判据 FAIL。
    """
    wmat = np.asarray(W, dtype=float)
    mean = wmat.mean(axis=0)
    std = wmat.std(axis=0, ddof=1)
    mask = mean > 1e-8
    ratio = std[mask] / mean[mask]
    n_assets = int(mask.sum())
    if n_assets == 0:
        return {
            "n_assets": 0,
            "ratio_mean": None,
            "ratio_median": None,
            "ratio_p95": None,
            "ratio_max": None,
            "share_lt_1": None,
            "n_ratio_ge_1": 0,
            "strict_pass": True,
        }
    return {
        "n_assets": n_assets,
        "ratio_mean": float(np.mean(ratio)),
        "ratio_median": float(np.median(ratio)),
        "ratio_p95": float(np.quantile(ratio, 0.95)),
        "ratio_max": float(np.max(ratio)),
        "share_lt_1": float(np.mean(ratio < 1.0)),
        "n_ratio_ge_1": int(np.sum(ratio >= 1.0)),
        "strict_pass": bool(np.all(ratio < 1.0)),
    }


def last_td(dates: Sequence[str], target: str) -> str | None:
    """dates 为 YYYYMMDD 升序；target 为 YYYY-MM-DD 或 YYYYMMDD，返回 ≤target 最后交易日。"""
    tgt = str(target).replace("-", "")
    hit: str | None = None
    for d in dates:
        if str(d) <= tgt:
            hit = str(d)
        else:
            break
    return hit


def seed_for_date(date_text: str) -> int:
    """跨月预注册种子派生：`seed_d = 20261217 + int(YYYYMMDD)`。"""
    return C3_SEED + int(str(date_text).replace("-", ""))


def stable_pass_verdict(
    oos_pass_months: int,
    oos_months: int,
    ratio_max_median: float,
    forward_pass: bool | None,
) -> dict[str, Any]:
    """稳定判据（§5.3）：OOS pass>=5/7 且 max ratio 中位<1.0 且前向 PASS（None 不阻塞）。"""
    passed = bool(
        int(oos_pass_months) >= C3_PASS_RATE_THRESHOLD
        and float(ratio_max_median) < 1.0
        and (forward_pass is not False)
    )
    return {
        "pass": passed,
        "oos_pass_months": int(oos_pass_months),
        "oos_months": int(oos_months),
        "ratio_max_median": float(ratio_max_median),
        "forward_pass": forward_pass,
    }


# ── 内部工具 ────────────────────────────────────────────
def _read_json(path: Path) -> tuple[Any, str, int]:
    raw = path.read_bytes()
    return (
        json.loads(raw.decode("utf-8")),
        "sha256:" + hashlib.sha256(raw).hexdigest(),
        len(raw),
    )


def _ratio_core(
    wmat: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    mean = wmat.mean(axis=0)
    std = wmat.std(axis=0, ddof=1)
    mask = mean > 1e-8
    ratio = std[mask] / mean[mask]
    return mean, std, mask, ratio, np.where(mask)[0]


def _metric_item(scope: str, metric: str, computed: Any, reference: Any) -> dict[str, Any]:
    if computed is _MISSING:
        computed = None
    if reference is _MISSING:
        reference = None
    if reference is None or isinstance(reference, (bool, str, list, tuple, dict)):
        passed = computed == reference
        diff: float | None = 0.0 if passed else None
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
            passed = diff_val <= 1e-9
            diff = diff_val
    return {
        "scope": scope,
        "metric": metric,
        "computed": computed,
        "reference": reference,
        "diff": diff,
        "pass": bool(passed),
    }


def _parity_block(
    reference_path: Path,
    reference_files: dict[str, str],
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "reference_files": reference_files,
        "tolerance": {
            "counts": "exact",
            "bool_str_null": "exact",
            "float_abs": 1e-9,
        },
        "items": items,
        "all_pass": all(item["pass"] for item in items),
    }


def _reference_path(override: str | Path | None, default: str) -> Path:
    return Path(default) if override is None else Path(override)


def _load_mv_rows(
    market: MarketData,
    dates_needed: Sequence[str],
    market_root: str | Path,
) -> Any:
    needed = list(dates_needed)
    if all(d in market.mv.index for d in needed):
        return market.mv.loc[needed]
    return load_mv(market.symbols, needed, market_root=market_root)


def _solve_qp(
    solver: Callable[..., dict] | None,
    sigma_ann: np.ndarray,
    *,
    w_prev: np.ndarray,
    w_bench: np.ndarray,
    industry_id: np.ndarray,
    style_z: np.ndarray,
) -> dict:
    solve_fn = qp.solve_constrained_portfolio if solver is None else solver
    return solve_fn(
        sigma_ann,
        mu=None,
        lam_risk=1.0,
        lam_cost=0.0,
        w_prev=w_prev,
        w_bench=w_bench,
        industry_id=industry_id,
        style_Z=style_z,
        w_max=W_MAX,
        max_industry_dev=IND_DEV,
        max_style_dev=STYLE_DEV,
        max_turnover=TURNOVER_MAX,
        max_leverage=LEVERAGE_MAX,
        sum_mode="eq",
        max_iter=2000,
        tol=1e-5,
    )


# ── official ────────────────────────────────────────────
def _resolve_official_delta(official_delta: float | int | None) -> float:
    """官方协议 δ 解析（REQ-20261223-05 U4）：None → v2 默认 0.5；显式仅 0（legacy）或 0.5。"""
    if official_delta is None:
        return C3_OFFICIAL_DELTA
    if isinstance(official_delta, bool) or not isinstance(official_delta, (int, float)):
        raise DeltaValueError(
            f"official_delta 仅允许 0 或 0.5（合法集 {C3_OFFICIAL_ALLOWED_DELTAS}），得 {official_delta!r}"
        )
    delta = float(official_delta)
    if delta not in C3_OFFICIAL_ALLOWED_DELTAS:
        raise DeltaValueError(
            f"official_delta 仅允许 0 或 0.5（合法集 {C3_OFFICIAL_ALLOWED_DELTAS}），得 {official_delta!r}"
        )
    return delta


def run_c3_official(
    market: MarketData,
    *,
    market_root: str | Path = DEFAULT_MARKET_ROOT,
    reference_path: str | Path | None = None,
    solver: Callable[..., dict] | None = None,
    boot_date: str | None = None,
    official_delta: float | int | None = None,
) -> dict[str, Any]:
    """official C3 重算（协议 v2：δ=0.50 单次 shrink + 锚点 parity；legacy δ=0 保持 v1 行为）。

    `official_delta=None`（默认）或 `0.5` → 协议 v2（schema `b3b.c3.official.v2`，parity 对
    `constants.C3_OFFICIAL_V2_ANCHORS` 锚点，不读 `s3_wrapup_metrics.json`）；
    `official_delta=0` → legacy δ=0（schema `b3b.c3.official.v1`，只读对照
    `s3_wrapup_metrics.json` 逐字段 + sha 锚点，与旧实现逐字段一致）；其余值抛 `DeltaValueError`。
    """
    delta = _resolve_official_delta(official_delta)
    use_v2 = delta == C3_OFFICIAL_DELTA
    date_pos = {d: i for i, d in enumerate(market.dates)}
    symbols = list(market.symbols)
    n_assets = len(symbols)
    b = np.ones(n_assets) / n_assets
    if boot_date is None:
        try:
            months_all = month_ends(market_root)
        except (OSError, FileNotFoundError):
            months_all = []
        months = [d for d in months_all if d in date_pos]
        if months:
            all_reb = [d for d in months if date_pos[d] >= LOOKBACK]
            boot = all_reb[-1] if all_reb else C3_OFFICIAL_BOOT_DATE
            if boot != C3_OFFICIAL_BOOT_DATE:
                raise RuntimeError(
                    f"INPUT_DRIFT: official boot_date={boot} != {C3_OFFICIAL_BOOT_DATE}（停单上报）"
                )
            mv_wide = load_mv(symbols, all_reb, market_root=market_root)
        else:
            boot = C3_OFFICIAL_BOOT_DATE
            mv_wide = _load_mv_rows(market, [boot], market_root)
    else:
        boot = boot_date
        mv_wide = _load_mv_rows(market, [boot], market_root)
    if boot not in date_pos:
        raise RuntimeError(f"official boot_date={boot} 不在日期索引（停单上报）")
    pos_boot = date_pos[boot]
    x_boot = winsorize(market.ret.iloc[pos_boot - LOOKBACK + 1 : pos_boot + 1].to_numpy())
    if boot in mv_wide.index:
        mv_row_b = mv_wide.loc[boot].to_numpy()
    else:
        mv_row_b = np.nanmedian(mv_wide.to_numpy(), axis=0)
    z_boot = style_matrix(x_boot, market.ret, pos_boot, mv_row_b)
    rng = np.random.default_rng(C3_SEED)
    n_boot = C3_B_OFFICIAL
    boot_w: list[np.ndarray] = []
    boot_conv = 0
    for _ in range(n_boot):
        idx = rng.integers(0, x_boot.shape[0], size=x_boot.shape[0])
        xb = x_boot[idx]
        s_bl, _ = lw_mu_cov(xb)
        if use_v2:
            # 官方协议 v2：每次 bootstrap 仅一次 δ 收缩（不就地改 s_bl），再年化 *252 求 QP
            s_bl = apply_delta_shrink(s_bl, C3_OFFICIAL_DELTA)
        sol = _solve_qp(
            solver,
            s_bl * 252.0,
            w_prev=b,
            w_bench=b,
            industry_id=market.industry_id,
            style_z=z_boot,
        )
        if sol["max_violation"] <= C3_OFFICIAL_MAX_VIOLATION:
            boot_conv += 1
        boot_w.append(sol["w"])
    w_mat = np.vstack(boot_w)
    mean, std, mask, ratio, idx_map = _ratio_core(w_mat)
    jworst = int(np.nanargmax(ratio)) if len(ratio) else 0
    worst_j = int(idx_map[jworst]) if len(ratio) else 0
    result = {
        "B": n_boot,
        "n_assets": int(mask.sum()),
        "ratio_mean": float(np.mean(ratio)),
        "ratio_median": float(np.median(ratio)),
        "ratio_p95": float(np.quantile(ratio, 0.95)),
        "ratio_max": float(np.max(ratio)),
        "share_lt_1": float(np.mean(ratio < 1.0)),
        "n_ratio_ge_1": int(np.sum(ratio >= 1.0)),
        "worst_asset": symbols[worst_j] if len(ratio) else None,
        "worst_mean_weight": float(mean[worst_j]) if len(ratio) else None,
        "worst_std_weight": float(std[worst_j]) if len(ratio) else None,
        "weights_sum_mean": float(w_mat.sum(axis=1).mean()),
        "n_feasible_boot": int(boot_conv),
    }

    if use_v2:
        # 协议 v2：锚点 parity（冻结于 constants.C3_OFFICIAL_V2_ANCHORS），不读历史参考文件
        items = [
            _metric_item("official_v2", key, result.get(key, _MISSING), anchor)
            for key, anchor in C3_OFFICIAL_V2_ANCHORS.items()
        ]
        parity_check = _parity_block(
            Path("constants.py"),
            {"constants.py": "C3_OFFICIAL_V2_ANCHORS"},
            items,
        )
        return {
            "schema": C3_SCHEMA_OFFICIAL_V2,
            "preregistration": {
                "boot_date": boot,
                "B": n_boot,
                "seed": C3_SEED,
                "window": C3_WINDOW,
                "criterion": "全部有效资产(mean>1e-8) std/mean<1.0",
                "delta": C3_OFFICIAL_DELTA,
                "protocol": "c3_official_v2",
            },
            "approval": dict(C3_OFFICIAL_V2_APPROVAL),
            "result": result,
            "official_status": dict(OFFICIAL_STATUS_V2),
            "parity_check": parity_check,
            "disclosure": list(C3_DISCLOSURE),
        }

    ref_file = _reference_path(reference_path, C3_WRAPUP_METRICS_JSON)
    ref_payload, ref_sha, _ref_size = _read_json(ref_file)
    if (
        ref_file.resolve() == Path(C3_WRAPUP_METRICS_JSON).resolve()
        and ref_sha != "sha256:" + C3_WRAPUP_METRICS_SHA256
    ):
        raise RuntimeError(f"s3_wrapup_metrics.json sha256 与锚点不一致（{ref_sha}；停单上报）")
    ref_result = ref_payload["bootstrap"]["gmv_con"]
    items = [
        _metric_item("official", key, result.get(key, _MISSING), ref_value)
        for key, ref_value in ref_result.items()
    ]
    parity_check = _parity_block(
        ref_file,
        {ref_file.name: ref_sha},
        items,
    )
    return {
        "schema": C3_SCHEMA_OFFICIAL,
        "preregistration": {
            "boot_date": boot,
            "B": n_boot,
            "seed": C3_SEED,
            "window": C3_WINDOW,
            "criterion": "全部有效资产(mean>1e-8) std/mean<1.0",
        },
        "result": result,
        "official_status": dict(OFFICIAL_STATUS),
        "parity_check": parity_check,
        "disclosure": list(C3_DISCLOSURE),
    }


# ── single-month ───────────────────────────────────────
def run_c3_single_month(
    market: MarketData,
    *,
    market_root: str | Path = DEFAULT_MARKET_ROOT,
    reference_path: str | Path | None = None,
    solver: Callable[..., dict] | None = None,
    boot_date: str | None = None,
) -> dict[str, Any]:
    """single-month C3 重算（复刻 `s3_c3_stability.py` L71-L153；M0/M3/M4；Sfull 也施加 δ）。"""
    date_pos = {d: i for i, d in enumerate(market.dates)}
    symbols = list(market.symbols)
    n_assets = len(symbols)
    b = np.ones(n_assets) / n_assets
    if boot_date is None:
        if not market.w_dates:
            raise RuntimeError("single-month 无 w_dates（停单上报）")
        boot = market.w_dates[-1]
        if boot != C3_SINGLE_MONTH_BOOT_DATE:
            raise RuntimeError(
                f"INPUT_DRIFT: single-month boot_date={boot} != {C3_SINGLE_MONTH_BOOT_DATE}（停单上报）"
            )
    else:
        boot = boot_date
    if boot not in date_pos:
        raise RuntimeError(f"single-month boot_date={boot} 不在日期索引（停单上报）")
    pos_boot = date_pos[boot]
    mv_wide = _load_mv_rows(market, [boot], market_root)
    mv_row = mv_wide.loc[boot].to_numpy()
    x_full = winsorize(market.ret.iloc[pos_boot - C3_WINDOW + 1 : pos_boot + 1].to_numpy())
    z_style = style_matrix(x_full, market.ret, pos_boot, mv_row)
    rng = np.random.default_rng(C3_SEED)
    n_boot = C3_B_SINGLE_MONTH
    idx_sets = [rng.integers(0, C3_WINDOW, size=C3_WINDOW) for _ in range(n_boot)]
    results: list[dict[str, Any]] = []
    for method in METHODS:
        mid = str(method["id"])
        delta = float(method["delta"])
        if delta not in ALLOWED_DELTAS:
            raise ValueError(f"非法 delta：{delta}")
        weights: list[np.ndarray] = []
        for bi in range(n_boot):
            xb = x_full[idx_sets[bi]]
            s_bl, _ = lw_mu_cov(xb)
            s_use = apply_delta_shrink(s_bl, delta)
            sol = _solve_qp(
                solver,
                s_use * 252.0,
                w_prev=b,
                w_bench=b,
                industry_id=market.industry_id,
                style_z=z_style,
            )
            weights.append(sol["w"])
        w_mat = np.vstack(weights)
        mean, std, mask, ratio, idx_map = _ratio_core(w_mat)
        jworst = int(np.nanargmax(ratio))
        worst_j = int(idx_map[jworst])
        s_full_raw, _ = lw_mu_cov(x_full)
        s_full = apply_delta_shrink(s_full_raw, delta)
        ex_vol = float(math.sqrt(max(float(mean @ (s_full * 252.0) @ mean), 0.0)))
        turnover = float(0.5 * np.abs(mean - b).sum())
        results.append(
            {
                "id": mid,
                "delta": delta,
                "B": n_boot,
                "n_assets": int(mask.sum()),
                "ratio_median": float(np.median(ratio)),
                "ratio_p95": float(np.quantile(ratio, 0.95)),
                "ratio_max": float(np.max(ratio)),
                "n_ratio_ge_1": int(np.sum(ratio >= 1.0)),
                "share_lt_1": float(np.mean(ratio < 1.0)),
                "worst_asset": symbols[worst_j],
                "worst_mean_weight": float(mean[worst_j]),
                "worst_std_weight": float(std[worst_j]),
                "worst_ratio": float(ratio[jworst]),
                "strict_pass": bool(np.all(ratio < 1.0)),
                "avg_weights_l1_vs_bench": turnover,
                "avg_max_weight": float(mean.max()),
                "ex_ante_vol_mean_w": ex_vol,
            }
        )

    ref_file = _reference_path(reference_path, C3_SINGLE_MONTH_JSON)
    ref_payload, ref_sha, _ref_size = _read_json(ref_file)
    ref_by_id = {str(r["id"]): r for r in ref_payload["results"]}
    compare_fields = [
        "id",
        "delta",
        "B",
        "n_assets",
        "ratio_median",
        "ratio_p95",
        "ratio_max",
        "n_ratio_ge_1",
        "share_lt_1",
        "worst_asset",
        "worst_mean_weight",
        "worst_std_weight",
        "worst_ratio",
        "strict_pass",
        "avg_weights_l1_vs_bench",
        "avg_max_weight",
        "ex_ante_vol_mean_w",
    ]
    items: list[dict[str, Any]] = []
    for rec in results:
        ref = ref_by_id.get(rec["id"])
        for field in compare_fields:
            items.append(
                _metric_item(
                    rec["id"],
                    field,
                    rec.get(field, _MISSING),
                    ref.get(field, _MISSING) if ref is not None else _MISSING,
                )
            )
    parity_check = _parity_block(ref_file, {ref_file.name: ref_sha}, items)
    return {
        "schema": C3_SCHEMA_SINGLE_MONTH,
        "preregistration": {
            "boot_date": boot,
            "B": n_boot,
            "seed": C3_SEED,
            "window": C3_WINDOW,
            "methods": [{"id": str(m["id"]), "delta": float(m["delta"])} for m in METHODS],
        },
        "results": results,
        "parity_check": parity_check,
        "disclosure": list(C3_DISCLOSURE),
    }


# ── cross-month ────────────────────────────────────────
def _summarize_role(per_date: list[dict[str, Any]], mid: str, role: str) -> dict[str, Any]:
    sub = [r for r in per_date if r["method"] == mid and r["role"] == role]
    if not sub:
        return {}
    return {
        "months": len(sub),
        "pass_months": int(sum(1 for r in sub if r["strict_pass"])),
        "pass_rate": float(sum(1 for r in sub if r["strict_pass"]) / len(sub)),
        "ratio_max_median": float(np.median([r["ratio_max"] for r in sub])),
        "ratio_max_worst": float(np.max([r["ratio_max"] for r in sub])),
        "ratio_max_best": float(np.min([r["ratio_max"] for r in sub])),
        "share_lt_1_median": float(np.median([r["share_lt_1"] for r in sub])),
        "ge1_total": int(sum(r["n_ratio_ge_1"] for r in sub)),
        "avg_max_weight": float(np.mean([r["avg_max_weight"] for r in sub])),
        "avg_l1_turnover": float(np.mean([r["avg_l1_turnover"] for r in sub])),
        "avg_ex_ante_vol": float(np.mean([r["ex_ante_vol"] for r in sub])),
        "worst_dates": [r["date"] for r in sub if r["strict_pass"] is False],
    }


def _flatten(prefix: str, value: Any, out: dict[str, Any]) -> None:
    if isinstance(value, dict):
        for key, val in value.items():
            _flatten(f"{prefix}.{key}" if prefix else str(key), val, out)
    else:
        out[prefix] = value


def run_c3_cross_month(
    market: MarketData,
    *,
    market_root: str | Path = DEFAULT_MARKET_ROOT,
    reference_path: str | Path | None = None,
    solver: Callable[..., dict] | None = None,
) -> dict[str, Any]:
    """cross-month C3 重算（复刻 `s3_c3_review.py` L88-L221；`ex_ante_vol` 用未施加 δ 的 Sfull）。"""
    date_pos = {d: i for i, d in enumerate(market.dates)}
    symbols = list(market.symbols)
    n_assets = len(symbols)
    b = np.ones(n_assets) / n_assets
    plan: list[tuple[str, str]] = []
    for target in C3_TARGET_OOS:
        d = last_td(market.dates, target)
        if d and all(x[0] != d for x in plan):
            plan.append((d, "OOS"))
    da = last_td(market.dates, C3_ANCHOR)
    if da:
        plan.append((da, "ANCHOR"))
    dfw = last_td(market.dates, C3_FORWARD)
    if dfw and dfw != da:
        plan.append((dfw, "FORWARD"))
    oos_dates = [d for d, role in plan if role == "OOS"]
    all_boot_dates = [d for d, _ in plan]
    mv_wide = _load_mv_rows(market, all_boot_dates, market_root)
    per_date: list[dict[str, Any]] = []
    for d, role in plan:
        pos = date_pos[d]
        if pos - (C3_WINDOW - 1) < 0:
            continue
        x_full = winsorize(market.ret.iloc[pos - C3_WINDOW + 1 : pos + 1].to_numpy())
        mv_row = mv_wide.loc[d].to_numpy()
        z_style = style_matrix(x_full, market.ret, pos, mv_row)
        seed_d = seed_for_date(d)
        rng = np.random.default_rng(seed_d)
        n_boot = C3_B_CROSS_MONTH
        idx_sets = [rng.integers(0, C3_WINDOW, size=C3_WINDOW) for _ in range(n_boot)]
        w_by_method: dict[str, list[np.ndarray]] = {str(m["id"]): [] for m in METHODS}
        for bi in range(n_boot):
            xb = x_full[idx_sets[bi]]
            s_bl, _ = lw_mu_cov(xb)
            for method in METHODS:
                mid = str(method["id"])
                delta = float(method["delta"])
                s_use = apply_delta_shrink(s_bl, delta)
                sol = _solve_qp(
                    solver,
                    s_use * 252.0,
                    w_prev=b,
                    w_bench=b,
                    industry_id=market.industry_id,
                    style_z=z_style,
                )
                w_by_method[mid].append(sol["w"])
        s_full, _ = lw_mu_cov(x_full)
        for method in METHODS:
            mid = str(method["id"])
            delta = float(method["delta"])
            w_mat = np.vstack(w_by_method[mid])
            mean, _std, mask, ratio, idx_map = _ratio_core(w_mat)
            jw = int(np.nanargmax(ratio))
            wj = int(idx_map[jw])
            ex_vol = float(math.sqrt(max(float(mean @ (s_full * 252.0) @ mean), 0.0)))
            per_date.append(
                {
                    "date": d,
                    "role": role,
                    "method": mid,
                    "delta": delta,
                    "n_assets": int(mask.sum()),
                    "ratio_median": float(np.median(ratio)),
                    "ratio_p95": float(np.quantile(ratio, 0.95)),
                    "ratio_max": float(np.max(ratio)),
                    "n_ratio_ge_1": int(np.sum(ratio >= 1.0)),
                    "share_lt_1": float(np.mean(ratio < 1.0)),
                    "worst_asset": symbols[wj],
                    "worst_mean_weight": float(mean[wj]),
                    "strict_pass": bool(np.all(ratio < 1.0)),
                    "avg_max_weight": float(mean.max()),
                    "avg_l1_turnover": float(0.5 * np.abs(mean - b).sum()),
                    "ex_ante_vol": ex_vol,
                }
            )

    method_ids = [str(m["id"]) for m in METHODS]
    summary = {
        mid: {role: _summarize_role(per_date, mid, role) for role in ("OOS", "ANCHOR", "FORWARD")}
        for mid in method_ids
    }
    fwd_ok: dict[str, bool | None] = {}
    for mid in ("M3", "M4"):
        fwd = summary[mid].get("FORWARD", {})
        if fwd.get("months"):
            fwd_ok[mid] = fwd.get("pass_months", 0) == fwd.get("months", -1)
        else:
            fwd_ok[mid] = None
    verdicts: dict[str, dict[str, Any]] = {}
    for mid in ("M3", "M4"):
        s_oos = summary[mid]["OOS"]
        verdicts[mid] = stable_pass_verdict(
            s_oos["pass_months"],
            s_oos["months"],
            s_oos["ratio_max_median"],
            fwd_ok[mid],
        )

    ref_file = _reference_path(reference_path, C3_CROSS_MONTH_JSON)
    ref_payload, ref_sha, _ref_size = _read_json(ref_file)
    compare_fields = [
        "date",
        "role",
        "method",
        "delta",
        "n_assets",
        "ratio_median",
        "ratio_p95",
        "ratio_max",
        "n_ratio_ge_1",
        "share_lt_1",
        "worst_asset",
        "worst_mean_weight",
        "strict_pass",
        "avg_max_weight",
        "avg_l1_turnover",
        "ex_ante_vol",
    ]
    ref_per = {(r["date"], r["role"], r["method"]): r for r in ref_payload["per_date"]}
    per_keys = [(r["date"], r["role"], r["method"]) for r in per_date]
    items: list[dict[str, Any]] = []
    for rec in per_date:
        key = (rec["date"], rec["role"], rec["method"])
        ref = ref_per.get(key)
        scope = f"per_date/{key[0]}/{key[1]}/{key[2]}"
        for field in compare_fields:
            items.append(
                _metric_item(
                    scope,
                    field,
                    rec.get(field, _MISSING),
                    ref.get(field, _MISSING) if ref is not None else _MISSING,
                )
            )
    for key in ref_per:
        if key not in per_keys:
            items.append(
                _metric_item(f"per_date/{key[0]}/{key[1]}/{key[2]}", "row_present", False, True)
            )

    ref_sum_flat: dict[str, Any] = {}
    _flatten("summary", ref_payload["summary"], ref_sum_flat)
    comp_sum_flat: dict[str, Any] = {}
    _flatten("summary", summary, comp_sum_flat)
    for path, ref_val in ref_sum_flat.items():
        items.append(_metric_item("summary", path, comp_sum_flat.get(path, _MISSING), ref_val))
    ref_verd_flat: dict[str, Any] = {}
    _flatten("verdicts", ref_payload["verdicts"], ref_verd_flat)
    comp_verd_flat: dict[str, Any] = {}
    _flatten("verdicts", verdicts, comp_verd_flat)
    for path, ref_val in ref_verd_flat.items():
        items.append(_metric_item("verdicts", path, comp_verd_flat.get(path, _MISSING), ref_val))

    anchor_date = next((d for d, role in plan if role == "ANCHOR"), None)
    forward_date = next((d for d, role in plan if role == "FORWARD"), None)
    preregistration = {
        "B": C3_B_CROSS_MONTH,
        "seed": C3_SEED,
        "seed_rule": "seed_d = 20261217 + int(YYYYMMDD)",
        "window": C3_WINDOW,
        "oos_targets": list(C3_TARGET_OOS),
        "oos_dates": oos_dates,
        "anchor": anchor_date,
        "forward": forward_date,
        "strict_criterion": "全部有效资产(mean>1e-8) std/mean<1.0",
        "stable_pass_criterion": "时间外推 PASS ≥5/7 且 max ratio 中位<1.0 且前向点(若有) PASS",
        "note": "M3/M4 的 δ 选择只基于 2026-10-30；2019-2025 年末日期为时间外推（非未来样本 OOS）；不追加方法/不调 δ",
    }
    parity_check = _parity_block(ref_file, {ref_file.name: ref_sha}, items)
    return {
        "schema": C3_SCHEMA_CROSS_MONTH,
        "preregistration": preregistration,
        "per_date": per_date,
        "summary": summary,
        "verdicts": verdicts,
        "parity_check": parity_check,
        "disclosure": list(C3_DISCLOSURE),
    }


__all__ = [
    "ANCHOR",
    "B_CROSS_MONTH",
    "B_OFFICIAL",
    "B_SINGLE_MONTH",
    "CROSS_MONTH_REFERENCE_FILE",
    "FORWARD",
    "METHODS",
    "OFFICIAL_REFERENCE_FILE",
    "OFFICIAL_STATUS",
    "OFFICIAL_STATUS_V2",
    "PASS_RATE_THRESHOLD",
    "SEED",
    "SINGLE_MONTH_REFERENCE_FILE",
    "TARGET_OOS",
    "WINDOW",
    "last_td",
    "ratio_stats",
    "run_c3_cross_month",
    "run_c3_official",
    "run_c3_single_month",
    "seed_for_date",
    "stable_pass_verdict",
]
