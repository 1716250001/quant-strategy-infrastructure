# -*- coding: utf-8 -*-
"""S6 Phase2-A 本地准实时巡检 + 影子/paper 干跑（s6_live_monitor.v1；REQ-20261220-01 B7-A）。

定位：每次进程调用 = 一个评估周期（one-shot、确定性、幂等；无内置循环/定时器/线程/网络）。
    - 输入单源 = 本机 btf run 产物目录（manifest/metrics/data_quality_report/snapshots/
      fills/rejections/events 7 文件）；不读生产库、不读 15m bars、不接实时行情；
    - 评估语义单一真源：`s6_monitor.build_monitor(run_dir, thresholds, as_of=as_of)`；
      治理校验单一真源：`s6_governance.evaluate_governance(thresholds)`；
    - 时钟：`--as-of` 唯一时间锚（缺省取 run 末快照 date；无快照且未传 → rc=1）；无墙钟；
    - 模式：默认 `dry_run`（无论治理是否通过都产出并列出 violations）；
      `paper` 需治理 `passed=true`，否则 rc=1 且零文件写出；
    - 输出（out 目录，缺省 工作区/回测产物/derived/s6_live_monitor/）：
      `live_<run_id>.json`、`latest.json`、`audit.jsonl`（append-only、按键去重幂等）；
      仅 paper 且治理通过：`shadow_<run_id>.json` + `paper_fills.jsonl`；
    - 本地准实时巡检/影子干跑：基于 btf run 产物重放阈值，不接券商、不生成真实订单、
      不代表实盘实时监控或实时熔断；
    - 仅 stdlib + btf + 同目录本地模块（s6_monitor / s6_governance）。

CLI：
    python tools/s6_live_monitor.py --run <run_dir> [--out <dir>] [--thresholds <path>]
                                    [--as-of YYYY-MM-DD] [--mode {dry_run,paper}] [--json]
退出码：0 成功 / 1 run 数据错或解析失败、paper 治理未通过、写出失败 / 2 用法或阈值配置错。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

_TOOLS_DIR = Path(__file__).resolve().parent
_BTF_ROOT = _TOOLS_DIR.parent
for _path_text in (str(_BTF_ROOT), str(_TOOLS_DIR)):
    if _path_text not in sys.path:
        sys.path.insert(0, _path_text)

from btf.config.thresholds import load_thresholds
from btf.config.validation import ConfigError

import s6_governance
import s6_monitor

#: 巡检载荷版本
SCHEMA_VERSION = "s6_live_monitor.v1"
#: 影子干跑载荷版本
SHADOW_SCHEMA_VERSION = "shadow_dryrun.v1"
#: 固定免责声明（live 载荷）
DISCLAIMER = (
    "本地准实时巡检/影子干跑：基于 btf run 产物重放阈值，"
    "不接券商、不生成真实订单、不代表实盘实时监控或实时熔断。"
)
#: 固定免责声明（shadow 载荷）
SHADOW_DISCLAIMER = "影子/paper 干跑：仅本地模拟，不接券商、不下真实订单。"
#: 工作区根（tools → 仓根 btf → 代码 → 量化策略）
_WORKSPACE_ROOT = Path(__file__).resolve().parents[3]
#: 默认输出目录
_DEFAULT_OUT = _WORKSPACE_ROOT / "回测产物" / "derived" / "s6_live_monitor"
#: live 载荷内 governance.violations 样本上限
_MAX_VIOLATION_SAMPLES = 10


def _dump_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2, default=float) + "\n"


def _write_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_dump_json(payload), encoding="utf-8", newline="\n")
    return path


def _normalize_date_text(value: Any) -> str | None:
    """订单 `created_at`（YYYYMMDD 或 YYYY-MM-DD/ISO）→ YYYY-MM-DD；不可解析 → None。"""
    text = str(value or "").strip()
    if len(text) == 8 and text.isdigit():
        candidate = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    elif len(text) >= 10 and text[4] == "-" and text[7] == "-":
        candidate = text[:10]
    else:
        return None
    try:
        return s6_governance.normalize_as_of(candidate)
    except ValueError:
        return None


def _notional(price: Any, qty: Any) -> float | None:
    try:
        return float(price) * float(qty)
    except (TypeError, ValueError):
        return None


def _build_shadow(
    run_dir: Path, as_of: str, run_id: str
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """影子/paper 干跑：消费 events 订单意图 + fills 回测基线（仅本地模拟）。"""
    events = s6_monitor._read_jsonl(run_dir / "events.jsonl")
    fills = s6_monitor._read_jsonl(run_dir / "fills.jsonl")

    orders: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") != "order_submitted":
            continue
        payload = event.get("payload")
        order = payload.get("order") if isinstance(payload, dict) else None
        if not isinstance(order, dict):
            continue
        created = _normalize_date_text(order.get("created_at"))
        if created is None or created > as_of:
            continue
        orders.append(order)

    fills_by_order: dict[str, list[dict[str, Any]]] = {}
    for fill in fills:
        order_id = fill.get("order_id")
        if order_id is None:
            continue
        fills_by_order.setdefault(str(order_id), []).append(fill)

    shadow_fills: list[dict[str, Any]] = []
    n_matched = 0
    for order in orders:
        order_id = order.get("order_id")
        order_id_text = "" if order_id is None else str(order_id)
        matched = fills_by_order.get(order_id_text, []) if order_id is not None else []
        if matched:
            n_matched += 1
            for fill in matched:
                price = fill.get("price")
                qty = fill.get("qty")
                shadow_fills.append(
                    {
                        "order_id": order_id_text,
                        "symbol": order.get("symbol", fill.get("symbol")),
                        "side": order.get("side", fill.get("side")),
                        "qty": qty,
                        "status": "SIMULATED_MATCH",
                        "fill_id": fill.get("fill_id"),
                        "fill_date": fill.get("fill_date"),
                        "price": price,
                        "notional": _notional(price, qty),
                    }
                )
        else:
            shadow_fills.append(
                {
                    "order_id": order_id_text,
                    "symbol": order.get("symbol"),
                    "side": order.get("side"),
                    "qty": order.get("qty"),
                    "status": "UNFILLED_SHADOW",
                    "fill_id": None,
                    "fill_date": None,
                    "price": None,
                    "notional": None,
                }
            )

    shadow_fills.sort(
        key=lambda row: (
            str(row["order_id"]),
            row["fill_id"] is None,
            str(row["fill_id"] or ""),
        )
    )
    n_orders = len(orders)
    summary = {
        "n_orders": n_orders,
        "n_matched": n_matched,
        "n_unfilled": n_orders - n_matched,
        "fill_rate": (n_matched / n_orders) if n_orders else None,
    }
    shadow_payload = {
        "schema_version": SHADOW_SCHEMA_VERSION,
        "as_of": as_of,
        "run_id": run_id,
        "mode": "paper",
        "orders_consumed": n_orders,
        "shadow_fills": shadow_fills,
        "summary": summary,
        "disclaimer": SHADOW_DISCLAIMER,
    }
    return shadow_payload, shadow_fills


def _audit_key(obj: dict[str, Any]) -> tuple[Any, Any, str, Any] | None:
    event = obj.get("event")
    if event == "EVALUATION":
        sub = obj.get("mode")
        bucket = "EVALUATION"
    elif event == "ALERT":
        sub = obj.get("code")
        bucket = "ALERT"
    elif event == "BREAKER_FIRST_TRIGGER":
        sub = obj.get("key")
        bucket = "BREAKER"
    elif event == "PAPER_DRYRUN":
        sub = ""
        bucket = "PAPER_DRYRUN"
    else:
        return None
    return (obj.get("run_id"), obj.get("as_of"), bucket, sub)


def _build_audit_events(
    live: dict[str, Any],
    governance: dict[str, Any],
    shadow_payload: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """按确定性顺序构造本次评估周期的事件（是否追加由去重键决定）。"""
    run_id = live["run_id"]
    as_of = live["as_of"]
    mode = live["mode"]
    events: list[dict[str, Any]] = [
        {
            "event": "EVALUATION",
            "run_id": run_id,
            "as_of": as_of,
            "mode": mode,
            "alert_summary": live["alert_summary"],
            "governance_passed": governance["passed"],
        }
    ]
    for alert in live["alerts"]:
        events.append(
            {
                "event": "ALERT",
                "run_id": run_id,
                "as_of": as_of,
                "code": alert.get("code"),
                "level": alert.get("level"),
                "layer": alert.get("layer"),
                "value": alert.get("value"),
                "threshold": alert.get("threshold"),
            }
        )
    first_trigger = live["first_trigger"]
    for key in sorted(first_trigger):
        events.append(
            {
                "event": "BREAKER_FIRST_TRIGGER",
                "run_id": run_id,
                "as_of": as_of,
                "key": key,
                "date": first_trigger[key],
            }
        )
    if shadow_payload is not None:
        summary = shadow_payload["summary"]
        events.append(
            {
                "event": "PAPER_DRYRUN",
                "run_id": run_id,
                "as_of": as_of,
                "orders_consumed": shadow_payload["orders_consumed"],
                "n_orders": summary["n_orders"],
                "n_matched": summary["n_matched"],
                "n_unfilled": summary["n_unfilled"],
                "fill_rate": summary["fill_rate"],
            }
        )
    return events


def _read_audit(path: Path) -> tuple[set[tuple[Any, Any, str, Any]], int]:
    """读取既有 audit.jsonl：返回已存在事件键集合与最大 seq。"""
    keys: set[tuple[Any, Any, str, Any]] = set()
    max_seq = 0
    if not path.is_file():
        return keys, max_seq
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise s6_monitor.MonitorDataError(f"读取失败：{path}（{exc}）") from None
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise s6_monitor.MonitorDataError(f"{path}:{lineno} JSON 解析失败（{exc}）") from None
        if not isinstance(obj, dict):
            raise s6_monitor.MonitorDataError(f"{path}:{lineno} 行不是 JSON 对象")
        seq = obj.get("seq")
        if isinstance(seq, int) and not isinstance(seq, bool) and seq > max_seq:
            max_seq = seq
        key = _audit_key(obj)
        if key is not None:
            keys.add(key)
    return keys, max_seq


def _append_audit(
    path: Path,
    existing_keys: set[tuple[Any, Any, str, Any]],
    max_seq: int,
    events: list[dict[str, Any]],
) -> int:
    """按键去重追加审计事件（键已存在则不追加；无新事件不触碰文件）。"""
    keys = set(existing_keys)
    seq = max_seq
    lines: list[str] = []
    for event in events:
        key = _audit_key(event)
        if key is None or key in keys:
            continue
        seq += 1
        keys.add(key)
        record = {"seq": seq, **event}
        lines.append(json.dumps(record, ensure_ascii=False, sort_keys=True, default=float) + "\n")
    if lines:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.writelines(lines)
    return len(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "S6 Phase2-A 本地准实时巡检/影子干跑（只读 btf run 产物；"
            "rc 0 成功 / 1 数据错或 paper 治理未过 / 2 用法或阈值配置错）"
        )
    )
    parser.add_argument("--run", required=True, help="run 目录（含 manifest.json 等产物）")
    parser.add_argument("--out", help="输出目录（默认 工作区/回测产物/derived/s6_live_monitor）")
    parser.add_argument(
        "--thresholds", help="阈值配置路径（白名单：btf/btf/config/thresholds*.json）"
    )
    parser.add_argument("--as-of", dest="as_of", help="YYYY-MM-DD（缺省取 run 末快照 date）")
    parser.add_argument(
        "--mode",
        choices=("dry_run", "paper"),
        default="dry_run",
        help="运行模式（默认 dry_run；paper 需治理校验通过）",
    )
    parser.add_argument("--json", action="store_true", help="向 stdout 输出完整 live JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    as_of: str | None = None
    if args.as_of is not None:
        try:
            as_of = s6_governance.normalize_as_of(args.as_of)
        except ValueError as exc:
            print(f"[error] {exc}", file=sys.stderr)
            return 2
    run_dir = Path(args.run)
    try:
        if as_of is None:
            as_of = s6_monitor._as_of_from_snapshots(
                s6_monitor._read_jsonl(run_dir / "snapshots.jsonl")
            )
        thresholds = load_thresholds(args.thresholds, as_of=as_of)
    except s6_monitor.MonitorDataError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1
    except ConfigError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2

    governance = s6_governance.evaluate_governance(thresholds)
    violations = governance["violations"]
    if args.mode == "paper" and not governance["passed"]:
        print(f"[error] governance violations={len(violations)}", file=sys.stderr)
        return 1

    try:
        monitor = s6_monitor.build_monitor(run_dir, thresholds, as_of=as_of)
    except s6_monitor.MonitorDataError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1
    run_id = monitor["run"]["run_id"]
    out_dir = Path(args.out) if args.out else _DEFAULT_OUT

    shadow_payload: dict[str, Any] | None = None
    shadow_fills: list[dict[str, Any]] = []
    if args.mode == "paper":
        try:
            shadow_payload, shadow_fills = _build_shadow(run_dir, as_of, run_id)
        except s6_monitor.MonitorDataError as exc:
            print(f"[error] {exc}", file=sys.stderr)
            return 1

    live_file = out_dir / f"live_{run_id}.json"
    shadow = None
    if shadow_payload is not None:
        shadow = {
            "orders_consumed": shadow_payload["orders_consumed"],
            "summary": shadow_payload["summary"],
            "file": str(out_dir / f"shadow_{run_id}.json"),
        }
    breaker = monitor["circuit_breaker_simulation"]
    live = {
        "schema_version": SCHEMA_VERSION,
        "mode": args.mode,
        "as_of": as_of,
        "run_id": run_id,
        "governance": {
            "passed": governance["passed"],
            "violations_count": len(violations),
            "violations": violations[:_MAX_VIOLATION_SAMPLES],
        },
        "alert_summary": monitor["alert_summary"],
        "alerts": monitor["alerts"],
        "first_trigger": breaker["first_trigger"],
        "breaker_state_reached": breaker["state_reached"],
        "shadow": shadow,
        "disclaimer": DISCLAIMER,
    }
    latest = {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "mode": args.mode,
        "as_of": as_of,
        "file": str(live_file),
    }
    events = _build_audit_events(live, governance, shadow_payload)
    audit_path = out_dir / "audit.jsonl"
    try:
        existing_keys, max_seq = _read_audit(audit_path)
        out_dir.mkdir(parents=True, exist_ok=True)
        _write_json(live_file, live)
        _write_json(out_dir / "latest.json", latest)
        if shadow_payload is not None:
            _write_json(out_dir / f"shadow_{run_id}.json", shadow_payload)
            paper_lines = "".join(
                json.dumps(row, ensure_ascii=False, sort_keys=True, default=float) + "\n"
                for row in shadow_fills
            )
            (out_dir / "paper_fills.jsonl").write_text(paper_lines, encoding="utf-8", newline="\n")
        _append_audit(audit_path, existing_keys, max_seq, events)
    except s6_monitor.MonitorDataError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"[error] 写出失败：{exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(live, ensure_ascii=False, sort_keys=True, indent=2, default=float))
    else:
        print(json.dumps(live["alert_summary"], ensure_ascii=False, sort_keys=True))
        print(f"[ok] {live_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
