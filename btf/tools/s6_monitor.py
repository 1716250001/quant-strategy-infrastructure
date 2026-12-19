# -*- coding: utf-8 -*-
"""S6 Phase 1 监控重放工具（monitor.v1；REQ-20261218-02 D2 / B6-2）。

只读迁移自 `数据\\研究缓存\\_build\\s6_phase1_monitor.py`（原脚本不删不改）：
    - 仅 stdlib + numpy + btf（不依赖 DataFrame / 科学计算扩展）；
    - 阈值全部来自 `thresholds.v1`（`btf.config.thresholds.load_thresholds`），
      本工具源码不写阈值魔数；过期/停用规则不参与告警比较（不静默继续生效）；
    - 独立硬上限：`L5_single_weight_p1` 的生效阈值 = `min(硬上限, 策略 max_weight)`
      （策略缺省/≤0 → 硬上限）；两者在 `thresholds_meta` 同时输出；策略阈值宽于
      硬上限 ⇒ `wide_policy_warning=true`，告警比较用生效值；
    - 确定性：不写墙钟——`as_of` 替代 `generated_at`；同输入同参数两次运行输出
      逐字节一致（`monitor_<run_id>.json` 与 `latest.json` 均如此）；
    - 熔断仅为**跑后重放模拟**（不执行动作；不接实盘/实时熔断）。

CLI：
    python tools/s6_monitor.py --run <run_dir> [--out <dir>] [--thresholds <path>]
                               [--as-of YYYY-MM-DD] [--json]
退出码：0 成功 / 1 run 产物缺失或解析失败（含写出失败）/ 2 用法或阈值配置错
（含白名单路径非法）。`--out` 缺省 = 工作区 `回测产物/derived/s6_monitor/`。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

_BTF_ROOT = Path(__file__).resolve().parents[1]
if str(_BTF_ROOT) not in sys.path:
    sys.path.insert(0, str(_BTF_ROOT))

from btf.analytics.inference import dsr_from_returns, psr_from_returns
from btf.config.thresholds import (
    HARD_LIMIT_RULE_ID,
    ThresholdRule,
    ThresholdsConfig,
    load_thresholds,
)
from btf.config.validation import ConfigError

#: 工作区根（tools → 仓根 btf → 代码 → 量化策略）
_WORKSPACE_ROOT = Path(__file__).resolve().parents[3]
#: 默认输出目录（与 btf.config.paths.OUTPUT_DIR 同根派生，不写私仓）
_DEFAULT_OUT = _WORKSPACE_ROOT / "回测产物" / "derived" / "s6_monitor"
#: 滚动 Sharpe 窗口（交易日数；非阈值）
_ROLLING_WINDOW = 252


class MonitorDataError(ValueError):
    """run 产物缺失或解析失败（CLI 映射退出码 1）。"""


# ─────────────────────────────────────────────────────────────
# 产物读取（只读）
# ─────────────────────────────────────────────────────────────
def _read_json(path: Path) -> Any:
    if not path.is_file():
        raise MonitorDataError(f"缺少产物文件：{path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MonitorDataError(f"读取/解析失败：{path}（{exc}）") from None


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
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
                    raise MonitorDataError(f"{path}:{lineno} 行不是 JSON 对象")
                rows.append(obj)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MonitorDataError(f"读取/解析失败：{path}（{exc}）") from None
    return rows


def _normalize_as_of(value: str) -> str:
    """`--as-of` 校验收敛为 YYYY-MM-DD（格式非法 → ValueError）。"""
    text = str(value).strip()
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        raise ValueError(f"--as-of 须为 YYYY-MM-DD，得 {value!r}")
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"--as-of 非法日期 {value!r}") from None
    return parsed.isoformat()


def _date_text(value: Any) -> str:
    """快照 date（YYYYMMDD 或 YYYY-MM-DD）→ YYYY-MM-DD 文本。"""
    text = str(value or "")
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    return text


def _as_of_from_snapshots(snapshots: list[dict[str, Any]]) -> str:
    if not snapshots:
        raise MonitorDataError("run 无快照，无法从末快照推断 as_of（请显式传入 --as-of）")
    text = _date_text(snapshots[-1].get("date"))
    try:
        return _normalize_as_of(text)
    except ValueError:
        raise MonitorDataError(f"末快照 date 无法解析为 as_of：{text!r}") from None


# ─────────────────────────────────────────────────────────────
# 计算辅助（纯函数）
# ─────────────────────────────────────────────────────────────
def _strategy_max_weight(config_effective: dict[str, Any]) -> float | None:
    """run 生效配置中的策略单标的上限（`risk.rules[name=max_weight].params.max_weight`）。"""
    risk_cfg = config_effective.get("risk") or {}
    for rule in risk_cfg.get("rules") or []:
        if not isinstance(rule, dict) or rule.get("name") != "max_weight":
            continue
        params = rule.get("params") or {}
        value = params.get("max_weight", params.get("limit"))
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value)
    return None


def _l5_effective(l5_threshold: float, strategy_value: float | None) -> float:
    """独立硬上限与策略阈值取更严：min(硬上限, 策略值)；策略缺省/≤0 ⇒ 硬上限。"""
    if strategy_value is None or strategy_value <= 0:
        return float(l5_threshold)
    return min(float(l5_threshold), float(strategy_value))


def _hit(value: float, comparator: str, threshold: float) -> bool:
    if comparator == "gt":
        return value > threshold
    if comparator == "ge":
        return value >= threshold
    if comparator == "lt":
        return value < threshold
    if comparator == "le":
        return value <= threshold
    if comparator == "eq":
        return value == threshold
    if comparator == "abs_gt":
        return abs(value) > threshold
    raise ValueError(f"未知 comparator：{comparator!r}")


def _longest_true(mask: np.ndarray) -> int:
    longest = cur = 0
    for flag in mask.tolist():
        cur = cur + 1 if flag else 0
        if cur > longest:
            longest = cur
    return int(longest)


def _rolling_sharpe_stats(
    daily_returns: np.ndarray, window: int = _ROLLING_WINDOW
) -> tuple[float | None, float | None, float | None]:
    """滚动窗口 Sharpe（剔除首日后；年化 ×√252）的最小值/中位数/为负占比。"""
    if daily_returns.size <= 1:
        return None, None, None
    eff = daily_returns[1:]
    if eff.size < window:
        return None, None, None
    views = sliding_window_view(eff, window)
    means = views.mean(axis=1)
    stds = views.std(axis=1, ddof=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        sr = means / stds * np.sqrt(float(window))
    if not np.any(~np.isnan(sr)):
        return None, None, None
    neg_ratio = float(np.mean(sr < 0))
    return float(np.nanmin(sr)), float(np.nanmedian(sr)), neg_ratio


def _impact_cost(fills: list[dict[str, Any]]) -> float | None:
    """价内滑点成本（元，正数=不利）：Σ sign×(price−ref_price)×qty；全缺 ref_price → None。"""
    if not fills:
        return None
    total = 0.0
    n_valid = 0
    for fill in fills:
        ref = fill.get("ref_price")
        if ref is None:
            continue
        price = float(fill.get("price", 0.0) or 0.0)
        qty = float(fill.get("qty", 0.0) or 0.0)
        sign = 1.0 if str(fill.get("side", "")).lower() == "buy" else -1.0
        total += sign * (price - float(ref)) * qty
        n_valid += 1
    return total if n_valid else None


def build_monitor(run_dir: Path, thresholds: ThresholdsConfig, *, as_of: str) -> dict[str, Any]:
    """读取 run 产物并生成 monitor.v1 载荷（纯只读 + 确定性）。"""
    manifest = _read_json(run_dir / "manifest.json")
    if not isinstance(manifest, dict):
        raise MonitorDataError(f"manifest.json 顶层不是对象：{run_dir}")
    metrics_raw = _read_json(run_dir / "metrics.json")
    metrics = metrics_raw.get("metrics", {}) if isinstance(metrics_raw, dict) else {}
    dq = _read_json(run_dir / "data_quality_report.json")
    if not isinstance(dq, dict):
        raise MonitorDataError(f"data_quality_report.json 顶层不是对象：{run_dir}")
    snaps_raw = _read_jsonl(run_dir / "snapshots.jsonl")
    fills = _read_jsonl(run_dir / "fills.jsonl")
    rejections = _read_jsonl(run_dir / "rejections.jsonl")
    events = _read_jsonl(run_dir / "events.jsonl")
    snaps = sorted(snaps_raw, key=lambda row: str(row.get("date", "")))

    cfg = manifest.get("config_effective") or {}
    if not isinstance(cfg, dict):
        cfg = {}
    run_cfg = cfg.get("run") or {}
    exec_cfg = cfg.get("execution") or {}
    risk_cfg = cfg.get("risk") or {}
    rules_by_id: dict[str, ThresholdRule] = {r.id: r for r in thresholds.rules}

    # ── 阈值与 thresholds_meta（独立硬上限取更严双显示）──
    strategy_value = _strategy_max_weight(cfg)
    l5_rule = rules_by_id[HARD_LIMIT_RULE_ID]
    hard_limit = float(l5_rule.threshold)
    l5_effective = _l5_effective(hard_limit, strategy_value)
    wide_policy_warning = strategy_value is not None and strategy_value > hard_limit
    threshold_values = thresholds.effective_values()
    threshold_values[HARD_LIMIT_RULE_ID] = l5_effective
    thresholds_meta = thresholds.meta()
    thresholds_meta["rules"][HARD_LIMIT_RULE_ID].update(
        {
            "strategy_value": strategy_value,
            "hard_limit": hard_limit,
            "effective": l5_effective,
            "wide_policy_warning": bool(wide_policy_warning),
        }
    )

    # ── L1 基础设施 ──
    event_kinds: dict[str, int] = {}
    for ev in events:
        kind = ev.get("kind") or ev.get("type") or "unknown"
        event_kinds[str(kind)] = event_kinds.get(str(kind), 0) + 1
    l1 = {
        "status": manifest.get("status"),
        "is_empty": manifest.get("is_empty"),
        "error": manifest.get("error"),
        "run_id": manifest.get("run_id"),
        "config_hash": manifest.get("config_hash"),
        "seed": manifest.get("seed"),
        "metrics_digest": manifest.get("metrics_digest"),
        "code_version": manifest.get("code_version"),
        "env_version": manifest.get("env_version"),
        "event_total": len(events),
        "event_kinds": event_kinds,
    }

    # ── L2 行情/数据质量 ──
    tables = dq.get("tables")
    data_version = manifest.get("data_version") or {}
    l2 = {
        "ok": bool(dq.get("ok")),
        "n_findings": int(dq.get("n_findings", 0) or 0),
        "mode": dq.get("mode"),
        "checked_symbols": dq.get("checked_symbols"),
        "rules": dq.get("rules"),
        "tables": tables if not isinstance(tables, dict) else len(tables),
        "seconds": dq.get("seconds"),
        "period": dq.get("period"),
        "data_version_anchor": data_version.get("anchor_date"),
        "data_version_hash": data_version.get("content_hash"),
        "data_version_tables": data_version.get("tables"),
    }

    # ── L3 策略事件 ──
    n_days = len(snaps)
    n_orders = int(event_kinds.get("order_submitted", 0))
    l3 = {
        "n_days": n_days,
        "market_open_events": int(event_kinds.get("market_open", 0)),
        "market_close_events": int(event_kinds.get("market_close", 0)),
        "session_end_events": int(event_kinds.get("session_end", 0)),
        "corporate_action_events": int(event_kinds.get("corporate_action", 0)),
        "order_submitted": n_orders,
        "orders_per_day": round(n_orders / n_days, 4) if n_days else None,
        "strategy": run_cfg.get("strategy"),
        "price_view": run_cfg.get("price_view"),
        "handler": exec_cfg.get("handler"),
        "slippage": exec_cfg.get("slippage"),
    }

    # ── L4 订单/成交 ──
    n_fills = len(fills)
    n_rej = len(rejections)
    n_req = n_fills + n_rej
    rej_by_code: dict[str, int] = {}
    for rej in rejections:
        code = str(rej.get("code") or "unknown")
        rej_by_code[code] = rej_by_code.get(code, 0) + 1
    l4: dict[str, Any] = {
        "orders": n_orders,
        "fills": n_fills,
        "rejections": n_rej,
        "reject_rate": round(n_rej / n_req, 4) if n_req else None,
        "fill_rate": round(n_fills / n_req, 4) if n_req else None,
        "reject_by_code": rej_by_code,
    }
    if n_fills:
        prices = np.array([float(f.get("price", 0.0) or 0.0) for f in fills], dtype=float)
        qtys = np.array([float(f.get("qty", 0.0) or 0.0) for f in fills], dtype=float)
        fees = np.array(
            [float((f.get("fee") or {}).get("total", 0.0) or 0.0) for f in fills], dtype=float
        )
        notional = prices * qtys
        slip_vals: list[float] = []
        for fill, price, qty in zip(fills, prices, qtys, strict=True):
            ref = fill.get("ref_price")
            if ref is None or float(ref) == 0.0:
                continue
            sign = 1.0 if str(fill.get("side", "")).lower() == "buy" else -1.0
            slip_vals.append(float(sign * (price - float(ref)) / float(ref) * 1e4))
        slip_arr = np.array(slip_vals, dtype=float) if slip_vals else None
        l4.update(
            {
                "notional": float(notional.sum()),
                "fees": float(fees.sum()),
                "slip_bps_median": float(np.median(slip_arr)) if slip_arr is not None else None,
                "slip_bps_p95": float(np.percentile(slip_arr, 95))
                if slip_arr is not None
                else None,
                "slip_bps_max": float(np.max(slip_arr)) if slip_arr is not None else None,
                "fill_timing": sorted({str(f.get("fill_timing")) for f in fills}),
            }
        )

    # ── L5 敞口（按快照 weights）──
    max_single = 0.0
    max_gross = 0.0
    max_positions = 0
    top5_list: list[float] = []
    cash_ratios: list[float] = []
    for snap in snaps:
        weights = snap.get("weights")
        if isinstance(weights, dict):
            clean = {str(k): float(v) for k, v in weights.items() if k != "@CASH" and v is not None}
            if clean:
                vals = sorted(clean.values(), reverse=True)
                max_single = max(max_single, abs(vals[0]))
                max_gross = max(max_gross, sum(abs(x) for x in clean.values()))
                max_positions = max(max_positions, len(clean))
                top5_list.append(sum(abs(x) for x in vals[:5]))
        try:
            total_value = float(snap.get("total_value", 0.0) or 0.0)
            cash = float(snap.get("cash", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
        if total_value != 0.0:
            cash_ratios.append(cash / total_value)
    l5 = {
        "max_single_weight": round(max_single, 4),
        "max_gross_exposure": round(max_gross, 4),
        "max_positions": int(max_positions),
        "avg_cash_ratio": round(float(np.mean(cash_ratios)), 4) if cash_ratios else None,
        "max_top5_weight": round(max(top5_list), 4) if top5_list else None,
        "risk_rules": risk_cfg.get("rules"),
    }

    # ── L6 盈亏/成本 ──
    if snaps:
        nav_arr = np.array([float(s.get("total_value", 0.0) or 0.0) for s in snaps], dtype=float)
        daily_arr = np.array([float(s.get("daily_return", 0.0) or 0.0) for s in snaps], dtype=float)
        peak = np.maximum.accumulate(nav_arr)
        with np.errstate(divide="ignore", invalid="ignore"):
            dd_calc = np.where(peak != 0.0, nav_arr / peak - 1.0, 0.0)
        underwater = dd_calc < 0
        underwater_days = int(underwater.sum())
        longest = _longest_true(underwater)
    else:
        nav_arr = np.array([], dtype=float)
        daily_arr = np.array([], dtype=float)
        underwater_days = 0
        longest = 0
    roll_min, roll_median, roll_neg_ratio = _rolling_sharpe_stats(daily_arr)
    psr = dsr5 = None
    if daily_arr.size > 2:
        rets = [float(x) for x in daily_arr[1:].tolist()]
        try:
            psr = float(psr_from_returns(rets, sr0=0.0))
            dsr5 = float(dsr_from_returns(rets, n_trials=5))
        except (ValueError, ZeroDivisionError, FloatingPointError):
            psr = dsr5 = None
    total_fees = float(metrics.get("total_fees", 0.0) or 0.0)
    impact = _impact_cost(fills)
    mean_nav = float(np.mean(nav_arr)) if nav_arr.size else 0.0
    total_cost = (total_fees + impact) if impact is not None else None
    total_cost_ratio = (total_cost / mean_nav) if (total_cost is not None and mean_nav) else None
    l6 = {
        "total_return": metrics.get("total_return"),
        "annualized_return": metrics.get("annualized_return"),
        "annualized_volatility": metrics.get("annualized_volatility"),
        "sharpe_ratio": metrics.get("sharpe_ratio"),
        "max_drawdown": metrics.get("max_drawdown"),
        "underwater_days": underwater_days,
        "longest_underwater_days": longest,
        "rolling_252_sharpe_min": roll_min,
        "rolling_252_sharpe_median": roll_median,
        "rolling_252_sharpe_negative_ratio": roll_neg_ratio,
        "total_fees": total_fees,
        "slippage_cost": impact,
        "total_cost": total_cost,
        "fee_ratio": metrics.get("fee_ratio"),
        "total_cost_ratio": total_cost_ratio,
        "psr_zero": psr,
        "dsr_n5": dsr5,
    }

    # ── 告警（跑后评估；阈值只来自 thresholds.v1）──
    alerts: list[dict[str, Any]] = []

    def _add(rule_id: str, code: str, message: str, value: Any, threshold: float) -> None:
        rule = rules_by_id[rule_id]
        alerts.append(
            {
                "level": rule.severity,
                "layer": rule.layer,
                "code": code,
                "message": message,
                "value": value,
                "threshold": threshold,
            }
        )

    def _active(rule_id: str) -> ThresholdRule | None:
        rule = rules_by_id.get(rule_id)
        return rule if (rule is not None and rule.effective) else None

    rule = _active("L2_findings_p1")
    if rule is not None and _hit(float(l2["n_findings"]), rule.comparator, rule.threshold):
        _add(
            "L2_findings_p1",
            "DATA_FINDINGS",
            f"数据质量 findings={l2['n_findings']}",
            l2["n_findings"],
            rule.threshold,
        )
    reject_rate = l4.get("reject_rate")
    if reject_rate is not None:
        hit_p0 = (r := _active("L4_reject_rate_p0")) is not None and _hit(
            float(reject_rate), r.comparator, r.threshold
        )
        hit_p1 = (r := _active("L4_reject_rate_p1")) is not None and _hit(
            float(reject_rate), r.comparator, r.threshold
        )
        if hit_p0:
            r0 = rules_by_id["L4_reject_rate_p0"]
            _add(
                "L4_reject_rate_p0",
                "REJECT_RATE_P0",
                f"拒单率 {reject_rate:.1%}",
                reject_rate,
                r0.threshold,
            )
        elif hit_p1:
            r1 = rules_by_id["L4_reject_rate_p1"]
            _add(
                "L4_reject_rate_p1",
                "REJECT_RATE_P1",
                f"拒单率 {reject_rate:.1%}",
                reject_rate,
                r1.threshold,
            )
    fill_rate = l4.get("fill_rate")
    rule = _active("L4_fill_rate_p2")
    if (
        fill_rate is not None
        and rule is not None
        and _hit(float(fill_rate), rule.comparator, rule.threshold)
    ):
        _add(
            "L4_fill_rate_p2",
            "FILL_RATE_LOW",
            f"成交率 {fill_rate:.1%}",
            fill_rate,
            rule.threshold,
        )
    l5_rule_active = _active(HARD_LIMIT_RULE_ID)
    if l5_rule_active is not None and _hit(
        float(l5["max_single_weight"]), l5_rule_active.comparator, l5_effective
    ):
        _add(
            HARD_LIMIT_RULE_ID,
            "SINGLE_WEIGHT",
            f"单标的最大权重 {l5['max_single_weight']:.1%}",
            l5["max_single_weight"],
            l5_effective,
        )
    rule = _active("L5_gross_p1")
    if rule is not None and _hit(float(l5["max_gross_exposure"]), rule.comparator, rule.threshold):
        _add(
            "L5_gross_p1",
            "GROSS_EXPOSURE",
            f"总杠杆 {l5['max_gross_exposure']:.2f}",
            l5["max_gross_exposure"],
            rule.threshold,
        )
    min_daily = float(np.min(daily_arr)) if daily_arr.size else None
    if min_daily is not None:
        hit_p0 = (r := _active("L6_daily_loss_p0")) is not None and _hit(
            min_daily, r.comparator, r.threshold
        )
        hit_p1 = (r := _active("L6_daily_loss_p1")) is not None and _hit(
            min_daily, r.comparator, r.threshold
        )
        if hit_p0:
            r0 = rules_by_id["L6_daily_loss_p0"]
            _add(
                "L6_daily_loss_p0",
                "DAILY_LOSS_P0",
                f"单日亏损 {min_daily:.2%}",
                min_daily,
                r0.threshold,
            )
        elif hit_p1:
            r1 = rules_by_id["L6_daily_loss_p1"]
            _add(
                "L6_daily_loss_p1",
                "DAILY_LOSS_P1",
                f"单日亏损 {min_daily:.2%}",
                min_daily,
                r1.threshold,
            )
    max_dd = l6["max_drawdown"]
    if max_dd is not None:
        hit_hard = (r := _active("L6_drawdown_hard")) is not None and _hit(
            float(max_dd), r.comparator, r.threshold
        )
        hit_soft = (r := _active("L6_drawdown_soft")) is not None and _hit(
            float(max_dd), r.comparator, r.threshold
        )
        if hit_hard:
            rh = rules_by_id["L6_drawdown_hard"]
            _add(
                "L6_drawdown_hard",
                "DRAWDOWN_HARD",
                f"最大回撤 {float(max_dd):.2%}",
                float(max_dd),
                rh.threshold,
            )
        elif hit_soft:
            rs = rules_by_id["L6_drawdown_soft"]
            _add(
                "L6_drawdown_soft",
                "DRAWDOWN_SOFT",
                f"最大回撤 {float(max_dd):.2%}",
                float(max_dd),
                rs.threshold,
            )
    neg_ratio = l6["rolling_252_sharpe_negative_ratio"]
    rule = _active("L6_rolling_sharpe_neg_ratio_p2")
    if (
        neg_ratio is not None
        and rule is not None
        and _hit(float(neg_ratio), rule.comparator, rule.threshold)
    ):
        _add(
            "L6_rolling_sharpe_neg_ratio_p2",
            "ROLLING_SHARPE_NEG",
            f"滚动 252 日 Sharpe 为负窗口占比 {float(neg_ratio):.1%}",
            float(neg_ratio),
            rule.threshold,
        )
    rule = _active("L6_total_cost_high")
    if (
        total_cost_ratio is not None
        and rule is not None
        and _hit(float(total_cost_ratio), rule.comparator, rule.threshold)
    ):
        _add(
            "L6_total_cost_high",
            "TOTAL_COST_HIGH",
            f"总成本/平均 NAV {float(total_cost_ratio):.2%}",
            float(total_cost_ratio),
            rule.threshold,
        )
    rule = _active("L6_psr_low")
    if psr is not None and rule is not None and _hit(psr, rule.comparator, rule.threshold):
        _add(
            "L6_psr_low",
            "PSR_LOW",
            f"PSR(0)={psr:.3f} < {rule.threshold:g}",
            psr,
            rule.threshold,
        )
    rule = _active("L6_dsr_low")
    if dsr5 is not None and rule is not None and _hit(dsr5, rule.comparator, rule.threshold):
        _add(
            "L6_dsr_low",
            "DSR_LOW",
            f"DSR(N=5)={dsr5:.3f} < {rule.threshold:g}",
            dsr5,
            rule.threshold,
        )

    # ── 熔断模拟（跑后重放日快照；阈值同样来自 thresholds.v1）──
    breaker_soft = float(rules_by_id["L6_drawdown_soft"].threshold)
    breaker_hard = float(rules_by_id["L6_drawdown_hard"].threshold)
    breaker_dl1 = float(rules_by_id["L6_daily_loss_p1"].threshold)
    breaker_dl0 = float(rules_by_id["L6_daily_loss_p0"].threshold)
    breaker_rr1 = float(rules_by_id["L4_reject_rate_p1"].threshold)
    timeline: list[dict[str, Any]] = []
    state = "NORMAL"
    threshold_dates: dict[str, str] = {}
    days_breached = {"soft": 0, "hard": 0, "throttle": 0}
    for snap in snaps:
        day_text = str(snap.get("date"))
        dd_value = float(snap.get("drawdown", 0.0) or 0.0)
        dr_value = float(snap.get("daily_return", 0.0) or 0.0)
        if dd_value <= breaker_hard or dr_value <= breaker_dl0:
            days_breached["hard"] += 1
            if "hard_halt" not in threshold_dates:
                threshold_dates["hard_halt"] = day_text
                timeline.append(
                    {
                        "date": day_text,
                        "event": "HARD_HALT",
                        "drawdown": dd_value,
                        "daily_return": dr_value,
                    }
                )
            if state not in ("HARD_HALT", "FORCED_UNWIND"):
                state = "HARD_HALT"
        elif dd_value <= breaker_soft or dr_value <= breaker_dl1:
            days_breached["soft"] += 1
            if "soft_halt" not in threshold_dates:
                threshold_dates["soft_halt"] = day_text
                timeline.append(
                    {
                        "date": day_text,
                        "event": "SOFT_HALT",
                        "drawdown": dd_value,
                        "daily_return": dr_value,
                    }
                )
            if state == "NORMAL":
                state = "SOFT_HALT"
        if reject_rate is not None and float(reject_rate) > breaker_rr1:
            if "throttle" not in threshold_dates:
                threshold_dates["throttle"] = "run-level"
                timeline.append(
                    {"date": "run-level", "event": "THROTTLE", "reject_rate": reject_rate}
                )
                days_breached["throttle"] = 1
    breaker = {
        "mode": "post-hoc replay（跑后重放，不是实时熔断）",
        "thresholds": {
            "soft_halt": breaker_soft,
            "hard_halt": breaker_hard,
            "daily_loss_p1": breaker_dl1,
            "daily_loss_p0": breaker_dl0,
            "reject_rate_p1": breaker_rr1,
        },
        "state_reached": state,
        "triggered": {k: (k in threshold_dates) for k in ("throttle", "soft_halt", "hard_halt")},
        "first_trigger": threshold_dates,
        "days_breached": days_breached,
        "timeline": timeline,
    }

    return {
        "schema_version": "monitor.v1",
        "phase": "S6-Phase1",
        "as_of": as_of,
        "run": {
            "run_id": manifest.get("run_id"),
            "path": str(run_dir),
            "strategy": run_cfg.get("strategy"),
            "period": run_cfg.get("period"),
            "n_days": n_days,
            "status": manifest.get("status"),
            "price_view": run_cfg.get("price_view"),
            "handler": exec_cfg.get("handler"),
            "slippage": exec_cfg.get("slippage"),
        },
        "thresholds": threshold_values,
        "thresholds_meta": thresholds_meta,
        "layers": {
            "L1_infrastructure": l1,
            "L2_market_data": l2,
            "L3_strategy_signal": l3,
            "L4_orders": l4,
            "L5_exposure": l5,
            "L6_pnl_cost": l6,
        },
        "alerts": alerts,
        "alert_summary": {
            "P0": sum(1 for a in alerts if a["level"] == "P0"),
            "P1": sum(1 for a in alerts if a["level"] == "P1"),
            "P2": sum(1 for a in alerts if a["level"] == "P2"),
            "P3": sum(1 for a in alerts if a["level"] == "P3"),
        },
        "circuit_breaker_simulation": breaker,
        "disclaimer": "跑后审计口径：基于 btf 回测产物重放阈值，不代表已有实盘监控或实时熔断。",
    }


def write_monitor(monitor: dict[str, Any], out_dir: Path) -> tuple[Path, Path]:
    """确定性落盘：`monitor_<run_id>.json` + `latest.json`（无墙钟时间戳）。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    run_id = monitor["run"]["run_id"]
    out_file = out_dir / f"monitor_{run_id}.json"
    out_file.write_text(
        json.dumps(monitor, ensure_ascii=False, sort_keys=True, indent=2, default=float) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    latest = {
        "schema_version": "monitor.v1",
        "run_id": run_id,
        "file": str(out_file),
        "as_of": monitor["as_of"],
    }
    latest_file = out_dir / "latest.json"
    latest_file.write_text(
        json.dumps(latest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return out_file, latest_file


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="S6 Phase1 监控重放（只读 btf run 产物；rc 0 成功 / 1 run 数据错 / 2 用法或阈值配置错）"
    )
    parser.add_argument("--run", required=True, help="run 目录（含 manifest.json 等产物）")
    parser.add_argument("--out", help="输出目录（默认 工作区/回测产物/derived/s6_monitor）")
    parser.add_argument(
        "--thresholds", help="阈值配置路径（白名单：btf/btf/config/thresholds*.json）"
    )
    parser.add_argument("--as-of", dest="as_of", help="YYYY-MM-DD（缺省取 run 末快照 date）")
    parser.add_argument("--json", action="store_true", help="向 stdout 输出完整 monitor JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    as_of: str | None = None
    if args.as_of is not None:
        try:
            as_of = _normalize_as_of(args.as_of)
        except ValueError as exc:
            print(f"[error] {exc}", file=sys.stderr)
            return 2
    run_dir = Path(args.run)
    try:
        if as_of is None:
            as_of = _as_of_from_snapshots(_read_jsonl(run_dir / "snapshots.jsonl"))
        thresholds = load_thresholds(args.thresholds, as_of=as_of)
    except MonitorDataError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1
    except ConfigError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    try:
        monitor = build_monitor(run_dir, thresholds, as_of=as_of)
    except MonitorDataError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1
    out_dir = Path(args.out) if args.out else _DEFAULT_OUT
    try:
        out_file, _latest_file = write_monitor(monitor, out_dir)
    except OSError as exc:
        print(f"[error] 写出失败：{exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(monitor, ensure_ascii=False, sort_keys=True, indent=2, default=float))
    else:
        print(json.dumps(monitor["alert_summary"], ensure_ascii=False, sort_keys=True))
        print(f"[ok] {out_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
