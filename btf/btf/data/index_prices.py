# -*- coding: utf-8 -*-
"""指数日线全历史装载器（REQ-20261212-02；`index_daily` 只读数据口）。

**做什么**：给策略层只读价格访问器（`StrategyContext.index_history`）提供
`index_daily` 的**单标的全历史**日线——一次装载、内存切片。

装载语义（H2，03 §3.2）：

- **下界跨 `run.period.start`**：本类签名**不含 `start`/`end`**（结构性保证）——
  一次装载盘上**全部**可用年文件（表覆盖起点 19931014）。回溯窗口（如
  `window=2500 + mom_lookback=250 + 1`）属**研究口径**，不得靠提前
  `run.period.start` 实现；`end` 截断只在 `StrategyContext.index_history` 侧
  `bisect_right` 完成。
- **缓存归属**：键 `symbol`，值是不可变 tuple `(dates, bars)`；由
  `runtime._run_engine` **每次 run 构造一个实例**（ctx 每 bar 重建，缓存放
  ctx 会逐日重读年文件）。
- **路由校验**：`daily_table_of(symbol) != "index_daily"` ⇒ `ValueError`
  （文案含目标表名与实际路由表）；**先校验后读盘**。指数码规则单一真源在
  `tables_meta.daily_table_of`，本模块不另写判定。
- **单位**：由 `INDEX_DAILY.conversions` 换算（`vol×100` 手→股、
  `amount×1000` 千元→元）；价格为**名义价**（指数无复权语义，不经
  `price_view`/`price_adjust`）。
- **坏行口径**（与 `feed._to_bar` 一致，02 §1.3-3）：`open/high/low/close/
  pre_close` **任一为空 ⇒ 剔除**并计数 `logger.warning`（文案含 symbol 与
  条数）；**禁填 0、禁代填**。`vol`/`amount` 空 ⇒ `0.0`（同 `_to_bar`）。
- **缺失语义**：该 symbol 无行 ⇒ `((), ())`（不是异常）；某年文件在枚举后
  被移走 ⇒ 跳过该年。
- **fail-loud**：表目录无年文件 / 年文件缺列（含 `pre_close`）/ 同一 symbol
  的 `(ts_code, trade_date)` 重复 ⇒ 抛 `IndexPriceDataError`——区别于
  「无数据」，不静默返回空。

IO 纪律：只经 `data.core.YearTableStore`（契约新 9：`data` 域唯一 IO 入口），
不直呼 `parquet_reader`；不 import `feed`（契约新 8：data 域模块互不依赖）。
"""

from __future__ import annotations

import logging
from itertools import pairwise
from pathlib import Path
from typing import Any

from btf.data.tables_meta import DAILY_ENGINE_COLUMNS, INDEX_DAILY, daily_table_of
from btf.domain.market import Bar
from btf.domain.types import TradingDate

__all__ = ["IndexPriceDataError", "IndexPriceLoader"]

logger = logging.getLogger(__name__)

#: 数据表（`tables_meta` 已登记：BY_YEAR，主键 `ts_code+trade_date`）
_TABLE = INDEX_DAILY.name
#: 列集**单一真源**（9 列，含 `pre_close/vol/amount`；禁手抄列名）
_COLUMNS = DAILY_ENGINE_COLUMNS
#: 单位换算**单一真源**（`vol×100`、`amount×1000`）
_CONVERSIONS = {c.field: c.factor for c in INDEX_DAILY.conversions}
#: 坏行判定字段（`Bar.pre_close` 为必填，与 `feed._to_bar` 同口径）
_ESSENTIALS = ("open", "high", "low", "close", "pre_close")

#: 序列形态：升序日期 ＋ 同长 bar
Series = tuple[tuple[TradingDate, ...], tuple[Bar, ...]]


class IndexPriceDataError(RuntimeError):
    """指数日线数据配置/完整性错误（fail-loud：不静默返回空冒充「无数据」）。"""


def _to_bar(row: dict, conversions: dict[str, float]) -> Bar | None:
    """原始行 → Bar（与 `feed._to_bar` 同口径；坏行返回 None 由调用方计数）。

    `row` 字段为库内原始口径（`vol` 手 / `amount` 千元）；`vol`/`amount`
    空 ⇒ `0.0`（不剔除该行）。
    """
    if any(row.get(k) is None for k in _ESSENTIALS):
        return None
    return Bar(
        symbol=row["ts_code"],
        date=TradingDate.from_ymd(str(row["trade_date"])),
        open=float(row["open"]),
        high=float(row["high"]),
        low=float(row["low"]),
        close=float(row["close"]),
        pre_close=float(row["pre_close"]),
        volume=(float(row["vol"]) if row.get("vol") is not None else 0.0)
        * conversions.get("vol", 1.0),
        amount=(float(row["amount"]) if row.get("amount") is not None else 0.0)
        * conversions.get("amount", 1.0),
    )


class IndexPriceLoader:
    """`index_daily` 全历史装载器（run 级单例；下界＝表覆盖起点 19931014）。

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
        self._cache: dict[str, Series] = {}

    def _resolve_store(self) -> Any:
        if self._store is None:
            from btf.data.core import YearTableStore

            self._store = YearTableStore(root=self._root, max_entries=self._max_entries)
        return self._store

    def __call__(self, symbol: str) -> Series:
        """该标的**全部**有效日线（升序）；二次调用零 IO。"""
        cached = self._cache.get(symbol)
        if cached is not None:
            return cached
        routed = daily_table_of(symbol)
        if routed != _TABLE:
            raise ValueError(
                f"标的 {symbol!r} 路由到 {routed!r}，非 {_TABLE!r}"
                f"——index_history 只接受指数代码（如 000300.SH）"
            )
        store = self._resolve_store()
        years = store.file_stems(_TABLE)
        if not years:
            raise IndexPriceDataError(
                f"表 {_TABLE} 在 {store.root} 下无年文件——指数日线不可用"
                f"（检查数据根配置或表布局；禁止静默返回空）"
            )
        bars: list[Bar] = []
        bad_rows = 0
        for stem in years:
            year = int(stem)
            names = store.schema_names(_TABLE, year=year)
            if not names:
                continue  # 年文件在枚举后被移走：按「该年无数据」跳过
            missing = [c for c in _COLUMNS if c not in names]
            if missing:
                raise IndexPriceDataError(
                    f"表 {_TABLE} 年文件 {year}.parquet 缺列 {missing}（实列：{', '.join(names)}）"
                )
            table = store.read_year_where(_TABLE, year, _COLUMNS, [symbol])
            if table is None or not table.num_rows:
                continue
            for row in table.to_pylist():
                bar = _to_bar(row, _CONVERSIONS)
                if bar is None:
                    bad_rows += 1
                    continue
                bars.append(bar)
        if bad_rows:
            logger.warning(
                "index_prices(%s): 剔除坏行 %d 条（OHLC/pre_close 空值）", symbol, bad_rows
            )
        bars.sort(key=lambda item: item.date)
        for prev, cur in pairwise(bars):
            if prev.date == cur.date:
                raise IndexPriceDataError(
                    f"表 {_TABLE} 标的 {symbol} 存在重复 trade_date={cur.date.to_ymd()}"
                    f"（主键 ts_code+trade_date 应唯一；静默去重会污染分位）"
                )
        out: Series = (tuple(item.date for item in bars), tuple(bars))
        self._cache[symbol] = out
        return out
