# -*- coding: utf-8 -*-
"""中央实验台账追加 CLI（REQ-20261217-01；台账唯一写入入口）。

    python tools/log_experiment.py --run <run_id> [--n-scope narrow|broad]
        [--n-trials-batch N] [--no-count] [--command STR] [--script STR]
        [--operator STR] [--note STR] [--params JSON|@file] [--params-hash STR]
        [--out-dir DIR] [--ledger PATH]

只追加（`btf.experiment.ledger.append_record`：锁 + 重试 + fsync）；不提供删改。
成功 rc=0 并打印追加后的单行 JSON；用法/IO/校验错 rc=2（stderr）。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from btf.experiment import ledger as ledger_mod

_SUMMARY_KEYS = (
    "final_nav",
    "total_return",
    "annualized_return",
    "sharpe_ratio",
    "max_drawdown",
    "n_fills",
)


def _parse_params(raw: str) -> dict[str, Any]:
    text = raw
    if raw.startswith("@"):
        text = Path(raw[1:]).read_text(encoding="utf-8")
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("--params 须为 JSON object")
    return data


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="向中央实验台账追加一条记录（append-only）")
    p.add_argument("--run", required=True, help="run_id（读 manifest/metrics 填摘要）")
    p.add_argument("--out-dir", help="RunStore 根目录（默认 OUTPUT_DIR/runs）")
    p.add_argument("--n-scope", choices=["narrow", "broad"], default="narrow")
    p.add_argument(
        "--n-trials-batch", type=int, default=None, help="本批试验次数（默认 1；--no-count 时可 0）"
    )
    p.add_argument("--no-count", action="store_true", help="counted_in_N=false（不计入 N）")
    p.add_argument("--command", default="bt run")
    p.add_argument("--script", default="bt run")
    p.add_argument("--operator", default="researcher")
    p.add_argument("--note", default="")
    p.add_argument("--params", default="{}", help="JSON 字符串或 @文件路径")
    p.add_argument("--params-hash", help="默认 manifest.config_hash")
    p.add_argument("--ledger", help="台账路径（默认 OUTPUT_DIR/experiment_log/experiments.jsonl）")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    from btf.config.paths import EXPERIMENT_LOG_PATH
    from btf.runtime import make_store

    try:
        if args.n_trials_batch is None:
            n_batch = 0 if args.no_count else 1
        else:
            n_batch = int(args.n_trials_batch)
        if n_batch < 0 or (not args.no_count and n_batch < 1):
            raise ValueError("--n-trials-batch 须 ≥1（--no-count 时允许 0）")
        params = _parse_params(args.params)
        store = make_store(args.out_dir)
        manifest = store.read_manifest(args.run)
        metrics = store.read_metrics(args.run)
    except (ValueError, FileNotFoundError, OSError, json.JSONDecodeError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    cfg = dict(manifest.config_effective or {})
    run_cfg = cfg.get("run") or {}
    strategy = str(run_cfg.get("strategy") or "")
    if not strategy:
        print("[error] manifest 缺 config_effective.run.strategy", file=sys.stderr)
        return 2
    summary: dict[str, float] = {}
    for key in _SUMMARY_KEYS:
        val = metrics.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
            summary[key] = float(val)
    record = {
        "schema_version": ledger_mod.LEDGER_SCHEMA_VERSION,
        "ts_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "run_id": manifest.run_id,
        "strategy": strategy,
        "params_hash": args.params_hash or str(manifest.config_hash),
        "params": params,
        "command": args.command,
        "script": args.script,
        "n_trials_batch": n_batch,
        "result_summary": summary,
        "counted_in_N": not args.no_count,
        "n_scope": args.n_scope,
        "operator": args.operator,
        "note": args.note,
    }
    target = Path(args.ledger) if args.ledger else EXPERIMENT_LOG_PATH
    try:
        appended = ledger_mod.append_record(target, record)
    except (ledger_mod.LedgerError, OSError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    print(json.dumps(appended, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
