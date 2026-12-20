# -*- coding: utf-8 -*-
"""REQ-20261219-01 D1/B3-A T2：风险预算优化器、可行判定、确定性降级与放松阶梯。

合成 fixture（N=25，1-2 个月，全同行业/等权基准可行），不读 `D:\\全量数据`；
主路径用真实 ADMM QP，降级/放松/注入路径用可控 solver 钩子。
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from risk_model.audit import check_feasible
from risk_model.config import (
    RiskBudgetDisabledError,
    load_risk_budget,
)
from risk_model.constants import (
    FACTOR_KEYS,
    LEGACY_HAIRCUT,
    LOOKBACK,
    MAX_ITER,
    TOL_SHARE,
)
from risk_model.data import MarketData
from risk_model.estimators import factor_model, shares_of, winsorize
from risk_model.risk_budget import RiskBudgetSolverError, run_b3a_suite, run_variant

_PACKAGE_DIR = Path(__file__).resolve().parents[1] / "risk_model"
_DEFAULT_CONFIG = _PACKAGE_DIR / "config" / "risk_budget.v1.json"

_MONTHLY_KEYS = [
    "month",
    "variant",
    "profile",
    "factor_shares",
    "caps",
    "feasible",
    "fallback_used",
    "relaxation_used",
    "haircut_before",
    "haircut_after",
    "iterations",
    "solver_status",
    "config_version",
    "config_sha256",
    "weights_source",
    "applied_shares",
    "relaxation_steps",
    "turnover",
    "mret",
    "ex_ante_vol",
    "max_weight",
    "sum_w",
    "max_violation",
]
_ALERT_KEYS = [
    "code",
    "severity",
    "month",
    "profile",
    "factor_shares",
    "caps",
    "excess",
    "iterations",
    "solver_status",
    "fallback_used",
    "relaxation_used",
    "config_version",
    "config_sha256",
    "message",
]


def _make_market(
    n_months: int = 1,
    n_assets: int = 25,
    seed: int = 20261219,
    common_vol: float = 0.008,
    idio_vol: float = 0.006,
) -> MarketData:
    rng = np.random.default_rng(seed)
    symbols = [f"S{i:02d}.SZ" for i in range(n_assets)]
    dates = pd.bdate_range("2019-01-01", periods=520).strftime("%Y%m%d").tolist()
    common = rng.normal(0.0, common_vol, size=(len(dates), 1))
    loadings = rng.uniform(0.8, 1.2, size=(1, n_assets))
    ret_arr = common @ loadings + rng.normal(0.0, idio_vol, size=(len(dates), n_assets))
    ret = pd.DataFrame(ret_arr, index=dates, columns=symbols)
    if n_months == 1:
        w_dates = [dates[300]]
    else:
        w_dates = [dates[260], dates[400]]
    mv = pd.DataFrame(
        rng.uniform(1e6, 5e6, size=(len(w_dates), n_assets)),
        index=w_dates,
        columns=symbols,
    )
    w_pivot = pd.DataFrame(
        np.tile(np.ones(n_assets) / n_assets, (len(w_dates), 1)),
        index=w_dates,
        columns=symbols,
    )
    return MarketData(
        symbols=symbols,
        dates=dates,
        ret=ret,
        mv=mv,
        industry_id=np.zeros(n_assets, dtype=int),
        w_dates=w_dates,
        w_pivot=w_pivot,
    )


def _base_payload() -> dict:
    return json.loads(_DEFAULT_CONFIG.read_text(encoding="utf-8"))


def _write_config(tmp_path: Path, mutate) -> Path:
    payload = _base_payload()
    mutate(payload)
    path = tmp_path / "risk_budget.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _load(tmp_path: Path, mutate) -> object:
    return load_risk_budget(_write_config(tmp_path, mutate), as_of="2026-12-20")


def _set_caps(payload: dict, caps: dict[str, float]) -> None:
    payload["profiles"][0]["caps"] = dict(caps)


def _enable_relaxation(payload: dict, why: str = "单测 fixture") -> None:
    payload["relaxation"]["enabled"] = True
    payload["relaxation"]["approver"] = "风控负责人（已确认）"
    payload["relaxation"]["why"] = why


def _equal_weight_shares(market: MarketData, month_index: int = 0) -> dict[str, float]:
    n_assets = len(market.symbols)
    b = np.ones(n_assets) / n_assets
    d = market.w_dates[month_index]
    pos = market.dates.index(d)
    x_win = winsorize(market.ret.iloc[pos - LOOKBACK + 1 : pos + 1].to_numpy())
    loadings, resid = factor_model(x_win)
    return shares_of(b, loadings, resid)


def _constant_solver(w_value: np.ndarray):
    def _solver(*_args, **_kwargs):
        return {"w": w_value.copy(), "max_violation": 0.0}

    return _solver


def test_shares_of_hand_computed_and_sums_to_one():
    w = np.array([0.5, 0.5])
    loadings = np.array([[1.0, 0.0], [0.0, 1.0]])
    resid = np.array([1.0, 1.0])
    shares = shares_of(w, loadings, resid)
    assert list(shares) == ["PC1", "PC2", "residual"]
    assert shares["PC1"] == pytest.approx(0.25, abs=1e-15)
    assert shares["PC2"] == pytest.approx(0.25, abs=1e-15)
    assert shares["residual"] == pytest.approx(0.5, abs=1e-15)
    assert sum(shares.values()) == pytest.approx(1.0, abs=1e-15)


def test_check_feasible_boundaries():
    caps = {key: 0.2 for key in FACTOR_KEYS}
    shares = {key: 0.1 for key in FACTOR_KEYS}
    assert check_feasible(shares, caps) is True
    shares["PC1"] = caps["PC1"]
    assert check_feasible(shares, caps) is True
    shares["PC1"] = caps["PC1"] + TOL_SHARE
    assert check_feasible(shares, caps) is True
    shares["PC1"] = caps["PC1"] + TOL_SHARE - 1e-9
    assert check_feasible(shares, caps) is True
    shares["PC1"] = caps["PC1"] + TOL_SHARE + 1e-9
    assert check_feasible(shares, caps) is False
    shares["PC1"] = caps["PC1"] + TOL_SHARE + 1e-6
    assert check_feasible(shares, caps) is False


def test_default_off_baseline_zero_regression_and_policy_independence():
    market = _make_market()
    cfg = load_risk_budget(as_of="2026-12-20")
    res = run_variant(market, config=cfg, profile_id=None, explicit_enable=False)
    row = res["monthly"][0]
    assert list(row) == _MONTHLY_KEYS
    assert row["variant"] == "baseline_self"
    assert row["profile"] is None
    assert row["caps"] is None
    assert row["feasible"] is None
    assert row["fallback_used"] is False
    assert row["relaxation_used"] is False
    assert row["haircut_before"] == 1.0
    assert row["haircut_after"] == 1.0
    assert row["iterations"] == 1
    assert row["solver_status"] == "converged"
    assert row["weights_source"] == "legacy_baseline"
    assert row["config_version"] == cfg.file_version
    assert row["config_sha256"] == cfg.file_sha256
    assert row["relaxation_steps"] == []
    assert row["factor_shares"] == row["applied_shares"]
    assert sum(row["factor_shares"].values()) == pytest.approx(1.0, abs=1e-12)
    assert row["sum_w"] == pytest.approx(1.0, abs=1e-4)
    assert res["alerts"] == []
    assert res["silent_count"] == 0
    summary = res["summary"]
    assert summary["months"] == 1
    assert summary["feasible_months"] is None
    assert summary["caps_met_months"] is None
    assert summary["fallback_months"] == 0
    assert summary["relaxation_months"] == 0
    assert summary["alert_counts"] == {}
    assert summary["converged_months"] == 1
    assert summary["avg_iters"] == 1.0
    assert summary["performance"]["months"] == 1

    res_keep = run_variant(
        market,
        config=cfg,
        profile_id=None,
        fallback_policy="prototype_keep",
        explicit_enable=False,
    )
    payload_a = json.dumps(
        {"summary": res["summary"], "monthly": res["monthly"], "alerts": res["alerts"]},
        ensure_ascii=False,
    )
    payload_b = json.dumps(
        {
            "summary": res_keep["summary"],
            "monthly": res_keep["monthly"],
            "alerts": res_keep["alerts"],
        },
        ensure_ascii=False,
    )
    assert payload_a == payload_b


def test_feasible_month_uses_risk_budget_weights(tmp_path):
    market = _make_market()
    loose = {key: 1.0 for key in FACTOR_KEYS}
    cfg = _load(tmp_path, lambda payload: _set_caps(payload, loose))
    res = run_variant(market, config=cfg, profile_id="cap85", explicit_enable=True)
    row = res["monthly"][0]
    assert row["variant"] == "cap85"
    assert row["profile"] == "cap85"
    assert row["caps"] == loose
    assert row["feasible"] is True
    assert row["fallback_used"] is False
    assert row["relaxation_used"] is False
    assert row["haircut_before"] == 1.0
    assert row["haircut_after"] == 1.0
    assert row["iterations"] == 1
    assert row["solver_status"] == "converged"
    assert row["weights_source"] == "risk_budget"
    assert row["relaxation_steps"] == []
    assert row["factor_shares"] == row["applied_shares"]
    assert all(row["factor_shares"][key] <= 1.0 + TOL_SHARE for key in FACTOR_KEYS)
    assert res["alerts"] == []
    assert res["silent_count"] == 0
    summary = res["summary"]
    assert summary["feasible_months"] == 1
    assert summary["caps_met_months"] == 1
    assert summary["fallback_months"] == 0
    assert summary["relaxation_months"] == 0
    assert summary["alert_counts"] == {}


def test_infeasible_month_default_legacy_haircut_degrade_and_audit(tmp_path):
    market = _make_market()
    tight = {key: 1.0 for key in FACTOR_KEYS}
    tight["PC1"] = 1e-9
    cfg = _load(tmp_path, lambda payload: _set_caps(payload, tight))
    res = run_variant(
        market,
        config=cfg,
        profile_id="cap85",
        fallback_policy="legacy_haircut",
        explicit_enable=True,
    )
    baseline = run_variant(market, config=cfg, profile_id=None)
    row = res["monthly"][0]
    assert row["feasible"] is False
    assert row["fallback_used"] is True
    assert row["relaxation_used"] is False
    assert row["haircut_before"] == 1.0
    assert row["haircut_after"] == LEGACY_HAIRCUT
    assert row["iterations"] == MAX_ITER
    assert row["solver_status"] == "max_iter"
    assert row["weights_source"] == "legacy_haircut_fallback"
    assert row["caps"] == tight
    assert row["factor_shares"]["PC1"] > tight["PC1"] + TOL_SHARE
    assert row["relaxation_steps"] == []
    assert np.allclose(
        res["weights"][0],
        LEGACY_HAIRCUT * baseline["weights"][0],
        atol=1e-12,
        rtol=0.0,
    )
    assert row["sum_w"] == pytest.approx(
        LEGACY_HAIRCUT * baseline["monthly"][0]["sum_w"], abs=1e-12
    )

    assert len(res["alerts"]) == 1
    alert = res["alerts"][0]
    assert list(alert) == _ALERT_KEYS
    assert alert["code"] == "RISK_BUDGET_INFEASIBLE"
    assert alert["severity"] == "P1"
    assert alert["month"] == market.w_dates[0]
    assert alert["profile"] == "cap85"
    assert alert["factor_shares"] == row["factor_shares"]
    assert alert["caps"] == tight
    assert "PC1" in alert["excess"]
    assert alert["excess"]["PC1"] == pytest.approx(
        row["factor_shares"]["PC1"] - tight["PC1"], abs=1e-15
    )
    assert alert["iterations"] == MAX_ITER
    assert alert["solver_status"] == "max_iter"
    assert alert["fallback_used"] is True
    assert alert["relaxation_used"] is False
    assert alert["config_version"] == cfg.profiles[0].version
    assert alert["config_sha256"] == cfg.file_sha256
    assert alert["message"].startswith(
        f"RISK_BUDGET_INFEASIBLE month={market.w_dates[0]} profile=cap85 "
        f"solver_status=max_iter iterations={MAX_ITER} breach=PC1:+"
    )
    assert alert["message"].endswith("fallback_used=true relaxation_used=false")
    assert res["silent_count"] == 0
    summary = res["summary"]
    assert summary["feasible_months"] == 0
    assert summary["caps_met_months"] == 0
    assert summary["fallback_months"] == 1
    assert summary["relaxation_months"] == 0
    assert summary["alert_counts"] == {"RISK_BUDGET_INFEASIBLE": 1}


def test_prototype_keep_retains_last_iterate_with_alert(tmp_path):
    market = _make_market()
    n_assets = len(market.symbols)
    b = np.ones(n_assets) / n_assets
    tight = {key: 1.0 for key in FACTOR_KEYS}
    tight["PC1"] = 0.05
    cfg = _load(tmp_path, lambda payload: _set_caps(payload, tight))
    res = run_variant(
        market,
        config=cfg,
        profile_id="cap85",
        fallback_policy="prototype_keep",
        explicit_enable=True,
        solver=_constant_solver(b),
    )
    row = res["monthly"][0]
    assert row["feasible"] is False
    assert row["fallback_used"] is False
    assert row["relaxation_used"] is False
    assert row["weights_source"] == "prototype_last_iterate"
    assert row["haircut_after"] == 1.0
    assert row["iterations"] == MAX_ITER
    assert row["solver_status"] == "max_iter"
    assert np.allclose(res["weights"][0], b, atol=1e-15, rtol=0.0)
    assert row["sum_w"] == pytest.approx(1.0, abs=1e-12)
    assert len(res["alerts"]) == 1
    alert = res["alerts"][0]
    assert alert["severity"] == "P1"
    assert alert["fallback_used"] is False
    assert alert["relaxation_used"] is False
    assert alert["message"].endswith("fallback_used=false relaxation_used=false")
    assert res["silent_count"] == 0


def test_relaxation_disabled_never_triggers_steps(tmp_path):
    market = _make_market()
    n_assets = len(market.symbols)
    b = np.ones(n_assets) / n_assets
    tight = {key: 1.0 for key in FACTOR_KEYS}
    tight["PC1"] = 0.05
    cfg = _load(tmp_path, lambda payload: _set_caps(payload, tight))
    res = run_variant(
        market,
        config=cfg,
        profile_id="cap85",
        fallback_policy="legacy_haircut",
        explicit_enable=True,
        solver=_constant_solver(b),
    )
    row = res["monthly"][0]
    assert cfg.relaxation.enabled is False
    assert row["relaxation_steps"] == []
    assert row["relaxation_used"] is False
    assert row["fallback_used"] is True
    assert res["alerts"][0]["relaxation_used"] is False
    assert np.allclose(res["weights"][0], LEGACY_HAIRCUT * b, atol=1e-15, rtol=0.0)


def test_relaxation_enabled_r1_fixes_and_records_order(tmp_path):
    market = _make_market(common_vol=0.002, idio_vol=0.008)
    n_assets = len(market.symbols)
    b = np.ones(n_assets) / n_assets
    shares = _equal_weight_shares(market)
    assert 0.2 < shares["PC1"] < 0.9
    pc1_cap = float(shares["PC1"] - 0.02)
    assert pc1_cap > 0.01
    caps = {key: 1.0 for key in FACTOR_KEYS}
    caps["PC1"] = pc1_cap

    def mutate(payload: dict) -> None:
        _set_caps(payload, caps)
        _enable_relaxation(payload, why="单测 fixture：R1 放松验证")

    cfg = _load(tmp_path, mutate)
    res = run_variant(
        market,
        config=cfg,
        profile_id="cap85",
        fallback_policy="legacy_haircut",
        explicit_enable=True,
        solver=_constant_solver(b),
    )
    row = res["monthly"][0]
    expected_cap = min(0.95, pc1_cap + 0.05)
    assert row["feasible"] is True
    assert row["fallback_used"] is False
    assert row["relaxation_used"] is True
    assert row["weights_source"] == "risk_budget_relaxed"
    assert row["haircut_after"] == 1.0
    assert row["iterations"] == 1
    assert row["solver_status"] == "converged"
    assert row["caps"]["PC1"] == expected_cap
    assert row["factor_shares"] == shares
    assert len(row["relaxation_steps"]) == 1
    step = row["relaxation_steps"][0]
    assert step["step"] == "R1_relax_cap"
    assert step["changed"] == {"caps": {"PC1": expected_cap}}
    assert step["iterations"] == 1
    assert step["feasible"] is True
    assert step["solver_status"] == "converged"
    assert step["factor_shares"] == shares
    assert shares["PC1"] <= expected_cap + TOL_SHARE
    assert res["alerts"] == []
    summary = res["summary"]
    assert summary["feasible_months"] == 1
    assert summary["fallback_months"] == 0
    assert summary["relaxation_months"] == 1
    assert summary["alert_counts"] == {}


def test_relaxation_exhausted_falls_back_with_full_audit(tmp_path):
    market = _make_market()
    n_assets = len(market.symbols)
    b = np.ones(n_assets) / n_assets
    shares = _equal_weight_shares(market)
    assert shares["PC1"] > 0.15
    caps = {key: 1.0 for key in FACTOR_KEYS}
    caps["PC1"] = 0.05
    cfg = _load(
        tmp_path,
        lambda payload: (_set_caps(payload, caps), _enable_relaxation(payload)),
    )
    res = run_variant(
        market,
        config=cfg,
        profile_id="cap85",
        fallback_policy="legacy_haircut",
        explicit_enable=True,
        solver=_constant_solver(b),
    )
    row = res["monthly"][0]
    assert row["feasible"] is False
    assert row["relaxation_used"] is True
    assert row["fallback_used"] is True
    assert row["weights_source"] == "legacy_haircut_fallback"
    assert row["haircut_before"] == 1.0
    assert row["haircut_after"] == LEGACY_HAIRCUT
    assert row["iterations"] == MAX_ITER
    assert row["solver_status"] == "max_iter"
    assert row["caps"]["PC1"] == 0.10
    assert row["factor_shares"] == shares
    assert np.allclose(res["weights"][0], LEGACY_HAIRCUT * b, atol=1e-15, rtol=0.0)
    steps = row["relaxation_steps"]
    assert [s["step"] for s in steps] == [
        "R1_relax_cap",
        "R2_relax_turnover",
        "R3_relax_single_weight",
    ]
    assert [s["changed"] for s in steps] == [
        {"caps": {"PC1": 0.10}},
        {"max_turnover": 0.30},
        {"w_max": 0.06},
    ]
    for step in steps:
        assert step["feasible"] is False
        assert step["iterations"] == MAX_ITER
        assert step["solver_status"] == "max_iter"
        assert step["factor_shares"] == shares
    assert len(res["alerts"]) == 1
    alert = res["alerts"][0]
    assert alert["severity"] == "P1"
    assert alert["fallback_used"] is True
    assert alert["relaxation_used"] is True
    assert alert["iterations"] == MAX_ITER
    assert alert["message"].endswith("fallback_used=true relaxation_used=true")
    assert res["silent_count"] == 0
    summary = res["summary"]
    assert summary["feasible_months"] == 0
    assert summary["fallback_months"] == 1
    assert summary["relaxation_months"] == 1
    assert summary["alert_counts"] == {"RISK_BUDGET_INFEASIBLE": 1}


def test_qp_failed_gives_p0_alert_and_default_fallback(tmp_path):
    market = _make_market()
    n_assets = len(market.symbols)
    b = np.ones(n_assets) / n_assets
    caps = {key: 1.0 for key in FACTOR_KEYS}
    caps["PC1"] = 0.05
    cfg = _load(tmp_path, lambda payload: _set_caps(payload, caps))

    def solver_nan_penalized(*_args, **kwargs):
        if kwargs.get("x_init") is None:
            return {"w": b.copy(), "max_violation": 0.0}
        return {"w": np.full(n_assets, np.nan), "max_violation": 0.0}

    res = run_variant(
        market,
        config=cfg,
        profile_id="cap85",
        fallback_policy="legacy_haircut",
        explicit_enable=True,
        solver=solver_nan_penalized,
    )
    row = res["monthly"][0]
    assert row["solver_status"] == "qp_failed"
    assert row["iterations"] == 1
    assert row["feasible"] is False
    assert row["fallback_used"] is True
    assert row["weights_source"] == "legacy_haircut_fallback"
    assert row["factor_shares"] == _equal_weight_shares(market)
    assert np.allclose(res["weights"][0], LEGACY_HAIRCUT * b, atol=1e-15, rtol=0.0)
    assert len(res["alerts"]) == 1
    alert = res["alerts"][0]
    assert alert["severity"] == "P0"
    assert alert["solver_status"] == "qp_failed"
    assert alert["iterations"] == 1
    assert "solver_status=qp_failed iterations=1" in alert["message"]
    assert res["silent_count"] == 0


def test_baseline_failure_raises_solver_error(tmp_path):
    market = _make_market()
    n_assets = len(market.symbols)
    caps = {key: 1.0 for key in FACTOR_KEYS}
    caps["PC1"] = 0.05
    cfg = _load(tmp_path, lambda payload: _set_caps(payload, caps))

    def solver_nan(*_args, **_kwargs):
        return {"w": np.full(n_assets, np.nan), "max_violation": 0.0}

    with pytest.raises(RiskBudgetSolverError):
        run_variant(market, config=cfg, profile_id=None, solver=solver_nan)
    with pytest.raises(RiskBudgetSolverError):
        run_variant(
            market,
            config=cfg,
            profile_id="cap85",
            fallback_policy="legacy_haircut",
            explicit_enable=True,
            solver=solver_nan,
        )


def test_disabled_config_gate_blocks_profile_run(tmp_path):
    market = _make_market()
    cfg = load_risk_budget(as_of="2026-12-20")
    with pytest.raises(RiskBudgetDisabledError):
        run_variant(market, config=cfg, profile_id="cap85", explicit_enable=False)
    for suite in ("parity", "degrade"):
        out = tmp_path / f"out_{suite}"
        with pytest.raises(RiskBudgetDisabledError):
            run_b3a_suite(
                suite=suite,
                config=cfg,
                market=market,
                out_dir=out,
            )
        files = sorted(p.name for p in out.iterdir()) if out.exists() else []
        assert files == []


def test_idempotence_same_input_same_output(tmp_path):
    market = _make_market(n_months=2)
    n_assets = len(market.symbols)
    b = np.ones(n_assets) / n_assets
    caps = {key: 1.0 for key in FACTOR_KEYS}
    caps["PC1"] = 0.05
    cfg = _load(tmp_path, lambda payload: _set_caps(payload, caps))
    kwargs = {
        "config": cfg,
        "profile_id": "cap85",
        "fallback_policy": "legacy_haircut",
        "explicit_enable": True,
        "solver": _constant_solver(b),
    }
    res_a = run_variant(market, **kwargs)
    res_b = run_variant(market, **kwargs)
    for key in ("summary", "monthly", "alerts"):
        payload_a = json.dumps(res_a[key], ensure_ascii=False, allow_nan=False)
        payload_b = json.dumps(res_b[key], ensure_ascii=False, allow_nan=False)
        assert payload_a == payload_b
    assert res_a["silent_count"] == 0
    assert len(res_a["monthly"]) == 2
    assert [row["month"] for row in res_a["monthly"]] == market.w_dates
