# -*- coding: utf-8 -*-
"""财务 PIT 全历史装载器（REQ-20261216-01；`income` / `fina_indicator` 只读数据口）。

**做什么**：给策略层只读财务访问器（`StrategyContext.fundamental_history`）提供
`income` / `fina_indicator` 的 PIT 序列——一次装载、按 `as_of`（end）切视图。

PIT 口径（与 `common.reader.read_financial_pit` 同源，逐位对拍见
`tests/test_pit_conformance.py` CF3–CF5）：

- **available_at** = `ann_date + 1 SSE 交易日`（`bisect_right(trade_cal_open_days,
  ann_date)` 的首个严格晚于开市日）；可见性唯一判据 `available_at <= end_ymd`。
- **income**：多版本（`report_type` + `update_flag`）——仅保留 `report_type == "1"`；
  可见行在同一 `end_date` 上按 `(ann_date, update_flag_num)` 稳定升序取末行
  （`update_flag_num` 非法/空 → `-1`）。
- **fina_indicator**：单版本存量——同 `(ts_code, end_date)` 多行 fail-loud。
- **负滞后**：`ann_date < end_date` 且登记于 `KNOWN_NEGATIVE_LAG_EXCEPTIONS`
  （与 `config.NEGATIVE_LAG_EXCEPTIONS` 3 行双实现对拍：CF1）→ 静默排除；未登记
  `ann_date < end_date` → `FundamentalDataError` fail-loud（不静默剔除）。
- **空/非法 `ann_date`/`end_date`、`available_at is None`** → stderr 告警计数并
  排除（`[btf.fundamentals_pit]`；真实库 0 行）。
- **缺值**：某字段该期无值 → `None`（**保留行位**）；多源表合并时 `end_date` 取
  并集、`available_at = max(各源行)`、该源表该期无行 → 字段 `None`。

IO 纪律：只经 `data.core.YearTableStore`（契约新 9）；不 import `pyarrow.parquet`、
不 import 项目根 `common`/`config`、不依赖 pandas；构造零 IO（首次调用才读盘）。
"""

from __future__ import annotations

import bisect
import math
import sys
from datetime import date
from pathlib import Path
from typing import Any, NamedTuple

from btf.domain.types import TradingDate

__all__ = [
    "FUNDAMENTAL_FIELDS",
    "KNOWN_NEGATIVE_LAG_EXCEPTIONS",
    "FundamentalDataError",
    "FundamentalPitLoader",
    "FundamentalPoint",
]

#: 字段白名单单一真源（非白名单 → ValueError）
FUNDAMENTAL_FIELDS: dict[str, str] = {
    # fina_indicator 源
    "roe": "fina_indicator",
    "roe_yearly": "fina_indicator",
    "roe_waa": "fina_indicator",
    "roe_dt": "fina_indicator",
    "bps": "fina_indicator",
    "or_yoy": "fina_indicator",
    "tr_yoy": "fina_indicator",
    "netprofit_yoy": "fina_indicator",
    "debt_to_assets": "fina_indicator",
    # income 源
    "revenue": "income",
    "total_revenue": "income",
    "operate_profit": "income",
    "total_profit": "income",
    "n_income": "income",
    "n_income_attr_p": "income",
    "ebit": "income",
    "ebitda": "income",
}

#: 已登记负滞后例外（与 config.NEGATIVE_LAG_EXCEPTIONS 双实现对拍：CF1；恰 3 行）
KNOWN_NEGATIVE_LAG_EXCEPTIONS: frozenset[tuple[str, str, str, str]] = frozenset(
    {
        ("income", "920185.BJ", "20120930", "20120119"),
        ("balancesheet", "920185.BJ", "20120930", "20120119"),
        ("fina_indicator", "603400.SH", "20260630", "20260422"),
    }
)

#: 各源表必需列（缺任一 → FundamentalDataError）
_REQUIRED_COLUMNS: dict[str, tuple[str, ...]] = {
    "income": ("ts_code", "ann_date", "end_date", "report_type", "update_flag"),
    "fina_indicator": ("ts_code", "ann_date", "end_date"),
}


class FundamentalDataError(RuntimeError):
    """财务 PIT 数据配置/完整性错误（fail-loud）。"""


class FundamentalPoint(NamedTuple):
    end_date: TradingDate  # value_dt = 报告期 end_date
    available_at: str  # YYYYMMDD = ann_date 的下一 SSE 开市日
    values: dict[str, float | None]  # 请求字段 → 原始值（None=缺失）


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
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _update_flag_num(value: Any) -> float:
    try:
        out = float(str(value).strip())
    except (TypeError, ValueError):
        return -1.0
    return out if math.isfinite(out) else -1.0


class FundamentalPitLoader:
    """`income` / `fina_indicator` 财务 PIT 全历史装载器（run 级单例）。

    `store` 可注入（测试/共享缓存）；缺省惰性新建 `YearTableStore(max_entries=32)`。
    构造零 IO：首次 `__call__` 才读 `trade_cal` 与源表年文件；原始行按
    `(symbol, 源表, 表内字段)` 缓存——同 symbol 不同 `end` 二次调用零 IO。
    """

    def __init__(
        self,
        root: Path | None = None,
        *,
        store: Any = None,
        max_entries: int = 32,
    ) -> None:
        self._root = Path(root) if root is not None else None
        self._store: Any = store
        self._max_entries = int(max_entries)
        self._open_days: list[str] | None = None
        #: (symbol, table, fields) -> 原始行（已做负滞后/日期/可用性校验与清洗）
        self._raw_cache: dict[tuple[str, str, tuple[str, ...]], list[dict[str, Any]]] = {}
        #: 原始表（年文件 + trade_cal）装载次数；构造 0，二次调用不增长
        self.load_count = 0

    def _resolve_store(self) -> Any:
        if self._store is None:
            from btf.data.core import YearTableStore

            self._store = YearTableStore(root=self._root, max_entries=self._max_entries)
        return self._store

    def _load_open_days(self) -> list[str]:
        if self._open_days is not None:
            return self._open_days
        store = self._resolve_store()
        table = store.read_file("trade_cal", columns=["exchange", "cal_date", "is_open"])
        self.load_count += 1
        if table is None:
            raise FundamentalDataError(
                f"缺少交易日历 trade_cal（root={store.root}）——财务 PIT 无法计算 available_at"
            )
        names = table.column_names
        missing = [c for c in ("exchange", "cal_date", "is_open") if c not in names]
        if missing:
            raise FundamentalDataError(f"trade_cal 缺列 {missing}（实列：{', '.join(names)}）")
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
            raise FundamentalDataError(f"trade_cal 无 SSE 开市日（root={store.root}）")
        self._open_days = sorted(days)
        return self._open_days

    def _load_table_rows(self, symbol: str, table: str, fields: tuple[str, ...]) -> list[dict]:
        """装载该 symbol 该表的全部原始行（谓词下推；含字段/负滞后校验）。"""
        key = (symbol, table, tuple(fields))
        cached = self._raw_cache.get(key)
        if cached is not None:
            return cached
        store = self._resolve_store()
        open_days = self._load_open_days()
        years = store.file_stems(table)
        if not years:
            raise FundamentalDataError(
                f"表 {table} 在 {store.root} 下无年文件——财务 PIT 数据不可用"
                f"（检查数据根配置或表布局；禁止静默返回空）"
            )
        base_cols = _REQUIRED_COLUMNS[table]
        columns = list(dict.fromkeys([*base_cols, *fields]))
        rows_raw: list[dict[str, Any]] = []
        for stem in years:
            year = int(stem)
            # OBS-20261217-02 / REQ-20261217-02：不再逐年前置 schema_names（与
            # read_year_where 双开文件）；缺列时在异常分支回读 schema 报 fail-loud。
            try:
                table_obj = store.read_year_where(table, year, columns, [symbol])
            except Exception as exc:
                names = store.schema_names(table, year=year)
                missing = [c for c in columns if c not in names]
                if missing:
                    raise FundamentalDataError(
                        f"表 {table} 年文件 {year}.parquet 缺列 {missing}"
                        f"（实列：{', '.join(names)}）"
                    ) from exc
                raise
            self.load_count += 1
            if table_obj is None or not table_obj.num_rows:
                continue  # 无文件 / 年文件被移走 / 该年无该标的行为
            rows_raw.extend(table_obj.to_pylist())

        # OBS-20261217-03 / REQ-20261217-02：fina 重复键检查行集与 common.reader 对齐
        # ——覆盖该 symbol 全部「end_date 合法」的原始行（不再只在通过日期/负滞后/
        # 可见性过滤后的子集上检查，避免坏 ann_date 行掩盖重复）。
        if table == "fina_indicator":
            fina_seen: set[str] = set()
            for row in rows_raw:
                if _clean_str(row.get("ts_code")) != symbol:
                    continue
                raw_end = _clean_str(row.get("end_date"))
                if not _is_valid_ymd(raw_end):
                    continue
                if raw_end in fina_seen:
                    raise FundamentalDataError(
                        f"fina_indicator 同 (ts_code,end_date) 重复：ts_code={symbol} "
                        f"end_date={raw_end}（单版本存量要求同键唯一，拒绝静默任取）"
                    )
                fina_seen.add(raw_end)

        out: list[dict[str, Any]] = []
        bad_rows = 0
        for row in rows_raw:
            ts_code = _clean_str(row.get("ts_code"))
            ann_date = _clean_str(row.get("ann_date"))
            end_date = _clean_str(row.get("end_date"))
            if table == "income":
                report_type = _clean_str(row.get("report_type"))
                if report_type != "1":
                    continue
            if ts_code != symbol:
                continue
            if not _is_valid_ymd(ann_date) or not _is_valid_ymd(end_date):
                bad_rows += 1
                continue
            if ann_date < end_date:
                exc_key = (table, symbol, end_date, ann_date)
                if exc_key in KNOWN_NEGATIVE_LAG_EXCEPTIONS:
                    continue
                raise FundamentalDataError(
                    f"未登记负滞后（fail-loud）：表={table} 标的={symbol} "
                    f"end_date={end_date} ann_date={ann_date}（ann_date < end_date）"
                )
            pos = bisect.bisect_right(open_days, ann_date)
            if pos >= len(open_days):
                bad_rows += 1
                continue
            available_at = open_days[pos]
            values = {f: _finite_or_none(row.get(f)) for f in fields}
            out.append(
                {
                    "end_date": end_date,
                    "ann_date": ann_date,
                    "available_at": available_at,
                    "update_flag": row.get("update_flag"),
                    "values": values,
                }
            )
        if bad_rows:
            print(
                f"[btf.fundamentals_pit] 表 {table} 标的 {symbol}: "
                f"{bad_rows} 行 ann_date/end_date 为空/非法或 available_at 越界，已排除",
                file=sys.stderr,
            )
        self._raw_cache[key] = out
        return out

    def __call__(self, symbol: str, fields: Any, end_ymd: str) -> tuple[FundamentalPoint, ...]:
        """截至 `end_ymd` 可见（`available_at <= end_ymd`）的财务报告期序列（升序）。"""
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("fundamental loader: symbol 必须是非空字符串（如 '000001.SZ'）")
        if (
            isinstance(fields, (str, bytes))
            or not isinstance(fields, (list, tuple))
            or not fields
            or not all(isinstance(f, str) for f in fields)
        ):
            raise ValueError(
                f"fundamental loader: fields 必须为非空字符串序列（白名单 {sorted(FUNDAMENTAL_FIELDS)}），"
                f"收到 {fields!r}"
            )
        unknown = [f for f in fields if f not in FUNDAMENTAL_FIELDS]
        if unknown:
            raise ValueError(
                f"fundamental loader: 字段 {unknown} 不在白名单 {sorted(FUNDAMENTAL_FIELDS)}"
            )
        if not _is_valid_ymd(end_ymd):
            raise ValueError(f"fundamental loader: end 必须为合法 YYYYMMDD，收到 {end_ymd!r}")
        sym = symbol.strip()
        req_fields = list(dict.fromkeys(fields))

        tables: list[str] = []
        for f in req_fields:
            t = FUNDAMENTAL_FIELDS[f]
            if t not in tables:
                tables.append(t)

        # 每源表：按 end_date 选版本（income）/ 唯一（fina）
        src_rows: dict[str, dict[str, dict[str, Any]]] = {}
        for table in tables:
            table_fields = tuple(f for f in req_fields if FUNDAMENTAL_FIELDS[f] == table)
            raw = self._load_table_rows(sym, table, table_fields)
            visible = [r for r in raw if r["available_at"] <= end_ymd]
            by_end: dict[str, dict[str, Any]] = {}
            if table == "income":
                visible.sort(key=lambda r: (r["ann_date"], _update_flag_num(r["update_flag"])))
                for r in visible:
                    by_end[r["end_date"]] = r
            else:
                for r in visible:
                    by_end[r["end_date"]] = r
            src_rows[table] = by_end

        all_ends = sorted({end for by_end in src_rows.values() for end in by_end})
        points: list[FundamentalPoint] = []
        for end_date in all_ends:
            avail = ""
            values: dict[str, float | None] = {}
            for f in req_fields:
                table = FUNDAMENTAL_FIELDS[f]
                row = src_rows[table].get(end_date)
                if row is None:
                    values[f] = None
                    continue
                if row["available_at"] > avail:
                    avail = row["available_at"]
                if f not in values:
                    values[f] = row["values"].get(f)
            points.append(
                FundamentalPoint(
                    end_date=TradingDate.from_ymd(end_date),
                    available_at=avail,
                    values=values,
                )
            )
        return tuple(points)
