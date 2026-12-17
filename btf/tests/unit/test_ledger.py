# -*- coding: utf-8 -*-
"""中央实验台账单测（REQ-20261217-01；T5：append-only / 并发 / 坏行 fail-loud / N 口径）。"""

from __future__ import annotations

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest
from btf.experiment import ledger

pytestmark = [pytest.mark.l1]

ROOT = Path(__file__).resolve().parents[2]


def _record(**overrides):
    rec = {
        "schema_version": ledger.LEDGER_SCHEMA_VERSION,
        "ts_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "run_id": "20261217_000000_aaaaaa",
        "strategy": "pkg.strat:Alpha",
        "params_hash": "sha256:" + "a" * 64,
        "params": {"window": 20},
        "command": "bt run --config cfg.yaml",
        "script": "bt run",
        "n_trials_batch": 1,
        "result_summary": {"sharpe_ratio": 1.2},
        "counted_in_N": True,
        "n_scope": "narrow",
        "operator": "researcher",
        "note": "",
    }
    rec.update(overrides)
    return rec


class TestValidateRecord:
    def test_valid_record_passes(self):
        ledger.validate_record(_record())

    @pytest.mark.parametrize(
        "field,value",
        [
            ("schema_version", "experiment_log.v0"),
            ("ts_utc", "2026-12-17 08:00:00"),
            ("run_id", ""),
            ("strategy", "   "),
            ("params", []),
            ("n_trials_batch", -1),
            ("n_trials_batch", True),
            ("result_summary", "x"),
            ("counted_in_N", "true"),
            ("n_scope", "global"),
            ("note", None),
            ("operator", ""),
        ],
    )
    def test_invalid_field_rejected(self, field, value):
        with pytest.raises(ledger.LedgerError) as ei:
            ledger.validate_record(_record(**{field: value}))
        assert field in str(ei.value)

    def test_extra_keys_allowed(self):
        ledger.validate_record(_record(extra={"k": 1}))


class TestAppendRead:
    def test_missing_file_returns_empty(self, tmp_path):
        assert ledger.read_records(tmp_path / "nope.jsonl") == []

    def test_append_read_roundtrip(self, tmp_path):
        path = tmp_path / "log" / "experiments.jsonl"
        rec = _record()
        appended = ledger.append_record(path, rec)
        assert appended == rec
        assert ledger.read_records(path) == [rec]
        assert not (path.parent / (path.name + ".lock")).exists()

    def test_middle_blank_line_fails_loud(self, tmp_path):
        path = tmp_path / "experiments.jsonl"
        ledger.append_record(path, _record())
        with path.open("a", encoding="utf-8") as fh:
            fh.write("\n")
        ledger.append_record(path, _record(run_id="r2"))
        with pytest.raises(ledger.LedgerError) as ei:
            ledger.read_records(path)
        assert "第 2 行" in str(ei.value)

    def test_corrupt_json_line_fails_loud_with_lineno(self, tmp_path):
        path = tmp_path / "experiments.jsonl"
        ledger.append_record(path, _record())
        with path.open("a", encoding="utf-8") as fh:
            fh.write("{bad json\n")
        with pytest.raises(ledger.LedgerError) as ei:
            ledger.read_records(path)
        assert "第 2 行" in str(ei.value)

    def test_bad_schema_line_fails_loud(self, tmp_path):
        path = tmp_path / "experiments.jsonl"
        bad = _record()
        bad.pop("strategy")
        path.write_text(json.dumps(bad) + "\n", encoding="utf-8")
        with pytest.raises(ledger.LedgerError) as ei:
            ledger.read_records(path)
        assert "第 1 行" in str(ei.value) and "strategy" in str(ei.value)

    def test_concurrent_append_threads_no_loss(self, tmp_path):
        path = tmp_path / "experiments.jsonl"
        n_threads, per_thread = 6, 5

        def worker(tid: int) -> None:
            for i in range(per_thread):
                ledger.append_record(path, _record(run_id=f"r-{tid}-{i}"))

        with ThreadPoolExecutor(max_workers=n_threads) as pool:
            list(pool.map(worker, range(n_threads)))
        records = ledger.read_records(path)
        assert len(records) == n_threads * per_thread
        assert len({r["run_id"] for r in records}) == n_threads * per_thread

    def test_concurrent_append_two_processes_no_loss(self, tmp_path):
        path = tmp_path / "experiments.jsonl"
        code = (
            "import sys; from datetime import UTC, datetime;"
            "from btf.experiment import ledger;"
            "p = sys.argv[1]; tag = sys.argv[2];"
            "base = {'schema_version': ledger.LEDGER_SCHEMA_VERSION,"
            " 'ts_utc': datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ'),"
            " 'run_id': 'r', 'strategy': 'pkg:S', 'params_hash': 'sha256:x',"
            " 'params': {}, 'command': 'c', 'script': 's', 'n_trials_batch': 1,"
            " 'result_summary': {}, 'counted_in_N': True, 'n_scope': 'narrow',"
            " 'operator': 'o', 'note': ''};"
            "[ledger.append_record(p, dict(base, run_id=f'{tag}-{i}')) for i in range(8)]"
        )
        procs = [
            subprocess.Popen([sys.executable, "-c", code, str(path), f"p{i}"]) for i in range(2)
        ]
        for p in procs:
            assert p.wait(timeout=60) == 0
        records = ledger.read_records(path)
        assert len(records) == 16
        assert len({r["run_id"] for r in records}) == 16

    def test_no_delete_or_update_api(self):
        public = {name for name in dir(ledger) if not name.startswith("_")}
        assert not any(
            any(k in name.lower() for k in ("delete", "update", "truncate", "rewrite"))
            for name in public
        )


class TestComputeN:
    def test_compute_n_narrow_broad_and_used(self):
        records = [
            _record(strategy="A", n_trials_batch=7, n_scope="narrow"),
            _record(strategy="A", n_trials_batch=5, n_scope="narrow"),
            _record(strategy="A", n_trials_batch=3, n_scope="narrow", counted_in_N=False),
            _record(strategy="B", n_trials_batch=20, n_scope="broad"),
            _record(strategy="A", n_trials_batch=2, n_scope="broad"),
        ]
        stats = ledger.compute_n(records, strategy="A")
        assert stats["narrow"] == 12
        assert stats["broad"] == 22
        assert stats["used"] == 22
        assert stats["available"] is True
        assert stats["records_total"] == 5
        assert stats["records_for_strategy"] == 4
        assert stats["used"] == max(stats["narrow"], stats["broad"])

    def test_compute_n_narrow_wins_when_larger(self):
        records = [
            _record(strategy="A", n_trials_batch=30, n_scope="narrow"),
            _record(strategy="B", n_trials_batch=10, n_scope="broad"),
        ]
        stats = ledger.compute_n(records, strategy="A")
        assert stats["used"] == 30
        assert stats["narrow"] == 30 and stats["broad"] == 10

    def test_compute_n_zero_or_uncounted_is_none_not_one(self):
        records = [_record(strategy="A", n_trials_batch=5, counted_in_N=False)]
        stats = ledger.compute_n(records, strategy="A")
        assert stats["narrow"] == 0 and stats["broad"] == 0
        assert stats["used"] is None
        assert stats["available"] is False
        empty = ledger.compute_n([], strategy="A")
        assert empty["used"] is None and empty["available"] is False

    def test_compute_n_filters_strategy_for_narrow_only(self):
        records = [_record(strategy="OTHER", n_trials_batch=9, n_scope="narrow")]
        stats = ledger.compute_n(records, strategy="A")
        assert stats["narrow"] == 0
        assert stats["records_for_strategy"] == 0
        assert stats["used"] is None


class TestLogExperimentCli:
    def _write_run(self, tmp_path: Path) -> tuple[Path, str]:
        run_id = "20261217_010101_abcdef"
        run_dir = tmp_path / "runs" / run_id
        run_dir.mkdir(parents=True)
        manifest = {
            "run_id": run_id,
            "status": "COMPLETED",
            "config_hash": "sha256:" + "b" * 64,
            "config_effective": {"run": {"strategy": "pkg.mod:Strat"}},
        }
        (run_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )
        metrics = {"contract_version": "runresult.v1", "metrics": {"sharpe_ratio": 1.25}}
        (run_dir / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
        return tmp_path / "runs", run_id

    def _run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(ROOT / "tools" / "log_experiment.py"), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=str(ROOT),
        )

    def test_cli_append_ok(self, tmp_path):
        runs, run_id = self._write_run(tmp_path)
        ledger_path = tmp_path / "experiment_log" / "experiments.jsonl"
        proc = self._run(
            "--run",
            run_id,
            "--out-dir",
            str(runs),
            "--ledger",
            str(ledger_path),
            "--n-scope",
            "broad",
            "--n-trials-batch",
            "3",
            "--params",
            '{"w": 20}',
            "--operator",
            "tester",
        )
        assert proc.returncode == 0, proc.stderr
        line = json.loads(proc.stdout.strip())
        assert line["run_id"] == run_id
        assert line["strategy"] == "pkg.mod:Strat"
        assert line["n_scope"] == "broad" and line["n_trials_batch"] == 3
        assert line["params"] == {"w": 20}
        assert line["result_summary"]["sharpe_ratio"] == 1.25
        records = ledger.read_records(ledger_path)
        assert len(records) == 1

    def test_cli_no_count_allows_zero(self, tmp_path):
        runs, run_id = self._write_run(tmp_path)
        ledger_path = tmp_path / "experiments.jsonl"
        proc = self._run(
            "--run",
            run_id,
            "--out-dir",
            str(runs),
            "--ledger",
            str(ledger_path),
            "--no-count",
            "--n-trials-batch",
            "0",
        )
        assert proc.returncode == 0, proc.stderr
        rec = ledger.read_records(ledger_path)[0]
        assert rec["counted_in_N"] is False and rec["n_trials_batch"] == 0

    def test_cli_bad_params_rc2(self, tmp_path):
        runs, run_id = self._write_run(tmp_path)
        ledger_path = tmp_path / "experiments.jsonl"
        proc = self._run(
            "--run",
            run_id,
            "--out-dir",
            str(runs),
            "--ledger",
            str(ledger_path),
            "--params",
            "[1,2]",
        )
        assert proc.returncode == 2
        assert not ledger_path.exists()

    def test_cli_missing_run_rc2(self, tmp_path):
        proc = self._run(
            "--run",
            "nope",
            "--out-dir",
            str(tmp_path / "runs"),
            "--ledger",
            str(tmp_path / "x.jsonl"),
        )
        assert proc.returncode == 2
