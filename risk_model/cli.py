# -*- coding: utf-8 -*-
"""`python -m risk_model` CLI（REQ-20261219-01 D1/B3-A + D2/B3-B）。

子命令：
  - `validate-config --as-of YYYY-MM-DD [--config PATH] [--allow-future]`（D1）
      成功：stdout 打印确定性 JSON `{"ok": true, "meta": {...}}`，退出 0；
      失败：stderr 打印 `RISK_BUDGET_CONFIG_ERROR: <问题列表>`（stdout 无 JSON），退出 1。
  - `run-b3a --suite {parity|degrade} --as-of YYYY-MM-DD --out-dir DIR
    --enable-risk-budget [--config PATH] [--profiles cap85,cap80]
    [--market-root PATH] [--weights-csv PATH]`（D1）
      不带 `--enable-risk-budget` → stderr `RISK_BUDGET_DISABLED: ...`，退出 1；
      `--out-dir` 不得指向 `s3_risk_model` 根；成功/parity/degradation 结果写 2 个产物，
      `all_pass=true` 退出 0，否则退出 1。
  - `run-b3b --suite {official|single-month|cross-month} --out-dir DIR
    [--market-root PATH] [--weights-csv PATH] [--official-delta {0|0.5}]`（D2 + REQ-20261223-05 U4）
      写 `b3b_c3_{official,single_month,cross_month}.json`；`parity_check.all_pass=true`
      退出 0，否则写产物后退出 1。`--official-delta` 仅 `--suite official` 适用：
      `0.5`（默认，官方协议 v2，δ=0.50）或 `0`（legacy 回归对照，δ=0）；其它值 rc=2。
  - `report --in-dir DIR --out PATH`（D2）
      读取 5 个 JSON 确定性渲染 Markdown 报告；缺任一输入 → 列缺项退出 1。
退出码：0 成功 / 1 配置·运行·parity·IO 失败 / 2 argparse 用法错。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .c3 import run_c3_cross_month, run_c3_official, run_c3_single_month
from .config import (
    RiskBudgetConfigError,
    RiskBudgetDisabledError,
    load_risk_budget,
)
from .constants import (
    C3_OFFICIAL_ALLOWED_DELTAS,
    DEFAULT_MARKET_ROOT,
    DEFAULT_OUT_DIR,
    DEFAULT_S3_DIR,
    DEFAULT_WEIGHTS_CSV,
)
from .data import MarketData, build_market_data
from .report import render_report
from .risk_budget import RiskBudgetSolverError, run_b3a_suite

_EXPECTED_POOL_SIZE = 99
_EXPECTED_EXCLUDED = "600837.SH"
_EXPECTED_MONTHS = 94
_EXPECTED_FIRST_MONTH = "20190131"
_EXPECTED_LAST_MONTH = "20261030"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m risk_model",
        description="REQ-20261219-01 risk_model（B3-A 风险预算配置/优化器/降级审计）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser(
        "validate-config",
        help="加载并校验 risk_budget.v1 配置，输出确定性 meta JSON",
    )
    p_val.add_argument("--as-of", required=True, help="评估日期 YYYY-MM-DD（必填，不取墙钟）")
    p_val.add_argument("--config", default=None, help="配置路径（默认包内 risk_budget.v1.json）")
    p_val.add_argument(
        "--allow-future", action="store_true", help="放行 effective_from 晚于 as_of 的配置"
    )

    p_run = sub.add_parser(
        "run-b3a",
        help="执行 B3-A parity（实现一致性复算）或 degrade（确定性降级语义）套件",
    )
    p_run.add_argument("--suite", choices=["parity", "degrade"], required=True)
    p_run.add_argument("--as-of", required=True, help="评估日期 YYYY-MM-DD（必填，不取墙钟）")
    p_run.add_argument(
        "--out-dir",
        required=True,
        help=(f"产物目录（必填；建议 {DEFAULT_OUT_DIR}，不得指向 s3_risk_model 根）"),
    )
    p_run.add_argument(
        "--enable-risk-budget",
        action="store_true",
        help="显式 opt-in 开启风险预算档（默认 enabled=false 时会拒绝）",
    )
    p_run.add_argument("--config", default=None, help="配置路径（默认包内 risk_budget.v1.json）")
    p_run.add_argument("--profiles", default="cap85,cap80", help="逗号分隔的 profile id 列表")
    p_run.add_argument(
        "--market-root",
        default=DEFAULT_MARKET_ROOT,
        help="只读主库根目录（daily/adj_factor/daily_basic/metadata）",
    )
    p_run.add_argument(
        "--weights-csv",
        default=DEFAULT_WEIGHTS_CSV,
        help="既有 gmv_con 权重 CSV（s3_weights.csv，只读）",
    )

    p_b3b = sub.add_parser(
        "run-b3b",
        help="执行 B3-B 三套 C3 权重稳定性重算（official / single-month / cross-month）",
    )
    p_b3b.add_argument(
        "--suite", choices=["official", "single-month", "cross-month"], required=True
    )
    p_b3b.add_argument(
        "--out-dir",
        required=True,
        help=f"产物目录（必填；建议 {DEFAULT_OUT_DIR}，不得指向 s3_risk_model 根）",
    )
    p_b3b.add_argument(
        "--market-root",
        default=DEFAULT_MARKET_ROOT,
        help="只读主库根目录（daily/adj_factor/daily_basic/metadata）",
    )
    p_b3b.add_argument(
        "--weights-csv",
        default=DEFAULT_WEIGHTS_CSV,
        help="既有 gmv_con 权重 CSV（s3_weights.csv，只读）",
    )
    p_b3b.add_argument(
        "--official-delta",
        type=float,
        default=None,
        help=(
            "仅 --suite official 适用：0.5=官方协议 v2（默认，δ=0.50）；"
            "0=legacy δ=0 回归对照；其它值拒绝（rc=2）"
        ),
    )

    p_report = sub.add_parser(
        "report",
        help="从 in-dir 的 5 个 JSON 确定性渲染 B3 实现验收报告（Markdown）",
    )
    p_report.add_argument("--in-dir", required=True, help="输入产物目录（读 5 个 JSON）")
    p_report.add_argument("--out", required=True, help="输出 Markdown 路径")
    return parser


def _is_forbidden_out_dir(out_dir: str | Path) -> bool:
    resolved = Path(out_dir).resolve()
    return resolved == Path(DEFAULT_S3_DIR).resolve() or resolved.name == "s3_risk_model"


def _input_drift_problems(market: MarketData) -> list[str]:
    problems: list[str] = []
    if len(market.symbols) != _EXPECTED_POOL_SIZE:
        problems.append(f"len(pool)={len(market.symbols)} != {_EXPECTED_POOL_SIZE}")
    if _EXPECTED_EXCLUDED in market.symbols:
        problems.append(f"{_EXPECTED_EXCLUDED} 仍在池内")
    if len(market.w_dates) != _EXPECTED_MONTHS:
        problems.append(f"len(w_dates)={len(market.w_dates)} != {_EXPECTED_MONTHS}")
    if not market.w_dates:
        problems.append("w_dates 为空")
    else:
        if market.w_dates[0] != _EXPECTED_FIRST_MONTH:
            problems.append(f"首月 {market.w_dates[0]} != {_EXPECTED_FIRST_MONTH}")
        if market.w_dates[-1] != _EXPECTED_LAST_MONTH:
            problems.append(f"末月 {market.w_dates[-1]} != {_EXPECTED_LAST_MONTH}")
    return problems


def _cmd_validate_config(args: argparse.Namespace) -> int:
    config = load_risk_budget(
        args.config,
        as_of=args.as_of,
        allow_future=bool(args.allow_future),
    )
    print(json.dumps({"ok": True, "meta": config.meta()}, ensure_ascii=False, indent=2))
    return 0


def _cmd_run_b3a(args: argparse.Namespace) -> int:
    if not args.enable_risk_budget:
        print(
            "RISK_BUDGET_DISABLED: run-b3a 需要显式 --enable-risk-budget"
            "（risk_budget.enabled 默认 false，opt-in）",
            file=sys.stderr,
        )
        return 1
    if _is_forbidden_out_dir(args.out_dir):
        print(
            f"RISK_MODEL_ERROR: --out-dir 不得指向 s3_risk_model 根（防覆盖既有证据）：{args.out_dir}",
            file=sys.stderr,
        )
        return 1
    config = load_risk_budget(args.config, as_of=args.as_of)
    profiles = [part.strip() for part in str(args.profiles).split(",") if part.strip()]
    if not profiles:
        print("RISK_MODEL_ERROR: --profiles 不得为空", file=sys.stderr)
        return 1
    market = build_market_data(args.market_root, args.weights_csv)
    drift = _input_drift_problems(market)
    if drift:
        print(
            "RISK_MODEL_ERROR: INPUT_DRIFT: "
            + "; ".join(drift)
            + "（停单上报，不得改池/改数凑数）",
            file=sys.stderr,
        )
        return 1
    result = run_b3a_suite(
        suite=args.suite,
        config=config,
        market=market,
        out_dir=args.out_dir,
        profiles=profiles,
        explicit_enable=True,
    )
    summary: dict[str, object] = {
        "ok": bool(result["ok"]),
        "suite": result["suite"],
        "files": result["files"],
        "all_pass": bool(result["all_pass"]),
    }
    if "parity_check" in result:
        check = result["parity_check"]
        summary["parity_items_total"] = len(check["items"])
        summary["parity_items_failed"] = [
            f"{item['variant']}:{item['metric']}" for item in check["items"] if not item["pass"]
        ]
    if "degradation_check" in result:
        summary["degradation_check"] = result["degradation_check"]
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


_B3B_FILENAMES = {
    "official": "b3b_c3_official.json",
    "single-month": "b3b_c3_single_month.json",
    "cross-month": "b3b_c3_cross_month.json",
}


def _d2_input_drift_problems(market: MarketData) -> list[str]:
    problems: list[str] = []
    if len(market.symbols) != _EXPECTED_POOL_SIZE:
        problems.append(f"len(pool)={len(market.symbols)} != {_EXPECTED_POOL_SIZE}")
    if _EXPECTED_EXCLUDED in market.symbols:
        problems.append(f"{_EXPECTED_EXCLUDED} 仍在池内")
    return problems


def _write_json_file(path: Path, payload: dict[str, Any]) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    path.write_bytes((text + "\n").encode("utf-8"))


def _cmd_run_b3b(args: argparse.Namespace) -> int:
    official_delta = getattr(args, "official_delta", None)
    if official_delta is not None and args.suite != "official":
        print("RISK_MODEL_ERROR: --official-delta 仅适用于 --suite official", file=sys.stderr)
        return 2
    if official_delta is not None and float(official_delta) not in C3_OFFICIAL_ALLOWED_DELTAS:
        print(
            f"RISK_MODEL_ERROR: --official-delta 仅允许 0 或 0.5（得 {official_delta}）",
            file=sys.stderr,
        )
        return 2
    if _is_forbidden_out_dir(args.out_dir):
        print(
            f"RISK_MODEL_ERROR: --out-dir 不得指向 s3_risk_model 根（防覆盖既有证据）：{args.out_dir}",
            file=sys.stderr,
        )
        return 1
    market = build_market_data(args.market_root, args.weights_csv)
    drift = _d2_input_drift_problems(market)
    if drift:
        print(
            "RISK_MODEL_ERROR: INPUT_DRIFT: "
            + "; ".join(drift)
            + "（停单上报，不得改池/改数凑数）",
            file=sys.stderr,
        )
        return 1
    if args.suite == "official":
        payload = run_c3_official(
            market, market_root=args.market_root, official_delta=official_delta
        )
    elif args.suite == "single-month":
        payload = run_c3_single_month(market, market_root=args.market_root)
    else:
        payload = run_c3_cross_month(market, market_root=args.market_root)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / _B3B_FILENAMES[args.suite]
    _write_json_file(path, payload)
    check = payload["parity_check"]
    all_pass = bool(check["all_pass"])
    summary: dict[str, object] = {
        "ok": all_pass,
        "suite": args.suite,
        "files": [str(path)],
        "all_pass": all_pass,
        "parity_items_total": len(check["items"]),
        "parity_items_failed": [
            f"{item.get('scope')}:{item.get('metric')}"
            for item in check["items"]
            if not item.get("pass")
        ],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if all_pass else 1


def _cmd_report(args: argparse.Namespace) -> int:
    text = render_report(args.in_dir)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    body = text if text.endswith("\n") else text + "\n"
    out.write_bytes(body.encode("utf-8"))
    print(json.dumps({"ok": True, "out": str(out)}, ensure_ascii=False, indent=2))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "validate-config":
            return _cmd_validate_config(args)
        if args.command == "run-b3a":
            return _cmd_run_b3a(args)
        if args.command == "run-b3b":
            return _cmd_run_b3b(args)
        if args.command == "report":
            return _cmd_report(args)
    except RiskBudgetConfigError as exc:
        print(f"RISK_BUDGET_CONFIG_ERROR: {exc}", file=sys.stderr)
        return 1
    except RiskBudgetDisabledError as exc:
        message = str(exc)
        if not message.startswith("RISK_BUDGET_DISABLED"):
            message = f"RISK_BUDGET_DISABLED: {message}"
        print(message, file=sys.stderr)
        return 1
    except RiskBudgetSolverError as exc:
        print(f"RISK_MODEL_ERROR: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"RISK_MODEL_ERROR: {exc}", file=sys.stderr)
        return 1
    parser.print_usage(sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
