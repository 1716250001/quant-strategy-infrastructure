# -*- coding: utf-8 -*-
"""L1 单测：s6_kill_switch 独立 kill switch 本地状态机（REQ-20261220-01 B7-A）。

覆盖 03 §4.4/§4.5：
    - 无状态文件 status → DISABLED 且不创建任何文件；
    - arm + 未签认阈值 → rc=1、零写入；arm + 合成签认 → ARMED + audit 1 行；
    - trigger：ARMED→TRIGGERED；DISABLED→rc=1 零变化；
    - sync --run：ARMED + 触发 run（HARD_HALT/SOFT_HALT）→ TRIGGERED source=auto；
      ARMED + 干净 run → 保持 ARMED 不追加审计；
    - halt TRIGGERED→HALTED；reset → DISABLED；
    - 重复同命令 → 幂等（state/audit 逐字节不变）；
    - 非法转移/缺 reason → rc=1 零写入；坏 state → rc=2；
    - 确定性：同序操作两次 state/audit 逐字节一致；
    - 静态扫描无 §4.1 禁用词。
"""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path

import pytest
from btf.config import thresholds as thr_mod

pytestmark = [pytest.mark.l1]

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
TOOL_PATH = TOOLS_DIR / "s6_kill_switch.py"
DEFAULT_JSON = Path(thr_mod.__file__).resolve().parent / "thresholds.v1.json"
AS_OF = "2026-12-20"
RUN_ID = "synth_ks_000000"
RUN_RETURNS = (0.0, 0.01, -0.005, 0.025, -0.01, 0.03, -0.01, 0.02)


def _load_tool():
    spec = importlib.util.spec_from_file_location("btf_s6_kill_switch_tool", TOOL_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


TOOL = _load_tool()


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


def _unsigned_config(tmp_path: Path, monkeypatch) -> None:
    """显式未签认默认配置：写 tmp thresholds.v1.json 并注入 _CONFIG_DIR。"""
    (tmp_path / "thresholds.v1.json").write_text(
        json.dumps(_unsigned_payload(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    monkeypatch.setattr(thr_mod, "_CONFIG_DIR", tmp_path)


def _signed_config(tmp_path: Path, monkeypatch) -> Path:
    (tmp_path / "thresholds.v1.json").write_text(
        DEFAULT_JSON.read_text(encoding="utf-8"), encoding="utf-8"
    )
    monkeypatch.setattr(thr_mod, "_CONFIG_DIR", tmp_path)
    path = tmp_path / "thresholds_signed.json"
    path.write_text(json.dumps(_signed_payload(), ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _make_run(
    root: Path,
    *,
    run_id: str = RUN_ID,
    returns: tuple[float, ...] = RUN_RETURNS,
    single_weight: float = 0.15,
) -> Path:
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
                "cash": round(nav * 0.85, 4),
                "market_value": round(nav * 0.15, 4),
                "total_value": round(nav, 4),
                "daily_return": ret if i else 0.0,
                "cumulative_return": round(nav / 1_000_000.0 - 1.0, 10),
                "drawdown": round(nav / peak - 1.0, 10),
                "weights": {"AAA.SZ": single_weight, "@CASH": round(1.0 - single_weight, 6)},
                "positions_qty": {"AAA.SZ": 100},
            }
        )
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
            "total_fees": 1_000.0,
            "n_fills": 0.0,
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
    (root / "fills.jsonl").write_text("", encoding="utf-8")
    (root / "rejections.jsonl").write_text("", encoding="utf-8")
    (root / "events.jsonl").write_text("", encoding="utf-8")
    return root


def _argv(state_dir: Path, *args: str, thresholds: Path | None = None, as_of: str = AS_OF):
    argv = ["--state-dir", str(state_dir), "--as-of", as_of]
    if thresholds is not None:
        argv += ["--thresholds", str(thresholds)]
    return argv + list(args)


def _state(state_dir: Path) -> dict:
    return json.loads((state_dir / "state.json").read_text(encoding="utf-8"))


def _audit(state_dir: Path) -> list[dict]:
    lines = (state_dir / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


# ═════════════════════════════════════════════════════════════
class TestStatusAndArm:
    def test_status_disabled_no_writes(self, tmp_path, capsys):
        state_dir = tmp_path / "ks"
        rc = TOOL.main(["--state-dir", str(state_dir), "--as-of", AS_OF, "status"])
        assert rc == 0
        assert "DISABLED" in capsys.readouterr().out
        assert not state_dir.exists()

    def test_arm_unsigned_governance_blocks_zero_writes(self, tmp_path, monkeypatch, capsys):
        _unsigned_config(tmp_path, monkeypatch)
        state_dir = tmp_path / "ks"
        rc = TOOL.main(["--state-dir", str(state_dir), "--as-of", AS_OF, "arm"])
        assert rc == 1
        assert "governance violations=" in capsys.readouterr().err
        assert not state_dir.exists()

    def test_arm_signed_transitions_and_files(self, tmp_path, monkeypatch, capsys):
        signed = _signed_config(tmp_path, monkeypatch)
        state_dir = tmp_path / "ks"
        rc = TOOL.main(_argv(state_dir, "arm", thresholds=signed))
        assert rc == 0
        assert _state(state_dir) == {
            "schema_version": "kill_switch.v1",
            "state": "ARMED",
            "run_id": None,
            "reason": "arm",
            "source": "manual",
            "as_of": AS_OF,
            "seq": 1,
        }
        audit = _audit(state_dir)
        assert audit == [
            {
                "seq": 1,
                "as_of": AS_OF,
                "from": "DISABLED",
                "to": "ARMED",
                "source": "manual",
                "reason": "arm",
            }
        ]
        capsys.readouterr()
        assert TOOL.main(["--state-dir", str(state_dir), "--as-of", AS_OF, "status"]) == 0
        out = capsys.readouterr().out
        assert "state=ARMED" in out
        assert '"state": "ARMED"' in out


class TestTransitions:
    def test_trigger_from_disabled_illegal_zero_writes(self, tmp_path, capsys):
        state_dir = tmp_path / "ks"
        rc = TOOL.main(
            ["--state-dir", str(state_dir), "--as-of", AS_OF, "trigger", "--reason", "manual"]
        )
        assert rc == 1
        assert "非法转移" in capsys.readouterr().err
        assert not state_dir.exists()

    def test_trigger_arm_to_triggered(self, tmp_path, monkeypatch):
        signed = _signed_config(tmp_path, monkeypatch)
        state_dir = tmp_path / "ks"
        assert TOOL.main(_argv(state_dir, "arm", thresholds=signed)) == 0
        rc = TOOL.main(_argv(state_dir, "trigger", "--reason", "manual test"))
        assert rc == 0
        state = _state(state_dir)
        assert state["state"] == "TRIGGERED"
        assert state["reason"] == "manual test"
        assert state["source"] == "manual"
        assert state["seq"] == 2
        audit = _audit(state_dir)
        assert len(audit) == 2
        assert audit[1] == {
            "seq": 2,
            "as_of": AS_OF,
            "from": "ARMED",
            "to": "TRIGGERED",
            "source": "manual",
            "reason": "manual test",
        }

    def test_sync_clean_run_keeps_armed_no_writes(self, tmp_path, monkeypatch):
        signed = _signed_config(tmp_path, monkeypatch)
        state_dir = tmp_path / "ks"
        assert TOOL.main(_argv(state_dir, "arm", thresholds=signed)) == 0
        state_bytes = (state_dir / "state.json").read_bytes()
        audit_bytes = (state_dir / "audit.jsonl").read_bytes()
        clean_run = _make_run(tmp_path / "clean")
        rc = TOOL.main(_argv(state_dir, "sync", "--run", str(clean_run), thresholds=signed))
        assert rc == 0
        assert _state(state_dir)["state"] == "ARMED"
        assert (state_dir / "state.json").read_bytes() == state_bytes
        assert (state_dir / "audit.jsonl").read_bytes() == audit_bytes

    @pytest.mark.parametrize(
        ("returns", "expected_key"),
        [
            ((0.0, 0.01, -0.06, 0.02, 0.01, 0.01, 0.0, 0.01), "hard_halt"),
            ((0.0, 0.01, -0.04, 0.02, 0.01, 0.01, 0.0, 0.01), "soft_halt"),
        ],
    )
    def test_sync_triggered_run_auto_triggers(self, tmp_path, monkeypatch, returns, expected_key):
        signed = _signed_config(tmp_path, monkeypatch)
        state_dir = tmp_path / "ks"
        assert TOOL.main(_argv(state_dir, "arm", thresholds=signed)) == 0
        trigger_run = _make_run(tmp_path / "halt", returns=returns)
        rc = TOOL.main(_argv(state_dir, "sync", "--run", str(trigger_run), thresholds=signed))
        assert rc == 0
        state = _state(state_dir)
        assert state["state"] == "TRIGGERED"
        assert state["source"] == "auto"
        assert state["reason"] == f"auto:{expected_key}"
        assert state["run_id"] == RUN_ID
        assert state["seq"] == 2
        audit = _audit(state_dir)
        assert audit[1]["from"] == "ARMED"
        assert audit[1]["to"] == "TRIGGERED"
        assert audit[1]["source"] == "auto"
        assert audit[1]["reason"] == f"auto:{expected_key}"
        assert audit[1]["run_id"] == RUN_ID

        # 非 ARMED：只读评估、状态不变、不再追加
        state_bytes = (state_dir / "state.json").read_bytes()
        audit_bytes = (state_dir / "audit.jsonl").read_bytes()
        assert (
            TOOL.main(_argv(state_dir, "sync", "--run", str(trigger_run), thresholds=signed)) == 0
        )
        assert (state_dir / "state.json").read_bytes() == state_bytes
        assert (state_dir / "audit.jsonl").read_bytes() == audit_bytes

    def test_halt_and_reset_flow(self, tmp_path, monkeypatch):
        signed = _signed_config(tmp_path, monkeypatch)
        state_dir = tmp_path / "ks"
        assert TOOL.main(_argv(state_dir, "arm", thresholds=signed)) == 0
        assert TOOL.main(_argv(state_dir, "trigger", "--reason", "manual test")) == 0
        assert TOOL.main(_argv(state_dir, "halt", "--reason", "manual halt")) == 0
        state = _state(state_dir)
        assert state["state"] == "HALTED"
        assert state["reason"] == "manual halt"
        assert state["seq"] == 3
        audit = _audit(state_dir)
        assert audit[2]["from"] == "TRIGGERED" and audit[2]["to"] == "HALTED"

        assert TOOL.main(_argv(state_dir, "reset", "--reason", "manual reset")) == 0
        state = _state(state_dir)
        assert state["state"] == "DISABLED"
        assert state["reason"] == "manual reset"
        assert state["run_id"] is None
        assert state["seq"] == 4
        audit = _audit(state_dir)
        assert audit[3]["from"] == "HALTED" and audit[3]["to"] == "DISABLED"

        # 已是 DISABLED：reset 幂等 no-op
        state_bytes = (state_dir / "state.json").read_bytes()
        audit_bytes = (state_dir / "audit.jsonl").read_bytes()
        assert TOOL.main(_argv(state_dir, "reset", "--reason", "manual reset")) == 0
        assert (state_dir / "state.json").read_bytes() == state_bytes
        assert (state_dir / "audit.jsonl").read_bytes() == audit_bytes

    def test_halt_from_armed_allowed_and_from_disabled_illegal(self, tmp_path, monkeypatch):
        signed = _signed_config(tmp_path, monkeypatch)
        state_dir = tmp_path / "ks"
        assert TOOL.main(_argv(state_dir, "halt", "--reason", "x")) == 1
        assert not state_dir.exists()
        assert TOOL.main(_argv(state_dir, "arm", thresholds=signed)) == 0
        assert TOOL.main(_argv(state_dir, "halt", "--reason", "manual halt")) == 0
        assert _state(state_dir)["state"] == "HALTED"

    def test_idempotent_repeats(self, tmp_path, monkeypatch):
        signed = _signed_config(tmp_path, monkeypatch)
        state_dir = tmp_path / "ks"
        assert TOOL.main(_argv(state_dir, "arm", thresholds=signed)) == 0
        state_bytes = (state_dir / "state.json").read_bytes()
        audit_bytes = (state_dir / "audit.jsonl").read_bytes()
        assert TOOL.main(_argv(state_dir, "arm", thresholds=signed)) == 0
        assert (state_dir / "state.json").read_bytes() == state_bytes
        assert (state_dir / "audit.jsonl").read_bytes() == audit_bytes

        assert TOOL.main(_argv(state_dir, "trigger", "--reason", "dup")) == 0
        state_bytes = (state_dir / "state.json").read_bytes()
        audit_bytes = (state_dir / "audit.jsonl").read_bytes()
        assert TOOL.main(_argv(state_dir, "trigger", "--reason", "dup")) == 0
        assert (state_dir / "state.json").read_bytes() == state_bytes
        assert (state_dir / "audit.jsonl").read_bytes() == audit_bytes


class TestErrorsAndDeterminism:
    def test_missing_or_blank_reason_and_illegal_reset_zero_writes(self, tmp_path, monkeypatch):
        signed = _signed_config(tmp_path, monkeypatch)
        state_dir = tmp_path / "ks"
        assert TOOL.main(_argv(state_dir, "arm", thresholds=signed)) == 0
        state_bytes = (state_dir / "state.json").read_bytes()
        audit_bytes = (state_dir / "audit.jsonl").read_bytes()
        assert TOOL.main(_argv(state_dir, "trigger")) == 1
        assert TOOL.main(_argv(state_dir, "trigger", "--reason", "   ")) == 1
        assert TOOL.main(_argv(state_dir, "halt", "--reason", "")) == 1
        assert TOOL.main(_argv(state_dir, "reset", "--reason", "x")) == 1
        assert (state_dir / "state.json").read_bytes() == state_bytes
        assert (state_dir / "audit.jsonl").read_bytes() == audit_bytes

    def test_bad_state_returns_2(self, tmp_path):
        state_dir = tmp_path / "ks"
        state_dir.mkdir()
        (state_dir / "state.json").write_text("{bad", encoding="utf-8")
        assert TOOL.main(["--state-dir", str(state_dir), "--as-of", AS_OF, "status"]) == 2
        (state_dir / "state.json").write_text(
            json.dumps(
                {
                    "schema_version": "kill_switch.v1",
                    "state": "BOGUS",
                    "run_id": None,
                    "reason": "x",
                    "source": "manual",
                    "as_of": AS_OF,
                    "seq": 1,
                }
            ),
            encoding="utf-8",
        )
        assert TOOL.main(["--state-dir", str(state_dir), "--as-of", AS_OF, "status"]) == 2

    def test_invalid_as_of_returns_2(self, tmp_path, capsys):
        rc = TOOL.main(["--state-dir", str(tmp_path / "ks"), "--as-of", "2026/12/20", "status"])
        assert rc == 2
        assert "YYYY-MM-DD" in capsys.readouterr().err

    def test_thresholds_outside_whitelist_returns_2(self, tmp_path):
        bad = tmp_path / "thresholds.json"
        bad.write_text(json.dumps(_default_payload()), encoding="utf-8")
        rc = TOOL.main(_argv(tmp_path / "ks", "arm", thresholds=bad))
        assert rc == 2

    def test_sync_bad_run_returns_1(self, tmp_path, monkeypatch):
        signed = _signed_config(tmp_path, monkeypatch)
        state_dir = tmp_path / "ks"
        rc = TOOL.main(_argv(state_dir, "sync", "--run", str(tmp_path / "nope"), thresholds=signed))
        assert rc == 1
        assert not state_dir.exists()

    def test_determinism_two_sequences_byte_identical(self, tmp_path, monkeypatch):
        signed = _signed_config(tmp_path, monkeypatch)

        def run_sequence(base: Path) -> tuple[bytes, bytes]:
            state_dir = base / "ks"
            assert TOOL.main(_argv(state_dir, "arm", thresholds=signed)) == 0
            assert TOOL.main(_argv(state_dir, "trigger", "--reason", "det")) == 0
            assert TOOL.main(_argv(state_dir, "halt", "--reason", "det-halt")) == 0
            assert TOOL.main(_argv(state_dir, "reset", "--reason", "det-reset")) == 0
            return (
                (state_dir / "state.json").read_bytes(),
                (state_dir / "audit.jsonl").read_bytes(),
            )

        first = run_sequence(tmp_path / "a")
        second = run_sequence(tmp_path / "b")
        assert first == second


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
