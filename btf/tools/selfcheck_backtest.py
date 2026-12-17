# -*- coding: utf-8 -*-
"""回测 30 条上线自检独立门禁入口（REQ-20261217-01）。

    python tools/selfcheck_backtest.py --run <run_id|run_dir> [选项]

与 `bt selfcheck` **同一实现**（`btf.app.run_selfcheck`）——同参数同输出逐字节
一致；本脚本只是 argparse 入口 + 打印摘要 + 退出码（不复制业务逻辑）。
退出码：0 = 30 条均 PASS/合规 WAIVED/NA；1 = 有 FAIL/缺证据/未签/过期；
2 = 用法或 IO 错。**只读** run 产物，只写 `--out` 报告一个文件。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from btf.app import SelfCheckError, format_selfcheck_json, run_selfcheck


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="回测 30 条上线自检（只读产物；rc 0/1/2）")
    p.add_argument("--run", required=True, help="run_id 或 run_dir（需含 manifest.json）")
    p.add_argument(
        "--out", help="报告输出路径（默认 <OUTPUT_DIR>/selfcheck/<run_id>/selfcheck_report.json）"
    )
    p.add_argument("--out-dir", help="RunStore 根目录（默认 OUTPUT_DIR/runs）")
    p.add_argument("--signoff-dir", help="签字目录（默认 <OUTPUT_DIR>/signoff/<run_id>）")
    p.add_argument(
        "--evidence-dir", help="证据目录（默认 <OUTPUT_DIR>/selfcheck/<run_id>/evidence）"
    )
    p.add_argument(
        "--ledger", help="台账路径（默认 <OUTPUT_DIR>/experiment_log/experiments.jsonl）"
    )
    p.add_argument(
        "--scan-root",
        action="append",
        default=[],
        help="追加 lint 扫描根（可重复；默认始终含仓 btf/ 与策略模块源文件）",
    )
    p.add_argument(
        "--whitelist",
        help="lint 白名单 JSON（默认 evidence/lint_whitelist.json 若存在，否则 tools/selfcheck_whitelist.json）",
    )
    p.add_argument("--as-of", help="YYYY-MM-DD（缺省本地当日；签字过期判定基准）")
    p.add_argument("--json", action="store_true", help="同时向 stdout 输出完整 JSON")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = run_selfcheck(
            args.run,
            out=args.out,
            out_dir=args.out_dir,
            signoff_dir=args.signoff_dir,
            evidence_dir=args.evidence_dir,
            ledger=args.ledger,
            scan_roots=args.scan_root or (),
            whitelist=args.whitelist,
            as_of=args.as_of,
        )
    except (SelfCheckError, OSError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    print(result["summary_text"])
    if args.json:
        print(format_selfcheck_json(result["report"]), end="")
    return int(result["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
