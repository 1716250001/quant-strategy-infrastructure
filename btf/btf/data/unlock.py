# -*- coding: utf-8 -*-
"""外部解禁日程只读缓存装载器（REQ-20261223-05 U3-C；只读数据口）。

**做什么**：给策略层只读访问器（`StrategyContext.unlock_schedule`）提供限售
解禁日程的**未来窗口**查询——一次整表装载、按标的分组、内存切片。

契约要点（03 §3.4）：

- **显式路径、无默认**：`UnlockLoader(cache_path, *, expected_sha256=None)`；
  构造零 IO；`preflight()` 装配期校验文件存在/非空/sha256（缺省锚点
  `UNLOCK_CACHE_DEFAULT_SHA256`）/必需 6 源列齐全，任一失败 → `UnlockDataError`
  （文案含路径 + 原因）。
- **字段隔离**：仅投影并输出日程 5 字段（`UNLOCK_FIELDS`）：
  `unlock_date / release_shares / actual_unlock_shares /
  release_ratio_float_mv / limit_share_type`；事后 4 字段与简称/序号
  **永不读取、不输出、不在 `UnlockEvent`/`UNLOCK_FIELDS` 出现**。
- **代码映射（纯前缀规则，`UNLOCK_CODE_RULES`）**：6 位码 `920 → .BJ`；
  `6 → .SH`；`0/2/3 → .SZ`；`4/8 → .BJ`；其它 → `UnlockDataError`（fail-loud）。
  `metadata/stock_basic` 存在性**不做硬门禁**（实测 1/5,331 码为历史退市/吸收码，
  如 `300114`，前缀规则仍可映射，不得 fail-loud）。
- **日期**：解禁时间冻结只认 `YYYY-MM-DD` 字符串且须为合法日历日（源列为
  date32 时先归一为 `YYYY-MM-DD` 再校验）；
  **周末解禁日合法保留**（如 `002024` @2024-12-14）；转为 `TradingDate`。
- **数值**：`release_shares / actual_unlock_shares / release_ratio_float_mv`
  缺失或 NaN → `None`；±inf 或不可转 float → `UnlockDataError`；0/负值保留。
  `limit_share_type` 缺失/空白 → `None` 保留事件（不丢行）。
- **排序**：按 `ts_code` 分组，组内按 `(unlock_date, 原始稳定序)` 升序。
- **窗口**：`window(symbol, end_ymd, horizon_trading_days)` 取 SSE 开市日序列
  （`trade_cal`：`exchange=="SSE"` 且 `is_open==1`；缓存于 `self._open_days`），
  计算严格大于 `end_ymd` 的第 `horizon_trading_days` 个交易日 `horizon_end`，
  返回 `(end_ymd, horizon_end]` 内事件（升序）。
- **PIT 披露（显式例外）**：本缓存**无公告日**；解禁日历按静态排期提前可知，
  属全系统**唯一显式前视例外**（日历本身可越 `end`/`run.end` 计算；仅用于
  `StrategyContext.unlock_schedule`，不是 as-of 历史序列）。缓存右删失截至
  **2025-12-31**（含 2020-01 样本；超界日期无记录即窗口为空，不静默外推）。
- **缓存语义**：首次 `__call__`/`window` 触发一次整表装载（`load_count += 1`；
  `_file_loaded=True`）；后续同/异 symbol 命中内存缓存不增；`UnlockDataError`
  不缓存半成品（`_file_loaded` 保持 `False`）。

IO 纪律：仅经 `YearTableStore.read_external_table` / `read_file`。
"""

from __future__ import annotations

import hashlib
import math
from bisect import bisect_right
from datetime import date, datetime
from pathlib import Path
from typing import Any, NamedTuple

from btf.domain.types import TradingDate

__all__ = [
    "UNLOCK_CACHE_DEFAULT_SHA256",
    "UNLOCK_CODE_RULES",
    "UNLOCK_FIELDS",
    "UnlockDataError",
    "UnlockEvent",
    "UnlockLoader",
]

#: 默认缓存 sha256 锚点（27,570 行 / 5,331 码 / 2010-01-04~2025-12-31）
UNLOCK_CACHE_DEFAULT_SHA256 = "76bd7c76e426614934a6cfd6bea228dd6190192b7d827dc855cb461c30f96561"
#: 日程 5 字段（顺序冻结；仅这些字段进入加载结果）
UNLOCK_FIELDS: tuple[str, ...] = (
    "unlock_date",
    "release_shares",
    "actual_unlock_shares",
    "release_ratio_float_mv",
    "limit_share_type",
)
#: 6 位码 → 交易所后缀（有序规则；说明性常量，执行同序）
UNLOCK_CODE_RULES: tuple[tuple[str, str], ...] = (
    ("startswith('920')", ".BJ"),
    ("startswith('6')", ".SH"),
    ("startswith('0') or startswith('2') or startswith('3')", ".SZ"),
    ("startswith('4') or startswith('8')", ".BJ"),
)

#: 6 源列投影（仅日程字段；事后 4 列 + 简称/序号 永不读取）
_COL_CODE = "股票代码"
_COL_DATE = "解禁时间"
_COL_RELEASE = "解禁数量"
_COL_ACTUAL = "实际解禁数量"
_COL_RATIO = "占解禁前流通市值比例"
_COL_TYPE = "限售股类型"
_SOURCE_COLUMNS: tuple[str, ...] = (
    _COL_CODE,
    _COL_DATE,
    _COL_RELEASE,
    _COL_ACTUAL,
    _COL_RATIO,
    _COL_TYPE,
)
_CAL_COLUMNS: tuple[str, ...] = ("exchange", "cal_date", "is_open")


class UnlockDataError(RuntimeError):
    """解禁缓存配置/完整性错误（fail-loud：不静默返回空冒充「无事件」）。"""


class UnlockEvent(NamedTuple):
    """单条解禁日程事件（仅日程 5 字段；日期为首元素）。"""

    unlock_date: TradingDate
    release_shares: float | None
    actual_unlock_shares: float | None
    release_ratio_float_mv: float | None
    limit_share_type: str | None


def _is_sha256_hex(value: Any) -> bool:
    return (
        isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)
    )


def _is_valid_ymd(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 8 or not value.isdigit():
        return False
    try:
        date(int(value[:4]), int(value[4:6]), int(value[6:8]))
    except ValueError:
        return False
    return True


def _suffix_for_code(code: str) -> str | None:
    """按 `UNLOCK_CODE_RULES` 有序规则映射 6 位码 → 交易所后缀。"""
    if code.startswith("920"):
        return ".BJ"
    if code.startswith("6"):
        return ".SH"
    if code[0] in "023":
        return ".SZ"
    if code[0] in "48":
        return ".BJ"
    return None


def _to_ts_code(raw_code: Any, row_no: int) -> str:
    if not isinstance(raw_code, str):
        raise UnlockDataError(f"解禁缓存第 {row_no} 行股票代码非字符串: {raw_code!r}")
    code = raw_code.strip()
    if len(code) != 6 or not code.isdigit():
        raise UnlockDataError(f"解禁缓存第 {row_no} 行股票代码须为 6 位纯数字: {raw_code!r}")
    suffix = _suffix_for_code(code)
    if suffix is None:
        raise UnlockDataError(f"解禁缓存第 {row_no} 行股票代码无法映射交易所后缀: {code!r}")
    return f"{code}{suffix}"


def _validate_symbol(symbol: Any) -> str:
    if not isinstance(symbol, str) or not symbol.strip():
        raise UnlockDataError("unlock symbol 必须是非空字符串（如 '000001.SZ'）")
    sym = symbol.strip()
    parts = sym.split(".")
    if len(parts) != 2:
        raise UnlockDataError(f"unlock symbol 须形如 <6位>.<SH|SZ|BJ>: {symbol!r}")
    code, suffix = parts
    if len(code) != 6 or not code.isdigit() or suffix not in ("SH", "SZ", "BJ"):
        raise UnlockDataError(f"unlock symbol 须形如 <6位>.<SH|SZ|BJ>: {symbol!r}")
    expected = _suffix_for_code(code)
    if expected != f".{suffix}":
        raise UnlockDataError(
            f"unlock symbol 后缀与代码映射规则不一致: {symbol!r}（期望 {expected}）"
        )
    return sym


def _parse_unlock_date(raw: Any, row_no: int) -> TradingDate:
    if isinstance(raw, date) and not isinstance(raw, datetime):
        # 源 parquet 列类型为 date32（只读投影后 to_pylist 得 date）→ 归一为
        # YYYY-MM-DD 字符串，再走同一冻结格式校验
        raw = raw.strftime("%Y-%m-%d")
    if not isinstance(raw, str) or len(raw) != 10 or raw[4] != "-" or raw[7] != "-":
        raise UnlockDataError(f"解禁缓存第 {row_no} 行解禁时间须为 YYYY-MM-DD: {raw!r}")
    digits = raw[:4] + raw[5:7] + raw[8:10]
    if not digits.isdigit():
        raise UnlockDataError(f"解禁缓存第 {row_no} 行解禁时间须为 YYYY-MM-DD: {raw!r}")
    try:
        ymd = TradingDate.from_ymd(digits)
    except ValueError as exc:
        raise UnlockDataError(f"解禁缓存第 {row_no} 行解禁时间非法日历日: {raw!r}") from exc
    return ymd


def _parse_optional_number(raw: Any, col: str, row_no: int) -> float | None:
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise UnlockDataError(f"解禁缓存第 {row_no} 行 {col} 不可转 float: {raw!r}") from exc
    if math.isnan(value):
        return None
    if math.isinf(value):
        raise UnlockDataError(f"解禁缓存第 {row_no} 行 {col} 为非有限值: {raw!r}")
    return value


def _parse_type(raw: Any) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


class UnlockLoader:
    """解禁日程只读缓存装载器（run 级单例；显式路径、无默认路径）。"""

    def __init__(
        self,
        cache_path: str | Path,
        *,
        expected_sha256: str | None = None,
        store: Any = None,
    ) -> None:
        self._cache_path = Path(cache_path)
        self._expected_sha256 = expected_sha256
        self._store: Any = store
        #: 按 ts_code 缓存整表分组结果（`load_count` 只增一次）
        self._cache: dict[str, tuple[UnlockEvent, ...]] = {}
        self._open_days: tuple[str, ...] | None = None
        #: 整表装载次数；构造 0，首次 __call__/window 后为 1（之后不增长）
        self.load_count = 0
        self._file_loaded = False

    @property
    def cache_path(self) -> Path:
        """显式缓存路径（只读属性）。"""
        return self._cache_path

    @property
    def expected_sha256(self) -> str:
        """生效期望 sha256（显式值或默认锚点）。"""
        return self._expected_sha256 or UNLOCK_CACHE_DEFAULT_SHA256

    def _resolve_store(self) -> Any:
        if self._store is None:
            from btf.data.core import YearTableStore

            self._store = YearTableStore(max_entries=32)
        return self._store

    def preflight(self) -> None:
        """装配期只读校验：文件存在/非空/sha256/6 源列齐全。"""
        p = self._cache_path
        if not p.exists():
            raise UnlockDataError(f"解禁缓存文件缺失: {p}")
        if not p.is_file():
            raise UnlockDataError(f"解禁缓存路径不是普通文件: {p}")
        try:
            size = p.stat().st_size
        except OSError as exc:
            raise UnlockDataError(f"解禁缓存无法 stat: {p}: {exc}") from exc
        if size <= 0:
            raise UnlockDataError(f"解禁缓存文件为空: {p}")
        expected = self._expected_sha256 or UNLOCK_CACHE_DEFAULT_SHA256
        if not _is_sha256_hex(expected):
            raise UnlockDataError(
                f"解禁缓存期望 sha256 格式非法（须 64 位小写 hex）: {expected!r}（路径 {p}）"
            )
        actual = _file_sha256(p)
        if actual != expected:
            raise UnlockDataError(f"解禁缓存 sha256 漂移: {p}（实算 {actual}，期望 {expected}）")
        store = self._resolve_store()
        try:
            table = store.read_external_table(p, columns=list(_SOURCE_COLUMNS))
        except Exception as exc:
            missing = _probe_missing_columns(store, p)
            if missing:
                raise UnlockDataError(f"解禁缓存缺列 {missing}（路径 {p}）") from exc
            raise UnlockDataError(f"解禁缓存缺列或读取失败（路径 {p}）: {exc}") from exc
        names = set(getattr(table, "column_names", ()))
        missing = [c for c in _SOURCE_COLUMNS if c not in names]
        if missing:
            raise UnlockDataError(f"解禁缓存缺列 {missing}（路径 {p}）")

    def _load_all(self) -> None:
        """首次装载整表（一次读取 6 源列 → 校验 → 按 ts_code 分组排序）。"""
        p = self._cache_path
        store = self._resolve_store()
        try:
            table = store.read_external_table(p, columns=list(_SOURCE_COLUMNS))
        except Exception as exc:
            raise UnlockDataError(f"解禁缓存读取失败（路径 {p}）: {exc}") from exc
        names = set(getattr(table, "column_names", ()))
        missing = [c for c in _SOURCE_COLUMNS if c not in names]
        if missing:
            raise UnlockDataError(f"解禁缓存缺列 {missing}（路径 {p}）")
        cols = {name: table.column(name).to_pylist() for name in _SOURCE_COLUMNS}
        grouped: dict[str, list[tuple[str, int, UnlockEvent]]] = {}
        n = len(cols[_COL_CODE])
        for idx in range(n):
            row_no = idx + 1
            ts_code = _to_ts_code(cols[_COL_CODE][idx], row_no)
            unlock_date = _parse_unlock_date(cols[_COL_DATE][idx], row_no)
            release_shares = _parse_optional_number(cols[_COL_RELEASE][idx], _COL_RELEASE, row_no)
            actual_unlock_shares = _parse_optional_number(
                cols[_COL_ACTUAL][idx], _COL_ACTUAL, row_no
            )
            release_ratio_float_mv = _parse_optional_number(
                cols[_COL_RATIO][idx], _COL_RATIO, row_no
            )
            limit_share_type = _parse_type(cols[_COL_TYPE][idx])
            event = UnlockEvent(
                unlock_date=unlock_date,
                release_shares=release_shares,
                actual_unlock_shares=actual_unlock_shares,
                release_ratio_float_mv=release_ratio_float_mv,
                limit_share_type=limit_share_type,
            )
            grouped.setdefault(ts_code, []).append((unlock_date.to_ymd(), idx, event))
        cache: dict[str, tuple[UnlockEvent, ...]] = {}
        for ts_code, items in grouped.items():
            items.sort(key=lambda item: (item[0], item[1]))
            cache[ts_code] = tuple(item[2] for item in items)
        self._cache = cache
        self._file_loaded = True
        self.load_count += 1

    def __call__(self, symbol: str) -> tuple[UnlockEvent, ...]:
        """该标的全部解禁日程（升序）；无该码 → `()`。"""
        sym = _validate_symbol(symbol)
        if not self._file_loaded:
            self._load_all()
        return self._cache.get(sym, ())

    def _load_open_days(self) -> tuple[str, ...]:
        if self._open_days is not None:
            return self._open_days
        store = self._resolve_store()
        try:
            table = store.read_file("trade_cal", columns=list(_CAL_COLUMNS))
        except Exception as exc:
            raise UnlockDataError(f"交易日历 trade_cal 读取失败: {exc}") from exc
        if table is None:
            raise UnlockDataError("交易日历 trade_cal 不存在或为空（无法计算窗口）")
        names = set(getattr(table, "column_names", ()))
        missing = [c for c in _CAL_COLUMNS if c not in names]
        if missing:
            raise UnlockDataError(f"交易日历 trade_cal 缺列 {missing}")
        exch = table.column("exchange").to_pylist()
        cal = table.column("cal_date").to_pylist()
        is_open = table.column("is_open").to_pylist()
        days: list[str] = []
        for e, d, o in zip(exch, cal, is_open, strict=True):
            if e is None or str(e).strip() != "SSE":
                continue
            try:
                opened = o is not None and int(o) == 1
            except (TypeError, ValueError):
                opened = False
            if not opened:
                continue
            day_str = "" if d is None else str(d).strip()
            if not _is_valid_ymd(day_str):
                raise UnlockDataError(f"交易日历 trade_cal 存在非法 cal_date={d!r}")
            days.append(day_str)
        if not days:
            raise UnlockDataError("交易日历 trade_cal 无 SSE 开市日（无法计算窗口）")
        days.sort()
        self._open_days = tuple(days)
        return self._open_days

    def window(
        self, symbol: str, end_ymd: str, horizon_trading_days: int
    ) -> tuple[UnlockEvent, ...]:
        """`(end_ymd, horizon_end]` 内解禁事件（升序）；显式未来窗口例外。"""
        if (
            isinstance(horizon_trading_days, bool)
            or not isinstance(horizon_trading_days, int)
            or not 1 <= horizon_trading_days <= 120
        ):
            raise ValueError(
                f"horizon_trading_days 须为 1..120 的整数，得 {horizon_trading_days!r}"
            )
        if not _is_valid_ymd(end_ymd):
            raise UnlockDataError(f"window end_ymd 非法: {end_ymd!r}")
        events = self(symbol)  # 校验 symbol + 首次整表装载
        days = self._load_open_days()
        idx = bisect_right(days, end_ymd) + horizon_trading_days - 1
        if idx >= len(days):
            raise UnlockDataError(
                f"交易日历不足：end={end_ymd} 后第 {horizon_trading_days} 个 SSE 开市日"
                f"超出日历末端 {days[-1]}"
            )
        horizon_end = days[idx]
        return tuple(ev for ev in events if end_ymd < ev.unlock_date.to_ymd() <= horizon_end)


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _probe_missing_columns(store: Any, path: Path) -> list[str] | None:
    """缺列诊断：逐列只读 6 源列；全部失败 → None（非缺列/不可读）。"""
    missing: list[str] = []
    ok = 0
    for col in _SOURCE_COLUMNS:
        try:
            sub = store.read_external_table(path, columns=[col])
        except Exception:
            missing.append(col)
            continue
        ok += 1
        if col not in set(getattr(sub, "column_names", ())):
            missing.append(col)
    return missing if ok else None
