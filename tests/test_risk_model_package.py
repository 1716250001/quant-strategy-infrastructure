# -*- coding: utf-8 -*-
"""REQ-20261219-01 D1/B3-A T8：独立子包导入无副作用、CLI 契约、依赖红线 AST 扫描。"""

from __future__ import annotations

import ast
import builtins
import importlib
import json
import subprocess
import sys
from pathlib import Path

from risk_model.constants import DEFAULT_S3_DIR

_PACKAGE_DIR = Path(__file__).resolve().parents[1] / "risk_model"
_CODE_ROOT = Path(__file__).resolve().parents[1]
_ALLOWED_THIRD_PARTY = {"numpy", "pandas", "scipy", "pyarrow"}
_FORBIDDEN_ROOTS = {
    "jsonschema",
    "btf",
    "tools",
    "common",
    "config",
    "cli",
    "fetch",
    "alt",
    "wind",
    "push",
}


def _run_cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "risk_model", *args],
        cwd=str(cwd or _CODE_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )


def _iter_import_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                continue
            if node.module:
                roots.add(node.module.split(".")[0])
    return roots


def test_import_and_reload_have_no_side_effects(monkeypatch):
    import risk_model

    assert risk_model.__version__ == "0.1.0"
    assert hasattr(risk_model, "load_risk_budget")
    assert hasattr(risk_model, "run_variant")

    def _blocked(*_args, **_kwargs):
        raise AssertionError("import/reload 不应触磁盘")

    monkeypatch.setattr(builtins, "open", _blocked)
    monkeypatch.setattr(Path, "read_text", _blocked)
    monkeypatch.setattr(Path, "read_bytes", _blocked)
    monkeypatch.setattr(Path, "write_text", _blocked)
    monkeypatch.setattr(Path, "write_bytes", _blocked)
    reloaded = importlib.reload(risk_model)
    assert reloaded.__version__ == "0.1.0"
    assert hasattr(reloaded, "load_risk_budget")


def test_cli_help_lists_subcommands():
    proc = _run_cli("--help")
    assert proc.returncode == 0
    assert "validate-config" in proc.stdout
    assert "run-b3a" in proc.stdout
    assert "usage:" in proc.stdout


def test_validate_config_good_emits_deterministic_meta_json():
    first = _run_cli("validate-config", "--as-of", "2026-12-20")
    second = _run_cli("validate-config", "--as-of", "2026-12-20")
    assert first.returncode == 0
    assert first.stderr == ""
    assert first.stdout == second.stdout
    payload = json.loads(first.stdout)
    assert payload["ok"] is True
    meta = payload["meta"]
    assert meta["schema_version"] == "risk_budget.v1"
    assert meta["file_version"] == 1
    assert meta["file_sha256"].startswith("sha256:")
    assert meta["enabled"] is False
    assert meta["degradation"] == {"policy": "legacy_haircut", "haircut": 0.8}
    assert meta["config_version"] == {"cap85": 1, "cap80": 1}
    assert meta["approval_status"]["cap85"] == "pending_confirmation"
    assert meta["as_of"] == "2026-12-20"


def test_validate_config_bad_prints_error_and_no_stdout_json(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(
        json.dumps({"schema_version": "risk_budget.v1", "file_version": 1}),
        encoding="utf-8",
    )
    proc = _run_cli("validate-config", "--as-of", "2026-12-20", "--config", str(bad))
    assert proc.returncode == 1
    assert proc.stdout.strip() == ""
    assert "RISK_BUDGET_CONFIG_ERROR" in proc.stderr
    assert "degradation" in proc.stderr


def test_run_b3a_without_enable_flag_refused(tmp_path):
    out = tmp_path / "out"
    proc = _run_cli(
        "run-b3a",
        "--suite",
        "parity",
        "--as-of",
        "2026-12-20",
        "--out-dir",
        str(out),
    )
    assert proc.returncode == 1
    assert "RISK_BUDGET_DISABLED" in proc.stderr
    assert not (out / "b3a_parity.json").exists()


def test_run_b3a_rejects_s3_risk_model_root_out_dir():
    proc = _run_cli(
        "run-b3a",
        "--suite",
        "parity",
        "--as-of",
        "2026-12-20",
        "--out-dir",
        DEFAULT_S3_DIR,
        "--enable-risk-budget",
    )
    assert proc.returncode == 1
    assert "--out-dir" in proc.stderr
    assert "s3_risk_model" in proc.stderr
    assert not (Path(DEFAULT_S3_DIR) / "b3a_parity.json").exists()


def test_argparse_usage_error_returns_two(tmp_path):
    proc = _run_cli(
        "run-b3a",
        "--suite",
        "unknown-suite",
        "--as-of",
        "2026-12-20",
        "--out-dir",
        str(tmp_path / "out"),
    )
    assert proc.returncode == 2


def test_cli_help_lists_run_b3b_and_report():
    proc = _run_cli("--help")
    assert proc.returncode == 0
    assert "run-b3b" in proc.stdout
    assert "report" in proc.stdout


def test_run_b3b_argument_validation_and_out_dir_guard(tmp_path):
    missing_out = _run_cli("run-b3b", "--suite", "official")
    assert missing_out.returncode == 2
    unknown = _run_cli(
        "run-b3b",
        "--suite",
        "unknown-suite",
        "--out-dir",
        str(tmp_path / "out"),
    )
    assert unknown.returncode == 2
    bad_dir = tmp_path / "s3_risk_model"
    guarded = _run_cli(
        "run-b3b",
        "--suite",
        "official",
        "--out-dir",
        str(bad_dir),
    )
    assert guarded.returncode == 1
    assert "--out-dir" in guarded.stderr
    assert "s3_risk_model" in guarded.stderr
    assert not bad_dir.exists()


def test_report_missing_inputs_rc1_lists_missing(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    out = tmp_path / "report.md"
    proc = _run_cli("report", "--in-dir", str(empty), "--out", str(out))
    assert proc.returncode == 1
    assert "RISK_MODEL_ERROR" in proc.stderr
    assert "b3a_parity.json" in proc.stderr
    assert "b3b_c3_cross_month.json" in proc.stderr
    assert not out.exists()


def test_dependency_redline_ast_scan():
    py_files = sorted(_PACKAGE_DIR.rglob("*.py"))
    names = {path.name for path in py_files}
    assert {
        "__init__.py",
        "__main__.py",
        "cli.py",
        "config.py",
        "constants.py",
        "data.py",
        "estimators.py",
        "qp.py",
        "metrics.py",
        "risk_budget.py",
        "audit.py",
        "c3.py",
        "report.py",
    } <= names
    allowed = set(sys.stdlib_module_names) | _ALLOWED_THIRD_PARTY | {"risk_model"}
    violations: list[tuple[str, str]] = []
    for path in py_files:
        roots = _iter_import_roots(path)
        for root in sorted(roots):
            if root not in allowed:
                violations.append((path.name, root))
    assert violations == []
    for path in py_files:
        roots = _iter_import_roots(path)
        assert roots.isdisjoint(_FORBIDDEN_ROOTS), (path.name, roots & _FORBIDDEN_ROOTS)


def test_package_has_no_wall_clock_calls():
    banned = (
        "time.time(",
        "time.monotonic(",
        "time.perf_counter(",
        "date.today(",
        "datetime.now(",
        "datetime.utcnow(",
    )
    for path in sorted(_PACKAGE_DIR.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for token in banned:
            assert token not in text, (path.name, token)
        assert "import time" not in text, path.name
