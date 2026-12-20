# -*- coding: utf-8 -*-
"""S6 Phase3 前置最小可验集：本地模拟网关/预检/对照/内部自对账（REQ-20261220-02 W4）。

定位（仅本地、纯确定性、无网络、无外部交易通道）：
    子命令 `precheck`  pre-trade 七项本地校验（A 股主板散户约束）→ pretrade_report.v1
    子命令 `oms`       本地模拟网关 / OMS 订单生命周期 → paper_oms.v1
    子命令 `parity`    回测 ↔ 模拟一致性对照（P1–P7）→ parity_report.v1
    子命令 `reconcile` 本地内部自对账（C1–C10）→ local_reconcile.v1

契约（03 §5）：
    - 仅标准库 + btf（阈值加载复用 `btf.config.thresholds.load_thresholds`）；
    - 无墙钟：`--as-of` 或缺省取 run 末快照 date（`as_of` 不得取自运行时刻）；
    - 缺省不落盘（仅显式 `--out` 才写）；输出 `json.dumps(payload, ensure_ascii=False,
      sort_keys=True, indent=2) + "\\n"`；
    - 退出码：0 成功/通过；1 run 数据错或对照/勾稽不通过；2 用法/输入结构错；
    - 固定 disclaimer 逐字写入每个输出 payload；
    - `precheck` 七项：现金/可用数量、T+1 可卖、100 股整数倍、涨跌停价、ST/停牌、
      单票集中度（仅 buy，受独立硬上限约束、策略放宽不可绕过）、总敞口（仅 buy）；
      无 prev_close 且未提供上下限时不做 PRICE_LIMIT 项（见 README 条目 checks 说明）；
    - `oms` 终态五选一（判定顺序写死）：REJECTED → CANCELLED → UNFILLED →
      PARTIALLY_FILLED → FILLED；lifecycle：REJECTED 为 [SUBMITTED, REJECTED]，
      其余为 [SUBMITTED, ACKED, 终态]；
    - 不实现两融/做空/20% 涨跌幅板块规则（本工具面向 A 股主板散户约束）；
    - 不涉及外部交易通道、不发送真实委托；不含任何实时行情/延迟类指标。

CLI：
    python tools/s6_paper_gateway.py precheck --intents <paper_intents.v1.json>
        --account <paper_account.v1.json> [--thresholds <path>] [--as-of YYYY-MM-DD]
        [--out <json>] [--json]
    python tools/s6_paper_gateway.py oms --run <run_dir> [--cancels <paper_cancels.v1.json>]
        [--as-of YYYY-MM-DD] [--out <json>] [--json]
    python tools/s6_paper_gateway.py parity --run <run_dir> --oms <paper_oms.v1.json>
        [--out <json>] [--json]
    python tools/s6_paper_gateway.py reconcile --run <run_dir> [--out <json>] [--json]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

_BTF_ROOT = Path(__file__).resolve().parents[1]
if str(_BTF_ROOT) not in sys.path:
    sys.path.insert(0, str(_BTF_ROOT))

from btf.config.thresholds import load_thresholds
from btf.config.validation import ConfigError

SCHEMA_PRETRADE = "pretrade_report.v1"
SCHEMA_OMS = "paper_oms.v1"
SCHEMA_PARITY = "parity_report.v1"
SCHEMA_RECONCILE = "local_reconcile.v1"

ACCOUNT_SCHEMA = "paper_account.v1"
INTENTS_SCHEMA = "paper_intents.v1"
CANCELS_SCHEMA = "paper_cancels.v1"

#: 固定 disclaimer（逐字；所有输出 payload 必含）
DISCLAIMER = (
    "本地模拟网关/预检/对照/内部自对账：仅基于 btf run 产物与显式输入，"
    "不接券商、不下真实订单，不等同券商对账 R1–R9 口径。"
)

#: 单票独立硬上限规则 / 总敞口规则 id（数值取自 thresholds，不硬编码）
SINGLE_WEIGHT_RULE_ID = "L5_single_weight_p1"
GROSS_RULE_ID = "L5_gross_p1"

#: precheck reasons 固定顺序（七项 + NO_REFERENCE_PRICE 独立前置）
REASON_ORDER = (
    "INSUFFICIENT_CASH",
    "INSUFFICIENT_POSITION",
    "T1_LOCKED",
    "NOT_ROUND_LOT",
    "PRICE_LIMIT",
    "ST_BLOCKED",
    "SUSPENDED_BLOCKED",
    "SINGLE_WEIGHT_HARD_LIMIT",
    "GROSS_EXPOSURE_LIMIT",
)

#: oms 终态集合
OMS_STATES = ("FILLED", "PARTIALLY_FILLED", "UNFILLED", "REJECTED", "CANCELLED")


class UsageError(Exception):
    """用法/输入结构错（CLI 映射退出码 2）。"""


class DataError(Exception):
    """run 产物缺失/解析失败或数据错（CLI 映射退出码 1）。"""


# ── 通用辅助 ────────────────────────────────────────────────
def _dump_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2, default=float) + "\n"


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _normalize_as_of(value: Any) -> str:
    """严格 YYYY-MM-DD（非法 → ValueError）。"""
    if not isinstance(value, str):
        raise ValueError(f"as_of 须为 YYYY-MM-DD 字符串，得 {value!r}")
    text = value.strip()
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        raise ValueError(f"as_of 须为 YYYY-MM-DD，得 {value!r}")
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"as_of 非法日期 {value!r}") from None
    return parsed.isoformat()


def _normalize_date_text(value: Any) -> str | None:
    """订单 `created_at` / 快照 date（YYYYMMDD 或 YYYY-MM-DD/ISO）→ YYYY-MM-DD。"""
    text = str(value or "").strip()
    if len(text) == 8 and text.isdigit():
        candidate = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    elif len(text) >= 10 and text[4] == "-" and text[7] == "-":
        candidate = text[:10]
    else:
        return None
    try:
        return _normalize_as_of(candidate)
    except ValueError:
        return None


def _close(a: Any, b: Any) -> bool:
    """容差判定：abs(a-b) <= 1e-6*max(1,abs(b))（写死，不引入可调参数）。"""
    if not _is_number(a) or not _is_number(b):
        return False
    a_f = float(a)
    b_f = float(b)
    return abs(a_f - b_f) <= 1e-6 * max(1.0, abs(b_f))


def _load_json_input(path_text: str, label: str) -> Any:
    """显式输入 JSON 读取（缺失/非法 → UsageError → rc=2）。"""
    path = Path(path_text)
    if not path.is_file():
        raise UsageError(f"{label} 文件不存在/不可读：{path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UsageError(f"{label} 非法 JSON：{path}（{exc}）") from None


def _write_out(path_text: str | None, payload: dict[str, Any]) -> None:
    if not path_text:
        return
    path = Path(path_text)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_dump_json(payload), encoding="utf-8", newline="\n")
    except OSError as exc:
        raise DataError(f"写出失败：{exc}") from None


# ── run 产物读取（只读；缺失/解析失败 → DataError → rc=1） ────
def _read_run_json(path: Path) -> Any:
    if not path.is_file():
        raise DataError(f"缺少 run 产物：{path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DataError(f"run 产物读取/解析失败：{path}（{exc}）") from None


def _read_run_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, 1):
                text = line.strip()
                if not text:
                    continue
                obj = json.loads(text)
                if not isinstance(obj, dict):
                    raise DataError(f"{path}:{lineno} 行不是 JSON 对象")
                rows.append(obj)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DataError(f"run 产物读取/解析失败：{path}（{exc}）") from None
    return rows


def _read_run_id(run_dir: Path) -> str:
    manifest = _read_run_json(run_dir / "manifest.json")
    if not isinstance(manifest, dict):
        raise DataError("manifest.json 顶层不是 JSON 对象")
    run_id = manifest.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        raise DataError("manifest.json 缺少 run_id")
    return run_id


def _read_metrics_obj(run_dir: Path) -> dict[str, Any]:
    metrics_raw = _read_run_json(run_dir / "metrics.json")
    if isinstance(metrics_raw, dict) and isinstance(metrics_raw.get("metrics"), dict):
        return metrics_raw["metrics"]
    return {}


def _as_of_from_run(run_dir: Path) -> str:
    snapshots = _read_run_jsonl(run_dir / "snapshots.jsonl")
    if not snapshots:
        raise DataError("run 无快照，无法从末快照推断 as_of（请显式传入 --as-of）")
    text = _normalize_date_text(snapshots[-1].get("date"))
    if text is None:
        raise DataError(f"末快照 date 无法解析为 as_of：{snapshots[-1].get('date')!r}")
    return text


def _extract_submitted_orders(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """从 events 提取 `kind == "order_submitted"` 的 `payload.order`。"""
    orders: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") != "order_submitted":
            continue
        payload = event.get("payload")
        order = payload.get("order") if isinstance(payload, dict) else None
        if isinstance(order, dict):
            orders.append(order)
    return orders


# ── 5.3.1 precheck ─────────────────────────────────────────
def _parse_position(entry: Any, symbol: str) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise UsageError(f"positions[{symbol!r}] 须为 JSON object")
    for key in ("qty", "available_qty", "today_buy_qty"):
        value = entry.get(key)
        if not _is_int(value) or value < 0:
            raise UsageError(f"positions[{symbol!r}].{key} 须为非负整数")
    for key in ("last_price", "prev_close"):
        value = entry.get(key)
        if value is not None and not _is_number(value):
            raise UsageError(f"positions[{symbol!r}].{key} 须为数值或 null")
    for key in ("is_st", "is_suspended"):
        if not isinstance(entry.get(key), bool):
            raise UsageError(f"positions[{symbol!r}].{key} 须为布尔")
    limits: dict[str, float | None] = {}
    for key in ("limit_up", "limit_down"):
        value = entry.get(key)
        if value is not None and not _is_number(value):
            raise UsageError(f"positions[{symbol!r}].{key} 须为数值或 null")
        limits[key] = float(value) if value is not None else None
    return {
        "qty": entry["qty"],
        "available_qty": entry["available_qty"],
        "today_buy_qty": entry["today_buy_qty"],
        "last_price": float(entry["last_price"]) if entry.get("last_price") is not None else None,
        "prev_close": float(entry["prev_close"]) if entry.get("prev_close") is not None else None,
        "is_st": entry["is_st"],
        "is_suspended": entry["is_suspended"],
        "limit_up": limits["limit_up"],
        "limit_down": limits["limit_down"],
    }


def _parse_account(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise UsageError("paper_account 顶层须为 JSON object")
    if raw.get("schema_version") != ACCOUNT_SCHEMA:
        raise UsageError(f"paper_account.schema_version 须为 {ACCOUNT_SCHEMA!r}")
    try:
        as_of = _normalize_as_of(raw.get("as_of"))
    except ValueError as exc:
        raise UsageError(f"paper_account.as_of 非法：{exc}") from None
    nav = raw.get("nav")
    cash = raw.get("cash")
    if not _is_number(nav) or nav <= 0:
        raise UsageError("paper_account.nav 须为 > 0 的数值")
    if not _is_number(cash):
        raise UsageError("paper_account.cash 须为数值")
    positions_raw = raw.get("positions")
    if not isinstance(positions_raw, dict):
        raise UsageError("paper_account.positions 须为 JSON object")
    positions: dict[str, dict[str, Any]] = {}
    for symbol, entry in positions_raw.items():
        if not isinstance(symbol, str) or not symbol:
            raise UsageError("paper_account.positions 的键须为非空标的字符串")
        positions[symbol] = _parse_position(entry, symbol)
    strategy_raw = raw.get("strategy")
    max_weight: float | None = None
    if strategy_raw is not None:
        if not isinstance(strategy_raw, dict):
            raise UsageError("paper_account.strategy 须为 JSON object")
        if strategy_raw.get("max_weight") is not None:
            mw = strategy_raw["max_weight"]
            if not _is_number(mw):
                raise UsageError("paper_account.strategy.max_weight 须为数值")
            max_weight = float(mw)
    return {
        "as_of": as_of,
        "nav": float(nav),
        "cash": float(cash),
        "positions": positions,
        "max_weight": max_weight,
    }


def _parse_intents(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, dict):
        raise UsageError("paper_intents 顶层须为 JSON object")
    if raw.get("schema_version") != INTENTS_SCHEMA:
        raise UsageError(f"paper_intents.schema_version 须为 {INTENTS_SCHEMA!r}")
    orders_raw = raw.get("orders")
    if not isinstance(orders_raw, list):
        raise UsageError("paper_intents.orders 须为数组")
    orders: list[dict[str, Any]] = []
    for idx, item in enumerate(orders_raw):
        if not isinstance(item, dict):
            raise UsageError(f"paper_intents.orders[{idx}] 须为 JSON object")
        order_id = item.get("order_id")
        symbol = item.get("symbol")
        if not isinstance(order_id, str) or not order_id:
            raise UsageError(f"paper_intents.orders[{idx}].order_id 须为非空字符串")
        if not isinstance(symbol, str) or not symbol:
            raise UsageError(f"paper_intents.orders[{idx}].symbol 须为非空字符串")
        side = item.get("side")
        if side not in ("buy", "sell"):
            raise UsageError(f"paper_intents.orders[{idx}].side 仅允许 buy/sell，得 {side!r}")
        qty = item.get("qty")
        if not _is_int(qty) or qty <= 0:
            raise UsageError(f"paper_intents.orders[{idx}].qty 须为正整数")
        price = item.get("price")
        if price is not None and not _is_number(price):
            raise UsageError(f"paper_intents.orders[{idx}].price 须为数值或 null")
        order_type = item.get("order_type")
        if order_type not in ("limit", "market"):
            raise UsageError(f"paper_intents.orders[{idx}].order_type 仅允许 limit/market")
        orders.append(
            {
                "order_id": order_id,
                "symbol": symbol,
                "side": side,
                "qty": qty,
                "price": price,
                "order_type": order_type,
            }
        )
    return orders


def _price_limits(pos: dict[str, Any] | None) -> tuple[float | None, float | None]:
    """涨跌停价：优先显式 limit_up/limit_down；否则按 prev_close ×1.10/×0.90 量化 0.01。"""
    if pos is None:
        return None, None
    limit_up = pos["limit_up"]
    limit_down = pos["limit_down"]
    prev_close = pos["prev_close"]
    if prev_close is not None:
        base = Decimal(str(prev_close))
        if limit_up is None:
            limit_up = float(
                (base * Decimal("1.10")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            )
        if limit_down is None:
            limit_down = float(
                (base * Decimal("0.90")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            )
    return limit_up, limit_down


def _evaluate_order(
    order: dict[str, Any],
    account: dict[str, Any],
    *,
    hard_limit: float,
    gross_limit: float,
    single_limit: float,
) -> dict[str, Any]:
    symbol = order["symbol"]
    side = order["side"]
    qty = order["qty"]
    price = order["price"]
    pos = account["positions"].get(symbol)
    if price is not None:
        ref_price: Any = price
    elif pos is not None and pos["last_price"] is not None:
        ref_price = pos["last_price"]
    else:
        ref_price = None
    base = {
        "order_id": order["order_id"],
        "symbol": symbol,
        "side": side,
        "qty": qty,
        "ref_price": ref_price,
    }
    if ref_price is None:
        return {**base, "decision": "REJECT", "reasons": ["NO_REFERENCE_PRICE"]}

    ref = float(ref_price)
    nav = account["nav"]
    pos_qty = pos["qty"] if pos is not None else 0
    pos_available = pos["available_qty"] if pos is not None else 0
    pos_today_buy = pos["today_buy_qty"] if pos is not None else 0
    hits: set[str] = set()

    # 1. 现金 / 可用数量
    if side == "buy":
        if ref * qty > account["cash"]:
            hits.add("INSUFFICIENT_CASH")
    elif qty > pos_available:
        hits.add("INSUFFICIENT_POSITION")
    # 2. T+1 可卖
    if side == "sell" and qty > (pos_qty - pos_today_buy):
        hits.add("T1_LOCKED")
    # 3. 100 股整数倍（全部卖出允许零股）
    if side == "buy":
        if qty % 100 != 0:
            hits.add("NOT_ROUND_LOT")
    elif qty % 100 != 0 and qty != pos_qty:
        hits.add("NOT_ROUND_LOT")
    # 4. 涨跌停价（无 prev_close 且未提供上下限 → 不做该项）
    limit_up, limit_down = _price_limits(pos)
    if (limit_up is not None and ref > limit_up) or (limit_down is not None and ref < limit_down):
        hits.add("PRICE_LIMIT")
    # 5. ST / 停牌
    if pos is not None and pos["is_st"]:
        hits.add("ST_BLOCKED")
    if pos is not None and pos["is_suspended"]:
        hits.add("SUSPENDED_BLOCKED")
    # 6/7. 集中度与总敞口（仅 buy）
    if side == "buy":
        if (pos_qty + qty) * ref / nav > single_limit:
            hits.add("SINGLE_WEIGHT_HARD_LIMIT")
        total_mv = sum(
            p["qty"] * (p["last_price"] if p["last_price"] is not None else 0.0)
            for p in account["positions"].values()
        )
        if (total_mv + ref * qty) / nav > gross_limit:
            hits.add("GROSS_EXPOSURE_LIMIT")

    reasons = [code for code in REASON_ORDER if code in hits]
    return {**base, "decision": "REJECT" if reasons else "ACCEPT", "reasons": reasons}


def _cmd_precheck(args: argparse.Namespace) -> int:
    account = _parse_account(_load_json_input(args.account, "--account"))
    orders = _parse_intents(_load_json_input(args.intents, "--intents"))
    cli_as_of: str | None = None
    if args.as_of is not None:
        try:
            cli_as_of = _normalize_as_of(args.as_of)
        except ValueError as exc:
            raise UsageError(str(exc)) from None
    as_of = cli_as_of if cli_as_of is not None else account["as_of"]
    try:
        thresholds = load_thresholds(args.thresholds, as_of=as_of)
    except ConfigError as exc:
        raise UsageError(f"阈值配置错：{exc}") from None
    values = thresholds.effective_values()
    try:
        hard_limit = float(values[SINGLE_WEIGHT_RULE_ID])
        gross_limit = float(values[GROSS_RULE_ID])
    except KeyError as exc:
        raise UsageError(f"阈值配置缺少必需规则：{exc}") from None
    strategy_max = account["max_weight"]
    single_limit = min(hard_limit, strategy_max) if strategy_max is not None else hard_limit

    evaluated = [
        _evaluate_order(
            order,
            account,
            hard_limit=hard_limit,
            gross_limit=gross_limit,
            single_limit=single_limit,
        )
        for order in orders
    ]
    n_accepted = sum(1 for row in evaluated if row["decision"] == "ACCEPT")
    payload = {
        "schema_version": SCHEMA_PRETRADE,
        "as_of": as_of,
        "thresholds_meta": {"single_weight_hard_limit": hard_limit, "gross_limit": gross_limit},
        "orders": evaluated,
        "summary": {
            "n_orders": len(evaluated),
            "n_accepted": n_accepted,
            "n_rejected": len(evaluated) - n_accepted,
        },
        "disclaimer": DISCLAIMER,
    }
    _write_out(args.out, payload)
    if args.json:
        print(_dump_json(payload), end="")
    else:
        summary = {
            "summary": payload["summary"],
            "thresholds_meta": payload["thresholds_meta"],
        }
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True, default=float))
        print(
            "[ok] paper_gateway precheck "
            f"n_orders={payload['summary']['n_orders']} "
            f"n_rejected={payload['summary']['n_rejected']}"
        )
    return 0


# ── 5.3.2 oms ──────────────────────────────────────────────
def _parse_cancels(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise UsageError("paper_cancels 顶层须为 JSON object")
    if raw.get("schema_version") != CANCELS_SCHEMA:
        raise UsageError(f"paper_cancels.schema_version 须为 {CANCELS_SCHEMA!r}")
    items = raw.get("cancels")
    if not isinstance(items, list):
        raise UsageError("paper_cancels.cancels 须为数组")
    mapping: dict[str, str] = {}
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise UsageError(f"paper_cancels.cancels[{idx}] 须为 JSON object")
        order_id = item.get("order_id")
        if not isinstance(order_id, str) or not order_id:
            raise UsageError(f"paper_cancels.cancels[{idx}].order_id 须为非空字符串")
        try:
            cancel_at = _normalize_as_of(item.get("cancel_at"))
        except ValueError as exc:
            raise UsageError(f"paper_cancels.cancels[{idx}].cancel_at 非法：{exc}") from None
        mapping[order_id] = cancel_at
    return mapping


def _cmd_oms(args: argparse.Namespace) -> int:
    cli_as_of: str | None = None
    if args.as_of is not None:
        try:
            cli_as_of = _normalize_as_of(args.as_of)
        except ValueError as exc:
            raise UsageError(str(exc)) from None
    cancels: dict[str, str] = {}
    if args.cancels:
        cancels = _parse_cancels(_load_json_input(args.cancels, "--cancels"))
    run_dir = Path(args.run)
    run_id = _read_run_id(run_dir)
    events = _read_run_jsonl(run_dir / "events.jsonl")
    fills = _read_run_jsonl(run_dir / "fills.jsonl")
    rejections = _read_run_jsonl(run_dir / "rejections.jsonl")
    as_of = cli_as_of if cli_as_of is not None else _as_of_from_run(run_dir)

    submitted: list[tuple[dict[str, Any], str]] = []
    for order in _extract_submitted_orders(events):
        created = _normalize_date_text(order.get("created_at"))
        if created is None or created > as_of:
            continue
        submitted.append((order, created))
    submitted.sort(key=lambda item: (item[1], str(item[0].get("order_id") or "")))

    fills_by_order: dict[str, list[dict[str, Any]]] = {}
    for fill in fills:
        oid = fill.get("order_id")
        if oid is None:
            continue
        fills_by_order.setdefault(str(oid), []).append(fill)

    reject_codes: dict[str, str] = {}
    for rejection in rejections:
        order_obj = rejection.get("order")
        oid = order_obj.get("order_id") if isinstance(order_obj, dict) else None
        if oid is None:
            continue
        reject_codes.setdefault(str(oid), str(rejection.get("code")))

    orders_out: list[dict[str, Any]] = []
    counts = {state: 0 for state in OMS_STATES}
    for order, created in submitted:
        order_id = str(order.get("order_id") or "")
        qty = order.get("qty")
        if not _is_number(qty):
            raise DataError(f"order_submitted 订单 {order_id!r} qty 非数值：{qty!r}")
        raw_fills = fills_by_order.get(order_id, [])
        fill_items = [
            {
                "fill_id": fill.get("fill_id"),
                "qty": fill.get("qty"),
                "price": fill.get("price"),
                "fill_date": fill.get("fill_date"),
            }
            for fill in raw_fills
        ]
        fill_items.sort(key=lambda item: (str(item["fill_date"] or ""), str(item["fill_id"] or "")))
        filled_qty = sum((fill.get("qty") or 0) for fill in raw_fills)
        reject_code = reject_codes.get(order_id)
        cancel_raw = cancels.get(order_id)
        cancel_at = cancel_raw if (cancel_raw is not None and cancel_raw <= as_of) else None
        if reject_code is not None:
            state = "REJECTED"
        elif cancel_at is not None:
            state = "CANCELLED"
        elif filled_qty == 0:
            state = "UNFILLED"
        elif filled_qty < qty:
            state = "PARTIALLY_FILLED"
        else:
            state = "FILLED"
        counts[state] += 1
        lifecycle = (
            ["SUBMITTED", "REJECTED"] if state == "REJECTED" else ["SUBMITTED", "ACKED", state]
        )
        orders_out.append(
            {
                "order_id": order_id,
                "symbol": order.get("symbol"),
                "side": order.get("side"),
                "qty": qty,
                "order_type": order.get("order_type"),
                "created_at": created,
                "state": state,
                "filled_qty": filled_qty,
                "fills": fill_items,
                "reject_code": reject_code,
                "cancel_at": cancel_at,
                "lifecycle": lifecycle,
            }
        )
    summary = {
        "n_orders": len(orders_out),
        "n_filled": counts["FILLED"],
        "n_partially_filled": counts["PARTIALLY_FILLED"],
        "n_unfilled": counts["UNFILLED"],
        "n_rejected": counts["REJECTED"],
        "n_cancelled": counts["CANCELLED"],
    }
    payload = {
        "schema_version": SCHEMA_OMS,
        "as_of": as_of,
        "run_id": run_id,
        "orders": orders_out,
        "summary": summary,
        "disclaimer": DISCLAIMER,
    }
    _write_out(args.out, payload)
    if args.json:
        print(_dump_json(payload), end="")
    else:
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
        print(f"[ok] paper_gateway oms n_orders={summary['n_orders']} as_of={as_of}")
    return 0


# ── parity / reconcile 公共数据装载 ──────────────────────────
def _load_run_bundle(run_dir: Path) -> dict[str, Any]:
    return {
        "run_id": _read_run_id(run_dir),
        "metrics": _read_metrics_obj(run_dir),
        "events": _read_run_jsonl(run_dir / "events.jsonl"),
        "fills": _read_run_jsonl(run_dir / "fills.jsonl"),
        "rejections": _read_run_jsonl(run_dir / "rejections.jsonl"),
        "snapshots": _read_run_jsonl(run_dir / "snapshots.jsonl"),
    }


def _load_oms_payload(path_text: str) -> dict[str, Any]:
    raw = _load_json_input(path_text, "--oms")
    if not isinstance(raw, dict):
        raise UsageError("--oms 顶层须为 JSON object")
    if raw.get("schema_version") != SCHEMA_OMS:
        raise UsageError(f"--oms schema_version 须为 {SCHEMA_OMS!r}")
    try:
        oms_as_of = _normalize_as_of(raw.get("as_of"))
    except ValueError as exc:
        raise UsageError(f"--oms as_of 非法：{exc}") from None
    orders = raw.get("orders")
    if not isinstance(orders, list):
        raise UsageError("--oms orders 须为数组")
    for idx, item in enumerate(orders):
        if not isinstance(item, dict):
            raise UsageError(f"--oms orders[{idx}] 须为 JSON object")
        for key in (
            "order_id",
            "created_at",
            "symbol",
            "side",
            "qty",
            "state",
            "filled_qty",
            "fills",
            "reject_code",
        ):
            if key not in item:
                raise UsageError(f"--oms orders[{idx}] 缺少字段：{key}")
        if not _is_number(item["qty"]):
            raise UsageError(f"--oms orders[{idx}].qty 须为数值")
        if not _is_number(item["filled_qty"]):
            raise UsageError(f"--oms orders[{idx}].filled_qty 须为数值")
        if not isinstance(item["fills"], list):
            raise UsageError(f"--oms orders[{idx}].fills 须为数组")
    return {"as_of": oms_as_of, "orders": orders}


def _make_check(check_id: str, diffs: list[Any]) -> dict[str, Any]:
    return {
        "id": check_id,
        "passed": len(diffs) == 0,
        "n_diff": len(diffs),
        "diffs": diffs[:20],
    }


def _order_tuple(order_id: Any, created_at: Any, symbol: Any, side: Any, qty: Any) -> dict:
    return {
        "order_id": order_id,
        "created_at": created_at,
        "symbol": symbol,
        "side": side,
        "qty": qty,
    }


def _check_p1(
    run_orders: list[dict[str, Any]], oms_orders: list[dict[str, Any]], oms_as_of: str
) -> list[dict[str, Any]]:
    run_counter: Counter = Counter()
    for order in run_orders:
        created = _normalize_date_text(order.get("created_at"))
        if created is None or created > oms_as_of:
            continue
        run_counter[
            (
                order.get("order_id"),
                created,
                order.get("symbol"),
                order.get("side"),
                order.get("qty"),
            )
        ] += 1
    oms_counter: Counter = Counter()
    for item in oms_orders:
        created = _normalize_date_text(item.get("created_at")) or str(item.get("created_at"))
        oms_counter[
            (item.get("order_id"), created, item.get("symbol"), item.get("side"), item.get("qty"))
        ] += 1
    diffs: list[dict[str, Any]] = []
    for kind, delta in (
        ("missing_in_oms", run_counter - oms_counter),
        ("missing_in_run", oms_counter - run_counter),
    ):
        for key, count in sorted(delta.items(), key=lambda kv: [str(part) for part in kv[0]]):
            diffs.append(
                {
                    "issue": kind,
                    "order": _order_tuple(key[0], key[1], key[2], key[3], key[4]),
                    "count": count,
                }
            )
    return diffs


def _fill_item_tuple(fill: dict[str, Any]) -> dict[str, Any]:
    return {
        "fill_id": fill.get("fill_id"),
        "qty": fill.get("qty"),
        "price": fill.get("price"),
        "fill_date": fill.get("fill_date"),
    }


def _sort_fill_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(items, key=lambda x: (str(x["fill_date"] or ""), str(x["fill_id"] or "")))


def _check_p2(
    fills: list[dict[str, Any]], oms_orders: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    run_fills_by_order: dict[str, list[dict[str, Any]]] = {}
    for fill in fills:
        oid = fill.get("order_id")
        if oid is None:
            continue
        run_fills_by_order.setdefault(str(oid), []).append(fill)
    oms_by_id = {str(item.get("order_id")): item for item in oms_orders}
    diffs: list[dict[str, Any]] = []
    for oid in sorted(set(run_fills_by_order) | set(oms_by_id)):
        run_raw = run_fills_by_order.get(oid, [])
        run_sum = sum((fill.get("qty") or 0) for fill in run_raw)
        run_items = _sort_fill_items([_fill_item_tuple(fill) for fill in run_raw])
        if oid not in oms_by_id:
            if run_raw:
                diffs.append(
                    {"order_id": oid, "issue": "missing_in_oms", "run_filled_qty": run_sum}
                )
            continue
        item = oms_by_id[oid]
        oms_sum = item.get("filled_qty")
        if float(oms_sum) != float(run_sum):
            diffs.append(
                {
                    "order_id": oid,
                    "issue": "filled_qty_mismatch",
                    "oms": oms_sum,
                    "run": run_sum,
                }
            )
        oms_raw = [fill for fill in item.get("fills", []) if isinstance(fill, dict)]
        oms_items = _sort_fill_items([_fill_item_tuple(fill) for fill in oms_raw])
        if oms_items != run_items:
            diffs.append(
                {
                    "order_id": oid,
                    "issue": "fills_mismatch",
                    "oms": oms_items,
                    "run": run_items,
                }
            )
    return diffs


def _check_p3(oms_orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    diffs: list[dict[str, Any]] = []
    for item in oms_orders:
        oid = str(item.get("order_id"))
        state = item.get("state")
        filled = float(item["filled_qty"])
        qty = float(item["qty"])
        reject_code = item.get("reject_code")
        cancel_at = item.get("cancel_at")
        if state not in OMS_STATES:
            diffs.append({"order_id": oid, "issue": "unknown_state", "state": state})
            continue
        if state == "FILLED" and not (filled >= qty):
            diffs.append(
                {
                    "order_id": oid,
                    "issue": "filled_requires_filled_ge_qty",
                    "filled_qty": item["filled_qty"],
                    "qty": item["qty"],
                }
            )
        elif state == "PARTIALLY_FILLED" and not (0 < filled < qty):
            diffs.append(
                {
                    "order_id": oid,
                    "issue": "partial_requires_0_lt_filled_lt_qty",
                    "filled_qty": item["filled_qty"],
                    "qty": item["qty"],
                }
            )
        elif state == "UNFILLED" and not (filled == 0 and not reject_code and not cancel_at):
            diffs.append(
                {
                    "order_id": oid,
                    "issue": "unfilled_requires_zero_filled_and_no_reject_no_cancel",
                    "filled_qty": item["filled_qty"],
                    "reject_code": reject_code,
                    "cancel_at": cancel_at,
                }
            )
        elif state == "REJECTED" and not (bool(reject_code) and filled == 0):
            diffs.append(
                {
                    "order_id": oid,
                    "issue": "rejected_requires_reject_code_and_zero_filled",
                    "filled_qty": item["filled_qty"],
                    "reject_code": reject_code,
                }
            )
        if state != "REJECTED" and bool(reject_code):
            diffs.append(
                {
                    "order_id": oid,
                    "issue": "reject_code_requires_rejected_state",
                    "state": state,
                    "reject_code": reject_code,
                }
            )
    return diffs


def _check_p7(
    events: list[dict[str, Any]],
    fills: list[dict[str, Any]],
    rejections: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    submitted_ids = {
        str(order.get("order_id"))
        for order in _extract_submitted_orders(events)
        if order.get("order_id") is not None
    }
    fill_order_ids = {
        str(fill.get("order_id")) for fill in fills if fill.get("order_id") is not None
    }
    rejection_ids: set[str] = set()
    for rejection in rejections:
        order_obj = rejection.get("order")
        oid = order_obj.get("order_id") if isinstance(order_obj, dict) else None
        if oid is not None:
            rejection_ids.add(str(oid))
    diffs: list[dict[str, Any]] = []
    for oid in sorted(rejection_ids):
        if oid not in submitted_ids:
            diffs.append({"order_id": oid, "issue": "rejection_order_not_in_orders"})
        if oid in fill_order_ids:
            diffs.append({"order_id": oid, "issue": "rejection_order_in_fills"})
    return diffs


def _cmd_parity(args: argparse.Namespace) -> int:
    oms = _load_oms_payload(args.oms)
    bundle = _load_run_bundle(Path(args.run))
    run_orders = _extract_submitted_orders(bundle["events"])
    snapshots = bundle["snapshots"]
    metrics_obj = bundle["metrics"]

    checks: list[dict[str, Any]] = []
    checks.append(_make_check("P1_ORDERS_SET", _check_p1(run_orders, oms["orders"], oms["as_of"])))
    checks.append(_make_check("P2_FILLS", _check_p2(bundle["fills"], oms["orders"])))
    checks.append(_make_check("P3_STATE_MACHINE", _check_p3(oms["orders"])))

    p4_diffs: list[dict[str, Any]] = []
    n_fills_val = metrics_obj.get("n_fills")
    if not _is_number(n_fills_val) or float(n_fills_val) != float(len(bundle["fills"])):
        p4_diffs.append(
            {
                "issue": "n_fills_mismatch",
                "metrics_n_fills": n_fills_val,
                "len_fills": len(bundle["fills"]),
            }
        )
    checks.append(_make_check("P4_METRICS_FILLS", p4_diffs))

    p5_diffs: list[dict[str, Any]] = []
    final_nav = metrics_obj.get("final_nav")
    if not snapshots:
        p5_diffs.append({"issue": "no_snapshots"})
    elif not _close(final_nav, snapshots[-1].get("total_value")):
        p5_diffs.append(
            {
                "issue": "final_nav_mismatch",
                "metrics_final_nav": final_nav,
                "last_snapshot_total_value": snapshots[-1].get("total_value"),
            }
        )
    checks.append(_make_check("P5_METRICS_NAV", p5_diffs))

    p6_diffs: list[dict[str, Any]] = []
    prev_date: str | None = None
    for idx, row in enumerate(snapshots):
        raw_date = row.get("date")
        norm_date = _normalize_date_text(raw_date)
        date_key = norm_date if norm_date is not None else str(raw_date)
        if prev_date is not None and not (date_key > prev_date):
            p6_diffs.append(
                {
                    "index": idx,
                    "issue": "date_not_strictly_ascending",
                    "prev": prev_date,
                    "cur": date_key,
                }
            )
        prev_date = date_key
        total = row.get("total_value")
        cash = row.get("cash")
        market_value = row.get("market_value")
        if not (_is_number(cash) and _is_number(market_value) and _is_number(total)):
            p6_diffs.append(
                {
                    "index": idx,
                    "date": raw_date,
                    "issue": "value_missing_or_non_numeric",
                    "total_value": total,
                    "cash": cash,
                    "market_value": market_value,
                }
            )
        elif not _close(total, float(cash) + float(market_value)):
            p6_diffs.append(
                {
                    "index": idx,
                    "date": raw_date,
                    "issue": "total_value_ne_cash_plus_market_value",
                    "total_value": total,
                    "cash_plus_market_value": float(cash) + float(market_value),
                }
            )
        positions_qty = row.get("positions_qty")
        if isinstance(positions_qty, dict):
            for symbol, value in positions_qty.items():
                if not _is_number(value) or value < 0:
                    p6_diffs.append(
                        {
                            "index": idx,
                            "date": raw_date,
                            "issue": "negative_position",
                            "symbol": symbol,
                            "qty": value,
                        }
                    )
        elif positions_qty is not None:
            p6_diffs.append({"index": idx, "date": raw_date, "issue": "positions_qty_invalid"})
    checks.append(_make_check("P6_SNAPSHOTS", p6_diffs))

    checks.append(
        _make_check(
            "P7_REJECTIONS",
            _check_p7(bundle["events"], bundle["fills"], bundle["rejections"]),
        )
    )

    n_failed = sum(1 for check in checks if not check["passed"])
    passed = n_failed == 0
    payload = {
        "schema_version": SCHEMA_PARITY,
        "as_of": oms["as_of"],
        "run_id": bundle["run_id"],
        "oms_file": str(args.oms),
        "checks": checks,
        "summary": {"n_checks": len(checks), "n_failed": n_failed, "passed": passed},
        "disclaimer": DISCLAIMER,
    }
    _write_out(args.out, payload)
    if args.json:
        print(_dump_json(payload), end="")
    else:
        summary = {"n_checks": len(checks), "n_failed": n_failed, "passed": passed}
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
        print(f"[{'ok' if passed else 'fail'}] paper_gateway parity n_failed={n_failed}")
    return 0 if passed else 1


# ── 5.3.4 reconcile ────────────────────────────────────────
def _cmd_reconcile(args: argparse.Namespace) -> int:
    bundle = _load_run_bundle(Path(args.run))
    run_orders = _extract_submitted_orders(bundle["events"])
    fills = bundle["fills"]
    snapshots = bundle["snapshots"]
    metrics_obj = bundle["metrics"]

    # C1 订单号唯一
    order_id_counts: dict[str, int] = {}
    for order in run_orders:
        oid = str(order.get("order_id"))
        order_id_counts[oid] = order_id_counts.get(oid, 0) + 1
    c1_diffs = [
        {"order_id": oid, "issue": "duplicate_order_id", "count": count}
        for oid, count in sorted(order_id_counts.items())
        if count > 1
    ]

    # C2 fills 的 order_id 必须存在于 order_submitted
    c2_diffs: list[dict[str, Any]] = []
    fill_order_ids: set[str] = set()
    for idx, fill in enumerate(fills):
        oid = fill.get("order_id")
        if oid is None:
            c2_diffs.append({"index": idx, "issue": "fill_missing_order_id"})
            continue
        fill_order_ids.add(str(oid))
    for oid in sorted(fill_order_ids - set(order_id_counts)):
        c2_diffs.append({"order_id": oid, "issue": "fill_order_missing"})

    # C3 每单累计成交数量 <= 订单数量
    order_qty_by_id: dict[str, Any] = {}
    for order in run_orders:
        oid = str(order.get("order_id"))
        if oid not in order_qty_by_id:
            order_qty_by_id[oid] = order.get("qty")
    filled_by_order: dict[str, float] = {}
    for fill in fills:
        oid = fill.get("order_id")
        if oid is None:
            continue
        key = str(oid)
        filled_by_order[key] = filled_by_order.get(key, 0.0) + float(fill.get("qty") or 0)
    c3_diffs: list[dict[str, Any]] = []
    for oid in sorted(filled_by_order):
        if oid not in order_qty_by_id:
            continue
        order_qty = order_qty_by_id[oid]
        if not _is_number(order_qty) or filled_by_order[oid] > float(order_qty):
            c3_diffs.append(
                {
                    "order_id": oid,
                    "issue": "fill_qty_exceeds_order",
                    "filled_qty": filled_by_order[oid],
                    "qty": order_qty,
                }
            )

    # C4 metrics.n_fills == len(fills)
    c4_diffs: list[dict[str, Any]] = []
    n_fills_val = metrics_obj.get("n_fills")
    if not _is_number(n_fills_val) or float(n_fills_val) != float(len(fills)):
        c4_diffs.append(
            {
                "issue": "n_fills_mismatch",
                "metrics_n_fills": n_fills_val,
                "len_fills": len(fills),
            }
        )

    # C5 fill_date 落在 snapshots [min date, max date]
    snap_dates = [
        norm for row in snapshots if (norm := _normalize_date_text(row.get("date"))) is not None
    ]
    c5_diffs: list[dict[str, Any]] = []
    if not snap_dates:
        if fills:
            c5_diffs.append({"issue": "no_snapshots", "n_fills": len(fills)})
    else:
        low, high = min(snap_dates), max(snap_dates)
        for fill in fills:
            fill_date = _normalize_date_text(fill.get("fill_date"))
            if fill_date is None or fill_date < low or fill_date > high:
                c5_diffs.append(
                    {
                        "fill_id": fill.get("fill_id"),
                        "order_id": fill.get("order_id"),
                        "fill_date": fill.get("fill_date"),
                        "issue": "fill_date_out_of_range",
                        "range": [low, high],
                    }
                )

    # C6 snapshots date 严格递增
    c6_diffs: list[dict[str, Any]] = []
    prev_date: str | None = None
    for idx, row in enumerate(snapshots):
        raw_date = row.get("date")
        norm_date = _normalize_date_text(raw_date)
        if norm_date is None:
            c6_diffs.append({"index": idx, "date": raw_date, "issue": "invalid_snapshot_date"})
            continue
        if prev_date is not None and not norm_date > prev_date:
            c6_diffs.append(
                {
                    "index": idx,
                    "date": raw_date,
                    "issue": "date_not_strictly_ascending",
                    "prev": prev_date,
                    "cur": norm_date,
                }
            )
        prev_date = norm_date

    # C7 每行 total_value == cash + market_value
    c7_diffs: list[dict[str, Any]] = []
    for idx, row in enumerate(snapshots):
        total = row.get("total_value")
        cash = row.get("cash")
        market_value = row.get("market_value")
        if not (_is_number(cash) and _is_number(market_value) and _is_number(total)):
            c7_diffs.append(
                {
                    "index": idx,
                    "date": row.get("date"),
                    "issue": "value_missing_or_non_numeric",
                }
            )
        elif not _close(total, float(cash) + float(market_value)):
            c7_diffs.append(
                {
                    "index": idx,
                    "date": row.get("date"),
                    "issue": "total_value_ne_cash_plus_market_value",
                    "total_value": total,
                    "cash_plus_market_value": float(cash) + float(market_value),
                }
            )

    # C8 final_nav == 末快照 total_value
    c8_diffs: list[dict[str, Any]] = []
    final_nav = metrics_obj.get("final_nav")
    if not snapshots:
        c8_diffs.append({"issue": "no_snapshots"})
    elif not _close(final_nav, snapshots[-1].get("total_value")):
        c8_diffs.append(
            {
                "issue": "final_nav_mismatch",
                "metrics_final_nav": final_nav,
                "last_snapshot_total_value": snapshots[-1].get("total_value"),
            }
        )

    # C9 positions_qty 值均 >= 0
    c9_diffs: list[dict[str, Any]] = []
    for idx, row in enumerate(snapshots):
        positions_qty = row.get("positions_qty")
        if not isinstance(positions_qty, dict):
            if positions_qty is not None:
                c9_diffs.append(
                    {"index": idx, "date": row.get("date"), "issue": "positions_qty_invalid"}
                )
            continue
        for symbol, value in positions_qty.items():
            if not _is_number(value) or value < 0:
                c9_diffs.append(
                    {
                        "index": idx,
                        "date": row.get("date"),
                        "symbol": symbol,
                        "qty": value,
                        "issue": "negative_position",
                    }
                )

    # C10 metrics.total_fees == sum(fill.fee.total)
    c10_diffs: list[dict[str, Any]] = []
    fee_total = 0.0
    for fill in fills:
        fee = fill.get("fee")
        total = fee.get("total") if isinstance(fee, dict) else None
        if not _is_number(total):
            c10_diffs.append({"fill_id": fill.get("fill_id"), "issue": "missing_fee_total"})
            continue
        fee_total += float(total)
    metrics_fees = metrics_obj.get("total_fees")
    if not _is_number(metrics_fees):
        c10_diffs.append({"issue": "metrics_total_fees_missing", "value": metrics_fees})
    elif not _close(metrics_fees, fee_total):
        c10_diffs.append(
            {
                "issue": "total_fees_mismatch",
                "metrics_total_fees": metrics_fees,
                "sum_fill_fee_total": fee_total,
            }
        )

    checks = [
        _make_check("C1_ORDER_UNIQUE", c1_diffs),
        _make_check("C2_FILL_ORDER_EXISTS", c2_diffs),
        _make_check("C3_FILL_QTY_LE_ORDER", c3_diffs),
        _make_check("C4_N_FILLS", c4_diffs),
        _make_check("C5_FILL_DATES_IN_RANGE", c5_diffs),
        _make_check("C6_SNAPSHOT_DATES_ASC", c6_diffs),
        _make_check("C7_SNAPSHOT_VALUE_EQ", c7_diffs),
        _make_check("C8_FINAL_NAV_EQ", c8_diffs),
        _make_check("C9_POSITIONS_NONNEG", c9_diffs),
        _make_check("C10_TOTAL_FEES", c10_diffs),
    ]
    n_failed = sum(1 for check in checks if not check["passed"])
    passed = n_failed == 0
    payload = {
        "schema_version": SCHEMA_RECONCILE,
        "run_id": bundle["run_id"],
        "checks": checks,
        "summary": {"n_checks": len(checks), "n_failed": n_failed, "passed": passed},
        "disclaimer": DISCLAIMER,
    }
    _write_out(args.out, payload)
    if args.json:
        print(_dump_json(payload), end="")
    else:
        summary = {"n_checks": len(checks), "n_failed": n_failed, "passed": passed}
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
        print(f"[{'ok' if passed else 'fail'}] paper_gateway reconcile n_failed={n_failed}")
    return 0 if passed else 1


# ── CLI ─────────────────────────────────────────────────────
def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--out", help="输出 JSON 文件路径（缺省不落盘）")
    parser.add_argument("--json", action="store_true", help="向 stdout 输出完整 payload JSON")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "S6 Phase3 前置本地模拟网关/预检/对照/内部自对账"
            "（rc 0 成功/通过 / 1 run 数据错或对照/勾稽不通过 / 2 用法或输入结构错）"
        )
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_pre = sub.add_parser("precheck", help="pre-trade 七项本地校验（pretrade_report.v1）")
    p_pre.add_argument("--intents", required=True, help="paper_intents.v1 JSON 路径")
    p_pre.add_argument("--account", required=True, help="paper_account.v1 JSON 路径")
    p_pre.add_argument("--thresholds", help="阈值配置路径（白名单同 load_thresholds）")
    p_pre.add_argument("--as-of", dest="as_of", help="YYYY-MM-DD（缺省取 account.as_of）")
    _add_common(p_pre)

    p_oms = sub.add_parser("oms", help="本地模拟网关/OMS 订单生命周期（paper_oms.v1）")
    p_oms.add_argument("--run", required=True, help="run 目录（含 manifest.json 等产物）")
    p_oms.add_argument("--cancels", help="paper_cancels.v1 JSON 路径（可选）")
    p_oms.add_argument("--as-of", dest="as_of", help="YYYY-MM-DD（缺省取 run 末快照 date）")
    _add_common(p_oms)

    p_par = sub.add_parser("parity", help="回测↔模拟一致性对照（parity_report.v1）")
    p_par.add_argument("--run", required=True, help="run 目录")
    p_par.add_argument("--oms", required=True, help="paper_oms.v1 JSON 路径")
    _add_common(p_par)

    p_rec = sub.add_parser("reconcile", help="本地内部自对账（local_reconcile.v1）")
    p_rec.add_argument("--run", required=True, help="run 目录")
    _add_common(p_rec)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "precheck":
            return _cmd_precheck(args)
        if args.command == "oms":
            return _cmd_oms(args)
        if args.command == "parity":
            return _cmd_parity(args)
        return _cmd_reconcile(args)
    except UsageError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    except DataError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
