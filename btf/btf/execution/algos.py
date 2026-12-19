# -*- coding: utf-8 -*-
"""执行算法最小实现（**REQ-20261218-02 D4 / B5-1**；纯 stdlib，零随机/零墙钟）。

范围（03 路线图 §3.5，首期只做 TWAP + POV；VWAP/IS 后置）：

- **时间片网格**（`SESSION_BUCKETS`）：连续竞价 4 个一小时片
  `09:30-10:30 / 10:30-11:30 / 13:00-14:00 / 14:00-15:00`；
  **跳过午休 11:30–13:00 与集合竞价 09:15–09:25 / 14:57–15:00**——
  网格起点 09:30（不落 09:15–09:25 开盘集合竞价），切片边界不落 14:57–15:00
  收盘集合竞价（15:00 为日终端点；日 bar 级近似无盘中信息，收盘集合竞价不单独
  落片，真实分钟回放等 REQ-20261218-01 D5）。
  `session_slices(n)` 把上午（`ceil(n/2)` 片）与下午（`floor(n/2)` 片）各自
  等时切分，午休时段永不落片；`n=4` 与 `SESSION_BUCKETS` 逐项一致。
- **TWAP**：母单按片等时切分（默认 `n_slices=4`，可配 `1–8`）；每片数量
  **整手向下**，余量归最后一片；末片不足一手并入前片并披露（`merged=True`
  ——不足 N 手整手时坍缩为单片，由 `twap_stats["tail_merged"]` 与报告披露）。
  价格模型为**日 bar 级近似**：各片价格 = 当日 `bar.open` 经既有滑点模型
  `apply()`（无分钟数据；TCA/披露标注「无日内价格路径；真实分钟回放等 01-D5」）。
- **POV**：单日总量上限 = `floor_lot(bar.volume × effective_rate)`（整手向下；
  卖出按整数股），`effective_rate = min(rate, handler_params.volume_participation)`
  （若同时配置 VPP → 取更严并披露）；`rate` 缺省 `0.10`、**硬上限 `0.30`**
  （`> 0.30` → `AlgoConfigError`，runtime 装配期转 `ConfigError`）。
  单日总量 cap 不足一手 → `VOLUME_CAP` 拒单（`NextOpenHandler._check` 沿用）；
  触发记录 `pov_stats = {"pov_cap_triggered": int, "pov_capped_qty": int}`。
  各片上限受同一日 cap 约束（片级 ≤ `bar.volume × rate`，保守不把日成交量
  `rate` 重复乘片数），按片等时分摊、余量归最后一片。
- **默认 `next_open`**：不经本模块任何切片逻辑（handler 走既有单笔路径，逐位零回归）。

注意：本模块只做**纯函数式数量/片网格计划**——涨跌停/停牌/整手/VPP/卖单语义
全部留在 `NextOpenHandler._check`（切片执行前逐单检查，单一真源）。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = [
    "ALGO_NAMES",
    "AUCTION_WINDOWS",
    "CONTINUOUS_SESSIONS",
    "DEFAULT_ALGO",
    "LUNCH_BREAK",
    "POV_RATE_DEFAULT",
    "POV_RATE_HARD_CAP",
    "POV_SLICES",
    "SESSION_BUCKETS",
    "TWAP_SLICES_DEFAULT",
    "TWAP_SLICES_MAX",
    "TWAP_SLICES_MIN",
    "AlgoConfigError",
    "pov_day_cap",
    "pov_effective_rate",
    "pov_plan",
    "session_slices",
    "split_qty",
    "twap_plan",
    "validate_algo",
]

#: 算法枚举（schema `execution.algo` 同源）
ALGO_NAMES: tuple[str, ...] = ("next_open", "twap", "pov")
DEFAULT_ALGO = "next_open"

#: TWAP 片数（默认 4＝SESSION_BUCKETS；可配 1–8）
TWAP_SLICES_DEFAULT = 4
TWAP_SLICES_MIN = 1
TWAP_SLICES_MAX = 8

#: POV 参与率（缺省 0.10；硬上限 0.30——配置 >0.30 → 装配期 ConfigError）
POV_RATE_DEFAULT = 0.10
POV_RATE_HARD_CAP = 0.30
#: POV 分片数（= 连续竞价 4 片；与 SESSION_BUCKETS 同源）
POV_SLICES = 4

#: 连续竞价时段（上午 / 下午；午休 11:30–13:00 跳过）
CONTINUOUS_SESSIONS: tuple[tuple[str, str], ...] = (("09:30", "11:30"), ("13:00", "15:00"))
#: 午休（仅披露/测试锚点；不产生任何片）
LUNCH_BREAK: tuple[str, str] = ("11:30", "13:00")
#: 集合竞价（09:15–09:25 开盘集合竞价；14:57–15:00 收盘集合竞价——均排除）
AUCTION_WINDOWS: tuple[tuple[str, str], ...] = (("09:15", "09:25"), ("14:57", "15:00"))
#: 时间片网格常量（连续竞价 4 片；TWAP n=4 与 POV 分片即此网格）
SESSION_BUCKETS: tuple[tuple[str, str], ...] = (
    ("09:30", "10:30"),
    ("10:30", "11:30"),
    ("13:00", "14:00"),
    ("14:00", "15:00"),
)


class AlgoConfigError(ValueError):
    """执行算法配置非法（runtime 装配期转 `ConfigError`，fail-loud）。"""


def _to_min(hhmm: str) -> int:
    hh, mm = hhmm.split(":")
    return int(hh) * 60 + int(mm)


def _to_hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _label(start: str, end: str) -> str:
    """片标签（产物 `time_bucket` 口径：`HH:MM-HH:MM`）。"""
    return f"{start}-{end}"


def session_slices(n_slices: int = TWAP_SLICES_DEFAULT) -> tuple[tuple[str, str, str], ...]:
    """等时片网格 → 长度 N 的 `(label, start, end)` 元组（纯函数、确定性）。

    规则：
      - `n_slices=1`：全日单片（标签 `09:30-15:00`，实际仅覆盖两段连续竞价，
        午休 11:30–13:00 与集合竞价不交易）；
      - `n_slices>=2`：上午 `ceil(N/2)` 片、下午 `floor(N/2)` 片，各自等时切分；
        各片严格落在连续竞价时段内（午休/集合竞价**永不落片**）；
      - `n_slices=4` 与 `SESSION_BUCKETS` 逐项一致。
    """
    if isinstance(n_slices, bool) or not isinstance(n_slices, int):
        raise AlgoConfigError(f"n_slices 须为整数（1–8），得 {n_slices!r}")
    if not (TWAP_SLICES_MIN <= n_slices <= TWAP_SLICES_MAX):
        raise AlgoConfigError(
            f"n_slices 须 ∈ [{TWAP_SLICES_MIN},{TWAP_SLICES_MAX}]，得 {n_slices!r}"
        )
    if n_slices == 1:
        return ((_label("09:30", "15:00"), "09:30", "15:00"),)
    out: list[tuple[str, str, str]] = []
    counts = ((n_slices + 1) // 2, n_slices // 2)
    for (s0, s1), k in zip(CONTINUOUS_SESSIONS, counts, strict=True):
        a, b = _to_min(s0), _to_min(s1)
        span = (b - a) // k  # 120/k：k∈{1,2,3,4} 均整除（120/60/40/30 分钟）
        for i in range(k):
            st = _to_hhmm(a + i * span)
            en = _to_hhmm(a + (i + 1) * span)
            out.append((_label(st, en), st, en))
    return tuple(out)


def split_qty(total_qty: int, n_slices: int, lot: int = 1) -> tuple[list[int], bool]:
    """母单数量按片等时切分 → `(各片数量列表, tail_merged)`。

    口径（03 §3.5）：每片数量**整手向下**（`per = floor(total/n)` 再向下取整到
    `lot`），余量归最后一片；若末片不足一手（`tail < lot`）并入前片并返回
    `merged=True`（不足 N 手整手 ⇒ 坍缩为单片并披露）。输出仅保留正数片。
    """
    total = int(total_qty)
    n = int(n_slices)
    unit = max(1, int(lot))
    if total <= 0:
        return ([], False)
    if n <= 1:
        return ([total], False)
    per = (total // n) // unit * unit
    if per <= 0:
        # 不足 N 手整手（每片整手向下 = 0）→ 全量并入单片并披露
        return ([total], True)
    alloc = [per] * (n - 1)
    tail = total - per * (n - 1)
    if tail < unit:
        alloc[-1] += tail
        return (alloc, True)
    alloc.append(tail)
    return (alloc, False)


def twap_plan(
    qty: int, n_slices: int = TWAP_SLICES_DEFAULT, lot: int = 1
) -> tuple[list[tuple[str, int]], bool]:
    """TWAP 切片计划 → `([(片标签, 数量), ...], tail_merged)`（零数量片剔除）。

    坍缩为单片时使用**末片**标签（余量归最后一片语义）。
    """
    grid = session_slices(n_slices)
    alloc, merged = split_qty(qty, n_slices, lot)
    if not alloc:
        return ([], merged)
    if len(alloc) == 1 and n_slices > 1:
        return ([(grid[-1][0], alloc[0])], merged)
    pairs = [(grid[i][0], q) for i, q in enumerate(alloc) if q > 0]
    return (pairs, merged)


def pov_day_cap(volume: float, rate: float, lot: int = 1, *, is_buy: bool = True) -> int:
    """POV 单日总量上限：`floor_lot(volume × rate)`（卖出按整数股）。"""
    cap = int(float(volume) * float(rate))
    if is_buy:
        unit = max(1, int(lot))
        cap = cap // unit * unit
    return max(0, cap)


def pov_plan(
    order_qty: int,
    volume: float,
    rate: float,
    lot: int = 1,
    *,
    is_buy: bool = True,
    n_slices: int = POV_SLICES,
) -> dict[str, Any]:
    """POV 切片计划（确定性）→ dict：

    `slices`        [(片标签, 数量), ...]（正数片；片级上限受同一日 cap 约束）
    `day_cap`       单日总量上限（`floor_lot(volume×rate)`；≤0 ⇒ 调用方已按
                    `VOLUME_CAP` 拒单）
    `exec_qty`      `min(order_qty, day_cap)`
    `triggered`     委托量 > day_cap（POV 上限触发）
    `capped_qty`    被 cap 削去的委托量（`order_qty − exec_qty`；未触发 ⇒ 0）
    """
    unit = max(1, int(lot)) if is_buy else 1
    day_cap = pov_day_cap(volume, rate, lot, is_buy=is_buy)
    exec_qty = max(0, min(int(order_qty), day_cap))
    triggered = int(order_qty) > day_cap
    capped_qty = (int(order_qty) - exec_qty) if triggered else 0
    grid = session_slices(n_slices)
    alloc, _merged = split_qty(exec_qty, n_slices, unit)
    if not alloc:
        pairs: list[tuple[str, int]] = []
    elif len(alloc) == 1 and n_slices > 1:
        pairs = [(grid[-1][0], alloc[0])]
    else:
        pairs = [(grid[i][0], q) for i, q in enumerate(alloc) if q > 0]
    return {
        "slices": pairs,
        "day_cap": int(day_cap),
        "exec_qty": int(exec_qty),
        "triggered": bool(triggered),
        "capped_qty": int(capped_qty),
    }


def pov_effective_rate(rate: float, vpp: float | None = None) -> float:
    """POV 有效参与率：同时配置 VPP → 取更严 `min(rate, vpp)`（并披露）。"""
    r = float(rate)
    return r if vpp is None else min(r, float(vpp))


def validate_algo(algo: Any, params: Any = None) -> dict[str, Any]:
    """`execution.algo` / `algo_params` 校验 + 归一化（fail-loud：AlgoConfigError）。

    返回归一化后的生效参数 dict（`next_open → {}`；`twap → {"n_slices": int}`；
    `pov → {"rate": float}`）。非法枚举/未知键/越界/类型错全部拒载。
    """
    if not isinstance(algo, str) or algo not in ALGO_NAMES:
        raise AlgoConfigError(f"execution.algo 须 ∈ {ALGO_NAMES}，得 {algo!r}")
    if params is None:
        raw: dict[str, Any] = {}
    elif isinstance(params, Mapping):
        raw = dict(params)
    else:
        raise AlgoConfigError(f"execution.algo_params 须为 object，得 {type(params).__name__}")
    if algo == "next_open":
        if raw:
            raise AlgoConfigError(
                f"execution.algo=next_open 不接受 algo_params（得键 {sorted(raw)}）"
            )
        return {}
    if algo == "twap":
        unknown = sorted(set(raw) - {"n_slices"})
        if unknown:
            raise AlgoConfigError(
                f"execution.algo=twap 的 algo_params 含未知键 {unknown}（支持 n_slices）"
            )
        n = raw.get("n_slices", TWAP_SLICES_DEFAULT)
        if isinstance(n, bool) or not isinstance(n, int):
            raise AlgoConfigError(f"twap n_slices 须为整数（1–8），得 {n!r}")
        if not (TWAP_SLICES_MIN <= n <= TWAP_SLICES_MAX):
            raise AlgoConfigError(
                f"twap n_slices 须 ∈ [{TWAP_SLICES_MIN},{TWAP_SLICES_MAX}]，得 {n!r}"
            )
        return {"n_slices": int(n)}
    # algo == "pov"
    unknown = sorted(set(raw) - {"rate"})
    if unknown:
        raise AlgoConfigError(f"execution.algo=pov 的 algo_params 含未知键 {unknown}（支持 rate）")
    rate = raw.get("rate", POV_RATE_DEFAULT)
    if isinstance(rate, bool) or not isinstance(rate, (int, float)):
        raise AlgoConfigError(f"pov rate 须为数值，得 {rate!r}")
    rate_f = float(rate)
    if not (0.0 < rate_f <= POV_RATE_HARD_CAP):
        raise AlgoConfigError(
            f"pov rate 须 ∈ (0, {POV_RATE_HARD_CAP}]（30% 硬上限），得 {rate_f!r}"
        )
    return {"rate": rate_f}
