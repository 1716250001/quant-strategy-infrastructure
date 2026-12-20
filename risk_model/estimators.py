# -*- coding: utf-8 -*-
"""协方差/因子模型/份额分解/风格矩阵（REQ-20261219-01 D1/B3-A；忠实移植原型）。

原型来源映射（`数据\\研究缓存\\_build\\`）：
  - `winsorize` / `lw_mu_cov` / `style_matrix` ← `s3_risk_wrapup.py` L115-L136、L224-L241；
  - `factor_model` / `shares_of` ← `s3_opt_budget.py` L52-L69。

D1 不包含 δ 参数化（`apply_delta_shrink` 由 D2/B3-B 追加）。
"""

from __future__ import annotations

import numpy as np

from .constants import ALLOWED_DELTAS, K_PCA, WINSOR_P


class DeltaValueError(ValueError):
    """非法额外对角收缩 δ（只允许预注册的 0.0/0.25/0.50）。"""


def apply_delta_shrink(S: np.ndarray, delta: float) -> np.ndarray:  # noqa: N803
    """额外对角收缩 `(1-δ)S + δ·diag(S)`（δ=0 原样返回入参，不修改入参）。

    契约（03 §5.1）：允许值仅 `ALLOWED_DELTAS=(0.0,0.25,0.5)`；其它值（含 bool/
    字符串/None）抛 `DeltaValueError`；候选仅 0.50、0.25 仅对照、默认 0.0。
    与 `s3_c3_review.py` L135、`s3_c3_stability.py` L106 逐表达式一致。
    """
    if isinstance(delta, bool) or not isinstance(delta, (int, float)):
        raise DeltaValueError(f"delta 仅允许 {ALLOWED_DELTAS}，得 {delta!r}")
    delta_f = float(delta)
    if delta_f not in ALLOWED_DELTAS:
        raise DeltaValueError(f"delta 仅允许 {ALLOWED_DELTAS}，得 {delta!r}")
    if delta_f == 0.0:
        return S
    return (1.0 - delta_f) * S + delta_f * np.diag(np.diag(S))


def winsorize(X: np.ndarray, p: float = WINSOR_P) -> np.ndarray:  # noqa: N803
    """逐列按 [p, 1-p] 分位缩尾（原型 s3_risk_wrapup.py L115-L119）。"""
    lo = np.quantile(X, p, axis=0)
    hi = np.quantile(X, 1.0 - p, axis=0)
    return np.clip(X, lo, hi)


def lw_mu_cov(X: np.ndarray) -> tuple[np.ndarray, float]:  # noqa: N803
    """Ledoit-Wolf（μI 目标）精确向量化公式（原型 s3_risk_wrapup.py L125-L136）。"""
    t_len, n_assets = X.shape
    xc = X - X.mean(axis=0)
    sample = (xc.T @ xc) / t_len
    mu = float(np.trace(sample) / n_assets)
    target = mu * np.eye(n_assets)
    d2 = float(np.sum((sample - target) ** 2))
    n2 = np.sum(xc * xc, axis=1)
    b2 = float((np.sum(n2 * n2) - t_len * np.sum(sample * sample)) / (t_len * t_len))
    alpha = min(max(b2 / d2, 0.0), 1.0) if d2 > 0 else 0.0
    return (1.0 - alpha) * sample + alpha * target, alpha


def factor_model(X: np.ndarray, k: int = K_PCA) -> tuple[np.ndarray, np.ndarray]:  # noqa: N803
    """样本协方差 PCA(k) 因子载荷 B 与残差方差 resid（原型 s3_opt_budget.py L52-L59）。"""
    sample = np.cov(X, rowvar=False, ddof=1)
    vals, vecs = np.linalg.eigh(sample)
    order = np.argsort(vals)[::-1][:k]
    vals_k = np.maximum(vals[order], 0.0)
    loadings = vecs[:, order] * np.sqrt(vals_k)
    resid = np.maximum(np.diag(sample) - np.sum(loadings * loadings, axis=1), 1e-12)
    return loadings, resid


def shares_of(w: np.ndarray, B: np.ndarray, resid: np.ndarray) -> dict[str, float]:  # noqa: N803
    """组合权重 w 的 PC1..PCk + residual 方差份额（原型 s3_opt_budget.py L62-L69）。"""
    proj = w @ B
    fvar = proj**2
    resvar = float(np.sum(w * w * resid))
    total = float(fvar.sum() + resvar)
    out = {f"PC{i + 1}": float(fvar[i] / total) for i in range(B.shape[1])}
    out["residual"] = float(resvar / total)
    return out


def style_matrix(X: np.ndarray, ret, pos: int, mv_row: np.ndarray) -> np.ndarray:  # noqa: N803
    """N×3 风格暴露：size(log mv)、beta(252d vs 等权池)、momentum(120d 跳最近 20d)。

    复刻 `s3_risk_wrapup.py` L224-L241（含 nanmedian 填充、ddof=0 标准化与 ±3 截断）。
    """
    m = X.mean(axis=1)
    mc = m - m.mean()
    xc = X - X.mean(axis=0)
    beta = (xc * mc[:, None]).sum(axis=0) / max(float((mc * mc).sum()), 1e-12)
    mom_win = ret.iloc[max(0, pos - 139) : max(0, pos - 19)].to_numpy()
    mom = (1.0 + mom_win).prod(axis=0) - 1.0 if len(mom_win) else np.zeros(X.shape[1])
    size = np.log(np.maximum(mv_row.astype(float), 1e-6))
    z_cols = []
    for v in (size, beta, mom):
        v = np.asarray(v, float)
        med = np.nanmedian(v)
        v = np.where(np.isfinite(v), v, med if np.isfinite(med) else 0.0)
        sd = float(np.std(v))
        z = (v - float(np.mean(v))) / sd if sd > 1e-12 else np.zeros_like(v)
        z_cols.append(np.clip(z, -3.0, 3.0))
    return np.column_stack(z_cols)


__all__ = [
    "DeltaValueError",
    "apply_delta_shrink",
    "factor_model",
    "lw_mu_cov",
    "shares_of",
    "style_matrix",
    "winsorize",
]
