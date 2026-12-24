# -*- coding: utf-8 -*-
"""REQ-20261219-01 D2/B3-B T3：δ 参数化 / C3 重算辅助 / 报告渲染 契约。

全部使用合成 fixture / `tmp_path`，不读 `D:\\全量数据`；真实三套 C3 parity 由 CLI 实跑验证。
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from risk_model.c3 import (
    ANCHOR,
    B_CROSS_MONTH,
    B_OFFICIAL,
    B_SINGLE_MONTH,
    FORWARD,
    METHODS,
    OFFICIAL_STATUS,
    OFFICIAL_STATUS_V2,
    PASS_RATE_THRESHOLD,
    SEED,
    TARGET_OOS,
    WINDOW,
    last_td,
    ratio_stats,
    run_c3_official,
    seed_for_date,
    stable_pass_verdict,
)
from risk_model.constants import (
    ALLOWED_DELTAS,
    C3_ANCHOR,
    C3_B_CROSS_MONTH,
    C3_B_OFFICIAL,
    C3_B_SINGLE_MONTH,
    C3_DISCLOSURE,
    C3_FORWARD,
    C3_OFFICIAL_ALLOWED_DELTAS,
    C3_OFFICIAL_DELTA,
    C3_OFFICIAL_V2_ANCHORS,
    C3_OFFICIAL_V2_APPROVAL,
    C3_SCHEMA_OFFICIAL,
    C3_SCHEMA_OFFICIAL_V2,
    C3_SEED,
    C3_TARGET_OOS,
    LOOKBACK,
    REPORT_FIXED_DISCLOSURES,
)
from risk_model.estimators import DeltaValueError, apply_delta_shrink, lw_mu_cov, winsorize
from risk_model.report import ReportInputError, render_report


def test_apply_delta_shrink_zero_is_bit_identical_and_no_mutation():
    s = np.array([[0.4, 0.1, 0.0], [0.1, 0.3, 0.05], [0.0, 0.05, 0.2]])
    before = s.copy()
    out = apply_delta_shrink(s, 0.0)
    assert np.array_equal(out, s)
    assert np.array_equal(s, before)
    assert out is s


def test_apply_delta_shrink_formula_and_invalid_values():
    s = np.array([[0.4, 0.1, 0.0], [0.1, 0.3, 0.05], [0.0, 0.05, 0.2]])
    before = s.copy()
    for delta in (0.25, 0.5):
        expected = (1.0 - delta) * s + delta * np.diag(np.diag(s))
        out = apply_delta_shrink(s, delta)
        assert np.allclose(out, expected, atol=1e-15, rtol=0.0)
        assert not np.shares_memory(out, s)
    assert np.array_equal(s, before)
    for bad in (0.3, -0.1, 1.0, "0.5", None, True, False):
        with pytest.raises(DeltaValueError):
            apply_delta_shrink(s, bad)  # type: ignore[arg-type]


def test_prereg_constants_pinned():
    assert ALLOWED_DELTAS == (0.0, 0.25, 0.5)
    assert TARGET_OOS == (
        "2019-12-31",
        "2020-12-31",
        "2021-12-31",
        "2022-12-30",
        "2023-12-29",
        "2024-12-31",
        "2025-12-31",
    )
    assert TARGET_OOS == C3_TARGET_OOS
    assert ANCHOR == C3_ANCHOR == "2026-10-30"
    assert FORWARD == C3_FORWARD == "2026-11-30"
    assert B_SINGLE_MONTH == C3_B_SINGLE_MONTH == 150
    assert B_OFFICIAL == C3_B_OFFICIAL == 100
    assert B_CROSS_MONTH == C3_B_CROSS_MONTH == 100
    assert SEED == C3_SEED == 20261217
    assert WINDOW == 252
    assert PASS_RATE_THRESHOLD == 5
    assert METHODS == [
        {"id": "M0", "delta": 0.0},
        {"id": "M3", "delta": 0.25},
        {"id": "M4", "delta": 0.5},
    ]
    assert all(isinstance(item, str) and item for item in C3_DISCLOSURE)


def test_ratio_stats_edge_cases():
    w_mat = np.array(
        [
            [0.5, 0.0, 0.0],
            [0.5, 0.0, 2.0],
            [0.5, 0.0, 1.0],
        ]
    )
    stats = ratio_stats(w_mat)
    assert stats["n_assets"] == 2
    assert stats["ratio_mean"] == pytest.approx(0.5, abs=1e-15)
    assert stats["ratio_median"] == pytest.approx(0.5, abs=1e-15)
    assert stats["ratio_p95"] == pytest.approx(0.95, abs=1e-15)
    assert stats["ratio_max"] == pytest.approx(1.0, abs=1e-15)
    assert stats["n_ratio_ge_1"] == 1
    assert stats["share_lt_1"] == pytest.approx(0.5, abs=1e-15)
    assert stats["strict_pass"] is False

    w_pass = np.array([[0.5, 0.4], [0.5, 0.4], [0.5, 0.4]])
    stats_pass = ratio_stats(w_pass)
    assert stats_pass["n_assets"] == 2
    assert stats_pass["ratio_max"] == pytest.approx(0.0, abs=1e-15)
    assert stats_pass["strict_pass"] is True
    assert stats_pass["n_ratio_ge_1"] == 0


def test_stable_pass_verdict_logic():
    assert stable_pass_verdict(5, 7, 0.99, True)["pass"] is True
    assert stable_pass_verdict(7, 7, 0.95, True)["pass"] is True
    assert stable_pass_verdict(4, 7, 0.9, True)["pass"] is False
    assert stable_pass_verdict(5, 7, 1.0, True)["pass"] is False
    assert stable_pass_verdict(5, 7, 0.9, False)["pass"] is False
    none_forward = stable_pass_verdict(5, 7, 0.9, None)
    assert none_forward["pass"] is True
    assert none_forward["forward_pass"] is None
    verdict = stable_pass_verdict(5, 7, 0.9, True)
    assert list(verdict) == [
        "pass",
        "oos_pass_months",
        "oos_months",
        "ratio_max_median",
        "forward_pass",
    ]


def test_last_td_and_seed_for_date():
    dates = ["20191230", "20191231", "20200102", "20261030", "20261130"]
    assert last_td(dates, "2019-12-31") == "20191231"
    assert last_td(dates, "20200101") == "20191231"
    assert last_td(dates, "20191230") == "20191230"
    assert last_td(dates, "2019-01-01") is None
    assert last_td(dates, "2026-12-31") == "20261130"
    assert seed_for_date("2019-12-31") == 20261217 + 20191231
    assert seed_for_date("20191231") == 20261217 + 20191231


def _write_report_fixture(in_dir: Path, omit: str | None = None) -> None:
    in_dir.mkdir(parents=True, exist_ok=True)
    files: dict[str, dict] = {}
    files["b3a_parity.json"] = {
        "schema": "b3a.parity.v1",
        "meta": {
            "file_sha256": "sha256:" + "a" * 64,
            "config_version": {"cap85": 1, "cap80": 1},
            "as_of": "2026-12-20",
            "enabled_in_config": False,
            "approval_status": {
                "cap85": "pending_confirmation",
                "cap80": "pending_confirmation",
                "relaxation": "pending_confirmation",
            },
        },
        "variants": {},
        "stored_gmv_con": {"performance": {"months": 94}},
        "parity_check": {
            "reference_files": {"s3_opt_budget.json": "sha256:" + "b" * 64},
            "tolerance": {"counts": "exact", "float_abs": 1e-9},
            "items": [
                {
                    "variant": "cap85",
                    "metric": "months",
                    "computed": 94,
                    "reference": 94,
                    "diff": 0.0,
                    "pass": True,
                },
                {
                    "variant": "cap80",
                    "metric": "avg_shares.PC1",
                    "computed": 0.8025,
                    "reference": 0.8025,
                    "diff": 0.0,
                    "pass": True,
                },
            ],
            "all_pass": True,
        },
    }
    files["b3a_degrade.json"] = {
        "schema": "b3a.degrade.v1",
        "variants": {
            "cap85": {
                "summary": {
                    "months": 94,
                    "feasible_months": 63,
                    "fallback_months": 31,
                    "relaxation_months": 0,
                    "alert_counts": {"RISK_BUDGET_INFEASIBLE": 31},
                },
                "alerts": [{"code": "RISK_BUDGET_INFEASIBLE"}] * 31,
                "monthly": [
                    {"weights_source": "risk_budget"},
                    {"weights_source": "legacy_haircut_fallback"},
                ],
            },
            "cap80": {
                "summary": {
                    "months": 94,
                    "feasible_months": 52,
                    "fallback_months": 42,
                    "relaxation_months": 0,
                    "alert_counts": {"RISK_BUDGET_INFEASIBLE": 42},
                },
                "alerts": [{"code": "RISK_BUDGET_INFEASIBLE"}] * 42,
                "monthly": [],
            },
        },
        "degradation_check": {
            "infeasible_months": 73,
            "fallback_months": 73,
            "alerts_count": 73,
            "silent_count": 0,
            "all_pass": True,
        },
        "disclosure": "工程验收用降级语义验证；performance 为混合口径",
    }
    parity_ok = {
        "reference_files": {"ref.json": "sha256:" + "c" * 64},
        "tolerance": {"counts": "exact", "float_abs": 1e-9},
        "items": [
            {
                "scope": "official",
                "metric": "ratio_max",
                "computed": 1.0627430541768168,
                "reference": 1.0627430541768168,
                "diff": 0.0,
                "pass": True,
            }
        ],
        "all_pass": True,
    }
    files["b3b_c3_official.json"] = {
        "schema": "b3b.c3.official.v2",
        "preregistration": {
            "boot_date": "20261130",
            "B": 100,
            "seed": 20261217,
            "window": 252,
            "criterion": "全部有效资产(mean>1e-8) std/mean<1.0",
            "delta": 0.5,
            "protocol": "c3_official_v2",
        },
        "approval": dict(C3_OFFICIAL_V2_APPROVAL),
        "result": {
            "B": 100,
            "n_assets": 99,
            "ratio_mean": 0.5526170120413911,
            "ratio_median": 0.5443738228384847,
            "ratio_p95": 0.7677619261300663,
            "ratio_max": 0.937292560258492,
            "share_lt_1": 1.0,
            "n_ratio_ge_1": 0,
            "worst_asset": "002142.SZ",
            "worst_mean_weight": 0.009215200531422704,
            "worst_std_weight": 0.008637338899392602,
            "weights_sum_mean": 1.000000009793376,
            "n_feasible_boot": 100,
        },
        "official_status": dict(OFFICIAL_STATUS_V2),
        "parity_check": {
            "reference_files": {"constants.py": "C3_OFFICIAL_V2_ANCHORS"},
            "tolerance": {"counts": "exact", "bool_str_null": "exact", "float_abs": 1e-9},
            "items": [
                {
                    "scope": "official_v2",
                    "metric": "ratio_max",
                    "computed": 0.937292560258492,
                    "reference": 0.937292560258492,
                    "diff": 0.0,
                    "pass": True,
                }
            ],
            "all_pass": True,
        },
        "disclosure": list(C3_DISCLOSURE),
    }
    single_result_template = {
        "id": "M0",
        "delta": 0.0,
        "B": 150,
        "n_assets": 99,
        "ratio_median": 0.6469063118873288,
        "ratio_p95": 0.9134685161371904,
        "ratio_max": 1.0678096957834762,
        "n_ratio_ge_1": 1,
        "share_lt_1": 0.98989898989899,
        "worst_asset": "601899.SH",
        "worst_mean_weight": 0.005642335219892928,
        "worst_std_weight": 0.00602494025466226,
        "worst_ratio": 1.0678096957834762,
        "strict_pass": False,
        "avg_weights_l1_vs_bench": 0.0588481159841749,
        "avg_max_weight": 0.013483630994417361,
        "ex_ante_vol_mean_w": 0.12149094567832977,
    }
    files["b3b_c3_single_month.json"] = {
        "schema": "b3b.c3.single_month.v1",
        "preregistration": {
            "boot_date": "20261030",
            "B": 150,
            "seed": 20261217,
            "window": 252,
            "methods": [{"id": "M0", "delta": 0.0}],
        },
        "results": [single_result_template],
        "parity_check": parity_ok,
        "disclosure": list(C3_DISCLOSURE),
    }
    files["b3b_c3_cross_month.json"] = {
        "schema": "b3b.c3.cross_month.v1",
        "preregistration": {
            "B": 100,
            "seed": 20261217,
            "seed_rule": "seed_d = 20261217 + int(YYYYMMDD)",
            "window": 252,
            "oos_targets": list(TARGET_OOS),
            "oos_dates": ["20191231"],
            "anchor": "20261030",
            "forward": "20261130",
            "stable_pass_criterion": "时间外推 PASS ≥5/7 且 max ratio 中位<1.0 且前向点(若有) PASS",
            "note": "M3/M4 的 δ 选择只基于 2026-10-30",
        },
        "per_date": [
            {
                "date": "20191231",
                "role": "OOS",
                "method": "M0",
                "delta": 0.0,
                "n_assets": 99,
                "ratio_median": 0.6753533041407564,
                "ratio_p95": 0.9934190581273002,
                "ratio_max": 1.0667871914640215,
                "n_ratio_ge_1": 4,
                "share_lt_1": 0.9595959595959596,
                "worst_asset": "601319.SH",
                "worst_mean_weight": 0.010178265067275916,
                "strict_pass": False,
                "avg_max_weight": 0.016050756941742905,
                "avg_l1_turnover": 0.059575376702520826,
                "ex_ante_vol": 0.16780820380490166,
            }
        ],
        "summary": {
            "M0": {
                "OOS": {
                    "months": 1,
                    "pass_months": 0,
                    "pass_rate": 0.0,
                    "ratio_max_median": 1.0667871914640215,
                    "ratio_max_worst": 1.0667871914640215,
                    "ratio_max_best": 1.0667871914640215,
                    "share_lt_1_median": 0.9595959595959596,
                    "ge1_total": 4,
                    "avg_max_weight": 0.016050756941742905,
                    "avg_l1_turnover": 0.059575376702520826,
                    "avg_ex_ante_vol": 0.16780820380490166,
                    "worst_dates": ["20191231"],
                },
                "ANCHOR": {},
                "FORWARD": {},
            },
            "M3": {
                "OOS": {
                    "months": 1,
                    "pass_months": 0,
                    "pass_rate": 0.0,
                    "ratio_max_median": 1.0,
                    "ratio_max_worst": 1.0,
                    "ratio_max_best": 1.0,
                    "share_lt_1_median": 1.0,
                    "ge1_total": 0,
                    "avg_max_weight": 0.01,
                    "avg_l1_turnover": 0.05,
                    "avg_ex_ante_vol": 0.12,
                    "worst_dates": [],
                },
                "ANCHOR": {},
                "FORWARD": {},
            },
            "M4": {
                "OOS": {
                    "months": 1,
                    "pass_months": 1,
                    "pass_rate": 1.0,
                    "ratio_max_median": 0.9,
                    "ratio_max_worst": 0.9,
                    "ratio_max_best": 0.9,
                    "share_lt_1_median": 1.0,
                    "ge1_total": 0,
                    "avg_max_weight": 0.01,
                    "avg_l1_turnover": 0.05,
                    "avg_ex_ante_vol": 0.12,
                    "worst_dates": [],
                },
                "ANCHOR": {},
                "FORWARD": {},
            },
        },
        "verdicts": {
            "M3": {
                "pass": False,
                "oos_pass_months": 2,
                "oos_months": 7,
                "ratio_max_median": 1.0764676165484948,
                "forward_pass": True,
            },
            "M4": {
                "pass": True,
                "oos_pass_months": 7,
                "oos_months": 7,
                "ratio_max_median": 0.9576972293787448,
                "forward_pass": True,
            },
        },
        "parity_check": parity_ok,
        "disclosure": list(C3_DISCLOSURE),
    }
    for name, payload in files.items():
        if name == omit:
            continue
        (in_dir / name).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )


def test_render_report_deterministic_and_fixed_disclosures(tmp_path):
    in_dir = tmp_path / "b3_v1"
    _write_report_fixture(in_dir)
    first = render_report(in_dir)
    second = render_report(in_dir)
    assert first == second
    for phrase in REPORT_FIXED_DISCLOSURES:
        assert phrase in first, phrase
    assert "| variant | metric | computed | reference | diff | pass |" in first
    assert "degradation_check" in first
    assert "single-month" in first
    assert "cross-month" in first
    assert "成本代理与三分基线" in first
    assert "产物 sha256 表" in first
    assert "s3_opt_budget.json" in first
    assert "无墙钟" in first
    assert "复现命令" in first
    assert first.endswith("\n")


def test_render_report_missing_input_lists_missing(tmp_path):
    in_dir = tmp_path / "missing"
    _write_report_fixture(in_dir, omit="b3b_c3_cross_month.json")
    with pytest.raises(ReportInputError) as excinfo:
        render_report(in_dir)
    message = str(excinfo.value)
    assert "b3b_c3_cross_month.json" in message
    assert "b3a_parity.json" not in message


# ============================================================
# REQ-20261223-05 U4（B 篇）：官方 C3 协议 v2（δ=0.50）+ legacy δ=0
# ============================================================
def _synthetic_market(n_days: int = 260, n_assets: int = 4, seed: int = 7):
    """合成 MarketData（仅 run_c3_official 所需字段；不读 `D:\\全量数据`）。"""
    from risk_model.data import MarketData

    rng = np.random.default_rng(seed)
    dates = [str(20200101 + i) for i in range(n_days)]
    symbols = [f"00000{i}.SZ" for i in range(1, n_assets + 1)]
    # 单因子 + 特质结构：保证协方差非对角非零（LW 收缩 δ=0.5 才会真实改变矩阵）
    common = rng.normal(0.0, 0.01, size=(n_days, 1))
    idio = rng.normal(0.0, 0.006, size=(n_days, n_assets))
    ret = pd.DataFrame(common + idio, index=dates, columns=symbols)
    mv = pd.DataFrame(5.0e6 * np.ones((1, n_assets)), index=[dates[-1]], columns=symbols)
    return MarketData(
        symbols=symbols,
        dates=dates,
        ret=ret,
        mv=mv,
        industry_id=np.array([i % 2 for i in range(n_assets)], dtype=int),
        w_dates=[],
        w_pivot=pd.DataFrame(),
    )


class _CapturingSolver:
    """合成 QP solver：记录每次传入的 sigma_ann 并返回固定等权解。"""

    def __init__(self, max_violation: float = 0.0):
        self.calls: list[np.ndarray] = []
        self.max_violation = max_violation

    def __call__(self, sigma_ann, **kwargs):
        self.calls.append(np.array(sigma_ann, copy=True))
        n = sigma_ann.shape[0]
        return {"w": np.full(n, 1.0 / n), "max_violation": self.max_violation}


def _expected_v2_sigmas(market, n_boot: int = 100) -> tuple[np.ndarray, list[np.ndarray]]:
    """按 v2 契约手算每次 bootstrap 的未收缩 s_bl（供逐位比对 solver 收到的 sigma_ann）。"""
    pos_boot = len(market.dates) - 1
    x_boot = winsorize(market.ret.iloc[pos_boot - LOOKBACK + 1 : pos_boot + 1].to_numpy())
    rng = np.random.default_rng(C3_SEED)
    out: list[np.ndarray] = []
    for _ in range(n_boot):
        idx = rng.integers(0, x_boot.shape[0], size=x_boot.shape[0])
        s_bl, _ = lw_mu_cov(x_boot[idx])
        out.append(s_bl)
    return x_boot, out


def test_official_v2_constants_anchors_approval_and_status_pinned():
    """B-1：v2 常量/锚点/审批/状态字面值冻结；v1 旧状态保留。"""
    assert C3_OFFICIAL_DELTA == 0.5
    assert C3_OFFICIAL_ALLOWED_DELTAS == (0.0, 0.5)
    assert C3_SCHEMA_OFFICIAL == "b3b.c3.official.v1"
    assert C3_SCHEMA_OFFICIAL_V2 == "b3b.c3.official.v2"
    assert C3_OFFICIAL_V2_ANCHORS == {
        "n_assets": 99,
        "ratio_max": 0.937292560258492,
        "share_lt_1": 1.0,
        "n_ratio_ge_1": 0,
        "n_feasible_boot": 100,
        "worst_asset": "002142.SZ",
    }
    approval = C3_OFFICIAL_V2_APPROVAL
    assert approval["protocol"] == "c3_official_v2"
    assert approval["approver"] == "用户（卡夏）"
    assert approval["effective_date"] == "2026-12-23"
    assert approval["review_by"] == "2027-03-31"
    assert approval["decision"]
    assert {"approver", "effective_date", "review_by", "decision"} <= set(approval)
    assert OFFICIAL_STATUS_V2 == {
        "protocol_version": "c3_official_v2",
        "official_delta": 0.5,
        "c3_strict": "PASS",
        "n_ratio_ge_1": 0,
        "ratio_max": 0.937292560258492,
        "five_launch_checks": "4/5",
        "overall_launch_checks_pass": False,
        "multi_boot_sensitivity": "5/8",
    }
    assert OFFICIAL_STATUS == {
        "c3_strict": "FAIL",
        "n_ratio_ge_1": 1,
        "ratio_max": 1.0627430542,
        "five_launch_checks": "3/5",
        "overall_launch_checks_pass": False,
    }


def test_official_v2_applies_delta_shrink_once_per_bootstrap():
    """B-2：v2 每个 bootstrap 仅一次 shrink（不累积、不就地改 s_bl），再 *252 求 QP。"""
    market = _synthetic_market()
    solver = _CapturingSolver()
    payload = run_c3_official(market, solver=solver, boot_date=market.dates[-1])
    assert payload["schema"] == C3_SCHEMA_OFFICIAL_V2
    assert len(solver.calls) == B_OFFICIAL == 100
    _x_boot, raw_list = _expected_v2_sigmas(market, len(solver.calls))
    changed = 0
    for call, s_bl in zip(solver.calls, raw_list, strict=True):
        expected = apply_delta_shrink(s_bl, C3_OFFICIAL_DELTA) * 252.0
        assert np.array_equal(call, expected)
        if not np.array_equal(expected, s_bl * 252.0):
            changed += 1
            twice = (
                apply_delta_shrink(apply_delta_shrink(s_bl, C3_OFFICIAL_DELTA), C3_OFFICIAL_DELTA)
                * 252.0
            )
            assert not np.array_equal(call, twice), "shrink 只应施加一次，不得累积"
    assert changed > 0, "合成数据需出现非对角样本以验证 δ 实际生效"
    # 同一市场重复调用：捕获序列逐位相同（不累积、无隐性状态）
    solver_again = _CapturingSolver()
    run_c3_official(market, solver=solver_again, boot_date=market.dates[-1])
    assert len(solver_again.calls) == len(solver.calls)
    for a, b in zip(solver.calls, solver_again.calls, strict=True):
        assert np.array_equal(a, b)


def test_official_v2_payload_structure_and_anchor_parity(monkeypatch):
    """B-3：v2 schema/preregistration/approval/result 键集/锚点 parity 结构（合成锚点）。"""
    import risk_model.c3 as c3_module

    market = _synthetic_market()
    monkeypatch.setattr(
        c3_module,
        "C3_OFFICIAL_V2_ANCHORS",
        {
            "n_assets": 4,
            "ratio_max": 0.0,
            "share_lt_1": 1.0,
            "n_ratio_ge_1": 0,
            "n_feasible_boot": 100,
            "worst_asset": "000001.SZ",
        },
    )
    payload = run_c3_official(market, solver=_CapturingSolver(), boot_date=market.dates[-1])
    assert payload["schema"] == "b3b.c3.official.v2"
    assert set(payload) == {
        "schema",
        "preregistration",
        "approval",
        "result",
        "official_status",
        "parity_check",
        "disclosure",
    }
    pre = payload["preregistration"]
    assert set(pre) == {"boot_date", "B", "seed", "window", "criterion", "delta", "protocol"}
    assert pre["delta"] == 0.5
    assert pre["protocol"] == "c3_official_v2"
    assert pre["boot_date"] == market.dates[-1]
    assert pre["B"] == 100 and pre["seed"] == 20261217 and pre["window"] == 252
    assert payload["approval"] == dict(C3_OFFICIAL_V2_APPROVAL)
    assert payload["official_status"] == OFFICIAL_STATUS_V2
    assert set(payload["result"]) == {
        "B",
        "n_assets",
        "ratio_mean",
        "ratio_median",
        "ratio_p95",
        "ratio_max",
        "share_lt_1",
        "n_ratio_ge_1",
        "worst_asset",
        "worst_mean_weight",
        "worst_std_weight",
        "weights_sum_mean",
        "n_feasible_boot",
    }
    check = payload["parity_check"]
    assert check["all_pass"] is True
    assert check["reference_files"] == {"constants.py": "C3_OFFICIAL_V2_ANCHORS"}
    assert {item["scope"] for item in check["items"]} == {"official_v2"}
    assert [item["metric"] for item in check["items"]] == list(C3_OFFICIAL_V2_ANCHORS.keys())
    assert all(item["pass"] is True for item in check["items"])
    assert payload["disclosure"] == list(C3_DISCLOSURE)


def test_official_legacy_delta0_keeps_v1_shape_and_field_parity(tmp_path):
    """B-4：legacy official_delta=0 保持 v1 结构/旧状态/参考逐字段 parity；δ 不施加。"""
    market = _synthetic_market()
    boot = market.dates[-1]
    ref = tmp_path / "gmv_con_ref.json"
    ref.write_text(json.dumps({"bootstrap": {"gmv_con": {}}}), encoding="utf-8")

    solver = _CapturingSolver()
    first = run_c3_official(
        market,
        solver=solver,
        boot_date=boot,
        reference_path=ref,
        official_delta=0,
    )
    assert first["schema"] == "b3b.c3.official.v1"
    assert first["official_status"] == OFFICIAL_STATUS
    assert "approval" not in first
    assert set(first) == {
        "schema",
        "preregistration",
        "result",
        "official_status",
        "parity_check",
        "disclosure",
    }
    assert set(first["preregistration"]) == {"boot_date", "B", "seed", "window", "criterion"}
    assert first["disclosure"] == list(C3_DISCLOSURE)

    # legacy δ=0：solver 收到的 sigma_ann == lw_mu_cov(xb) * 252（未施加 shrink）
    x_boot, raw_list = _expected_v2_sigmas(market, len(solver.calls))
    assert x_boot is not None
    for call, s_bl in zip(solver.calls, raw_list, strict=True):
        assert np.array_equal(call, s_bl * 252.0)

    # 以本次结果为参考文件 → 逐字段 parity all_pass
    ref.write_text(json.dumps({"bootstrap": {"gmv_con": first["result"]}}), encoding="utf-8")
    second = run_c3_official(
        market,
        solver=_CapturingSolver(),
        boot_date=boot,
        reference_path=ref,
        official_delta=0.0,
    )
    assert second["result"] == first["result"]
    check = second["parity_check"]
    assert check["all_pass"] is True
    assert {item["scope"] for item in check["items"]} == {"official"}
    assert {item["metric"] for item in check["items"]} == set(first["result"])
    assert list(check["reference_files"]) == [ref.name]
    assert all(item["pass"] is True for item in check["items"])


def test_official_delta_invalid_values_raise_and_cli_rc2(tmp_path, capsys):
    """B-5：API 非法 δ 抛 DeltaValueError；CLI 非法/错套件 → rc=2。"""
    market = _synthetic_market()
    boot = market.dates[-1]
    for bad in (0.25, -0.5, 1.0, True, False, "0.5", float("nan"), float("inf")):
        with pytest.raises(DeltaValueError) as excinfo:
            run_c3_official(market, solver=_CapturingSolver(), boot_date=boot, official_delta=bad)
        assert "official_delta" in str(excinfo.value)

    from risk_model.cli import main as cli_main

    out = tmp_path / "out"
    rc = cli_main(
        ["run-b3b", "--suite", "official", "--official-delta", "0.25", "--out-dir", str(out)]
    )
    assert rc == 2
    err = capsys.readouterr().err
    assert "official-delta" in err and "仅允许 0 或 0.5" in err
    assert not out.exists()

    rc_nan = cli_main(
        ["run-b3b", "--suite", "official", "--official-delta", "nan", "--out-dir", str(out)]
    )
    assert rc_nan == 2
    assert "仅允许 0 或 0.5" in capsys.readouterr().err
    assert not out.exists()

    rc_other = cli_main(
        ["run-b3b", "--suite", "single-month", "--official-delta", "0", "--out-dir", str(out)]
    )
    assert rc_other == 2
    assert "--official-delta 仅适用于 --suite official" in capsys.readouterr().err
    assert not out.exists()


def test_official_v2_deterministic_and_explicit_half_equals_default():
    """B-6：同输入两次 payload 相等（确定性）；显式 0.5 与默认等价。"""
    market = _synthetic_market()
    boot = market.dates[-1]
    a = run_c3_official(market, solver=_CapturingSolver(), boot_date=boot)
    b = run_c3_official(market, solver=_CapturingSolver(), boot_date=boot)
    c = run_c3_official(market, solver=_CapturingSolver(), boot_date=boot, official_delta=0.5)
    assert a == b == c
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def test_official_v2_disclosures_have_five_items_keywords_and_no_old_claims(tmp_path):
    """B-7：C3_DISCLOSURE / REPORT_FIXED_DISCLOSURES / report 输出含五条关键词且无旧句。"""
    keywords = (
        "0/99",
        "0.9373",
        "5/8",
        "1.1216",
        "非跨时点稳健",
        "近似中性",
        "4/5",
        "C4",
        "未验收",
        "s3_wrapup_metrics.json",
        "只读未改",
    )
    c3_text = "\n".join(C3_DISCLOSURE)
    rep_text = "\n".join(REPORT_FIXED_DISCLOSURES)
    for kw in ("C3", *keywords):
        assert kw in c3_text, f"C3_DISCLOSURE 缺关键词 {kw}"
        assert kw in rep_text, f"REPORT_FIXED_DISCLOSURES 缺关键词 {kw}"
    for bad in ("官方判定仍 FAIL", "3/5", "官方 C3 严格判据未改"):
        assert bad not in c3_text, bad
        assert bad not in rep_text, bad

    in_dir = tmp_path / "b3_v2_report"
    _write_report_fixture(in_dir)
    out = render_report(in_dir)
    for kw in keywords:
        assert kw in out, f"报告输出缺关键词 {kw}"
    assert "官方判定仍 FAIL" not in out
    assert "3/5" not in out
    assert "b3b.c3.official.v2" in out
