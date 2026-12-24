# -*- coding: utf-8 -*-
"""`bt selfcheck` / `tools/selfcheck_backtest.py` 端到端单测（T3/T4/T7/T8/T10/T12/T13/T14）。

fixture run 全部在 `tmp_path` 手工构造（不读主库/研究缓存/历史 run）。
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
from btf.analytics import selfcheck as sc
from btf.app.services import _parse_junit_dir
from btf.cli.main import main

pytestmark = [pytest.mark.l2]

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "selfcheck_backtest.py"
RUN_ID = "20261217_090000_fixture"
AS_OF = "2026-12-17"
STRATEGY = "fixture_strat:Alpha"


# ─────────────────────────────────────────────────────────────
# fixture 构造
# ─────────────────────────────────────────────────────────────
def _snapshots() -> tuple[list[dict], float]:
    """8 个正贡献月（每月 3 个日收益 ≈ +10%），有效日收益 24 个。"""
    returns = [0.032, 0.033, 0.0319]
    dates = [
        "20260105",
        "20260106",
        "20260107",
        "20260202",
        "20260203",
        "20260204",
        "20260302",
        "20260303",
        "20260304",
        "20260401",
        "20260402",
        "20260403",
        "20260504",
        "20260505",
        "20260506",
        "20260601",
        "20260602",
        "20260603",
        "20260701",
        "20260702",
        "20260703",
        "20260803",
        "20260804",
        "20260805",
        "20260806",
    ]
    rows: list[dict] = []
    tv = 1_000_000.0
    peak = tv
    for idx, ymd in enumerate(dates):
        r = 0.0 if idx == 0 else returns[(idx - 1) % 3]
        tv *= 1.0 + r
        peak = max(peak, tv)
        rows.append(
            {
                "date": ymd,
                "cash": tv,
                "market_value": 0.0,
                "total_value": tv,
                "daily_return": r,
                "cumulative_return": tv / 1_000_000.0 - 1.0,
                "drawdown": tv / peak - 1.0,
                "weights": {},
                "positions_qty": {},
            }
        )
    return rows, tv


def _config(strat_root: Path) -> dict:
    return {
        "schema_version": "backtest.v1",
        "run": {
            "strategy": STRATEGY,
            "strategy_paths": [str(strat_root)],
            "price_view": "nominal",
            "period": {"start": "2026-01-05", "end": "2026-08-31"},
        },
        "execution": {"cost_model": "tiered_v1", "slippage": {"model": "none"}},
        "analysis": {"annualization_factor": 252, "risk_free_rate": 0.0},
        "data": {"feed": "memory"},
    }


def _write_run(runs: Path, strat_root: Path) -> Path:
    from btf.experiment.manifest import RUNRESULT_CONTRACT, RunManifest

    run_dir = runs / RUN_ID
    run_dir.mkdir(parents=True)
    manifest = RunManifest(
        run_id=RUN_ID,
        status="COMPLETED",
        contract_version=RUNRESULT_CONTRACT,
        config_hash="sha256:" + "c" * 64,
        config_effective=_config(strat_root),
        metrics_digest="sha256:" + "d" * 64,
    )
    (run_dir / "manifest.json").write_text(
        json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    snaps, tv_end = _snapshots()
    metrics = {
        "final_nav": tv_end,
        "total_return": tv_end / 1_000_000.0 - 1.0,
        "annualized_return": 0.4,
        "sharpe_ratio": 1.5,
        "win_rate": 0.55,
        "profit_loss_ratio": 1.4,
        "max_drawdown": -0.02,
        "n_fills": 0.0,
    }
    (run_dir / "metrics.json").write_text(
        json.dumps({"contract_version": RUNRESULT_CONTRACT, "metrics": metrics}, indent=2),
        encoding="utf-8",
    )
    for name, rows in (
        ("snapshots.jsonl", snaps),
        ("fills.jsonl", []),
        ("trades.jsonl", []),
        ("events.jsonl", []),
        ("rejections.jsonl", []),
    ):
        text = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows)
        (run_dir / name).write_text(text, encoding="utf-8")
    return run_dir


def _all_junit_specs() -> list[tuple[str, str]]:
    specs: set[tuple[str, str]] = set()
    for item in sc.SELFCHECK_ITEMS:
        for spec in item["required_tests"]:
            mod, fn = spec.split("::", 1)
            specs.add((mod, fn))
    return sorted(specs)


def _write_junit(ev: Path, name: str = "junit_all.xml") -> None:
    cases = "".join(
        f'<testcase classname="{mod}" name="{fn}" time="0.001"/>' for mod, fn in _all_junit_specs()
    )
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<testsuites><testsuite name="pytest" tests="{len(_all_junit_specs())}">'
        f"{cases}</testsuite></testsuites>\n"
    )
    (ev / name).write_text(xml, encoding="utf-8")


def _ev(data: dict) -> dict:
    return {"ok": True, "error": "", "data": data}


def _signoff(
    item_id: int, role: str, decision: str, evidence_path: str, reason: str = "书面理由"
) -> dict:
    return {
        "schema_version": "signoff.v1",
        "item_id": item_id,
        "role": role,
        "owner": {
            "risk": "风控-张三",
            "compliance": "合规-李四",
            "operations": "运营-王五",
            "strategy_owner": "策略-赵六",
        }[role],
        "signed_at": "2026-12-01",
        "decision": decision,
        "reason": reason,
        "evidence_path": evidence_path,
    }


def _write_evidence(ev: Path, signoffs_dir: Path, run_id: str = RUN_ID) -> None:
    ev.mkdir(parents=True, exist_ok=True)
    signoffs_dir.mkdir(parents=True, exist_ok=True)
    _write_junit(ev)
    metrics = {
        "sharpe_ratio": 1.5,
        "win_rate": 0.55,
        "profit_loss_ratio": 1.4,
        "max_drawdown": -0.02,
    }
    files = {
        "walkforward_report.json": {
            "folds": [{"test_metrics": dict(metrics)}, {"test_metrics": dict(metrics)}],
            "n_folds": 2,
        },
        "optimize_report.json": {
            "n_trials": 12,
            "perturbation": {
                "deltas": [-0.1, 0.1],
                "points": [{"delta": 0.1, "objective": 0.9}],
                "n_points": 1,
                "sensitive": False,
                "relative_degradation": 0.04,
                "coverage": {
                    "all_numeric_params_covered": True,
                    "params_tested": ["window"],
                    "params_total": 1,
                },
            },
        },
        "nested_cv.json": {
            "schema_version": "nested_cv.v1",
            "performed": True,
            "method": "nested walk-forward",
            "reason": "参数搜索与最终评估隔离",
            "n_trials_optimize": 12,
        },
        "fill_policy.json": {
            "schema_version": "fill_policy.v1",
            "policy": "none",
            "scope": "全区间无缺失值填充",
            "covers_future_observations": False,
            "reason": "",
        },
        "coverage_report.json": {
            "schema_version": "coverage.v1",
            "run_id": run_id,
            "universe": "all_a_share",
            "n_listed_total": 5000,
            "n_delisted_included": 120,
            "n_delisted_missing": 0,
            "reconciled": True,
            "method": "stock_basic+delist_audit+trade_cal",
            "as_of": AS_OF,
        },
        "na_5_margin.json": {
            "schema_version": "na_margin.v1",
            "account_type": "cash",
            "leverage": False,
            "margin": False,
            "reason": "现金账户：无融资/杠杆/保证金/强平",
        },
        "na_8_rating_esg.json": {
            "schema_version": "na_rating_esg.v1",
            "credit_rating_available": False,
            "esg_available": False,
            "industry_pit_evidence": "test_industry_pit / test_industry_loader",
            "reason": "信用评级/ESG 无本地表",
        },
        "na_15_identifier.json": {
            "schema_version": "na_identifier.v1",
            "cusip_isin_available": False,
            "primary_key": "ts_code",
            "reason": "本地库无 CUSIP/ISIN 映射",
        },
        "capacity_curve.json": {
            "schema_version": "reality.capacity.v1",
            "completed": True,
            "reason": "",
            "daily_turnover_cap": 100000000.0,
            "max_impact_cost": 0.002,
            "participation_cap": 0.05,
            "decay_curve": [0.05, 0.03, 0.01],
        },
        "tca_calibration.json": {
            "schema_version": "reality.tca.v1",
            "completed": True,
            "reason": "",
            "benchmark_source": "broker_fill_sample",
            "buckets": [{"bucket": "small", "bps": 4.2}],
            "cost_model_calibrated": True,
            "sample_period": "2026Q1",
        },
        "exit_policy.json": {
            "schema_version": "reality.exit.v1",
            "completed": True,
            "reason": "",
            "triggers": {
                "consecutive_loss_days": 20,
                "cumulative_drawdown": -0.15,
                "sharpe_decay": 0.5,
                "market_regime_change": "vol_regime",
            },
        },
        "paper_live.json": {
            "schema_version": "reality.paper_live.v1",
            "completed": True,
            "reason": "",
            "paper": {"start": "2026-01-01", "end": "2026-03-01"},
            "small_live": {"start": "2026-03-02", "end": "2026-05-01"},
            "oos_consistent": True,
        },
        "dsr_limitations.json": {
            "schema_version": "reality.dsr.v1",
            "completed": True,
            "reason": "",
            "acknowledged": True,
            "limitations": ["N 估计不确定", "i.i.d. 假设可能不成立"],
        },
    }
    for name, data in files.items():
        (ev / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    signoffs: list[dict] = [
        _signoff(
            4,
            "risk",
            "WAIVED",
            "fill_policy.json",
            reason="分项级仅 flat_rate 可分别置零；买卖价差未建模；跨夜利率现金账户 N/A",
        ),
        _signoff(5, "risk", "NOT_APPLICABLE", "na_5_margin.json", "现金账户无杠杆"),
        _signoff(5, "strategy_owner", "NOT_APPLICABLE", "na_5_margin.json", "现金账户无杠杆"),
        _signoff(8, "risk", "WAIVED", "na_8_rating_esg.json", "评级/ESG 数据源未接入"),
        _signoff(8, "strategy_owner", "WAIVED", "na_8_rating_esg.json", "评级/ESG 数据源未接入"),
        _signoff(15, "risk", "NOT_APPLICABLE", "na_15_identifier.json", "无 CUSIP/ISIN"),
        _signoff(15, "strategy_owner", "NOT_APPLICABLE", "na_15_identifier.json", "无 CUSIP/ISIN"),
    ]
    reality_paths = {
        26: "capacity_curve.json",
        27: "tca_calibration.json",
        28: "exit_policy.json",
        29: "paper_live.json",
        30: "dsr_limitations.json",
    }
    for item_id, ev_path in reality_paths.items():
        for role in ("risk", "compliance", "operations"):
            signoffs.append(_signoff(item_id, role, "PASS", ev_path))
    for idx, data in enumerate(signoffs):
        (signoffs_dir / f"item-{data['item_id']:02d}-{idx}.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )


def _write_ledger(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    base = {
        "schema_version": "experiment_log.v1",
        "ts_utc": "2026-12-17T08:00:00Z",
        "strategy": STRATEGY,
        "params_hash": "sha256:" + "e" * 64,
        "params": {},
        "command": "bt run --config <cfg>",
        "script": "bt run",
        "result_summary": {"sharpe_ratio": 1.5},
        "counted_in_N": True,
        "operator": "researcher",
        "note": "",
    }
    rows = [
        dict(base, run_id="r1", n_trials_batch=7, n_scope="narrow"),
        dict(base, run_id="r2", n_trials_batch=5, n_scope="narrow"),
        dict(base, run_id="r3", n_trials_batch=20, n_scope="broad", strategy="other:Sys"),
    ]
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows),
        encoding="utf-8",
    )


def _write_strategy(strat_root: Path) -> None:
    (strat_root / "fixture_strat.py").parent.mkdir(parents=True, exist_ok=True)
    (strat_root / "fixture_strat.py").write_text(
        '"""夹具策略（合规：无全样本统计/bfill/rolling 缺 min_periods）。"""\n'
        "class Alpha:\n"
        "    def signal(self, window):\n"
        "        return sum(window) / len(window)\n",
        encoding="utf-8",
    )


def _tree_hashes(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not root.exists():
        return out
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _make_fixture(tmp_path: Path, *, with_evidence: bool = True) -> dict:
    runs = tmp_path / "runs"
    strat_root = tmp_path / "strat"
    _write_strategy(strat_root)
    run_dir = _write_run(runs, strat_root)
    ev = tmp_path / "evidence"
    signoffs = tmp_path / "signoff"
    ledger = tmp_path / "experiment_log" / "experiments.jsonl"
    if with_evidence:
        _write_evidence(ev, signoffs)
        _write_ledger(ledger)
    return {
        "runs": runs,
        "run_dir": run_dir,
        "strat_root": strat_root,
        "ev": ev,
        "signoffs": signoffs,
        "ledger": ledger,
    }


def _args(fx: dict, out: Path, extra: list[str] | None = None) -> list[str]:
    args = [
        "selfcheck",
        "--run",
        RUN_ID,
        "--out-dir",
        str(fx["runs"]),
        "--evidence-dir",
        str(fx["ev"]),
        "--signoff-dir",
        str(fx["signoffs"]),
        "--ledger",
        str(fx["ledger"]),
        "--as-of",
        AS_OF,
        "--out",
        str(out),
    ]
    return args + list(extra or [])


def _run_tool(fx: dict, out: Path, extra: list[str] | None = None) -> subprocess.CompletedProcess:
    cli_args = _args(fx, out, extra)[1:]  # 去掉 "selfcheck"
    return subprocess.run(
        [sys.executable, str(TOOL), *cli_args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


# ─────────────────────────────────────────────────────────────
# 用例
# ─────────────────────────────────────────────────────────────
class TestFullPassAndDualEntry:
    def test_full_pass_fixture_rc0_and_dual_entries_byte_identical(self, tmp_path, capsys):
        fx = _make_fixture(tmp_path)
        before_run = _tree_hashes(fx["run_dir"])
        before_ev = _tree_hashes(fx["ev"])
        before_so = _tree_hashes(fx["signoffs"])
        before_ledger = fx["ledger"].read_bytes()

        out_cli = tmp_path / "cli_report.json"
        rc = main(_args(fx, out_cli))
        captured = capsys.readouterr()
        assert rc == 0, captured.err + captured.out
        out_tool = tmp_path / "tool_report.json"
        proc = _run_tool(fx, out_tool)
        assert proc.returncode == 0, proc.stderr + proc.stdout
        # 双入口逐字节一致
        assert out_cli.read_bytes() == out_tool.read_bytes()

        report = json.loads(out_cli.read_text(encoding="utf-8"))
        assert report["schema_version"] == "selfcheck.v1"
        assert report["run_id"] == RUN_ID and report["as_of"] == AS_OF
        assert report["price_view"] == "nominal"
        assert len(report["items"]) == 30
        assert report["summary"] == {
            "total": 30,
            "pass": 26,
            "fail": 0,
            "waived": 2,
            "not_applicable": 2,
        }, [
            (i["item_id"], i["status"], i["reason_code"], i["reason"])
            for i in report["items"]
            if i["status"] != "PASS"
        ]
        assert report["errors"] == []
        assert report["n"]["narrow"] == 12 and report["n"]["broad"] == 20
        assert report["n"]["used"] == 20 and report["n"]["available"] is True
        by_id = {it["item_id"]: it["status"] for it in report["items"]}
        assert by_id[4] == "WAIVED" and by_id[8] == "WAIVED"
        assert by_id[5] == "NOT_APPLICABLE" and by_id[15] == "NOT_APPLICABLE"

        # stdout 30 行摘要 + SUMMARY + report（不沉默）
        lines = captured.out.splitlines()
        assert lines[0].startswith("#01 PASS")
        assert lines[29].startswith("#30 PASS")
        assert "SUMMARY total=30 pass=26 fail=0 waived=2 not_applicable=2 exit=0" in lines[30]
        assert lines[31].startswith("report: ")
        # 工具 stdout 同形
        tool_lines = proc.stdout.splitlines()
        assert tool_lines[0].startswith("#01 PASS")
        assert "SUMMARY total=30 pass=26 fail=0 waived=2 not_applicable=2 exit=0" in tool_lines[30]

        # 只读：run/evidence/signoff/ledger 哈希前后一致；只新增 out 文件
        assert _tree_hashes(fx["run_dir"]) == before_run
        assert _tree_hashes(fx["ev"]) == before_ev
        assert _tree_hashes(fx["signoffs"]) == before_so
        assert fx["ledger"].read_bytes() == before_ledger

    def test_inference_fields_present_in_report(self, tmp_path):
        fx = _make_fixture(tmp_path)
        out = tmp_path / "r.json"
        assert main(_args(fx, out)) == 0
        report = json.loads(out.read_text(encoding="utf-8"))
        items = {it["item_id"]: it for it in report["items"]}
        m18 = items[18]["metrics"]
        assert {"psr_zero", "dsr", "n_narrow", "n_broad", "n_used", "rf_unadjusted"} <= set(m18)
        assert {"sr_period", "sr_annual", "e_max_sr_period", "e_max_sr_annual"} <= set(
            items[19]["metrics"]
        )
        assert {"is_sharpe", "oos_sharpe", "abs_diff", "aux", "n_folds"} <= set(
            items[20]["metrics"]
        )
        assert {"deltas", "sensitive", "coverage", "n_points"} <= set(items[21]["metrics"])
        assert {"top5_share", "n_positive_months", "threshold"} <= set(items[22]["metrics"])
        assert {"skew", "kurt", "max_drawdown", "max_recovery_days"} <= set(items[23]["metrics"])
        assert {"fold_sharpes", "direction"} <= set(items[24]["metrics"])
        assert "performed" in items[25]["metrics"]
        assert items[30]["metrics"]["iid_assumed"] is True
        # metrics.json 15 项/内容未被改写
        assert (
            "sharpe_ratio"
            in json.loads((fx["run_dir"] / "metrics.json").read_text(encoding="utf-8"))["metrics"]
        )


class TestFailureAndDefaultPaths:
    def test_missing_evidence_rc1_lists_30_rows(self, tmp_path, capsys):
        fx = _make_fixture(tmp_path, with_evidence=False)
        out = tmp_path / "r.json"
        rc = main(_args(fx, out))
        captured = capsys.readouterr()
        assert rc == 1
        report = json.loads(out.read_text(encoding="utf-8"))
        assert report["summary"]["fail"] > 0
        assert len(report["items"]) == 30
        lines = captured.out.splitlines()
        assert len([ln for ln in lines if ln.startswith("#")]) == 30
        assert "exit=1" in lines[30]
        # 缺证据项必须写明 reason_code
        statuses = {it["status"] for it in report["items"]}
        assert statuses <= set(sc.VALID_STATUSES)
        assert any(it["reason_code"] == "missing_evidence" for it in report["items"])

    def test_default_report_path_and_only_report_written(self, tmp_path, monkeypatch, capsys):
        from btf.config import paths

        fx = _make_fixture(tmp_path)
        monkeypatch.setattr(paths, "SELFCHECK_DIR", tmp_path / "selfcheck")
        monkeypatch.setattr(paths, "SIGNOFF_DIR", fx["signoffs"])
        monkeypatch.setattr(paths, "EXPERIMENT_LOG_PATH", fx["ledger"])
        args = [
            "selfcheck",
            "--run",
            RUN_ID,
            "--out-dir",
            str(fx["runs"]),
            "--evidence-dir",
            str(fx["ev"]),
            "--as-of",
            AS_OF,
        ]
        rc = main(args)
        capsys.readouterr()
        assert rc in (0, 1)
        default_path = tmp_path / "selfcheck" / RUN_ID / "selfcheck_report.json"
        assert default_path.is_file()
        files = [
            p.relative_to(tmp_path / "selfcheck").as_posix()
            for p in (tmp_path / "selfcheck").rglob("*")
            if p.is_file()
        ]
        assert files == [f"{RUN_ID}/selfcheck_report.json"]

    def test_rc2_usage_errors(self, tmp_path, capsys):
        fx = _make_fixture(tmp_path)
        out = tmp_path / "r.json"
        # 不存在的 run
        assert (
            main(
                ["selfcheck", "--run", "nope_run", "--out-dir", str(fx["runs"]), "--out", str(out)]
            )
            == 2
        )
        capsys.readouterr()
        # 非法 --as-of
        bad = _args(fx, out)
        bad[bad.index("--as-of") + 1] = "2026/12/17"
        assert main(bad) == 2
        capsys.readouterr()
        # 工具同判
        proc = _run_tool(fx, out, extra=[])
        assert proc.returncode in (0, 1)
        bad_name = subprocess.run(
            [
                sys.executable,
                str(TOOL),
                "--run",
                "nope_run",
                "--out-dir",
                str(fx["runs"]),
                "--out",
                str(out),
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert bad_name.returncode == 2

    def test_determinism_same_inputs_same_bytes(self, tmp_path):
        fx = _make_fixture(tmp_path)
        out1, out2 = tmp_path / "a.json", tmp_path / "b.json"
        assert main(_args(fx, out1)) == 0
        assert main(_args(fx, out2)) == 0
        assert out1.read_bytes() == out2.read_bytes()
        a = json.loads(out1.read_text(encoding="utf-8"))
        b = json.loads(out2.read_text(encoding="utf-8"))
        b.pop("as_of")
        a.pop("as_of")
        assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)

    def test_json_flag_prints_full_json(self, tmp_path, capsys):
        fx = _make_fixture(tmp_path, with_evidence=False)
        out = tmp_path / "r.json"
        main(_args(fx, out, extra=["--json"]))
        text = capsys.readouterr().out
        idx = text.index("{\n")
        parsed = json.loads(text[idx:])
        assert parsed["schema_version"] == "selfcheck.v1"
        assert len(parsed["items"]) == 30


class TestOutForbiddenRoots:
    """OBS-20261217-11：显式 --out 不得指向受管产物目录（rc=2）。"""

    def test_explicit_out_in_managed_roots_rejected_rc2(self, tmp_path, capsys):
        fx = _make_fixture(tmp_path)
        cases = [
            ("runs", fx["runs"] / "x.json"),
            ("runs", fx["runs"] / RUN_ID / "x.json"),
            ("signoff", fx["signoffs"] / "x.json"),
            ("evidence", fx["ev"] / "x.json"),
            ("ledger", fx["ledger"].parent / "x.json"),
        ]
        for label, target in cases:
            rc = main(_args(fx, target))
            err = capsys.readouterr().err
            assert rc == 2, (label, target, err)
            assert "--out 不得指向" in err
            assert label in err
            assert not target.exists()

    def test_explicit_out_outside_roots_allowed(self, tmp_path, capsys):
        fx = _make_fixture(tmp_path)
        target = tmp_path / "report.json"
        rc = main(_args(fx, target))
        capsys.readouterr()
        assert rc in (0, 1)
        assert target.is_file()

    def test_default_runs_root_forbidden(self, tmp_path, monkeypatch, capsys):
        from btf.config import paths

        fx = _make_fixture(tmp_path)
        monkeypatch.setattr(paths, "RUNS_DIR", fx["runs"])
        target = fx["runs"] / "runs" / "x.json"  # <runs_root>/runs/x.json
        args = [
            "selfcheck",
            "--run",
            str(fx["run_dir"]),  # 目录直传：不指定 --out-dir，走默认 RUNS_DIR
            "--evidence-dir",
            str(fx["ev"]),
            "--signoff-dir",
            str(fx["signoffs"]),
            "--ledger",
            str(fx["ledger"]),
            "--as-of",
            AS_OF,
            "--out",
            str(target),
        ]
        rc = main(args)
        err = capsys.readouterr().err
        assert rc == 2 and "--out 不得指向" in err and "runs" in err
        assert not target.exists()

    def test_default_out_unrestricted(self, tmp_path, monkeypatch, capsys):
        import shutil

        from btf.config import paths

        fx = _make_fixture(tmp_path)
        so_root = tmp_path / "signoff_default"
        shutil.copytree(fx["signoffs"], so_root / RUN_ID)
        monkeypatch.setattr(paths, "SELFCHECK_DIR", tmp_path / "selfcheck")
        monkeypatch.setattr(paths, "SIGNOFF_DIR", so_root)
        monkeypatch.setattr(paths, "EXPERIMENT_LOG_PATH", fx["ledger"])
        args = [
            "selfcheck",
            "--run",
            RUN_ID,
            "--out-dir",
            str(fx["runs"]),
            "--evidence-dir",
            str(fx["ev"]),
            "--as-of",
            AS_OF,
        ]
        rc = main(args)
        capsys.readouterr()
        assert rc == 0
        assert (tmp_path / "selfcheck" / RUN_ID / "selfcheck_report.json").is_file()


class TestReportInjection:
    def test_default_report_unchanged_and_opt_in_injection_idempotent(self, tmp_path, capsys):
        fx = _make_fixture(tmp_path)
        report_path = tmp_path / "selfcheck_report.json"
        assert main(_args(fx, report_path)) == 0
        capsys.readouterr()

        default_html = tmp_path / "default.html"
        rc = main(
            ["report", "--run", RUN_ID, "--out-dir", str(fx["runs"]), "--out", str(default_html)]
        )
        capsys.readouterr()
        assert rc == 0
        html_default = default_html.read_text(encoding="utf-8")
        assert 'id="selfcheck"' not in html_default
        assert "回测自检（30 条上线清单）" not in html_default

        injected1 = tmp_path / "injected1.html"
        injected2 = tmp_path / "injected2.html"
        for target in (injected1, injected2):
            rc = main(
                [
                    "report",
                    "--run",
                    RUN_ID,
                    "--out-dir",
                    str(fx["runs"]),
                    "--selfcheck-report",
                    str(report_path),
                    "--out",
                    str(target),
                ]
            )
            capsys.readouterr()
            assert rc == 0
        html1 = injected1.read_text(encoding="utf-8")
        assert html1 == injected2.read_text(encoding="utf-8")  # 幂等
        assert 'id="selfcheck"' in html1
        assert "回测自检（30 条上线清单）" in html1
        assert html1.index('id="assumptions"') < html1.index('id="selfcheck"')
        assert html1.index('id="selfcheck"') < html1.index('id="reproduce"')
        for n in range(1, 31):
            assert f"#{n:02d}" in html1
        # 默认（不注入）HTML 与「无 selfcheck 直接构建」逐字节一致
        from btf.app import assemble_assumptions, build_report_file

        legacy = tmp_path / "legacy.html"
        build_report_file(RUN_ID, out=legacy, out_dir=fx["runs"])
        assert legacy.read_bytes() == default_html.read_bytes()
        assert assemble_assumptions is not None

    def test_selfcheck_flag_uses_default_path_and_missing_rc2(self, tmp_path, monkeypatch, capsys):
        from btf.config import paths

        fx = _make_fixture(tmp_path)
        monkeypatch.setattr(paths, "SELFCHECK_DIR", tmp_path / "selfcheck")
        monkeypatch.setattr(paths, "EXPERIMENT_LOG_PATH", fx["ledger"])
        rc = main(
            [
                "selfcheck",
                "--run",
                RUN_ID,
                "--out-dir",
                str(fx["runs"]),
                "--evidence-dir",
                str(fx["ev"]),
                "--signoff-dir",
                str(fx["signoffs"]),
                "--as-of",
                AS_OF,
            ]
        )
        capsys.readouterr()
        assert rc == 0
        out_html = tmp_path / "with_flag.html"
        rc = main(
            [
                "report",
                "--run",
                RUN_ID,
                "--out-dir",
                str(fx["runs"]),
                "--selfcheck",
                "--out",
                str(out_html),
            ]
        )
        capsys.readouterr()
        assert rc == 0
        assert 'id="selfcheck"' in out_html.read_text(encoding="utf-8")
        # 缺自检报告 ⇒ rc=2 + stderr
        rc = main(
            [
                "report",
                "--run",
                RUN_ID,
                "--out-dir",
                str(fx["runs"]),
                "--selfcheck-report",
                str(tmp_path / "missing.json"),
                "--out",
                str(tmp_path / "x.html"),
            ]
        )
        err = capsys.readouterr().err
        assert rc == 2 and "自检报告" in err

    def test_injected_reason_is_html_escaped(self, tmp_path, capsys):
        fx = _make_fixture(tmp_path)
        report_path = tmp_path / "selfcheck_report.json"
        assert main(_args(fx, report_path)) == 0
        capsys.readouterr()
        report = json.loads(report_path.read_text(encoding="utf-8"))
        report["items"][0]["status"] = "FAIL"
        report["items"][0]["reason_code"] = "probe"
        report["items"][0]["reason"] = "<script>alert(1)</script>"
        probe = tmp_path / "probe_report.json"
        probe.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        out_html = tmp_path / "probe.html"
        rc = main(
            [
                "report",
                "--run",
                RUN_ID,
                "--out-dir",
                str(fx["runs"]),
                "--selfcheck-report",
                str(probe),
                "--out",
                str(out_html),
            ]
        )
        capsys.readouterr()
        assert rc == 0
        html = out_html.read_text(encoding="utf-8")
        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


class TestJunitMergeAndRootTests:
    def test_junit_multiple_files_cross_suite_merged(self, tmp_path):
        ev = tmp_path / "evidence"
        ev.mkdir()
        btf_xml = (
            '<testsuite><testcase classname="tests.unit.test_ctx_fundamentals" '
            'name="test_not_injected_fail_loud"/>'
            '<testcase classname="tests.unit.test_fundamental_loader" '
            'name="test_available_at_cross_weekend"><failure message="x"/></testcase>'
            "</testsuite>"
        )
        root_xml = (
            '<testsuite><testcase classname="tests.test_financial_pit" '
            'name="test_u2_real_cross_year_boundary"/>'
            '<testcase classname="tests.test_pit_conformance" '
            'name="test_cf3_fundamental_loader_matches_common_reader"><skipped/></testcase>'
            "</testsuite>"
        )
        (ev / "junit_btf.xml").write_text(btf_xml, encoding="utf-8")
        (ev / "junit_root.xml").write_text(root_xml, encoding="utf-8")
        cases, errors = _parse_junit_dir(ev)
        assert errors == []
        assert len(cases) == 4
        by_name = {c["name"]: c for c in cases}
        assert by_name["test_not_injected_fail_loud"]["status"] == "passed"
        assert by_name["test_available_at_cross_weekend"]["status"] == "failed"
        assert by_name["test_u2_real_cross_year_boundary"]["status"] == "passed"
        assert by_name["test_cf3_fundamental_loader_matches_common_reader"]["status"] == "skipped"
        assert {c["classname"] for c in cases} == {
            "tests.unit.test_ctx_fundamentals",
            "tests.unit.test_fundamental_loader",
            "tests.test_financial_pit",
            "tests.test_pit_conformance",
        }
