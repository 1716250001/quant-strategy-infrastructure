# -*- coding: utf-8 -*-
"""L1 单测：s6_monitor 迁移工具（REQ-20261218-02 D2 / B6-2）。

覆盖 03 §12.4/§12.6：
    - 确定性：不写墙钟、两次运行 `monitor_<run_id>.json` 与 `latest.json` 逐字节一致；
    - `L5_single_weight_p1` 三态（策略宽于硬上限 / 更严 / 缺省）+ `wide_policy_warning`；
    - `TOTAL_COST_HIGH`/`PSR_LOW`/`DSR_LOW` 阈值全部来自 thresholds.v1（配置值双向触发）；
    - 过期/停用规则不参与告警；`thresholds_meta` 含来源/版本/哈希/审批/到期；
    - 退出码 0/1/2（run 缺失/解析失败 → 1；用法/阈值配置错 → 2）；
    - 仅 stdlib+numpy+btf（源码无阈值魔数；子进程屏蔽 pandas/scipy 仍可跑）。
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest
from btf.config import thresholds as thr_mod
from btf.config.thresholds import load_thresholds

pytestmark = [pytest.mark.l1]

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
TOOL_PATH = TOOLS_DIR / "s6_monitor.py"
DEFAULT_JSON = Path(thr_mod.__file__).resolve().parent / "thresholds.v1.json"
AS_OF = "2026-12-18"
RUN_ID = "synth_000000"
RUN_RETURNS = (0.0, 0.01, -0.005, 0.025, -0.01, 0.03, -0.01, 0.02)


def _load_tool():
    spec = importlib.util.spec_from_file_location("btf_s6_monitor_tool", TOOL_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


TOOL = _load_tool()


def _default_payload() -> dict:
    return json.loads(DEFAULT_JSON.read_text(encoding="utf-8"))


def _rule(payload: dict, rule_id: str) -> dict:
    return next(r for r in payload["rules"] if r["id"] == rule_id)


def _patch_config_dir(monkeypatch, tmp_path: Path) -> None:
    """把阈值配置目录指向 tmp（白名单内）并放置默认文件副本。"""
    (tmp_path / "thresholds.v1.json").write_text(
        DEFAULT_JSON.read_text(encoding="utf-8"), encoding="utf-8"
    )
    monkeypatch.setattr(thr_mod, "_CONFIG_DIR", tmp_path)


def _write_override(tmp_path: Path, mutate) -> Path:
    payload = _default_payload()
    mutate(payload)
    path = tmp_path / "thresholds_test.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _make_run(
    root: Path,
    *,
    run_id: str = RUN_ID,
    strategy_max_weight: float | None = 1.0,
    single_weight: float = 0.6,
    fees_total: float = 10_000.0,
    n_rejections: int = 0,
    max_drawdown: float = -0.02,
    returns: tuple[float, ...] = RUN_RETURNS,
) -> Path:
    """合成最小 run 目录（manifest/metrics/snapshots/fills/rejections/events/data_quality）。"""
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
    fee_each = fees_total / 2.0
    fills = [
        {
            "fill_id": "F00000001",
            "order_id": "O00000001",
            "symbol": "AAA.SZ",
            "side": "buy",
            "qty": 100_000,
            "price": 10.1,
            "ref_price": 10.0,
            "fee": {
                "commission": fee_each,
                "stamp_duty": 0.0,
                "transfer_fee": 0.0,
                "total": fee_each,
            },
            "fill_date": snaps[1]["date"],
            "fill_timing": "open",
        },
        {
            "fill_id": "F00000002",
            "order_id": "O00000002",
            "symbol": "AAA.SZ",
            "side": "sell",
            "qty": 100_000,
            "price": 9.9,
            "ref_price": 10.0,
            "fee": {
                "commission": fee_each,
                "stamp_duty": 0.0,
                "transfer_fee": 0.0,
                "total": fee_each,
            },
            "fill_date": snaps[2]["date"],
            "fill_timing": "open",
        },
    ]
    rejections = [
        {
            "order": {
                "order_id": f"OR{i}",
                "symbol": "AAA.SZ",
                "side": "buy",
                "order_type": "market",
                "qty": 100,
                "limit_price": None,
                "created_at": snaps[1]["date"],
                "tif": "day",
                "tag": None,
            },
            "code": "insufficient_cash",
            "message": "现金不足",
        }
        for i in range(n_rejections)
    ]
    events = [
        {"seq": i + 1, "kind": "market_open", "payload": {"date": s["date"]}}
        for i, s in enumerate(snaps)
    ]
    events.append({"seq": len(events) + 1, "kind": "order_submitted", "payload": {}})
    events.append({"seq": len(events) + 1, "kind": "order_submitted", "payload": {}})

    risk_rules = []
    if strategy_max_weight is not None:
        risk_rules.append(
            {"name": "max_weight", "params": {"max_weight": strategy_max_weight, "strict": True}}
        )
    manifest = {
        "run_id": run_id,
        "status": "COMPLETED",
        "is_empty": False,
        "error": None,
        "config_hash": "sha256:synth",
        "seed": {"master": 1},
        "metrics_digest": "sha256:synth",
        "code_version": {"git_commit": "synth", "dirty": False, "package_version": "btf==7.0.0"},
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
            "risk": {"rules": risk_rules},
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
            "max_drawdown": max_drawdown,
            "fee_ratio": 0.01,
            "total_fees": fees_total,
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
    (root / "rejections.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rejections) + "\n", encoding="utf-8"
    )
    (root / "events.jsonl").write_text(
        "\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n", encoding="utf-8"
    )
    return root


def _run(tmp_path: Path, run_dir: Path, *extra: str, out_name: str = "out") -> tuple[int, Path]:
    out_dir = tmp_path / out_name
    argv = ["--run", str(run_dir), "--out", str(out_dir), "--as-of", AS_OF, *extra]
    rc = TOOL.main(argv)
    return rc, out_dir


def _monitor(out_dir: Path, run_id: str = RUN_ID) -> dict:
    return json.loads((out_dir / f"monitor_{run_id}.json").read_text(encoding="utf-8"))


def _alerts(payload: dict) -> list[dict]:
    return payload["alerts"]


def _codes(payload: dict) -> list[str]:
    return [a["code"] for a in payload["alerts"]]


# ═════════════════════════════════════════════════════════════
class TestOutputAndDeterminism:
    def test_schema_keys_and_byte_identical_twice(self, tmp_path):
        run_dir = _make_run(tmp_path / "run")
        out_dir = tmp_path / "out"
        argv = ["--run", str(run_dir), "--out", str(out_dir), "--as-of", AS_OF]
        assert TOOL.main(argv) == 0
        mon_file = out_dir / f"monitor_{RUN_ID}.json"
        latest_file = out_dir / "latest.json"
        first_mon = mon_file.read_bytes()
        first_latest = latest_file.read_bytes()
        assert TOOL.main(argv) == 0
        assert mon_file.read_bytes() == first_mon
        assert latest_file.read_bytes() == first_latest

        text = first_mon.decode("utf-8")
        assert "generated_at" not in text
        payload = json.loads(text)
        assert set(payload) == {
            "schema_version",
            "phase",
            "as_of",
            "run",
            "thresholds",
            "thresholds_meta",
            "layers",
            "alerts",
            "alert_summary",
            "circuit_breaker_simulation",
            "disclaimer",
        }
        assert payload["schema_version"] == "monitor.v1"
        assert payload["phase"] == "S6-Phase1"
        assert payload["as_of"] == AS_OF
        assert payload["run"]["run_id"] == RUN_ID
        assert payload["run"]["n_days"] == len(RUN_RETURNS)
        assert set(payload["layers"]) == {
            "L1_infrastructure",
            "L2_market_data",
            "L3_strategy_signal",
            "L4_orders",
            "L5_exposure",
            "L6_pnl_cost",
        }
        assert len(payload["thresholds"]) == 14
        assert set(payload["thresholds_meta"]) == {
            "schema_version",
            "file_version",
            "file_sha256",
            "source",
            "rules",
        }
        assert len(payload["thresholds_meta"]["rules"]) == 14
        latest = json.loads(first_latest.decode("utf-8"))
        assert set(latest) == {"schema_version", "run_id", "file", "as_of"}
        assert latest["run_id"] == RUN_ID and latest["as_of"] == AS_OF
        assert latest["file"] == str(mon_file)

    def test_default_as_of_from_last_snapshot(self, tmp_path):
        run_dir = _make_run(tmp_path / "run")
        out_dir = tmp_path / "out"
        rc = TOOL.main(["--run", str(run_dir), "--out", str(out_dir)])
        assert rc == 0
        payload = _monitor(out_dir)
        assert payload["as_of"] == "2026-12-28"

    def test_json_flag_stdout(self, tmp_path, capsys):
        run_dir = _make_run(tmp_path / "run")
        rc, out_dir = _run(tmp_path, run_dir, "--json")
        assert rc == 0
        captured = capsys.readouterr().out
        assert json.loads(captured) == _monitor(out_dir)

    def test_console_summary_without_json(self, tmp_path, capsys):
        run_dir = _make_run(tmp_path / "run")
        rc, _out_dir = _run(tmp_path, run_dir)
        assert rc == 0
        out = capsys.readouterr().out
        assert "[ok]" in out and "P0" in out


class TestThresholdsMeta:
    def test_meta_carries_source_version_hash_governance(self, tmp_path):
        run_dir = _make_run(tmp_path / "run")
        rc, out_dir = _run(tmp_path, run_dir)
        assert rc == 0
        payload = _monitor(out_dir)
        meta = payload["thresholds_meta"]
        cfg = load_thresholds(as_of=AS_OF)
        assert meta["schema_version"] == "thresholds.v1"
        assert meta["file_version"] == 2
        assert meta["file_sha256"] == cfg.file_sha256
        assert meta["source"] == "default"
        for rule_id, entry in meta["rules"].items():
            assert entry["owner"] == "风控负责人"
            assert entry["approver"] == "用户授权（2026-12-20）"
            assert entry["expiry"] == "2027-03-31"
            assert entry["expired"] is False
            assert entry["severity"] in {"P0", "P1", "P2", "P3"}
            assert entry["action"] in {
                "ALERT_ONLY",
                "THROTTLE",
                "SOFT_HALT",
                "HARD_HALT",
                "BLOCK_OPEN",
            }
            if rule_id != "L5_single_weight_p1":
                assert entry["strategy_value"] is None
                assert entry["hard_limit"] is None
                assert entry["wide_policy_warning"] is False
                assert entry["effective"] is True
        l5 = meta["rules"]["L5_single_weight_p1"]
        assert l5["source"] == "hard_limit"
        assert l5["value"] == pytest.approx(0.20)
        assert l5["hard_limit"] == pytest.approx(0.20)


class TestL5HardLimit:
    def test_strategy_wider_than_hard_limit(self, tmp_path):
        run_dir = _make_run(tmp_path / "run", strategy_max_weight=1.0, single_weight=0.6)
        rc, out_dir = _run(tmp_path, run_dir)
        assert rc == 0
        payload = _monitor(out_dir)
        assert payload["thresholds"]["L5_single_weight_p1"] == pytest.approx(0.20)
        meta = payload["thresholds_meta"]["rules"]["L5_single_weight_p1"]
        assert meta["strategy_value"] == pytest.approx(1.0)
        assert meta["hard_limit"] == pytest.approx(0.20)
        assert meta["effective"] == pytest.approx(0.20)
        assert meta["wide_policy_warning"] is True
        hits = [a for a in _alerts(payload) if a["code"] == "SINGLE_WEIGHT"]
        assert len(hits) == 1
        assert hits[0]["level"] == "P1" and hits[0]["layer"] == "L5"
        assert hits[0]["threshold"] == pytest.approx(0.20)
        assert hits[0]["value"] == pytest.approx(0.6)

    def test_strategy_stricter_than_hard_limit(self, tmp_path):
        run_dir = _make_run(tmp_path / "run", strategy_max_weight=0.10, single_weight=0.6)
        rc, out_dir = _run(tmp_path, run_dir)
        assert rc == 0
        payload = _monitor(out_dir)
        assert payload["thresholds"]["L5_single_weight_p1"] == pytest.approx(0.10)
        meta = payload["thresholds_meta"]["rules"]["L5_single_weight_p1"]
        assert meta["strategy_value"] == pytest.approx(0.10)
        assert meta["effective"] == pytest.approx(0.10)
        assert meta["wide_policy_warning"] is False
        hits = [a for a in _alerts(payload) if a["code"] == "SINGLE_WEIGHT"]
        assert len(hits) == 1 and hits[0]["threshold"] == pytest.approx(0.10)

    def test_missing_strategy_rule_uses_hard_limit(self, tmp_path):
        run_dir = _make_run(tmp_path / "run", strategy_max_weight=None, single_weight=0.6)
        rc, out_dir = _run(tmp_path, run_dir)
        assert rc == 0
        payload = _monitor(out_dir)
        meta = payload["thresholds_meta"]["rules"]["L5_single_weight_p1"]
        assert meta["strategy_value"] is None
        assert meta["effective"] == pytest.approx(0.20)
        assert meta["wide_policy_warning"] is False
        assert payload["thresholds"]["L5_single_weight_p1"] == pytest.approx(0.20)
        hits = [a for a in _alerts(payload) if a["code"] == "SINGLE_WEIGHT"]
        assert len(hits) == 1 and hits[0]["threshold"] == pytest.approx(0.20)

    def test_below_effective_threshold_no_alert(self, tmp_path):
        run_dir = _make_run(tmp_path / "run", strategy_max_weight=1.0, single_weight=0.15)
        rc, out_dir = _run(tmp_path, run_dir)
        assert rc == 0
        payload = _monitor(out_dir)
        assert payload["thresholds_meta"]["rules"]["L5_single_weight_p1"]["wide_policy_warning"]
        assert "SINGLE_WEIGHT" not in _codes(payload)


class TestConfigDrivenAlerts:
    def test_total_cost_high_two_directions(self, tmp_path, monkeypatch):
        _patch_config_dir(monkeypatch, tmp_path)
        # 低成本 run：不触发
        low_run = _make_run(tmp_path / "low", fees_total=1_000.0)
        rc, out_low = _run(tmp_path, low_run, out_name="out_low")
        assert rc == 0
        assert "TOTAL_COST_HIGH" not in _codes(_monitor(out_low))
        # 高成本 run（费用 10 万 + 价内滑点 2 万）→ 触发，阈值来自配置 0.05
        high_run = _make_run(tmp_path / "high", fees_total=100_000.0)
        rc, out_high = _run(tmp_path, high_run, out_name="out_high")
        assert rc == 0
        payload = _monitor(out_high)
        hits = [a for a in _alerts(payload) if a["code"] == "TOTAL_COST_HIGH"]
        assert len(hits) == 1
        assert hits[0]["threshold"] == pytest.approx(
            payload["thresholds_meta"]["rules"]["L6_total_cost_high"]["value"]
        )
        assert hits[0]["level"] == "P2" and hits[0]["layer"] == "L6"
        # 配置阈值调高 → 同一高成本 run 不再触发（证明非硬编码）
        path = _write_override(
            tmp_path,
            lambda p: _rule(p, "L6_total_cost_high").update(
                {
                    "threshold": 0.5,
                    "version": 1,
                    "change_log": [{**_rule(p, "L6_total_cost_high")["change_log"][0], "to": 0.5}],
                }
            ),
        )
        rc, out_high2 = _run(tmp_path, high_run, "--thresholds", str(path), out_name="out_h2")
        assert rc == 0
        assert "TOTAL_COST_HIGH" not in _codes(_monitor(out_high2))

    def test_psr_dsr_from_config_two_directions(self, tmp_path, monkeypatch):
        _patch_config_dir(monkeypatch, tmp_path)
        run_dir = _make_run(tmp_path / "run")
        # 下界 1.01（PSR/DSR ≤ 1）→ 必触发；上界收紧为负 → 不触发
        trigger_path = _write_override(
            tmp_path,
            lambda p: (
                _rule(p, "L6_psr_low").update(
                    {
                        "threshold": 1.01,
                        "version": 1,
                        "change_log": [{**_rule(p, "L6_psr_low")["change_log"][0], "to": 1.01}],
                    }
                ),
                _rule(p, "L6_dsr_low").update(
                    {
                        "threshold": 1.01,
                        "version": 1,
                        "change_log": [{**_rule(p, "L6_dsr_low")["change_log"][0], "to": 1.01}],
                    }
                ),
            ),
        )
        rc, out_t = _run(tmp_path, run_dir, "--thresholds", str(trigger_path), out_name="out_t")
        assert rc == 0
        pt = _monitor(out_t)
        psr_hits = [a for a in _alerts(pt) if a["code"] == "PSR_LOW"]
        dsr_hits = [a for a in _alerts(pt) if a["code"] == "DSR_LOW"]
        assert len(psr_hits) == 1 and psr_hits[0]["threshold"] == pytest.approx(1.01)
        assert len(dsr_hits) == 1 and dsr_hits[0]["threshold"] == pytest.approx(1.01)
        assert psr_hits[0]["value"] == pytest.approx(pt["layers"]["L6_pnl_cost"]["psr_zero"])
        assert dsr_hits[0]["value"] == pytest.approx(pt["layers"]["L6_pnl_cost"]["dsr_n5"])
        # 对应 meta value 同步来自配置
        assert pt["thresholds_meta"]["rules"]["L6_psr_low"]["value"] == pytest.approx(1.01)
        assert pt["thresholds_meta"]["rules"]["L6_dsr_low"]["value"] == pytest.approx(1.01)

        no_path = _write_override(
            tmp_path,
            lambda p: (
                _rule(p, "L6_psr_low").update(
                    {
                        "threshold": -0.01,
                        "version": 1,
                        "change_log": [{**_rule(p, "L6_psr_low")["change_log"][0], "to": -0.01}],
                    }
                ),
                _rule(p, "L6_dsr_low").update(
                    {
                        "threshold": -0.01,
                        "version": 1,
                        "change_log": [{**_rule(p, "L6_dsr_low")["change_log"][0], "to": -0.01}],
                    }
                ),
            ),
        )
        rc, out_n = _run(tmp_path, run_dir, "--thresholds", str(no_path), out_name="out_n")
        assert rc == 0
        assert "PSR_LOW" not in _codes(_monitor(out_n))
        assert "DSR_LOW" not in _codes(_monitor(out_n))

    def test_expired_and_disabled_rules_are_skipped(self, tmp_path, monkeypatch):
        _patch_config_dir(monkeypatch, tmp_path)
        run_dir = _make_run(tmp_path / "run", fees_total=100_000.0)

        def _expire(payload: dict) -> None:
            payload["effective_from"] = "2020-01-01"
            rule = _rule(payload, "L6_total_cost_high")
            rule["effective_from"] = "2020-01-01"
            rule["expiry"] = "2021-01-01"

        exp_path = _write_override(tmp_path, _expire)
        rc, out_e = _run(tmp_path, run_dir, "--thresholds", str(exp_path), out_name="out_e")
        assert rc == 0
        pe = _monitor(out_e)
        assert "TOTAL_COST_HIGH" not in _codes(pe)
        meta = pe["thresholds_meta"]["rules"]["L6_total_cost_high"]
        assert meta["expired"] is True and meta["effective"] is False
        assert meta["expiry"] == "2021-01-01"
        # 其他规则仍生效（未被过期阻断）
        assert pe["thresholds_meta"]["rules"]["L5_single_weight_p1"]["expired"] is False

        def _disable(payload: dict) -> None:
            _rule(payload, "L6_total_cost_high")["enabled"] = False

        dis_path = _write_override(tmp_path, _disable)
        rc, out_d = _run(tmp_path, run_dir, "--thresholds", str(dis_path), out_name="out_d")
        assert rc == 0
        pd = _monitor(out_d)
        assert "TOTAL_COST_HIGH" not in _codes(pd)
        assert pd["thresholds_meta"]["rules"]["L6_total_cost_high"]["effective"] is False

    def test_reject_rate_and_breaker(self, tmp_path):
        run_dir = _make_run(tmp_path / "run", n_rejections=2)
        rc, out_dir = _run(tmp_path, run_dir)
        assert rc == 0
        payload = _monitor(out_dir)
        hits = [a for a in _alerts(payload) if a["code"] == "REJECT_RATE_P0"]
        assert len(hits) == 1
        assert hits[0]["level"] == "P0"
        assert hits[0]["threshold"] == pytest.approx(0.10)
        assert payload["layers"]["L4_orders"]["reject_rate"] == pytest.approx(0.5)
        breaker = payload["circuit_breaker_simulation"]
        assert breaker["triggered"]["throttle"] is True
        assert breaker["first_trigger"]["throttle"] == "run-level"
        assert breaker["thresholds"]["reject_rate_p1"] == pytest.approx(0.05)

    def test_daily_loss_and_breaker_hard(self, tmp_path):
        returns = (0.0, 0.01, -0.06, 0.02, 0.01, 0.01, 0.0, 0.01)
        run_dir = _make_run(tmp_path / "run", returns=returns)
        rc, out_dir = _run(tmp_path, run_dir)
        assert rc == 0
        payload = _monitor(out_dir)
        hits = [a for a in _alerts(payload) if a["code"] == "DAILY_LOSS_P0"]
        assert len(hits) == 1 and hits[0]["threshold"] == pytest.approx(-0.05)
        breaker = payload["circuit_breaker_simulation"]
        assert breaker["triggered"]["hard_halt"] is True
        assert breaker["state_reached"] == "HARD_HALT"
        assert breaker["days_breached"]["hard"] >= 1
        assert breaker["thresholds"]["hard_halt"] == pytest.approx(-0.15)


class TestErrorCodes:
    def test_missing_run_dir_returns_1(self, tmp_path, capsys):
        rc = TOOL.main(["--run", str(tmp_path / "nope"), "--out", str(tmp_path / "out")])
        assert rc == 1
        assert "error" in capsys.readouterr().err

    def test_missing_manifest_returns_1(self, tmp_path, capsys):
        run_dir = tmp_path / "empty_run"
        run_dir.mkdir()
        rc = TOOL.main(["--run", str(run_dir), "--out", str(tmp_path / "out"), "--as-of", AS_OF])
        assert rc == 1
        assert "manifest.json" in capsys.readouterr().err

    def test_corrupt_manifest_returns_1(self, tmp_path):
        run_dir = _make_run(tmp_path / "run")
        (run_dir / "manifest.json").write_text("{bad json", encoding="utf-8")
        rc = TOOL.main(["--run", str(run_dir), "--out", str(tmp_path / "out"), "--as-of", AS_OF])
        assert rc == 1

    def test_corrupt_snapshots_returns_1(self, tmp_path):
        run_dir = _make_run(tmp_path / "run")
        (run_dir / "snapshots.jsonl").write_text("{bad\n", encoding="utf-8")
        rc = TOOL.main(["--run", str(run_dir), "--out", str(tmp_path / "out"), "--as-of", AS_OF])
        assert rc == 1

    def test_thresholds_outside_whitelist_returns_2(self, tmp_path):
        run_dir = _make_run(tmp_path / "run")
        bad_path = tmp_path / "thresholds.json"
        bad_path.write_text(json.dumps(_default_payload()), encoding="utf-8")
        rc = TOOL.main(
            [
                "--run",
                str(run_dir),
                "--out",
                str(tmp_path / "out"),
                "--as-of",
                AS_OF,
                "--thresholds",
                str(bad_path),
            ]
        )
        assert rc == 2

    def test_invalid_thresholds_json_returns_2(self, tmp_path, monkeypatch):
        _patch_config_dir(monkeypatch, tmp_path)
        bad = tmp_path / "thresholds_bad.json"
        bad.write_text("{not-json", encoding="utf-8")
        run_dir = _make_run(tmp_path / "run")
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

    def test_invalid_as_of_returns_2(self, tmp_path, capsys):
        run_dir = _make_run(tmp_path / "run")
        rc = TOOL.main(
            ["--run", str(run_dir), "--out", str(tmp_path / "out"), "--as-of", "2026/12/18"]
        )
        assert rc == 2
        assert "YYYY-MM-DD" in capsys.readouterr().err

    def test_missing_required_run_is_usage_error(self):
        with pytest.raises(SystemExit) as ei:
            TOOL.main([])
        assert ei.value.code == 2


class TestDependenciesAndLiterals:
    FORBIDDEN_LITERALS = (
        "0.05",
        "0.95",
        "0.10",
        "0.20",
        "0.30",
        "-0.03",
        "-0.05",
        "-0.08",
        "-0.15",
        "0.80",
        "1.05",
    )

    def test_source_has_no_threshold_magic_or_banned_imports(self):
        source = TOOL_PATH.read_text(encoding="utf-8")
        for lit in self.FORBIDDEN_LITERALS:
            assert lit not in source, f"s6_monitor.py 含阈值字面量 {lit!r}"
        for banned in ("pandas", "scipy", "pyarrow"):
            assert banned not in source, f"s6_monitor.py 不得依赖 {banned}"
        assert "from btf.analytics.inference import dsr_from_returns, psr_from_returns" in source
        assert "load_thresholds(" in source

    def test_runs_with_pandas_scipy_blocked_in_subprocess(self, tmp_path):
        run_dir = _make_run(tmp_path / "run")
        out_dir = tmp_path / "out"
        code = (
            "import sys\n"
            "sys.modules['pandas'] = None\n"
            "sys.modules['scipy'] = None\n"
            "import importlib.util\n"
            f"spec = importlib.util.spec_from_file_location('s6m', {str(TOOL_PATH)!r})\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(mod)\n"
            "rc = mod.main(['--run', sys.argv[1], '--out', sys.argv[2], '--as-of', '2026-12-18'])\n"
            "raise SystemExit(rc)\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code, str(run_dir), str(out_dir)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr[-500:]
        assert (out_dir / f"monitor_{RUN_ID}.json").is_file()
