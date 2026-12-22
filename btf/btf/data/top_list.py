# -*- coding: utf-8 -*-
"""`top_list` 龙虎榜只读装载器（REQ-20261222-01 W2；只读数据口）。

**做什么**：给策略层只读龙虎榜访问器（`StrategyContext.top_list_history`）提供
`top_list` 的「单标的 × 单字段」全历史上榜日聚合序列——一次装载、内存切片。

装载语义：

- **下界跨 `run.period.start`**：本类签名不含 `start`/`end`——一次装载盘上
  **全部**可用年文件（2008–2026）；`end` 截断只在
  `StrategyContext.top_list_history` 侧 `bisect_right` 完成。
- **缓存归属**：键 `(symbol, field)`，值是不可变 tuple；由 `runtime._run_engine`
  每次 run 构造一个实例（ctx 每 bar 重建，缓存放 ctx 会逐日重读年文件）。
- **字段白名单**：`TOP_LIST_FIELDS`（仅**可加量**：`net_amount`（必需）+
  `l_buy` / `l_sell` / `l_amount` / `amount`）；非白名单 → `ValueError`。
  `net_rate / amount_rate / turnover_rate / pct_change / close / float_values /
  reason / name` 不进白名单。
- **聚合口径**：同 `(ts_code, trade_date)` 多 `reason` 多行**不 fail-loud**，
  按日对请求字段的**非 null 有限值求和**；组内全 null → `None`（**保留行位**，
  该日仍输出一条）；组内部分 null → 跳过 null 求和（与 pandas `sum` skipna
  语义一致；全 null 组输出 `None` 而**非** 0，策略层按预注册口径处理）。
- **缺失语义**：行值缺失/非有限 → 不计入求和；全 null 组 → `None` 保留行位；
  该 symbol 无行 → `((), ())`。
- **fail-loud**（`TopListDataError`）：表目录无年文件 / 年文件缺列（含 `field`）/
  空或异码 `ts_code` / 非法 `trade_date`（须 8 位合法日历日且年份与年文件一致）。
- **available_at = trade_date**（T 日 EOD）：`on_close` 当日可读、`on_open` 当日
  由 `StrategyContext._guard_end` 拒。

IO 纪律：只经 `data.core.YearTableStore`（契约新 9：`data` 域唯一 IO 入口），
不直呼 `parquet_reader`、不 import `pyarrow.parquet`、不依赖 pandas。
"""

from __future__ import annotations

import math
from datetime import date
from pathlib import Path
from typing import Any

from btf.data.tables_meta import TOP_LIST
from btf.domain.types import TradingDate

__all__ = [
    "TOP_LIST_FIELDS",
    "TopListDataError",
    "TopListLoader",
]

#: 数据表（`tables_meta` 已登记：BY_YEAR，逻辑键 `ts_code+trade_date`）
_TABLE = TOP_LIST.name
#: 字段白名单（仅可加量；`net_amount` 必需 + 4 个可选；顺序即文档展示序）
TOP_LIST_FIELDS: tuple[str, ...] = ("net_amount", "l_buy", "l_sell", "l_amount", "amount")

#: 序列形态：升序上榜日 ＋ 同长日聚合取值（`None` = 该日组内全 null）
Series = tuple[tuple[TradingDate, ...], tuple[float | None, ...]]


class TopListDataError(RuntimeError):
    """top_list 数据配置/完整性错误（fail-loud：不静默返回空冒充「无数据」）。"""


def _is_valid_ymd(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 8 or not value.isdigit():
        return False
    try:
        date(int(value[:4]), int(value[4:6]), int(value[6:8]))
    except ValueError:
        return False
    return True


def _finite_or_none(value: Any) -> float | None:
    if value is None:
        return None
    out = float(value)
    return out if math.isfinite(out) else None


class TopListLoader:
    """`top_list` 全历史上榜日聚合装载器（run 级单例；下界＝表覆盖起点）。

    `store` 可注入（测试/共享缓存）；缺省惰性新建 `YearTableStore(max_entries=32)`。
    构造零 IO；按 `(symbol, field)` 缓存，二次调用不增长 `load_count`。
    """

    def __init__(
        self,
        root: Path | None = None,
        *,
        store: Any = None,
        max_entries: int = 32,
    ) -> None:
        #: 缺省 root 由 `YearTableStore` 回落主库（`MARKET_DATA_DIR`）
        self._root = Path(root) if root is not None else None
        self._store: Any = store
        self._max_entries = int(max_entries)
        self._cache: dict[tuple[str, str], Series] = {}
        #: 年文件装载次数；构造 0，二次调用不增长
        self.load_count = 0

    def _resolve_store(self) -> Any:
        if self._store is None:
            from btf.data.core import YearTableStore

            self._store = YearTableStore(root=self._root, max_entries=self._max_entries)
        return self._store

    def __call__(self, symbol: str, field: str) -> Series:
        """该标的该字段的**全部**可用上榜日聚合序列（升序）；二次调用零 IO。"""
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("top_list loader: symbol 必须是非空字符串（如 '000001.SZ'）")
        if field not in TOP_LIST_FIELDS:
            raise ValueError(f"top_list 字段 {field!r} 不在白名单 {TOP_LIST_FIELDS}")
        sym = symbol.strip()
        key = (sym, field)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        store = self._resolve_store()
        years = store.file_stems(_TABLE)
        if not years:
            raise TopListDataError(
                f"表 {_TABLE} 在 {store.root} 下无年文件——龙虎榜数据不可用"
                f"（检查数据根配置或表布局；禁止静默返回空）"
            )
        columns = ("ts_code", "trade_date", field)
        #: 日聚合累加器：trade_date -> [sum|None, 是否含至少一个有限非 null 值]
        grouped: dict[str, list[Any]] = {}
        for stem in years:
            year = int(stem)
            # OBS-20261217-02 同型：正常路径不前置 schema_names（缺列在异常分支回读）
            try:
                table = store.read_year_where(_TABLE, year, columns, [sym])
            except Exception as exc:
                names = store.schema_names(_TABLE, year=year)
                missing = [c for c in columns if c not in names]
                if missing:
                    raise TopListDataError(
                        f"表 {_TABLE} 年文件 {year}.parquet 缺列 {missing}"
                        f"（实列：{', '.join(names)}）"
                    ) from exc
                raise
            self.load_count += 1
            if table is None or not table.num_rows:
                continue  # 无文件 / 年文件被移走 / 该年无该标的行为
            for code, day, value in zip(
                table.column("ts_code").to_pylist(),
                table.column("trade_date").to_pylist(),
                table.column(field).to_pylist(),
                strict=True,
            ):
                code_str = "" if code is None else str(code).strip()
                if code_str != sym:
                    raise TopListDataError(
                        f"表 {_TABLE} 年文件 {year}.parquet 返回非法 ts_code={code!r}"
                        f"（请求标的 {sym}；空/异码拒绝静默跳过）"
                    )
                day_str = "" if day is None else str(day).strip()
                if not _is_valid_ymd(day_str) or day_str[:4] != stem:
                    raise TopListDataError(
                        f"表 {_TABLE} 标的 {sym} 存在非法 trade_date={day!r}"
                        f"（须为 YYYYMMDD 且年份与年文件 {stem} 一致）"
                    )
                val = _finite_or_none(value)
                slot = grouped.get(day_str)
                if slot is None:
                    grouped[day_str] = [val, val is not None]
                elif val is not None:
                    slot[0] = val if slot[0] is None else slot[0] + val
                    slot[1] = True
        days = sorted(grouped)
        out: Series = (
            tuple(TradingDate.from_ymd(d) for d in days),
            tuple(grouped[d][0] if grouped[d][1] else None for d in days),
        )
        self._cache[key] = out
        return out
