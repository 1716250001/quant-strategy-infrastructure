# -*- coding: utf-8 -*-
"""申万 L1 行业 PIT 映射装载器（REQ-20261216-01；只读数据口）。

**做什么**：给策略层只读行业访问器（`StrategyContext.industry`）提供
`index_member_hist`（L1 区间）+ `index_classify`（L1 名称，按 `src` 消歧）的
日频行业名查询——首次调用装载两单文件、内存查询。

规则（与 `common.reader.read_industry_pit` **逐条同构**；对拍见
`tests/test_pit_conformance.py` CF6）：

1. 活跃集合 `A = {r | in_date <= end < coalesce(out_date, 99999999)}`
   （**半开区间**：`end == out_date` 当日已退出）；`A` 空 → `None`。
2. `len(A) == 1` → `rule = "single"`。
3. `len(A) > 1` → 确定性消歧（每步仅在被选子集非空且严格缩小时生效）：
   - `end < 20211213`：优先 SW2014 历史段（`out_date` 非空且 `<= 20211210`）
     → `prefer_sw2014_closed`；
   - `end >= 20211213`：优先 SW2021 新段（`in_date >= 20211213`）
     → `prefer_sw2021_new`；
   - 仍多取 `in_date` 最大 → `latest_in_date`；
   - 再按 `index_code` 升序 → `index_code_asc`。
4. 名称按 `end` 选 `src` 试序（切换前 SW2014→SW2021，切换后 SW2021→SW2014）；
   两 src 都无 → `IndustryDataError`（member 引用未分类 code）。

**披露**：发生消歧（`rule != "single"`）时 `overlap_resolved_count += 1`，
首次（每实例一次）以 `logger.warning` 输出披露（含 symbol/end/rule）——禁止静默任取。

**fail-loud**（`IndustryDataError`）：缺文件/缺列/非法日期/重复主键/未分类 code。

IO 纪律：只经 `data.core.YearTableStore`（契约新 9），SINGLE 布局走 `read_file`；
不 `import pyarrow.parquet`、不依赖 pandas。构造零 IO。
"""

from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Any

from btf.domain.types import TradingDate

__all__ = [
    "INDUSTRY_PIT_LEVEL",
    "INDUSTRY_PIT_SW2014_OUT_MAX",
    "INDUSTRY_PIT_SWITCH_DATE",
    "IndustryDataError",
    "IndustryLoader",
]

logger = logging.getLogger(__name__)

#: 层级 / 切换日 / SW2014 历史段 out_date 上界（与 config §7f 常量一致：CF2）
INDUSTRY_PIT_LEVEL = "L1"
INDUSTRY_PIT_SWITCH_DATE = "20211213"
INDUSTRY_PIT_SW2014_OUT_MAX = "20211210"

_HIST_TABLE = "index_member_hist"
_CLASSIFY_TABLE = "index_classify"
_HIST_COLUMNS = ("index_code", "con_code", "in_date", "out_date", "is_new", "src_tier")
_CLS_COLUMNS = ("index_code", "industry_name", "level", "src")
_SW2014 = "SW2014"
_SW2021 = "SW2021"
_OPEN_END = "99999999"


class IndustryDataError(RuntimeError):
    """行业 PIT 数据配置/完整性错误（fail-loud：不静默返回 None 冒充「无分类」）。"""


def _is_valid_ymd(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 8 or not value.isdigit():
        return False
    try:
        date(int(value[:4]), int(value[4:6]), int(value[6:8]))
    except ValueError:
        return False
    return True


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s or None


class IndustryLoader:
    """申万 L1 行业 PIT 装载器（run 级单例；首次调用读两单文件，之后纯内存）。"""

    def __init__(self, root: Path | None = None, *, store: Any = None) -> None:
        self._root = Path(root) if root is not None else None
        self._store: Any = store
        self._loaded = False
        self._hist_by_code: dict[str, list[dict[str, Any]]] = {}
        self._name_map: dict[tuple[str, str], str] = {}
        self._entries_cache: dict[str, list[tuple[str, str, str | None]]] = {}
        #: 文件读次数（首调 2，之后不增长）
        self.load_count = 0
        #: 发生消歧（rule != "single"）的查询次数（披露/测试）
        self.overlap_resolved_count = 0
        self._warned = False

    def _resolve_store(self) -> Any:
        if self._store is None:
            from btf.data.core import YearTableStore

            self._store = YearTableStore(root=self._root)
        return self._store

    def _load_files(self) -> None:
        if self._loaded:
            return
        store = self._resolve_store()
        hist_names = store.schema_names(_HIST_TABLE)
        if not hist_names:
            raise IndustryDataError(
                f"表 {_HIST_TABLE} 在 {store.root} 下缺失（无文件）——行业 PIT 数据不可用"
            )
        missing = [c for c in _HIST_COLUMNS if c not in hist_names]
        if missing:
            raise IndustryDataError(
                f"表 {_HIST_TABLE} 缺列 {missing}（实列：{', '.join(hist_names)}）"
            )
        cls_names = store.schema_names(_CLASSIFY_TABLE)
        if not cls_names:
            raise IndustryDataError(
                f"表 {_CLASSIFY_TABLE} 在 {store.root} 下缺失（无文件）——行业 PIT 数据不可用"
            )
        missing = [c for c in _CLS_COLUMNS if c not in cls_names]
        if missing:
            raise IndustryDataError(
                f"表 {_CLASSIFY_TABLE} 缺列 {missing}（实列：{', '.join(cls_names)}）"
            )
        hist = store.read_file(_HIST_TABLE, columns=list(_HIST_COLUMNS))
        self.load_count += 1
        cls = store.read_file(_CLASSIFY_TABLE, columns=list(_CLS_COLUMNS))
        self.load_count += 1
        if hist is None:
            raise IndustryDataError(f"表 {_HIST_TABLE} 读取返回空（文件缺失）")
        if cls is None:
            raise IndustryDataError(f"表 {_CLASSIFY_TABLE} 读取返回空（文件缺失）")

        for code, tier, index_code, in_date, out_date in zip(
            hist.column("con_code").to_pylist(),
            hist.column("src_tier").to_pylist(),
            hist.column("index_code").to_pylist(),
            hist.column("in_date").to_pylist(),
            hist.column("out_date").to_pylist(),
            strict=True,
        ):
            if _clean(tier) != INDUSTRY_PIT_LEVEL:
                continue
            con = _clean(code)
            if con is None:
                continue
            self._hist_by_code.setdefault(con, []).append(
                {
                    "index_code": _clean(index_code),
                    "in_date": _clean(in_date),
                    "out_date": _clean(out_date),
                }
            )

        seen_keys: set[tuple[str, str]] = set()
        for index_code, industry_name, level, src in zip(
            cls.column("index_code").to_pylist(),
            cls.column("industry_name").to_pylist(),
            cls.column("level").to_pylist(),
            cls.column("src").to_pylist(),
            strict=True,
        ):
            if _clean(level) != INDUSTRY_PIT_LEVEL:
                continue
            c = _clean(index_code)
            s = _clean(src)
            if c is None or s is None:
                continue
            key = (c, s)
            if key in seen_keys:
                raise IndustryDataError(f"表 {_CLASSIFY_TABLE} L1 同 (index_code,src) 重复：{key}")
            seen_keys.add(key)
            name = _clean(industry_name)
            if name is not None:
                self._name_map[key] = name
        self._loaded = True

    def _entries_for(self, symbol: str) -> list[tuple[str, str, str | None]]:
        cached = self._entries_cache.get(symbol)
        if cached is not None:
            return cached
        entries: list[tuple[str, str, str | None]] = []
        seen: set[tuple[str, str, str]] = set()
        for row in self._hist_by_code.get(symbol, []):
            index_code = row["index_code"]
            in_date = row["in_date"]
            out_date = row["out_date"]
            if index_code is None:
                raise IndustryDataError(f"表 {_HIST_TABLE} index_code 为空（symbol={symbol}）")
            if not _is_valid_ymd(in_date):
                raise IndustryDataError(f"表 {_HIST_TABLE} 标的 {symbol} 非法 in_date={in_date!r}")
            if out_date is not None and not _is_valid_ymd(out_date):
                raise IndustryDataError(
                    f"表 {_HIST_TABLE} 标的 {symbol} 非法 out_date={out_date!r}"
                )
            key = (index_code, symbol, in_date)
            if key in seen:
                raise IndustryDataError(
                    f"表 {_HIST_TABLE} 主键 (index_code,con_code,in_date) 重复：{key}"
                )
            seen.add(key)
            entries.append((index_code, in_date, out_date))
        self._entries_cache[symbol] = entries
        return entries

    def __call__(self, symbol: str, end: TradingDate) -> str | None:
        """截至 `end` 的申万 L1 行业名；无分类/未覆盖/退市 → `None`。"""
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("industry loader: symbol 必须是非空字符串（如 '000001.SZ'）")
        end_ymd = end.to_ymd()
        self._load_files()
        sym = symbol.strip()
        entries = self._entries_for(sym)
        active = [e for e in entries if e[1] <= end_ymd < (e[2] if e[2] is not None else _OPEN_END)]
        if not active:
            return None
        if len(active) == 1:
            chosen = active[0]
            rule = "single"
        else:
            cand = list(active)
            steps: list[str] = []
            if end_ymd < INDUSTRY_PIT_SWITCH_DATE:
                sub = [e for e in cand if e[2] is not None and e[2] <= INDUSTRY_PIT_SW2014_OUT_MAX]
                if 0 < len(sub) < len(cand):
                    cand = sub
                    steps.append("prefer_sw2014_closed")
            else:
                sub = [e for e in cand if e[1] >= INDUSTRY_PIT_SWITCH_DATE]
                if 0 < len(sub) < len(cand):
                    cand = sub
                    steps.append("prefer_sw2021_new")
            if len(cand) > 1:
                mx = max(e[1] for e in cand)
                sub = [e for e in cand if e[1] == mx]
                if len(sub) < len(cand):
                    cand = sub
                    steps.append("latest_in_date")
            if len(cand) > 1:
                cand = sorted(cand, key=lambda e: e[0])
                steps.append("index_code_asc")
            chosen = cand[0]
            if any(e[0] == chosen[0] for e in cand[1:]):
                raise IndustryDataError(
                    f"表 {_HIST_TABLE} 标的 {sym} @ {end_ymd} 重叠区间无法唯一消歧"
                )
            rule = "+".join(steps)
            self.overlap_resolved_count += 1
            if not self._warned:
                self._warned = True
                logger.warning(
                    "industry(%s) @ %s 重叠区间消歧：index_code=%s rule=%s",
                    sym,
                    end_ymd,
                    chosen[0],
                    rule,
                )

        order = (_SW2014, _SW2021) if end_ymd < INDUSTRY_PIT_SWITCH_DATE else (_SW2021, _SW2014)
        for src in order:
            name = self._name_map.get((chosen[0], src))
            if name is not None:
                return name
        raise IndustryDataError(
            f"表 {_HIST_TABLE} 引用未分类 index_code={chosen[0]!r}（symbol={sym} @ {end_ymd}）"
        )
