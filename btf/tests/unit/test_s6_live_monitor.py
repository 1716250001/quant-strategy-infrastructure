# -*- coding: utf-8 -*-
"""L1 单测：s6_live_monitor 本地准实时巡检 + 影子/paper 干跑（REQ-20261220-01 B7-A）。

覆盖 03 §4.3/§4.5：
    - 默认 dry_run：live/latest/audit 生成，alerts 与 s6_monitor.build_monitor 同结果；
    - 重复运行 → 全部输出逐字节一致（audit 不重复追加）；
    - 变更 as_of → 仅追加新事件、seq 连续；
    - --mode paper + 未签认阈值 → rc=1 且零文件写出；
    - --mode paper + 合成签认阈值 → shadow/paper_fills：SIMULATED_MATCH/UNFILLED_SHADOW/
      fill_rate/disclaimer/确定性；
    - run 缺失/坏 JSON → rc=1；用法/as_of 非法/阈值配置错 → rc=2；
    - 静态扫描：3 工具源码无 §4.1 禁用词；s6_live_monitor.py 无墙钟。
"""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path

import pytest
from btf.config import thresholds as thr_mod
from btf.config.thresholds import load_thresholds

pytestmark = [pytest.mark.l1]

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
TOOL_PATH = TOOLS_DIR / "s6_live_monitor.py"
MONITOR_PATH = TOOLS_DIR / "s6_monitor.py"
DEFAULT_JSON = Path(thr_mod.__file__).resolve().parent / "thresholds.v1.json"
AS_OF = "2026-12-20"
RUN_ID = "synth_live_000000"
RUN_RETURNS = (0.0, 0.01, -0.005, 0.025, -0.01, 0.03, -0.01, 0.02)
EXPECTED_DISCLAIMER = (
    "本地准实时巡检/影子干跑：基于 btf run 产物重放阈值，"
    "不接券商、不生成真实订单、不代表实盘实时监控或实时熔断。"
)
EXPECTED_SHADOW_DISCLAIMER = "影子/paper 干跑：仅本地模拟，不接券商、不下真实订单。"


def _load_tool(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


TOOL = _load_tool(TOOL_PATH, "btf_s6_live_monitor_tool")
REF_MONITOR = _load_tool(MONITOR_PATH, "btf_s6_monitor_ref")


def _default_payload() -> dict:
    return json.loads(DEFAULT_JSON.read_text(encoding="utf-8"))


def _signed_payload() -> dict:
    payload = copy.deepcopy(_default_payload())
    for rule in payload["rules"]:
        rule["approver"] = "风控负责人"
        rule["expiry"] = "2027-12-31"
        rule["change_log"][0]["approver"] = "风控负责人"
    return payload


def _unsigned_payload() -> dict:
    """合成未签认变体：从默认 deepcopy 回退 approver 占位 / expiry=null / version=1 / 原 1 条。"""
    payload = copy.deepcopy(_default_payload())
    for rule in payload["rules"]:
        rule["approver"] = "风控负责人（待确认）"
        rule["expiry"] = None
        rule["version"] = 1
        rule["change_log"] = rule["change_log"][:1]
    return payload


def _patch_config_dir(monkeypatch, tmp_path: Path, payload: dict | None = None) -> Path:
    (tmp_path / "thresholds.v1.json").write_text(
        DEFAULT_JSON.read_text(encoding="utf-8"), encoding="utf-8"
    )
    monkeypatch.setattr(thr_mod, "_CONFIG_DIR", tmp_path)
    if payload is None:
        return tmp_path / "thresholds.v1.json"
    path = tmp_path / "thresholds_signed.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _make_run(
    root: Path,
    *,
    run_id: str = RUN_ID,
    returns: tuple[float, ...] = RUN_RETURNS,
    single_weight: float = 0.6,
    with_orders: bool = True,
) -> Path:
    """合成最小 run 目录（含 payload.order 订单意图 + 成交基线）。"""
    root.mkdir(parents=True, exist_ok=True)
    nav = 1_000_000.0
    peak = nav
    snaps = []
    for i, ret in enumerate(returns):
        if i > 0:
            nav = nav * (1.0 + ret)
        peak = max(peak, nav)
        day = f"202612{21 + i:02d}"
        snaps.append(
            {
                "date": day,
                "cash": round(nav * 0.4, 4),
                "market_value": round(nav * 0.6, 4),
                "total_value": round(nav, 4),
                "daily_return": ret if i else 0.0,
                "cumulative_return": round(nav / 1_000_000.0 - 1.0, 10),
                "drawdown": round(nav / peak - 1.0, 10),
                "weights": {"AAA.SZ": single_weight, "@CASH": round(1.0 - single_weight, 6)},
                "positions_qty": {"AAA.SZ": 100},
            }
        )
    fills = [
        {
            "fill_id": "F00000001",
            "order_id": "O00000001",
            "symbol": "AAA.SZ",
            "side": "buy",
            "qty": 60_000,
            "price": 10.1,
            "ref_price": 10.0,
            "fee": {
                "commission": 10.0,
                "stamp_duty": 0.0,
                "transfer_fee": 0.0,
                "total": 10.0,
            },
            "fill_date": snaps[1]["date"],
            "fill_timing": "open",
        },
        {
            "fill_id": "F00000002",
            "order_id": "O00000001",
            "symbol": "AAA.SZ",
            "side": "buy",
            "qty": 40_000,
            "price": 10.2,
            "ref_price": 10.0,
            "fee": {
                "commission": 10.0,
                "stamp_duty": 0.0,
                "transfer_fee": 0.0,
                "total": 10.0,
            },
            "fill_date": snaps[1]["date"],
            "fill_timing": "open",
        },
    ]
    orders = [
        {
            "order_id": "O00000001",
            "created_at": "20261220",
            "symbol": "AAA.SZ",
            "side": "buy",
            "qty": 100_000,
            "order_type": "market",
            "limit_price": None,
            "tag": None,
            "tif": "day",
        },
        {
            "order_id": "O00000002",
            "created_at": "2026-12-20",
            "symbol": "AAA.SZ",
            "side": "sell",
            "qty": 50_000,
            "order_type": "market",
            "limit_price": None,
            "tag": None,
            "tif": "day",
        },
        {
            "order_id": "O00000003",
            "created_at": "20261221",
            "symbol": "AAA.SZ",
            "side": "buy",
            "qty": 10_000,
            "order_type": "market",
            "limit_price": None,
            "tag": None,
            "tif": "day",
        },
    ]
    events = [
        {"seq": i + 1, "kind": "market_open", "payload": {"date": s["date"]}}
        for i, s in enumerate(snaps)
    ]
    if with_orders:
        for order in orders:
            events.append(
                {"seq": len(events) + 1, "kind": "order_submitted", "payload": {"order": order}}
            )
    else:
        events.append({"seq": len(events) + 1, "kind": "order_submitted", "payload": {}})

    manifest = {
        "run_id": run_id,
        "status": "COMPLETED",
        "is_empty": False,
        "error": None,
        "config_hash": "sha256:synth",
        "seed": {"master": 1},
        "metrics_digest": "sha256:synth",
        "code_version": {"git_commit": "synth", "dirty": False, "package_version": "btf==8.0.0"},
        "env_version": {"python": "3.13", "libs": {}, "platform": "win32"},
        "data_version": {
            "anchor_date": snaps[-1]["date"],
            "content_hash": "sha256:synth",
            "tables": ["daily"],
        },
        "config_effective": {
            "run": {
                "strategy": "pkg.mod:SynthStrat",
                "period": {"start": "2026-12-21", "end": snaps[-1]["date"]},
                "price_view": "adjusted",
            },
            "execution": {
                "handler": "next_open",
                "cost_model": "tiered_v1",
                "slippage": {"model": "pct", "params": {"pct": 0.001}},
            },
            "risk": {
                "rules": [{"name": "max_weight", "params": {"max_weight": 1.0, "strict": True}}]
            },
        },
    }
    metrics = {
        "contract_version": "runresult.v1",
        "metrics": {
            "final_nav": snaps[-1]["total_value"],
            "total_return": 0.08,
            "annualized_return": 0.9,
            "annualized_volatility": 0.15,
            "sharpe_ratio": 3.0,
            "max_drawdown": -0.02,
            "fee_ratio": 0.01,
            "total_fees": 10_000.0,
            "n_fills": 2.0,
            "n_trading_days": float(len(snaps)),
        },
    }
    dq = {
        "ok": True,
        "n_findings": 0,
        "mode": "audit",
        "checked_symbols": 1,
        "rules": None,
        "tables": {"daily": {"rows": 1}},
        "seconds": 0.5,
        "period": {"start": snaps[0]["date"], "end": snaps[-1]["date"]},
    }
    (root / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    (root / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False), encoding="utf-8")
    (root / "data_quality_report.json").write_text(
        json.dumps(dq, ensure_ascii=False), encoding="utf-8"
    )
    (root / "snapshots.jsonl").write_text(
        "\n".join(json.dumps(s, ensure_ascii=False) for s in snaps) + "\n", encoding="utf-8"
    )
    (root / "fills.jsonl").write_text(
        "\n".join(json.dumps(f, ensure_ascii=False) for f in fills) + "\n", encoding="utf-8"
    )
    (root / "rejections.jsonl").write_text("", encoding="utf-8")
    (root / "events.jsonl").write_text(
        "\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n", encoding="utf-8"
    )
    return root


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


# ═════════════════════════════════════════════════════════════
class TestDryRun:
    def test_dry_run_outputs_and_single_source(self, tmp_path):
        run_dir = _make_run(tmp_path / "run")
        out_dir = tmp_path / "out"
        rc = TOOL.main(["--run", str(run_dir), "--out", str(out_dir), "--as-of", AS_OF])
        assert rc == 0
        live_file = out_dir / f"live_{RUN_ID}.json"
        live = _read_json(live_file)
        assert set(live) == {
            "schema_version",
            "mode",
            "as_of",
            "run_id",
            "governance",
            "alert_summary",
            "alerts",
            "first_trigger",
            "breaker_state_reached",
            "shadow",
            "disclaimer",
        }
        assert live["schema_version"] == "s6_live_monitor.v1"
        assert live["mode"] == "dry_run"
        assert live["as_of"] == AS_OF
        assert live["run_id"] == RUN_ID
        assert live["shadow"] is None
        assert live["disclaimer"] == EXPECTED_DISCLAIMER
        cfg = load_thresholds(as_of=AS_OF)
        gov = TOOL.s6_governance.evaluate_governance(cfg)
        assert live["governance"]["passed"] is gov["passed"]
        assert live["governance"]["violations_count"] == len(gov["violations"])
        assert len(live["governance"]["violations"]) <= 10
        assert live["governance"]["violations"] == gov["violations"][:10]

        ref = REF_MONITOR.build_monitor(run_dir, cfg, as_of=AS_OF)
        assert live["alerts"] == ref["alerts"]
        assert live["alert_summary"] == ref["alert_summary"]
        assert live["first_trigger"] == ref["circuit_breaker_simulation"]["first_trigger"]
        assert live["breaker_state_reached"] == ref["circuit_breaker_simulation"]["state_reached"]

        latest = _read_json(out_dir / "latest.json")
        assert latest == {
            "schema_version": "s6_live_monitor.v1",
            "run_id": RUN_ID,
            "mode": "dry_run",
            "as_of": AS_OF,
            "file": str(live_file),
        }
        audit = _read_jsonl(out_dir / "audit.jsonl")
        assert [row["seq"] for row in audit] == list(range(1, len(audit) + 1))
        assert audit[0]["event"] == "EVALUATION"
        assert audit[0]["mode"] == "dry_run"
        assert audit[0]["governance_passed"] is gov["passed"]
        assert any(row["event"] == "ALERT" and row["code"] == "SINGLE_WEIGHT" for row in audit)
        assert not any(row["event"] == "PAPER_DRYRUN" for row in audit)
        text = live_file.read_text(encoding="utf-8")
        assert "generated_at" not in text

    def test_breaker_first_trigger_audit_events(self, tmp_path):
        returns = (0.0, 0.01, -0.06, 0.02, 0.01, 0.01, 0.0, 0.01)
        run_dir = _make_run(tmp_path / "run", returns=returns)
        out_dir = tmp_path / "out"
        rc = TOOL.main(["--run", str(run_dir), "--out", str(out_dir), "--as-of", AS_OF])
        assert rc == 0
        live = _read_json(out_dir / f"live_{RUN_ID}.json")
        assert live["breaker_state_reached"] == "HARD_HALT"
        assert live["first_trigger"]["hard_halt"] == "20261223"
        audit = _read_jsonl(out_dir / "audit.jsonl")
        breaker_rows = [row for row in audit if row["event"] == "BREAKER_FIRST_TRIGGER"]
        assert [row["key"] for row in breaker_rows] == ["hard_halt"]
        assert breaker_rows[0]["date"] == "20261223"

    def test_repeat_run_byte_identical(self, tmp_path):
        run_dir = _make_run(tmp_path / "run")
        out_dir = tmp_path / "out"
        argv = ["--run", str(run_dir), "--out", str(out_dir), "--as-of", AS_OF]
        assert TOOL.main(argv) == 0
        names = [f"live_{RUN_ID}.json", "latest.json", "audit.jsonl"]
        first = {name: (out_dir / name).read_bytes() for name in names}
        assert TOOL.main(argv) == 0
        for name in names:
            assert (out_dir / name).read_bytes() == first[name]

    def test_new_as_of_appends_only_new_events_seq_contiguous(self, tmp_path):
        run_dir = _make_run(tmp_path / "run")
        out_dir = tmp_path / "out"
        assert TOOL.main(["--run", str(run_dir), "--out", str(out_dir), "--as-of", AS_OF]) == 0
        first_lines = (out_dir / "audit.jsonl").read_text(encoding="utf-8").splitlines()
        assert (
            TOOL.main(["--run", str(run_dir), "--out", str(out_dir), "--as-of", "2026-12-28"]) == 0
        )
        second_lines = (out_dir / "audit.jsonl").read_text(encoding="utf-8").splitlines()
        assert second_lines[: len(first_lines)] == first_lines
        assert len(second_lines) > len(first_lines)
        seqs = [json.loads(line)["seq"] for line in second_lines]
        assert seqs == list(range(1, len(seqs) + 1))
        new_rows = [json.loads(line) for line in second_lines[len(first_lines) :]]
        assert all(row["as_of"] == "2026-12-28" for row in new_rows)
        assert new_rows[0]["event"] == "EVALUATION"

    def test_json_flag_stdout(self, tmp_path, capsys):
        run_dir = _make_run(tmp_path / "run")
        out_dir = tmp_path / "out"
        rc = TOOL.main(["--run", str(run_dir), "--out", str(out_dir), "--as-of", AS_OF, "--json"])
        assert rc == 0
        captured = capsys.readouterr().out
        assert json.loads(captured) == _read_json(out_dir / f"live_{RUN_ID}.json")


class TestPaperMode:
    def test_paper_blocked_by_unsigned_thresholds_zero_writes(self, tmp_path, monkeypatch, capsys):
        _patch_config_dir(monkeypatch, tmp_path)
        unsigned = tmp_path / "thresholds_unsigned.json"
        unsigned.write_text(
            json.dumps(_unsigned_payload(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        run_dir = _make_run(tmp_path / "run")
        out_dir = tmp_path / "out_paper"
        rc = TOOL.main(
            [
                "--run",
                str(run_dir),
                "--out",
                str(out_dir),
                "--as-of",
                AS_OF,
                "--thresholds",
                str(unsigned),
                "--mode",
                "paper",
            ]
        )
        assert rc == 1
        assert "governance violations=" in capsys.readouterr().err
        assert not out_dir.exists()

    def test_paper_signed_shadow_and_fills(self, tmp_path, monkeypatch):
        signed = _patch_config_dir(monkeypatch, tmp_path, _signed_payload())
        run_dir = _make_run(tmp_path / "run")
        out_dir = tmp_path / "out_paper"
        argv = [
            "--run",
            str(run_dir),
            "--out",
            str(out_dir),
            "--as-of",
            AS_OF,
            "--thresholds",
            str(signed),
            "--mode",
            "paper",
        ]
        assert TOOL.main(argv) == 0
        shadow_file = out_dir / f"shadow_{RUN_ID}.json"
        shadow = _read_json(shadow_file)
        assert shadow["schema_version"] == "shadow_dryrun.v1"
        assert shadow["as_of"] == AS_OF
        assert shadow["run_id"] == RUN_ID
        assert shadow["mode"] == "paper"
        assert shadow["orders_consumed"] == 2
        assert shadow["summary"] == {
            "n_orders": 2,
            "n_matched": 1,
            "n_unfilled": 1,
            "fill_rate": 0.5,
        }
        rows = shadow["shadow_fills"]
        assert [(r["order_id"], r["status"]) for r in rows] == [
            ("O00000001", "SIMULATED_MATCH"),
            ("O00000001", "SIMULATED_MATCH"),
            ("O00000002", "UNFILLED_SHADOW"),
        ]
        assert [r["fill_id"] for r in rows] == ["F00000001", "F00000002", None]
        assert rows[0]["qty"] == 60_000
        assert rows[0]["price"] == pytest.approx(10.1)
        assert rows[0]["notional"] == pytest.approx(10.1 * 60_000)
        assert rows[0]["fill_date"] == "20261222"
        assert rows[2]["qty"] == 50_000
        assert rows[2]["price"] is None and rows[2]["notional"] is None
        assert shadow["disclaimer"] == EXPECTED_SHADOW_DISCLAIMER
        assert "O00000003" not in [r["order_id"] for r in rows]
        assert _read_jsonl(out_dir / "paper_fills.jsonl") == rows

        live = _read_json(out_dir / f"live_{RUN_ID}.json")
        assert live["mode"] == "paper"
        assert live["governance"]["passed"] is True
        assert live["governance"]["violations"] == []
        assert live["shadow"] == {
            "orders_consumed": 2,
            "summary": shadow["summary"],
            "file": str(shadow_file),
        }
        audit = _read_jsonl(out_dir / "audit.jsonl")
        paper_rows = [row for row in audit if row["event"] == "PAPER_DRYRUN"]
        assert len(paper_rows) == 1
        assert paper_rows[0]["n_orders"] == 2

        names = [f"live_{RUN_ID}.json", "latest.json", "audit.jsonl", f"shadow_{RUN_ID}.json"]
        first = {name: (out_dir / name).read_bytes() for name in names}
        first_fills = (out_dir / "paper_fills.jsonl").read_bytes()
        assert TOOL.main(argv) == 0
        for name in names:
            assert (out_dir / name).read_bytes() == first[name]
        assert (out_dir / "paper_fills.jsonl").read_bytes() == first_fills

    def test_paper_zero_orders_fill_rate_null(self, tmp_path, monkeypatch):
        signed = _patch_config_dir(monkeypatch, tmp_path, _signed_payload())
        run_dir = _make_run(tmp_path / "run", with_orders=False)
        out_dir = tmp_path / "out_paper"
        rc = TOOL.main(
            [
                "--run",
                str(run_dir),
                "--out",
                str(out_dir),
                "--as-of",
                AS_OF,
                "--thresholds",
                str(signed),
                "--mode",
                "paper",
            ]
        )
        assert rc == 0
        shadow = _read_json(out_dir / f"shadow_{RUN_ID}.json")
        assert shadow["orders_consumed"] == 0
        assert shadow["shadow_fills"] == []
        assert shadow["summary"] == {
            "n_orders": 0,
            "n_matched": 0,
            "n_unfilled": 0,
            "fill_rate": None,
        }
        assert (out_dir / "paper_fills.jsonl").read_text(encoding="utf-8") == ""


class TestErrorCodes:
    def test_missing_run_dir_returns_1(self, tmp_path, capsys):
        rc = TOOL.main(["--run", str(tmp_path / "nope"), "--as-of", AS_OF])
        assert rc == 1
        assert "error" in capsys.readouterr().err

    def test_corrupt_manifest_returns_1(self, tmp_path):
        run_dir = _make_run(tmp_path / "run")
        (run_dir / "manifest.json").write_text("{bad json", encoding="utf-8")
        rc = TOOL.main(["--run", str(run_dir), "--out", str(tmp_path / "out"), "--as-of", AS_OF])
        assert rc == 1

    def test_corrupt_audit_returns_1_zero_rewrite(self, tmp_path, capsys):
        run_dir = _make_run(tmp_path / "run")
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        (out_dir / "audit.jsonl").write_text("{bad\n", encoding="utf-8")
        rc = TOOL.main(["--run", str(run_dir), "--out", str(out_dir), "--as-of", AS_OF])
        assert rc == 1
        assert "error" in capsys.readouterr().err
        assert (out_dir / "audit.jsonl").read_text(encoding="utf-8") == "{bad\n"

    def test_invalid_as_of_returns_2(self, tmp_path, capsys):
        run_dir = _make_run(tmp_path / "run")
        rc = TOOL.main(["--run", str(run_dir), "--as-of", "2026/12/20"])
        assert rc == 2
        assert "YYYY-MM-DD" in capsys.readouterr().err

    def test_thresholds_outside_whitelist_returns_2(self, tmp_path):
        run_dir = _make_run(tmp_path / "run")
        bad = tmp_path / "thresholds.json"
        bad.write_text(json.dumps(_default_payload()), encoding="utf-8")
        rc = TOOL.main(
            [
                "--run",
                str(run_dir),
                "--out",
                str(tmp_path / "out"),
                "--as-of",
                AS_OF,
                "--thresholds",
                str(bad),
            ]
        )
        assert rc == 2

    def test_missing_required_run_is_usage_error(self):
        with pytest.raises(SystemExit) as ei:
            TOOL.main([])
        assert ei.value.code == 2


class TestStaticGuards:
    FORBIDDEN = (
        "pandas",
        "scipy",
        "pyarrow",
        "subprocess",
        "socket",
        "urllib",
        "requests",
        "http://",
        "https://",
        "broker",
        "place_order",
        "submit_order",
        "create_order",
    )

    def test_tool_sources_no_forbidden_tokens(self):
        for name in ("s6_governance.py", "s6_live_monitor.py", "s6_kill_switch.py"):
            text = (TOOLS_DIR / name).read_text(encoding="utf-8").lower()
            for token in self.FORBIDDEN:
                assert token not in text, f"{name} 含禁用词 {token!r}"

    def test_live_monitor_source_has_no_wall_clock(self):
        text = TOOL_PATH.read_text(encoding="utf-8")
        for token in ("datetime.now", "date.today"):
            assert token not in text, f"s6_live_monitor.py 含墙钟调用 {token!r}"
