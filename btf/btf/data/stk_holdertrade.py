# -*- coding: utf-8 -*-
"""`stk_holdertrade` 股东/高管增减持事件只读装载器（REQ-20261222-01 W3；只读事件口）。

**做什么**：给策略层只读事件访问器（`StrategyContext.holder_trade_events`）提供
`stk_holdertrade` 的「单标的 × 可选过滤」全历史事件序列——一次装载、内存切片。

装载语义：

- **下界跨 `run.period.start`**：本类签名不含 `start`/`end`——一次装载盘上
  **全部**可用年文件（1994/1996–2026）；`end` 截断与可见性过滤只在
  `StrategyContext.holder_trade_events` 侧完成。
- **缓存归属**：键 `(symbol, holder_type, in_de)`，值是不可变 tuple；由
  `runtime._run_engine` 每次 run 构造一个实例。
- **事件多行**：同 `(ts_code, ann_date)` 可多行（同一公告日多位股东/多笔增减持），
  **不聚合、不去重**；按 `holder_type` / `in_de` 过滤（`None` = 不过滤）。
- **PIT（用户 2026-12-22 裁定）**：`available_at = ann_date + 1 SSE 交易日`
  （`trade_cal` SSE 开市日 `bisect_right` 的首个严格晚于 `ann_date` 的开市日）；
  可见性 `available_at <= end`（公告日当日不可见、下一 SSE 开市日可见）。
  与研究口径 `ann_date <= T` 存在 1 交易日差；btf 验算须按 btf 口径重跑。
- **原始值纪律**：数值列原始值（缺值/非有限 → `None` 保留行位）；**不内置**
  研究侧 fallback 公式（如 `change_vol / total_share * 100`）。
- **枚举集合**：`holder_type ∈ HOLDER_TYPES`（C=公司 / G=高管 / P=个人）；
  `in_de ∈ IN_DE_VALUES`（IN=增持 / DE=减持）。
- **fail-loud**（`StkHoldertradeDataError`）：表目录无年文件 / 年文件缺列 /
  空或异码 `ts_code` / 非法 `ann_date`（8 位合法日历日且年份与年文件一致）/
  `holder_type` 或 `in_de` 不在冻结集合 / 无下一 SSE 开市日 / `trade_cal` 缺失、
  缺列或无 SSE 开市日。
- **排序**：`(available_at, ann_date)` 稳定升序（跨年按 `file_stems` 年序读取，
  稳定排序保留原始行序）。

IO 纪律：只经 `data.core.YearTableStore`（契约新 9：`data` 域唯一 IO 入口），
不直呼 `parquet_reader`、不 import `pyarrow.parquet`、不依赖 pandas。
"""

from __future__ import annotations

import bisect
import math
from datetime import date
from pathlib import Path
from typing import Any, NamedTuple

from btf.data.tables_meta import STK_HOLDERTRADE
from btf.domain.types import TradingDate

__all__ = [
    "HOLDER_TRADE_COLUMNS",
    "HOLDER_TRADE_VALUE_FIELDS",
    "HOLDER_TYPES",
    "IN_DE_VALUES",
    "HolderTradeEvent",
    "StkHoldertradeDataError",
    "StkHoldertradeLoader",
]

#: 数据表（`tables_meta` 已登记：BY_YEAR，逻辑键 `ts_code+ann_date`（事件多行非唯一））
_TABLE = STK_HOLDERTRADE.name
#: 持有人类型冻结集合（C=公司 / G=高管 / P=个人）
HOLDER_TYPES: tuple[str, ...] = ("C", "G", "P")
#: 增减持方向冻结集合（IN=增持 / DE=减持）
IN_DE_VALUES: tuple[str, ...] = ("IN", "DE")
#: 数值列（原始值；缺值/非有限→None 保留行位；不内置 fallback）
HOLDER_TRADE_VALUE_FIELDS: tuple[str, ...] = (
    "change_vol",
    "change_ratio",
    "after_share",
    "after_ratio",
    "avg_price",
    "total_share",
)
#: 事件列集（不含 ts_code / ann_date）
HOLDER_TRADE_COLUMNS: tuple[str, ...] = (
    "holder_name",
    "holder_type",
    "in_de",
    *HOLDER_TRADE_VALUE_FIELDS,
)


class StkHoldertradeDataError(RuntimeError):
    """stk_holdertrade 数据配置/完整性错误（fail-loud：不静默返回空冒充「无数据」）。"""


class HolderTradeEvent(NamedTuple):
    ann_date: TradingDate
    available_at: str
    holder_name: str | None
    holder_type: str
    in_de: str
    change_vol: float | None
    change_ratio: float | None
    after_share: float | None
    after_ratio: float | None
    avg_price: float | None
    total_share: float | None


def _is_valid_ymd(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 8 or not value.isdigit():
        return False
    try:
        date(int(value[:4]), int(value[4:6]), int(value[6:8]))
    except ValueError:
        return False
    return True


def _clean_str(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s or None


def _finite_or_none(value: Any) -> float | None:
    if value is None:
        return None
    out = float(value)
    return out if math.isfinite(out) else None


class StkHoldertradeLoader:
    """`stk_holdertrade` 事件全历史装载器（run 级单例；下界＝表覆盖起点）。

    `store` 可注入（测试/共享缓存）；缺省惰性新建 `YearTableStore(max_entries=32)`。
    构造零 IO：首次 `__call__` 才读 `trade_cal` 与源表年文件；`_open_days` 懒加载；
    按 `(symbol, holder_type, in_de)` 缓存，二次调用不增长 `load_count`。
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
        self._open_days: list[str] | None = None
        self._cache: dict[tuple[str, str | None, str | None], tuple[HolderTradeEvent, ...]] = {}
        #: 原始表（trade_cal + 年文件）装载次数；构造 0，二次调用不增长
        self.load_count = 0

    def _resolve_store(self) -> Any:
        if self._store is None:
            from btf.data.core import YearTableStore

            self._store = YearTableStore(root=self._root, max_entries=self._max_entries)
        return self._store

    def _load_open_days(self) -> list[str]:
        """SSE 开市日升序（与 `FundamentalPitLoader` 同口径）；懒加载 + 缓存。"""
        if self._open_days is not None:
            return self._open_days
        store = self._resolve_store()
        cal_cols = ("exchange", "cal_date", "is_open")
        try:
            table = store.read_file("trade_cal", columns=list(cal_cols))
        except Exception as exc:
            names = store.schema_names("trade_cal")
            missing = [c for c in cal_cols if c not in names]
            if missing:
                raise StkHoldertradeDataError(
                    f"trade_cal 缺列 {missing}（实列：{', '.join(names)}）"
                ) from exc
            raise
        self.load_count += 1
        if table is None:
            raise StkHoldertradeDataError(
                f"缺少交易日历 trade_cal（root={store.root}）"
                f"——stk_holdertrade PIT 无法计算 available_at"
            )
        names = table.column_names
        missing = [c for c in cal_cols if c not in names]
        if missing:
            raise StkHoldertradeDataError(f"trade_cal 缺列 {missing}（实列：{', '.join(names)}）")
        days: set[str] = set()
        for ex, cal, is_open in zip(
            table.column("exchange").to_pylist(),
            table.column("cal_date").to_pylist(),
            table.column("is_open").to_pylist(),
            strict=True,
        ):
            if _clean_str(ex) != "SSE":
                continue
            try:
                op = int(float(str(is_open).strip()))
            except (TypeError, ValueError):
                continue
            if op != 1:
                continue
            day = _clean_str(cal)
            if day is not None:
                days.add(day)
        if not days:
            raise StkHoldertradeDataError(f"trade_cal 无 SSE 开市日（root={store.root}）")
        self._open_days = sorted(days)
        return self._open_days

    def __call__(
        self,
        symbol: str,
        *,
        holder_type: str | None = None,
        in_de: str | None = None,
    ) -> tuple[HolderTradeEvent, ...]:
        """该标的全部事件（多行；按 `holder_type`/`in_de` 可选过滤；升序）；二次调用零 IO。"""
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("stk_holdertrade loader: symbol 必须是非空字符串（如 '000001.SZ'）")
        if holder_type is not None and holder_type not in HOLDER_TYPES:
            raise ValueError(
                f"stk_holdertrade loader: holder_type={holder_type!r} 不在冻结集合 {HOLDER_TYPES}"
            )
        if in_de is not None and in_de not in IN_DE_VALUES:
            raise ValueError(f"stk_holdertrade loader: in_de={in_de!r} 不在冻结集合 {IN_DE_VALUES}")
        sym = symbol.strip()
        key = (sym, holder_type, in_de)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        store = self._resolve_store()
        open_days = self._load_open_days()
        years = store.file_stems(_TABLE)
        if not years:
            raise StkHoldertradeDataError(
                f"表 {_TABLE} 在 {store.root} 下无年文件——股东增减持数据不可用"
                f"（检查数据根配置或表布局；禁止静默返回空）"
            )
        columns = ("ts_code", "ann_date", *HOLDER_TRADE_COLUMNS)
        events: list[HolderTradeEvent] = []
        for stem in years:
            year = int(stem)
            # OBS-20261217-02 同型：正常路径不前置 schema_names（缺列在异常分支回读）
            try:
                table = store.read_year_where(_TABLE, year, columns, [sym])
            except Exception as exc:
                names = store.schema_names(_TABLE, year=year)
                missing = [c for c in columns if c not in names]
                if missing:
                    raise StkHoldertradeDataError(
                        f"表 {_TABLE} 年文件 {year}.parquet 缺列 {missing}"
                        f"（实列：{', '.join(names)}）"
                    ) from exc
                raise
            self.load_count += 1
            if table is None or not table.num_rows:
                continue  # 无文件 / 年文件被移走 / 该年无该标的行为
            col = {name: table.column(name).to_pylist() for name in columns}
            for i in range(table.num_rows):
                code_raw = col["ts_code"][i]
                if _clean_str(code_raw) != sym:
                    raise StkHoldertradeDataError(
                        f"表 {_TABLE} 年文件 {year}.parquet 返回非法 ts_code={code_raw!r}"
                        f"（请求标的 {sym}；空/异码拒绝静默跳过）"
                    )
                ann_raw = col["ann_date"][i]
                ann_str = _clean_str(ann_raw)
                if not _is_valid_ymd(ann_str) or ann_str[:4] != stem:
                    raise StkHoldertradeDataError(
                        f"表 {_TABLE} 标的 {sym} 存在非法 ann_date={ann_raw!r}"
                        f"（须为 YYYYMMDD 且年份与年文件 {stem} 一致）"
                    )
                ht = _clean_str(col["holder_type"][i])
                if ht not in HOLDER_TYPES:
                    raise StkHoldertradeDataError(
                        f"表 {_TABLE} 标的 {sym} ann_date={ann_str} "
                        f"holder_type={col['holder_type'][i]!r} 不在冻结集合 {HOLDER_TYPES}"
                    )
                direction = _clean_str(col["in_de"][i])
                if direction not in IN_DE_VALUES:
                    raise StkHoldertradeDataError(
                        f"表 {_TABLE} 标的 {sym} ann_date={ann_str} "
                        f"in_de={col['in_de'][i]!r} 不在冻结集合 {IN_DE_VALUES}"
                    )
                pos = bisect.bisect_right(open_days, ann_str)
                if pos >= len(open_days):
                    raise StkHoldertradeDataError(
                        f"表 {_TABLE} 标的 {sym} ann_date={ann_str} 无下一 SSE 开市日"
                        f"（trade_cal 覆盖不足，无法计算 available_at）"
                    )
                available_at = open_days[pos]
                if holder_type is not None and ht != holder_type:
                    continue
                if in_de is not None and direction != in_de:
                    continue
                events.append(
                    HolderTradeEvent(
                        ann_date=TradingDate.from_ymd(ann_str),
                        available_at=available_at,
                        holder_name=_clean_str(col["holder_name"][i]),
                        holder_type=ht,
                        in_de=direction,
                        change_vol=_finite_or_none(col["change_vol"][i]),
                        change_ratio=_finite_or_none(col["change_ratio"][i]),
                        after_share=_finite_or_none(col["after_share"][i]),
                        after_ratio=_finite_or_none(col["after_ratio"][i]),
                        avg_price=_finite_or_none(col["avg_price"][i]),
                        total_share=_finite_or_none(col["total_share"][i]),
                    )
                )
        events.sort(key=lambda e: (e.available_at, e.ann_date))
        out = tuple(events)
        self._cache[key] = out
        return out
