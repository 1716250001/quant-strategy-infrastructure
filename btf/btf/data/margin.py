# -*- coding: utf-8 -*-
"""`margin_detail` 两融明细全历史装载器（REQ-20261223-05 U3-E；只读数据口）。

**做什么**：给策略层只读两融访问器（`StrategyContext.margin_history`）提供
`margin_detail` 的「单标的 × 单字段」全历史序列——一次装载、内存切片。

装载语义（与 `MoneyflowLoader`/`DailyBasicLoader` 同构；`common.reader.read_margin_pit`
逐位对拍见 `tests/test_pit_conformance.py` CF9）：

- **下界跨 `run.period.start`**：本类签名不含 `start`/`end`——一次装载盘上
  **全部**可用年文件（主库 15 分区 2012–2026）；`end` 截断只在
  `StrategyContext.margin_history` 侧 `bisect_right` 完成。
- **缓存归属**：键 `(symbol, field)`，值是不可变 tuple；由 `runtime._run_engine`
  每次 run 构造一个实例（ctx 每 bar 重建，缓存放 ctx 会逐日重读年文件）。
- **字段白名单**：`MARGIN_FIELDS`（8 个数值列，与 `config.MARGIN_PIT_FIELDS`
  一致：CF2）；非白名单 → `ValueError`。全开 8 列，顺序冻结。
- **单位换算**：`MARGIN.conversions` 为空（**原值无换算**；`rzye`/`rqye`/`rzrqye`
  等为元，`rqyl` 等为股）。
- **缺失语义**：某行值缺失/非有限 → `None`（**保留行位**）；0/负值不剔除；
  该 symbol 无行 → `((), ())`。
- **fail-loud**（`MarginDataError`）：表目录无年文件 / 年文件缺列（含 `field`）/
  空或异码 `ts_code` / 非法 `trade_date`（非 YYYYMMDD 合法日历日或年份与年文件
  stem 不一致）/ 同 symbol `trade_date` 重复（主键 `ts_code+trade_date` 唯一）。
- **available_at = trade_date**（T 日 EOD）：`on_close` 当日可读、`on_open` 当日
  由 `StrategyContext._guard_end` 拒。含 ETF/LOF 原样保留（如 `510050.SH` 非空）。

IO 纪律：只经 `data.core.YearTableStore`（契约新 9：`data` 域唯一 IO 入口）。
"""

from __future__ import annotations

import math
from datetime import date
from itertools import pairwise
from pathlib import Path
from typing import Any

from btf.data.tables_meta import MARGIN
from btf.domain.types import TradingDate

__all__ = [
    "MARGIN_FIELDS",
    "UNIT_FACTORS",
    "MarginDataError",
    "MarginLoader",
]

#: 数据表（`tables_meta` 已登记：BY_YEAR，主键 `ts_code+trade_date`）
_TABLE = MARGIN.name
#: 字段白名单（与 config.MARGIN_PIT_FIELDS 一致；顺序冻结）
MARGIN_FIELDS: tuple[str, ...] = (
    "rzye",
    "rqye",
    "rzmre",
    "rqyl",
    "rzche",
    "rqchl",
    "rqmcl",
    "rzrqye",
)
#: 单位换算（单一真源：tables_meta.MARGIN.conversions；缺省 ×1.0）
UNIT_FACTORS: dict[str, float] = {c.field: c.factor for c in MARGIN.conversions}

#: 序列形态：升序日期 ＋ 同长取值（`None` = 该行有记录但值缺失）
Series = tuple[tuple[TradingDate, ...], tuple[float | None, ...]]


class MarginDataError(RuntimeError):
    """margin_detail 数据配置/完整性错误（fail-loud：不静默返回空冒充「无数据」）。"""


def _is_valid_ymd(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 8 or not value.isdigit():
        return False
    try:
        date(int(value[:4]), int(value[4:6]), int(value[6:8]))
    except ValueError:
        return False
    return True


class MarginLoader:
    """`margin_detail` 全历史装载器（run 级单例；下界＝表覆盖起点）。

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
        """该标的该字段的**全部**可用历史（升序）；二次调用零 IO。"""
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("margin loader: symbol 必须是非空字符串（如 '000001.SZ'）")
        if field not in MARGIN_FIELDS:
            raise ValueError(f"margin 字段 {field!r} 不在白名单 {MARGIN_FIELDS}")
        sym = symbol.strip()
        key = (sym, field)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        store = self._resolve_store()
        years = store.file_stems(_TABLE)
        if not years:
            raise MarginDataError(
                f"表 {_TABLE} 在 {store.root} 下无年文件——两融数据不可用"
                f"（检查数据根配置或表布局；禁止静默返回空）"
            )
        columns = ("ts_code", "trade_date", field)
        factor = UNIT_FACTORS.get(field, 1.0)
        rows: list[tuple[TradingDate, float | None]] = []
        for stem in years:
            year = int(stem)
            try:
                table = store.read_year_where(_TABLE, year, columns, [sym])
            except Exception as exc:
                names = store.schema_names(_TABLE, year=year)
                missing = [c for c in columns if c not in names]
                if missing:
                    raise MarginDataError(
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
                    raise MarginDataError(
                        f"表 {_TABLE} 年文件 {year}.parquet 返回空/异码 ts_code={code!r}"
                        f"（期望 {sym}）"
                    )
                day_str = "" if day is None else str(day).strip()
                if not _is_valid_ymd(day_str):
                    raise MarginDataError(
                        f"表 {_TABLE} 标的 {sym} 存在非法 trade_date={day!r}（须为 YYYYMMDD）"
                    )
                if day_str[:4] != stem:
                    raise MarginDataError(
                        f"表 {_TABLE} 标的 {sym} 的 trade_date={day_str} 与年文件 stem={stem} 不一致"
                    )
                out_val: float | None
                if value is None:
                    out_val = None
                else:
                    try:
                        out_val = float(value) * factor
                    except (TypeError, ValueError) as exc:
                        raise MarginDataError(
                            f"表 {_TABLE} 标的 {sym} @ {day_str} 的 {field} 值非法: {value!r}"
                        ) from exc
                    if not math.isfinite(out_val):
                        out_val = None
                rows.append((TradingDate.from_ymd(day_str), out_val))
        rows.sort(key=lambda item: item[0])
        for prev, cur in pairwise(rows):
            if prev[0] == cur[0]:
                raise MarginDataError(
                    f"表 {_TABLE} 标的 {sym} 存在重复 trade_date={cur[0].to_ymd()}"
                    f"（主键 ts_code+trade_date 应唯一；静默去重会污染分位）"
                )
        out: Series = (
            tuple(item[0] for item in rows),
            tuple(item[1] for item in rows),
        )
        self._cache[key] = out
        return out
