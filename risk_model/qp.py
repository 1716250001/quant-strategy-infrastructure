# -*- coding: utf-8 -*-
"""轻量凸 QP 求解器（ADMM，numpy/scipy.linalg；REQ-20261219-01 D1/B3-A）。

忠实移植原型 `数据\\研究缓存\\_build\\s3_qp.py` L17-L169（不得改运算顺序/公式）：
  - `solve_qp`：`min 0.5 x'Px + q'x s.t. l <= Ax <= u`，ADMM `rho=1.0, alpha=1.6`，
    `M = P + rho·AᵀA + 1e-10·I`，`cho_factor(lower=True, check_finite=False)`；
  - `solve_constrained_portfolio`：五组约束（单只/行业/风格/换手/杠杆）+ 全额投资，
    行顺序与原型逐项一致。
"""

from __future__ import annotations

import numpy as np
from scipy.linalg import cho_factor, cho_solve


def solve_qp(
    P: np.ndarray,  # noqa: N803
    q: np.ndarray,
    A: np.ndarray,  # noqa: N803
    l: np.ndarray,  # noqa: E741
    u: np.ndarray,
    *,
    rho: float = 1.0,
    alpha: float = 1.6,
    max_iter: int = 4000,
    tol: float = 1e-7,
    x_init: np.ndarray | None = None,
) -> dict:
    """ADMM QP：`min 0.5 x'Px + q'x s.t. l <= Ax <= u`（原型 s3_qp.py L17-L63）。"""
    n = P.shape[0]
    m = A.shape[0]
    p_sym = 0.5 * (P + P.T)
    mat = p_sym + rho * (A.T @ A) + 1e-10 * np.eye(n)
    cf = cho_factor(mat, lower=True, check_finite=False)
    x = np.zeros(n) if x_init is None else np.asarray(x_init, dtype=float).copy()
    z = np.clip(A @ x if x_init is not None else np.zeros(m), l, u)
    y = np.zeros(m)
    a_t = A.T
    rp = rd = np.inf
    iters_done = 0
    for step in range(1, max_iter + 1):
        iters_done = step
        rhs = -q + rho * (a_t @ (z - y))
        x = cho_solve(cf, rhs, check_finite=False)
        ax = A @ x
        ax_hat = alpha * ax + (1.0 - alpha) * z
        z_prev = z
        z = np.clip(ax_hat + y, l, u)
        y = y + ax_hat - z
        rp = float(np.linalg.norm(ax - z, ord=np.inf))
        rd = float(rho * np.linalg.norm(a_t @ (z - z_prev), ord=np.inf))
        scale = max(1.0, float(np.linalg.norm(q, ord=np.inf)))
        if rp < tol * scale and rd < tol * scale:
            break
    return {
        "x": x,
        "z": z,
        "y": y,
        "iters": iters_done,
        "primal_res": rp,
        "dual_res": rd,
        "converged": bool(
            rp < tol * max(1.0, float(np.linalg.norm(q, ord=np.inf)))
            and rd < tol * max(1.0, float(np.linalg.norm(q, ord=np.inf)))
        ),
    }


def solve_constrained_portfolio(
    Sigma: np.ndarray,  # noqa: N803
    *,
    mu: np.ndarray | None = None,
    lam_risk: float = 1.0,
    lam_cost: float = 0.0,
    cost_buy: np.ndarray | None = None,
    cost_sell: np.ndarray | None = None,
    w_prev: np.ndarray,
    w_bench: np.ndarray,
    industry_id: np.ndarray,
    style_Z: np.ndarray,  # noqa: N803
    w_max: float = 0.05,
    max_industry_dev: float = 0.01,
    max_style_dev: float = 0.10,
    max_turnover: float = 0.20,
    max_leverage: float = 1.0,
    sum_mode: str = "eq",
    x_init: np.ndarray | None = None,
    **kw,
) -> dict:
    """约束组合优化（原型 s3_qp.py L66-L169，行顺序与公式逐项一致）。"""
    n_assets = Sigma.shape[0]
    sigma_sym = 0.5 * (Sigma + Sigma.T)
    p_mat = np.zeros((2 * n_assets, 2 * n_assets))
    p_mat[:n_assets, :n_assets] = lam_risk * sigma_sym
    q = np.zeros(2 * n_assets)
    if mu is not None:
        q[:n_assets] = -mu
    if lam_cost and cost_buy is not None and cost_sell is not None:
        q[n_assets:] = lam_cost * 0.5 * (cost_buy + cost_sell)

    rows = []
    lows = []
    highs = []

    def add_row(vec: np.ndarray, lo: float, hi: float):
        rows.append(vec)
        lows.append(lo)
        highs.append(hi)

    # 1) 杠杆 / 全额投资
    if sum_mode == "eq":
        add_row(np.concatenate([np.ones(n_assets), np.zeros(n_assets)]), 1.0, 1.0)
    else:
        add_row(
            np.concatenate([np.ones(n_assets), np.zeros(n_assets)]),
            -np.inf,
            max_leverage,
        )
    # 2) 单只权重上下界（0<=w<=w_max）
    for i in range(n_assets):
        e = np.zeros(2 * n_assets)
        e[i] = 1.0
        add_row(e, 0.0, w_max)
    # 3) 换手/成本线性化 u >= |w - w_prev|（以及 u>=0）
    for i in range(n_assets):
        e = np.zeros(2 * n_assets)
        e[i] = 1.0
        e[n_assets + i] = -1.0
        add_row(e, -np.inf, w_prev[i])
        e2 = np.zeros(2 * n_assets)
        e2[i] = -1.0
        e2[n_assets + i] = -1.0
        add_row(e2, -np.inf, -w_prev[i])
        e3 = np.zeros(2 * n_assets)
        e3[n_assets + i] = -1.0
        add_row(e3, -np.inf, 0.0)
    # 4) 单边换手 0.5*sum(u) <= tau
    add_row(
        np.concatenate([np.zeros(n_assets), 0.5 * np.ones(n_assets)]),
        -np.inf,
        max_turnover,
    )
    # 5) 行业相对基准偏离（按该期基准权重）
    for g in np.unique(industry_id):
        mask = (industry_id == g).astype(float)
        bw = float(mask @ w_bench)
        vec = np.concatenate([mask, np.zeros(n_assets)])
        add_row(vec, bw - max_industry_dev, bw + max_industry_dev)
    # 6) 风格暴露（相对基准）
    for k in range(style_Z.shape[1]):
        z = style_Z[:, k]
        bz = float(z @ w_bench)
        vec = np.concatenate([z, np.zeros(n_assets)])
        add_row(vec, bz - max_style_dev, bz + max_style_dev)

    a_mat = np.vstack(rows)
    lower = np.asarray(lows, dtype=float)
    upper = np.asarray(highs, dtype=float)
    sol = solve_qp(p_mat, q, a_mat, lower, upper, x_init=x_init, **kw)
    w = sol["x"][:n_assets]
    w = np.where(w < 0, 0.0, w)
    sol["w"] = w
    sol["A"] = a_mat
    sol["l"] = lower
    sol["u"] = upper
    sol["max_violation"] = float(
        max(0.0, (a_mat @ sol["x"] - upper).max(), (lower - a_mat @ sol["x"]).max())
    )
    return sol


__all__ = ["solve_constrained_portfolio", "solve_qp"]
