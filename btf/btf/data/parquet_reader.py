# -*- coding: utf-8 -*-
"""Parquet 布局统一读取器：by_year / single / metadata 三布局 + 谓词下推（PoC-1 任务 1.2/1.4）。

设计依据（05 §9.1 适配层 + 现有 common/reader.py 语义重实现）：
    - 三种布局对外统一为「表 → 行批」接口，调用方不感知物理布局；
    - 谓词下推：日期区间（str 比较即可，YYYYMMDD 字典序=时间序）+ 列裁剪；
    - 单位换算（1.4 契约）：在 `_apply_conversions` 单点落地——
      消费侧不再各自换算（评审 C1 数据约束对策）。

已知陷阱（沿用现有工程文档纪律）：
    - 旧写法 glob(dir/*.parquet) 拿到的是年份列表而非数据——本读取器按布局
      显式解析，by_year 目录中的非 YYYY.parquet 文件直接报错。
"""

from __future__ import annotations

import json
import os
import re
from bisect import bisect_right
from collections import OrderedDict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pyarrow.compute as pc
import pyarrow.parquet as pq

from btf.data.tables_meta import TABLES, Layout, TableMeta

_YEAR_RE = re.compile(r"^\d{4}\.parquet$")


class ReaderError(Exception):
    """读取层错误（布局违例/表未登记/文件缺失）。"""


# ── P-1″（19 号 §216-C/§218-C）：**整年表只读缓存**（价值白名单 + LRU + 预算）──
# 背景：`_read` 1,512 次仅 143 个不同文件，`daily/*` 每个年文件被打开 65 次
# （11 年 = 715 次 / 20.3 s）；瓶颈是整表解码，谓词下推无解（§213-B 已排除）。
# 键 = (真实路径, 列元组)；**不含 filters**——过滤在内存里做，缓存的是未过滤
# 整年表。预算由 `READ_CACHE_MB`（**不带 BTF_ 前缀**，§202-H 教训）控制，
# 默认 1536 MB；超预算按 LRU 淘汰（§213 内存红线）。
#
# 准入按**价值密度**（省时 ÷ 内存，§216-B 实测）：`fina_indicator` 92.9、
# `daily` 20.9、`adj_factor` **46**（T-1 重测：原 0.5 ms/MB 是探针漏掉
# filters 路径的**低估 92 倍**，§232-B）、`fund_adj` 同量级。故放行
# `{daily, fina_indicator, adj_factor, fund_adj}`；`daily_basic`(4.4) 与
# `index_daily`(0.5) 仍排除（前者由 S-2 日切片解决，后者本就低频）。
_CACHE_TABLES = frozenset({"daily", "fina_indicator", "adj_factor", "fund_adj"})
#: T-1（19 号 §232-A／§234）：`read_year_where` **整表缓存＋内存过滤**的表。
#: `adj_factor`/`fund_adj` 是 `symbol_range` 的读盘热点（804 次 / 23.9 s，
#: 30 ms/次里 84% 是"打开+解码"固定成本，filters 下推只快 16%）⇒ 整表缓存后
#: 只剩年文件首读。`daily` 不在此列：质量检查有多种列投影（6 组），逐组缓存
#: 整年表会放大内存；它改为"**仅当列组合命中既有整表键**（9 列＝引擎/shm 口径）
#: 才走缓存"，否则保持 filters 直读（行为与旧版逐位一致）。
_READ_WHERE_CACHE_TABLES = frozenset({"adj_factor", "fund_adj"})
_CACHE: OrderedDict[tuple[str, int, int, tuple[str, ...] | None], tuple[object, int]] = (
    OrderedDict()
)
_CACHE_BYTES = 0
#: T-1 预算 1024→1536 MB：`daily` 969 ＋ `adj_factor` ~420 ＋ `fina` 14 ≈ 1.4 GB
#: （实测 §回执）；不提高会把 `daily` 挤出预算（P-1 首版 578 次读盘的教训）。
_CACHE_MB_DEFAULT = 1536.0
#: P-7（19 号 §215/§220）：worker 由父进程共享的**只读**年表（键 = 本地缓存键）。
#: 命中直接返回（零拷贝）；`bt run` 单进程时永远为空（走 P-1″ 原路径）。
_SHM_TABLES: dict[tuple[str, tuple[str, ...] | None], object] = {}
#: P-7b（19 号 §236）：按路径的 shm 年表（规格列集, 表）——请求列集为其
#: **子集**时用 `select` 投影命中（`symbol_range` 的列序与 `_table_slice` 不同，
#: 否则不命中＝shm 白建）。
_SHM_BY_PATH: dict[str, tuple[tuple[str, ...], object]] = {}


def register_shm_table(path: Path, columns: Sequence[str], table: object) -> None:
    """登记一张 shm 只读年表（父进程 create → worker attach 后调用）。"""
    _SHM_TABLES[(str(Path(path).resolve()), tuple(columns))] = table
    _SHM_BY_PATH[str(Path(path).resolve())] = (tuple(columns), table)


def clear_shm_tables() -> None:
    """释放 worker 侧登记（atexit 顺序：先清表 → 再 release/close）。"""
    _SHM_TABLES.clear()
    _SHM_BY_PATH.clear()


def _cache_budget_bytes() -> int:
    """`READ_CACHE_MB` → 字节预算（缺省/非法值回默认；≤0 关闭缓存）。"""
    raw = os.environ.get("READ_CACHE_MB", "").strip()
    try:
        mb = float(raw) if raw else _CACHE_MB_DEFAULT
    except ValueError:
        mb = _CACHE_MB_DEFAULT
    return max(0, int(mb * 1024 * 1024))


def _cache_key(path: Path, kwargs: dict) -> tuple[str, tuple[str, ...] | None] | None:
    """缓存键；非白名单表/含其它参数（filters 等）→ None（不入缓存也不命中）。"""
    if set(kwargs) - {"columns", "memory_map"}:
        return None
    table_name = path.parent.name
    if table_name not in _CACHE_TABLES:
        return None
    cols = kwargs.get("columns")
    return (str(path), None if cols is None else tuple(cols))


def _cache_key_with_sig(
    path: Path,
    kwargs: dict,
) -> tuple[tuple[str, int, int, tuple[str, ...] | None], tuple[str, tuple[str, ...] | None]] | None:
    """D8：缓存键加入 `(size, mtime_ns)`，主库文件被改写后旧缓存自动失效。

    返回 `(带版本键, 原键)`；原键仍供 shm 登记/查询（shm 是进程内冻结快照，
    键不含 stat——同一路径的 shm 不随磁盘变化，符合「一次 run 内只读」纪律）。
    """
    key = _cache_key(path, kwargs)
    if key is None:
        return None
    try:
        st = path.stat()
    except OSError:  # 文件消失：退化为直读
        return None
    return (key[0], st.st_size, st.st_mtime_ns, key[1]), key


#: `db_version.json` 版本戳 memo：键 = 文件路径，值 = ((size, mtime_ns), stamp)。
#: 每次调用只做一次 stat；日更写入新版本后 stat 变化 ⇒ 重读版本号。
_STAMP_MEMO: dict[str, tuple[tuple[int, int], tuple[int, int, str]]] = {}


def data_stamp(root: Path | str) -> tuple[int, int, str]:
    """主库版本戳 `(size, mtime_ns, version)`；缺失/不可读 ⇒ `(0, 0, "")`。

    D8：`adjust._SHARED_ROWS` / `feed._CORPORATE_ACTIONS_CACHE` 的键加入本戳，
    主库日更（`metadata/db_version.json` 更新）后旧缓存自动失效。
    """
    path = Path(root) / "metadata" / "db_version.json"
    try:
        st = path.stat()
    except OSError:
        return (0, 0, "")
    sig = (st.st_size, st.st_mtime_ns)
    memo = _STAMP_MEMO.get(str(path))
    if memo is not None and memo[0] == sig:
        return memo[1]
    version = ""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        version = str(payload.get("version") or "") if isinstance(payload, dict) else ""
    except (OSError, ValueError):
        version = ""
    stamp = (sig[0], sig[1], version)
    _STAMP_MEMO[str(path)] = (sig, stamp)
    return stamp


def _read(path: Path, /, **kwargs):
    """`pq.read_table` 统一入口（IO-9）：对**主库**启用 `memory_map`。

    为什么只对主库启用：`memory_map=True` 会保持文件映射——Windows 下被映射
    的文件**不可删除/覆盖**。主库（`MARKET_DATA_DIR`）是只读原始数据，映射安全
    且省一次内核→用户态拷贝（大表收益随行数放大）；测试夹具写在 tmp 目录
    且会被删除，故按路径判定，非主库走普通读（行为与旧版逐字一致）。

    P-1″：白名单表命中只读缓存（键 `(路径, 列)`）时直接返回 Arrow 表——调用方
    **只读**（Arrow immutable；过滤/排序一律产生新表）。
    **仅主库启用缓存**：测试夹具会重写同一路径（指纹变异性自检须看到新数据），
    非主库一律直读（与 `memory_map` 同一判定）。
    """
    from btf.config.paths import MARKET_DATA_DIR

    try:
        in_master = path.resolve().is_relative_to(Path(MARKET_DATA_DIR).resolve())
    except OSError:  # pragma: no cover
        in_master = False
    if in_master:
        kwargs.setdefault("memory_map", True)
    keyed = _cache_key_with_sig(path.resolve(), kwargs) if in_master else None
    if keyed is None:  # 非主库/白名单外/带 filters → 不缓存
        return pq.read_table(path, **kwargs)
    key, base_key = keyed
    shm = _SHM_TABLES.get(base_key)  # P-7：shm 命中优先（零拷贝）
    if shm is None:  # P-7b：列集子集 → select 投影
        entry = _SHM_BY_PATH.get(base_key[0])
        cols = kwargs.get("columns")
        if entry is not None and cols is not None:
            spec_cols, spec_table = entry
            if set(cols) <= set(spec_cols):
                shm = spec_table.select(list(cols))
    if shm is not None:
        return shm
    global _CACHE_BYTES
    hit = _CACHE.get(key)
    if hit is not None:
        _CACHE.move_to_end(key)
        return hit[0]
    table = pq.read_table(path, **kwargs)
    budget = _cache_budget_bytes()
    size = int(getattr(table, "nbytes", 0) or 0)
    if budget > 0 and size <= budget:
        _CACHE[key] = (table, size)
        _CACHE_BYTES += size
        while _CACHE_BYTES > budget and _CACHE:
            _old_key, (_old_table, old_size) = _CACHE.popitem(last=False)
            _CACHE_BYTES -= old_size
    return table


def _concat_unified(parts: list) -> object:
    """schema 容忍拼接（PoC-3 实测：dividend 1990-1992 年文件由旧管道
    导出，large_string/null 列类型与后续年不一致，严格 concat 报错）。

    统一规则（无损最小集）：
        - 全部 schema 一致 → 直接 concat（B1/B2 热路径零开销）；
        - null ↔ 任意类型 → 取具体类型（null 列 cast 全 null 安全）；
        - large_string ↔ string → 统一 string（语义等价，cast 无损）；
        - 其它类型冲突 → ReaderError（拒绝静默数据变形）。
    """
    import pyarrow as pa

    if len(parts) == 1:
        return parts[0]
    schemas = {p.schema for p in parts}
    if len(schemas) == 1:
        return pa.concat_tables(parts)
    base = parts[0].schema
    names = base.names
    types = [base.field(i).type for i in range(len(names))]
    for p in parts[1:]:
        for i, f in enumerate(p.schema):
            cur, other = types[i], f.type
            if cur == other:
                continue
            if pa.types.is_null(cur):
                types[i] = other
            elif pa.types.is_null(other):
                continue
            elif {str(cur), str(other)} == {"string", "large_string"}:
                types[i] = pa.string()  # 互通：统一 string（cast 无损）
            else:
                raise ReaderError(
                    f"年文件列类型不可统一: {names[i]} {cur} vs {other}"
                    "（读取器只容忍 null/large_string 异构）"
                )
    target = pa.schema([pa.field(n, t) for n, t in zip(names, types, strict=True)])
    return pa.concat_tables([p.cast(target) for p in parts])


def _resolve_root(meta: TableMeta, root: Path) -> Path:
    if meta.layout is Layout.METADATA:
        return root / "metadata"
    return root / meta.name


def _list_year_files(meta: TableMeta, root: Path) -> list[tuple[int, Path]]:
    """by_year 布局的 (year, path) 升序列表；非年份文件即报错（防静默漏读）。"""
    directory = _resolve_root(meta, root)
    if not directory.is_dir():
        raise ReaderError(f"表目录缺失: {directory}")
    out: list[tuple[int, Path]] = []
    for p in sorted(directory.glob("*.parquet")):
        m = _YEAR_RE.match(p.name)
        if not m:
            raise ReaderError(f"by_year 布局含非年份文件 {p}（布局违例，拒绝静默跳过）")
        out.append((int(p.stem), p))
    return out


def read_full(
    table: str,
    root: Path,
    *,
    columns: Sequence[str] | None = None,
    years: Sequence[int] | None = None,
) -> object:
    """全表读取（single/metadata 布局主用；by_year 亦可但慎用——全量内存）。

    `years`（IO-3/P1-8）：仅读指定年份文件（by_year 布局）——**调用方负责
    证明超集性**：如 `dividend` 按**方案年度**归档（ex_date 可晚于文件年
    最多 5 年，实测分布见 `feed.corporate_actions`），须加回看窗口。
    """
    import pyarrow as pa

    meta = TABLES.get(table)
    if meta is None:
        raise ReaderError(f"表未登记: {table}（17 表注册表见 tables_meta）")
    if meta.layout is Layout.BY_YEAR:
        wanted = None if years is None else {int(y) for y in years}
        parts = [
            _read(p, columns=list(columns) if columns else None)
            for year, p in _list_year_files(meta, root)
            if wanted is None or year in wanted
        ]

        return _concat_unified(parts) if parts else pa.table({})
    path = _resolve_root(meta, root) / f"{table}.parquet"
    if not path.is_file():
        raise ReaderError(f"单文件缺失: {path}")
    return _read(path, columns=list(columns) if columns else None)


def read_range(
    table: str,
    root: Path,
    start_ymd: str,
    end_ymd: str,
    *,
    columns: Sequence[str] | None = None,
) -> object:
    """日期区间读取（谓词下推：布局内先按年份文件裁剪，再按日期列过滤）。

    仅适用于 date_col 语义为「逐日记录」的表（daily/adj_factor/stk_limit/
    moneyflow/fund_daily/etf_limit/index_daily/index_dailybasic/suspend_d 等）；
    区间型表（namechange/dividend/fina_indicator）用 read_full + 自行区间判定。
    """
    meta = TABLES.get(table)
    if meta is None:
        raise ReaderError(f"表未登记: {table}")
    if meta.date_col is None:
        raise ReaderError(f"表 {table} 无日期列（静态表），用 read_full")

    date_col = meta.date_col
    wanted = list(columns) if columns is not None else None

    import pyarrow as pa

    parts: list[pa.Table] = []
    if meta.layout is Layout.BY_YEAR:
        y0, y1 = int(start_ymd[:4]), int(end_ymd[:4])
        for year, path in _list_year_files(meta, root):
            if year < y0 or year > y1:
                continue
            t = _read(path, columns=wanted)
            # 文件级裁剪：整年在区间内则跳过行过滤（快路径）
            if year > y0 and year < y1:
                parts.append(t)
                continue
            mask = pc.and_(
                pc.greater_equal(t.column(date_col), start_ymd),
                pc.less_equal(t.column(date_col), end_ymd),
            )
            t = t.filter(mask)
            if t.num_rows:
                parts.append(t)
    else:
        t = read_full(table, root, columns=wanted)
        mask = pc.and_(
            pc.greater_equal(t.column(date_col), start_ymd),
            pc.less_equal(t.column(date_col), end_ymd),
        )
        t = t.filter(mask)
        if t.num_rows:
            parts.append(t)

    if not parts:
        # 空结果：以列名构造空表（保持 schema 可预期；调用方按 num_rows==0 处理）
        schema_cols = wanted or peek_columns(table, root)
        return pa.table(
            {
                c: pa.array([], type=pa.string())
                if c in (date_col, "ts_code")
                else pa.array([], type=pa.float64())
                for c in schema_cols
            }
        )
    return _concat_unified(parts)


def peek_columns(table: str, root: Path) -> list[str]:
    """列名探测（读任一文件的 schema，零数据代价）。

    公开理由（M1 任务 4.1 实证教训）：调用方按"想要的列"向 read_full
    传 columns 时，列在物理 schema 缺失会令 pyarrow Scanner 直接抛
    ArrowInvalid（stock_basic 无 market 列实测）——请求前先经本函数
    求交集，缺失列交由调用方语义回退（如板块按代码前缀推断）。
    """
    meta = TABLES[table]
    if meta.layout is Layout.BY_YEAR:
        files = _list_year_files(meta, root)
        if files:
            return pq.read_schema(files[0][1]).names
    path = _resolve_root(meta, root) / f"{table}.parquet"
    if path.is_file():
        return pq.read_schema(path).names
    return []


def _code_mask(column, symbol_set: list[str], pa):
    """标的谓词掩码（P1／19 号 §241）：**单标的用 `equal`，多标的仍 `is_in`**。

    `is_in` 对 1 元素集合要建哈希集再逐行查表；单元素时 `equal` 的向量化
    比较约快 2.5×（微基准 11.89 → 4.75 ms／129 万行）。
    **`len > 1` 必须回 `is_in`**——`equal` 只取首元素会静默漏标的（红线 1）。
    语义等价：值与 null 三态下 `is_in(col,[x])` ≡ `equal(col,x)`（null 均为
    null，`filter` 均视为 false）。
    """
    if len(symbol_set) == 1:
        return pc.equal(column, symbol_set[0])
    return pc.is_in(column, value_set=pa.array(symbol_set))


def read_codes(
    table: str,
    root: Path,
    symbols: Sequence[str],
    start_ymd: str,
    end_ymd: str,
    *,
    columns: Sequence[str] | None = None,
) -> object:
    """多标的区间读取（谓词下推：ts_code IN (...) AND 日期区间）。"""
    meta = TABLES.get(table)
    if meta is None:
        raise ReaderError(f"表未登记: {table}")
    date_col = meta.date_col
    wanted = list(columns) if columns is not None else None

    import pyarrow as pa

    symbol_set = list(set(symbols))
    parts: list[pa.Table] = []
    if meta.layout is Layout.BY_YEAR:
        y0, y1 = int(start_ymd[:4]), int(end_ymd[:4])
        for year, path in _list_year_files(meta, root):
            if year < y0 or year > y1:
                continue
            t = _read(path, columns=wanted)
            mask = _code_mask(t.column("ts_code"), symbol_set, pa)
            if year == y0 or year == y1:
                date_mask = pc.and_(
                    pc.greater_equal(t.column(date_col), start_ymd),
                    pc.less_equal(t.column(date_col), end_ymd),
                )
                mask = pc.and_(mask, date_mask)
            t = t.filter(mask)
            if t.num_rows:
                parts.append(t)
    else:
        t = read_full(table, root, columns=wanted)
        mask = _code_mask(t.column("ts_code"), symbol_set, pa)
        date_mask = pc.and_(
            pc.greater_equal(t.column(date_col), start_ymd),
            pc.less_equal(t.column(date_col), end_ymd),
        )
        t = t.filter(pc.and_(mask, date_mask))
        if t.num_rows:
            parts.append(t)

    if not parts:
        return pa.table({})
    return _concat_unified(parts)


def sort_by_date_int32(table, date_col: str = "trade_date"):
    """按日期升序排序（int32 键）——三处的**唯一排序实现**（19 号 §181 A-2/A-3, D-3）。

    为什么：`trade_date` 物理类型是 `large_string`，Arrow 的 sort 对
    large_string 走慢路径（十年实测 3.414 s vs int32 键 0.883 s）。本函数是
    `iter_day_slices` 快路径 / `state._limit_date_index` / `state._close_date_index`
    的唯一实现（避免三份走偏）。int32 上限 2,147,483,647，8 位 `YYYYMMDD`
    （最大 20991231）安全；若未来出现 9 位日期须重新评估。
    """
    import pyarrow as pa

    d = table.column(date_col).cast(pa.int32())
    idx = pc.sort_indices(pa.table({date_col: d}), sort_keys=[(date_col, "ascending")])
    return table.take(idx)


def iter_day_slices(
    table: str,
    root: Path,
    start_ymd: str,
    end_ymd: str,
    *,
    columns: Sequence[str] | None = None,
    symbols: Sequence[str] | None = None,
) -> Iterator[tuple[str, dict[str, list], int, int]]:
    """引擎热路径：按年流式 + 列式行区间（PoC-1 B1 重构，CP1 剖析结论落地）。

    yield (ymd, cols, lo, hi)：
        ymd  —— 交易日（YYYYMMDD，升序）
        cols —— **该年**的列式数据（{列名: list}，原始口径；单位换算在 Feed 层）
        lo/hi —— 该日在 cols 中的行区间 [lo, hi)

    symbols（v0.5 V5-3 B4）：**标的谓词下推**——read 后 Arrow `is_in`
    过滤再排序/pylist。子集宇宙场景（B2/B4 ~20 标的）行数从 ~170 万/年
    降至 ~5 千/年，sort+pylist 成本近零；None = 全市场（B3 语义不变）。

    性能设计（B1 剖析证据 2026-09-26）：
        - Arrow I/O+列裁剪 10 年仅 0.70s（谓词下推不是瓶颈）；
        - 瓶颈是 950 万行的 Python 对象化（逐行 dict ~50s + Bar 构造 ~16s）；
        - 故本函数**不做任何逐行 Python 对象化**——按年排序列分组，行区间
          交由消费方按需懒转换（事件循环当日只消费 ~4000 Bar，成本分摊进 B3）。
        - B1 余量回收（同日二次剖析，成本分解 I/O 0.60 / 双键排序 4.34 /
          pylist 3.03 / while 分组 1.02s）：
          ① ts_code 全局升序的年文件（主库 66 文件中 65 个实证，唯一例外
             daily/2026）单键 date 稳定排序与双键 (date, ts_code) **逐行
             等价**（probe_sort_equiv 全等验证，Arrow sort 稳定）——快路径
             跳过次键 4.34s→2.86s，升序守卫仅 0.16s，非升序回退双键；
          ② dates 排序后用 bisect_right（C 实现，O(log n)/日）找日界，
             替代 950 万次 Python 逐行比较 1.02s→≈0。
        - 确定性：年内按 (date, ts_code) 升序排序，同参数输出稳定。
    """
    meta = TABLES.get(table)
    if meta is None:
        raise ReaderError(f"表未登记: {table}")
    date_col = meta.date_col
    if date_col is None:
        raise ReaderError(f"表 {table} 无日期列（静态表）")
    wanted = list(columns) if columns is not None else None
    subset: list[str] | None = sorted(set(symbols)) if symbols is not None else None

    y0, y1 = int(start_ymd[:4]), int(end_ymd[:4])
    for year, path in _list_year_files(meta, root):
        if year < y0 or year > y1:
            continue
        t = _read(path, columns=wanted)
        if t.num_rows == 0:
            continue
        if subset is not None and "ts_code" in t.column_names:
            import pyarrow as pa

            t = t.filter(
                pc.is_in(
                    t.column("ts_code"),
                    value_set=pa.array(subset, type=t.schema.field("ts_code").type),
                )
            )
            if t.num_rows == 0:
                continue
        # 快路径（docstring 证据 ①）：ts_code 全局升序 → 稳定单键排序与双键逐行等价
        ts = t.column("ts_code")
        m = ts.length()
        ts_sorted = m <= 1 or bool(pc.all(pc.less_equal(ts.slice(0, m - 1), ts.slice(1))).as_py())
        keys = (
            [(date_col, "ascending")]
            if ts_sorted
            else [(date_col, "ascending"), ("ts_code", "ascending")]
        )
        if ts_sorted:
            # A-2：int32 键排序（large_string 慢路径）；非 8 位 YYYYMMDD 即报错，
            # 拒绝静默降级（int32 键仅对 8 位日期安全）
            first = str(t.column(date_col)[0].as_py())
            if not first.isdigit() or len(first) != 8:
                raise ReaderError(
                    f"{table}/{year}: {date_col} 非 8 位 YYYYMMDD（{first!r}），int32 排序键不安全"
                )
            t = sort_by_date_int32(t, date_col)
        else:
            # 非升序回退：**保持原双键语义**，不得走 int32 快路径（次键稳定性未证）
            t = t.sort_by(keys)
        cols = {n: t.column(n).to_pylist() for n in t.column_names}
        dates = cols[date_col]
        # 分组（docstring 证据 ②）：dates 已升序 → bisect_right 找日界
        i = 0
        n = len(dates)
        while i < n:
            day = dates[i]
            j = bisect_right(dates, day, i + 1, n)
            if start_ymd <= day <= end_ymd:
                yield day, cols, i, j
            i = j


# ─────────────────────────────────────────────────────────────
# EX-4 完全体（19 号 §9.2 / §49）：**磁盘知识**全部收拢在本模块与 `core`
# ─────────────────────────────────────────────────────────────
# 下列四个公开函数是「布局解析 + 文件级读取 + 元数据」的**唯一实现**；
# `core.YearTableStore` 逐一同名委托，`data` 域其余模块**只经 core**。
# 契约新 9 已强化为「仅 `btf.data.core` 可 import 本模块」，并由
# `tools/check_io_boundary.py`（`bt check` 第 9 项）机器守卫。


@dataclass(frozen=True)
class FileMeta:
    """单文件元数据（版本指纹**元数据档**的唯一取数口；不含数据页）。"""

    stem: str
    size: int
    mtime_ns: int
    num_rows: int
    num_row_groups: int
    #: (行组序号, 列路径, min, max)；无统计的列**跳过**（与 BB-1 原实现同口径）。
    #: min/max 保留**原始值**（指纹侧按 `repr` 格式化，与 BB-1 逐字节一致）
    stats: tuple[tuple[int, str, Any, Any], ...]


def table_files(table: str, root: Path, *, years: Sequence[int] | None = None) -> list[Path]:
    """表文件清单（升序；`years` 仅对 by_year 布局生效）。

    布局（`tables_meta.Layout`）：BY_YEAR → `root/{table}/YYYY.parquet`；
    SINGLE → `root/{table}/{table}.parquet`；METADATA → `root/metadata/{table}.parquet`。
    """
    meta = TABLES.get(table)
    if meta is None:
        raise ReaderError(f"表未登记: {table}")
    if meta.layout is Layout.BY_YEAR:
        if not _resolve_root(meta, root).is_dir():
            # 列表语义**容忍缺失**（指纹对可选表/合成 root 不炸）；读路径仍由
            # `_list_year_files` 严格守卫（目录缺失即 ReaderError，防静默漏读）
            return []
        files = [p for _y, p in _list_year_files(meta, root)]
        if years is not None:
            wanted = {str(y) for y in years}
            files = [p for p in files if p.stem in wanted]
        return files
    return [_resolve_root(meta, root) / f"{table}.parquet"]


def file_stems(table: str, root: Path, *, years: Sequence[int] | None = None) -> list[str]:
    """文件标识清单（by_year 布局 = 年份字符串；single/metadata = 表名）。

    供"逐文件读 schema/数据"的调用方（版本指纹 fast/full 档）**不接触 Path**。
    """
    return [p.stem for p in table_files(table, root, years=years)]


def read_file(
    table: str, root: Path, *, year: int | None = None, columns: Sequence[str] | None = None
):
    """单文件读取（低层；**文件缺失 → None**，不抛——调用方语义自理）。

    by_year 布局须给 `year`；single/metadata 布局忽略 `year`。
    """
    meta = TABLES.get(table)
    if meta is None:
        raise ReaderError(f"表未登记: {table}")
    if meta.layout is Layout.BY_YEAR:
        if year is None:
            raise ReaderError(f"表 {table} 为 by_year 布局，须给 year")
        path = _resolve_root(meta, root) / f"{int(year)}.parquet"
    else:
        path = _resolve_root(meta, root) / f"{table}.parquet"
    if not path.is_file():
        return None
    return _read(path, columns=list(columns) if columns else None)


def schema_names(table: str, root: Path, *, year: int | None = None) -> list[str]:
    """列名清单（读 schema，零数据代价）；无文件 → `[]`。"""
    meta = TABLES.get(table)
    if meta is None:
        raise ReaderError(f"表未登记: {table}")
    if meta.layout is Layout.BY_YEAR:
        files = table_files(table, root, years=[year] if year else None)
    else:
        files = table_files(table, root)
    for p in files:
        if p.is_file():
            return list(pq.read_schema(p).names)
    return []


def file_metas(table: str, root: Path, *, years: Sequence[int] | None = None) -> list[FileMeta]:
    """逐文件元数据（行数/行组/行组列统计/字节数/mtime）——**不读数据页**。

    用于版本指纹 `meta` 档（BB-1）：数据被重写 → mtime/大小/统计至少之一变化。
    """
    out: list[FileMeta] = []
    for p in table_files(table, root, years=years):
        if not p.is_file():
            continue
        md = pq.ParquetFile(p).metadata
        st = p.stat()
        stats: list[tuple[int, str, Any, Any]] = []
        for gi in range(md.num_row_groups or 0):
            rg = md.row_group(gi)
            for ci in range(rg.num_columns):
                col = rg.column(ci)
                s = col.statistics
                if s is None or not s.has_min_max:
                    continue
                stats.append((gi, col.path_in_schema, s.min, s.max))
        out.append(
            FileMeta(
                stem=p.stem,
                size=st.st_size,
                mtime_ns=st.st_mtime_ns,
                num_rows=md.num_rows or 0,
                num_row_groups=md.num_row_groups or 0,
                stats=tuple(stats),
            )
        )
    return out


def _stat_text(value: Any) -> str | None:
    """footer 统计值 → 8 位数字串（不满足即 None；**字节序≠日期序不得用**）。"""
    if isinstance(value, (bytes, bytearray)):
        try:
            value = bytes(value).decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(value, str) or len(value) != 8 or not value.isdigit():
        return None
    return value


def column_bounds(
    table: str, root: Path, *, year: int | None, column: str
) -> tuple[str, str] | None:
    """单列极值：**footer 行组统计聚合**（不读数据页）；不可用 → None。

    T-2（19 号 §233-B／§234）：`version.compute` 的 fast 档只需 `date_min`/
    `date_max` 两个标量，却对整列做 `pc.min_max`（实测 12.1 ms/次）；parquet
    footer 每个行组已写 `statistics.min/max`，聚合约 0.03–0.09 ms（94–538×）。

    四条守卫（§233-C；任一不满足即返回 None，由调用方**逐字回退** `pc.min_max`）：
    ① 任一行组无 `statistics` ⇒ None（该行组极值未知，**不得跳过**）；
    ② 列类型非 string/large_string ⇒ None；
    ③ 统计值须为 **8 位数字串**（`YYYYMMDD` 字节序＝日期序的前提，不假设）；
    ④ 零行组/空文件 ⇒ None。
    """
    import pyarrow as pa

    meta = TABLES.get(table)
    if meta is None:
        raise ReaderError(f"表未登记: {table}")
    if meta.layout is Layout.BY_YEAR:
        if year is None:
            raise ReaderError(f"表 {table} 为 by_year 布局，须给 year")
        path = _resolve_root(meta, root) / f"{int(year)}.parquet"
    else:
        path = _resolve_root(meta, root) / f"{table}.parquet"
    if not path.is_file():
        return None
    pf = pq.ParquetFile(path)
    schema = pf.schema_arrow
    if column not in schema.names:
        return None
    dtype = schema.field(column).type
    if not (pa.types.is_string(dtype) or pa.types.is_large_string(dtype)):
        return None
    idx = schema.names.index(column)
    md = pf.metadata
    if md.num_columns != len(schema.names):
        return None  # 嵌套 schema：列序不保证与 arrow 字段一致
    lo: str | None = None
    hi: str | None = None
    for gi in range(md.num_row_groups or 0):
        rg = md.row_group(gi)
        if rg.num_rows == 0:
            continue
        st = rg.column(idx).statistics
        if st is None or not st.has_min_max:
            return None
        vmin, vmax = _stat_text(st.min), _stat_text(st.max)
        if vmin is None or vmax is None:
            return None
        lo = vmin if lo is None or vmin < lo else lo
        hi = vmax if hi is None or vmax > hi else hi
    if lo is None or hi is None:
        return None
    return (lo, hi)


def read_year_where(
    table: str,
    root: Path,
    *,
    year: int,
    columns: Sequence[str] | None,
    key_values: Sequence[str],
):
    """小标的集整年读取（T-1／19 号 §232-A）：**白名单表走整表缓存＋内存过滤**。

    背景：`symbol_range`（`adj_factor`/`fund_adj`）每标的一次 filters 读
    **30 ms**，其中 **84% 是"打开文件+解码"固定成本**（filters 下推只快 16%）
    ⇒ 谓词下推几乎白买；缓存整年表后只剩年文件首读（12 次），其余内存过滤。

    语义（红线）：`filters` 结果与"整表 + `is_in`"**集合逐字节相同**（行序不
    承诺——`symbol_range` 已声明）；命中缓存后 `filter` 出新表，**不写回缓存**。

    非白名单表（`daily` 除 9 列引擎口径外、`stk_limit` 等）仍走 parquet 原生
    `filters=`（行为与旧版逐位一致，含行序）。
    """
    import pyarrow as pa

    meta = TABLES.get(table)
    if meta is None:
        raise ReaderError(f"表未登记: {table}")
    if meta.layout is not Layout.BY_YEAR:
        raise ReaderError(f"表 {table} 为 {meta.layout} 布局，不支持按年过滤")
    path = _resolve_root(meta, root) / f"{int(year)}.parquet"
    if not path.is_file():
        return None
    cols = list(columns) if columns else None
    key = (str(path.resolve()), None if cols is None else tuple(cols))
    hit_cache = False
    if key not in _SHM_TABLES and table not in _READ_WHERE_CACHE_TABLES:
        keyed = _cache_key_with_sig(Path(key[0]), {"columns": cols})
        hit_cache = keyed is not None and keyed[0] in _CACHE
    if table in _READ_WHERE_CACHE_TABLES or key in _SHM_TABLES or hit_cache:
        t = _read(path, columns=cols)
        if t is not None and "ts_code" in t.column_names:
            # P1（§241）：单标的走 `equal`（symbol_range 逐标的一次）；
            # 多标的仍 `is_in`（红线 1：不得只取首元素）
            return t.filter(_code_mask(t.column("ts_code"), sorted(key_values), pa))
    return pq.read_table(path, columns=cols, filters=[("ts_code", "in", list(key_values))])


def read_external_table(path: Path | str, *, columns: Sequence[str] | None = None):
    """显式单文件外部表只读读取（REQ-20261223-05 W4；外部缓存唯一读入口）。

    规则：`p = Path(path)` 必须是存在的普通 `.parquet` 文件（目录/通配/
    不存在/非 `.parquet` → `ReaderError`，文案含路径）；**只读**、不写盘、
    不做目录/年份解析、不改变既有 `read_full/read_range/read_codes/
    read_year_where` 语义；按 `columns` 投影（`None` = 全列）；返回
    `pyarrow.Table`。
    """
    p = Path(path)
    if p.suffix.lower() != ".parquet":
        raise ReaderError(f"外部表路径必须是非目录 .parquet 单文件: {p}")
    if not p.is_file():
        raise ReaderError(f"外部表文件不存在或不是普通文件: {p}")
    cols = list(columns) if columns is not None else None
    try:
        return _read(p, columns=cols)
    except ReaderError:
        raise
    except Exception as exc:
        raise ReaderError(f"外部表读取失败 {p}: {exc}") from exc


__all__ = [
    "FileMeta",
    "ReaderError",
    "column_bounds",
    "file_metas",
    "file_stems",
    "iter_day_slices",
    "peek_columns",
    "read_codes",
    "read_external_table",
    "read_file",
    "read_full",
    "read_range",
    "read_year_where",
    "schema_names",
    "sort_by_date_int32",
    "table_files",
]
