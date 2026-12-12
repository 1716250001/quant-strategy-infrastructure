# -*- coding: utf-8 -*-
"""指数估值序列装载器（REQ-20261211-01；`index_dailybasic` 只读数据口）。

**做什么**：给策略层只读估值访问器（`StrategyContext.valuation_history`）提供
`index_dailybasic` 的「单标的 × 单字段」全历史序列——一次装载、内存切片。

装载语义（B1/B2/B3，03 §二/§3.3）：

- **下界跨 `run.period.start`**：本类签名**不含 `start`/`end`**（结构性保证）——
  一次装载盘上**全部**可用年文件（表覆盖起点 20040102；单个指数首行可能更晚）。
  回溯窗口（如 W=2500 / lookback 2500）属**研究口径**，不得靠提前
  `run.period.start` 实现（那会污染绩效区间、属事后改口径）；`end` 截断只在
  `StrategyContext.valuation_history` 侧 `bisect_right` 完成。
- **缓存归属**：键 `(symbol, field)`，值是不可变 tuple；由 `runtime._run_engine`
  **每次 run 构造一个实例**（ctx 每 bar 重建，缓存放 ctx 会逐日重读年文件）。
- **字段白名单**：`pb / pe_ttm / pe`（无量纲）；`total_mv / float_mv` 本版不开放
  （跨表单位一致性另案，OBS-20261212-15）。非白名单 → `ValueError`（不静默回退）。
- **缺失语义**：某行值缺失 → 该行值为 `None`（**保留行位**，不填 0/前值）；0/负值
  **不剔除**（有效样本规则由策略按预注册口径处理）；该 symbol 无行 → `((), ())`。
- **fail-loud**：表未登记（`tables_meta`）/表目录无年文件/年文件缺列/
  `(symbol, trade_date)` 重复 → 抛错——区别于「无数据」，不静默返回空。
- **不建模发布时滞**：`index_dailybasic` 为 T 日 EOD 数据，`on_close` 即视为可用
  （OBS-20261212-17）；PIT 守卫（`end > now` 拒、`on_open` 当日拒）在
  `StrategyContext._guard_end`，与本类分工明确。

IO 纪律：只经 `data.core.YearTableStore`（契约新 9：`data` 域唯一 IO 入口），
不直呼 `parquet_reader`；不扩 `DataFeed` 协议。
"""

from __future__ import annotations

from itertools import pairwise
from pathlib import Path
from typing import Any

from btf.domain.types import TradingDate

__all__ = ["FIELD_WHITELIST", "IndexValuationLoader", "ValuationDataError"]

#: 数据表（`tables_meta` 已登记：BY_YEAR，主键 `ts_code+trade_date`，无单位换算）
_TABLE = "index_dailybasic"
#: v1 字段白名单（无量纲；顺序即文档展示序）
FIELD_WHITELIST: tuple[str, ...] = ("pb", "pe_ttm", "pe")

#: 序列形态：升序日期 ＋ 同长取值（`None` = 该行有记录但值缺失）
Series = tuple[tuple[TradingDate, ...], tuple[float | None, ...]]


class ValuationDataError(RuntimeError):
    """估值数据配置/完整性错误（fail-loud：不静默返回空冒充「无数据」）。"""


class IndexValuationLoader:
    """`index_dailybasic` 全历史装载器（run 级单例；下界＝表覆盖起点）。

    `store` 可注入（测试/共享缓存）；缺省惰性新建
    `YearTableStore(max_entries=32)`——**专用**容量，不与
    `runtime._table_store()`（`max_entries=16`，基准守卫）互踢 FIFO 条目。
    """

    def __init__(
        self, root: Path | None = None, *, store: Any = None, max_entries: int = 32
    ) -> None:
        #: 缺省 root 由 `YearTableStore` 回落主库（`MARKET_DATA_DIR`）
        self._root = Path(root) if root is not None else None
        self._store: Any = store
        self._max_entries = int(max_entries)
        self._cache: dict[tuple[str, str], Series] = {}

    def _resolve_store(self) -> Any:
        if self._store is None:
            from btf.data.core import YearTableStore

            self._store = YearTableStore(root=self._root, max_entries=self._max_entries)
        return self._store

    def __call__(self, symbol: str, field: str) -> Series:
        """该标的该字段的**全部**可用历史（升序）；二次调用零 IO。"""
        key = (symbol, field)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        if field not in FIELD_WHITELIST:
            raise ValueError(
                f"估值字段 {field!r} 不在白名单 {FIELD_WHITELIST}"
                f"（{_TABLE} 仅开放 pb/pe_ttm/pe；total_mv/float_mv 另案）"
            )
        store = self._resolve_store()
        years = store.file_stems(_TABLE)
        if not years:
            raise ValuationDataError(
                f"表 {_TABLE} 在 {store.root} 下无年文件——估值数据不可用"
                f"（检查数据根配置或表布局；禁止静默返回空）"
            )
        columns = ("ts_code", "trade_date", field)
        rows: list[tuple[TradingDate, float | None]] = []
        for stem in years:
            year = int(stem)
            names = store.schema_names(_TABLE, year=year)
            if not names:
                continue  # 年文件在枚举后被移走：按「该年无数据」跳过
            if field not in names:
                raise ValuationDataError(
                    f"表 {_TABLE} 年文件 {year}.parquet 缺列 {field!r}（实列：{', '.join(names)}）"
                )
            table = store.read_year_where(_TABLE, year, columns, [symbol])
            if table is None or not table.num_rows:
                continue
            for day, value in zip(
                table.column("trade_date").to_pylist(),
                table.column(field).to_pylist(),
                strict=True,
            ):
                rows.append(
                    (TradingDate.from_ymd(str(day)), None if value is None else float(value))
                )
        rows.sort(key=lambda item: item[0])
        for prev, cur in pairwise(rows):
            if prev[0] == cur[0]:
                raise ValuationDataError(
                    f"表 {_TABLE} 标的 {symbol} 存在重复 trade_date={cur[0].to_ymd()}"
                    f"（主键 ts_code+trade_date 应唯一；静默去重会污染分位）"
                )
        out: Series = (
            tuple(item[0] for item in rows),
            tuple(item[1] for item in rows),
        )
        self._cache[key] = out
        return out
