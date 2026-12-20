# -*- coding: utf-8 -*-
"""REQ-20261219-01 D2/B3-B T3：δ 参数化 / C3 重算辅助 / 报告渲染 契约。

全部使用合成 fixture / `tmp_path`，不读 `D:\\全量数据`；真实三套 C3 parity 由 CLI 实跑验证。
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from risk_model.c3 import (
    ANCHOR,
    B_CROSS_MONTH,
    B_OFFICIAL,
    B_SINGLE_MONTH,
    FORWARD,
    METHODS,
    PASS_RATE_THRESHOLD,
    SEED,
    TARGET_OOS,
    WINDOW,
    last_td,
    ratio_stats,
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
    C3_SEED,
    C3_TARGET_OOS,
    REPORT_FIXED_DISCLOSURES,
)
from risk_model.estimators import DeltaValueError, apply_delta_shrink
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
        "schema": "b3b.c3.official.v1",
        "preregistration": {
            "boot_date": "20261130",
            "B": 100,
            "seed": 20261217,
            "window": 252,
            "criterion": "全部有效资产(mean>1e-8) std/mean<1.0",
        },
        "result": {
            "B": 100,
            "n_assets": 99,
            "ratio_mean": 0.6558753345042287,
            "ratio_median": 0.6705641037991502,
            "ratio_p95": 0.9169905117550045,
            "ratio_max": 1.0627430541768168,
            "share_lt_1": 0.98989898989899,
            "n_ratio_ge_1": 1,
            "worst_asset": "002142.SZ",
            "worst_mean_weight": 0.010311017600194332,
            "worst_std_weight": 0.010957962336101437,
            "weights_sum_mean": 1.0,
            "n_feasible_boot": 100,
        },
        "official_status": {
            "c3_strict": "FAIL",
            "n_ratio_ge_1": 1,
            "ratio_max": 1.0627430542,
            "five_launch_checks": "3/5",
            "overall_launch_checks_pass": False,
        },
        "parity_check": parity_ok,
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
