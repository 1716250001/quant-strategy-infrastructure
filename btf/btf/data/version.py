# -*- coding: utf-8 -*-
"""DataVersion 指纹（PoC-1 任务 1.7；05 §20.3 算法）。

算法（内容寻址，DVC 思想轻量化）：
    sha256( 行数 ‖ 日期范围 ‖ 逐表列级样本哈希(每列首末+等距抽样) )——
    固定抽样规则保证确定性（同数据→同指纹；数据变化→指纹变化）。

两档模式（+ BB-1 新增的元数据档）：
    meta  —— **仅读 Parquet 元数据**（行数 / 行组统计 min-max / 文件大小；
             **不含 mtime**，G3/D6 起 fingerprint_version=2）：
             毫秒级、零数据页读取（BB-1 缺省档；"结构 + 文件级"指纹）。
    fast  —— 仅读取 (date_col, ts_code) 两列：行数+日期范围+键列抽样哈希；
             全库 17 表实测秒级（PoC-1 验证点：[待验证] 落定）；大表（千万行级）
             实测 6 表 × 10 年 ≈ 7.2s（BB-1 实测），故不作缺省。
    full  —— 全列抽样哈希（**数据修正检测**用；耗时随列数增长）。

`fingerprint_version=2` 的语义（D9 澄清）：它是**口径/结构版本**，只表示
meta 档已剔除 mtime（G3/D6）；**fast/full 的抽样算法未变**——同一数据在
v1 与 v2 下 fast/full 的 `sample_hash` 逐位一致，历史 manifest 仍可按版本号解读。

用法：
    fp = DataVersionFingerprint.compute(["daily", "stk_limit"], root)
    fp.digest  # 合成指纹；fp.tables["daily"].row_count 等明细
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pyarrow.compute as pc

from btf.data.tables_meta import TABLES

__all__ = ["DataVersionFingerprint", "TableFingerprint"]


@dataclass(frozen=True)
class TableFingerprint:
    """单表指纹。"""

    table: str
    row_count: int
    date_min: str | None
    date_max: str | None
    sample_hash: str  # 键列抽样哈希（fast）/全列抽样哈希（full）
    #: 指纹口径版本（G3/D6）：2 = meta 档不含 mtime；1 = 旧口径（历史产物可读）
    fingerprint_version: int = 2

    def as_dict(self) -> dict[str, object]:
        return {
            "table": self.table,
            "row_count": self.row_count,
            "date_min": self.date_min,
            "date_max": self.date_max,
            "sample_hash": self.sample_hash,
            "fingerprint_version": self.fingerprint_version,
        }


@dataclass(frozen=True)
class DataVersionFingerprint:
    """多表合成指纹（manifest.data_version.content_hash 的来源）。"""

    tables: dict[str, TableFingerprint] = field(default_factory=dict)
    #: 外部源内容摘要（如 `{"unlock_cache": "sha256:<64hex>"}`；REQ-20261223-05）。
    #: 未声明时为空 dict → `digest` 与旧口径逐位一致。
    external_sources: dict[str, str] = field(default_factory=dict)

    @property
    def digest(self) -> str:
        h = hashlib.sha256()
        for name in sorted(self.tables):
            tf = self.tables[name]
            h.update(name.encode())
            h.update(str(tf.row_count).encode())
            h.update((tf.date_min or "").encode())
            h.update((tf.date_max or "").encode())
            h.update(tf.sample_hash.encode())
        for name in sorted(self.external_sources):
            h.update(name.encode())
            h.update(self.external_sources[name].encode())
        return f"sha256:{h.hexdigest()[:16]}"

    def as_dict(self) -> dict[str, object]:
        return {n: t.as_dict() for n, t in sorted(self.tables.items())}


_SAMPLE_STRIDE = 9973  # 固定等距抽样步长（素数，确定性）


def _meta_fingerprint(table: str, metas: Sequence, date_col: str | None) -> TableFingerprint:
    """**元数据档**（BB-1）：只读 Parquet footer——毫秒级、不读数据页。

    组成（全部确定性、内容相关）：行数 ‖ 行组数 ‖ 每行组每列统计 min/max ‖
    文件字节数。**不含 mtime**（G3/D6）：同一份数据复制/备份恢复/重写年文件
    不应因 mtime 漂移而误红；要更严的内容级检测用 fast/full 档。
    输出带 `fingerprint_version=2`（旧口径为 1，历史 manifest 仍可读）。

    `metas`：`core.YearTableStore.file_metas(...)`（EX-4 完全体：本模块不再
    认识磁盘——布局解析/文件列举/stat 全在 `core`）。
    """
    row_count = 0
    date_min: str | None = None
    date_max: str | None = None
    parts: list[str] = []
    for fm in metas:
        row_count += fm.num_rows
        parts.append(f"{fm.stem}:{fm.num_rows}:{fm.num_row_groups}:{fm.size}")
        for gi, col_path, lo, hi in fm.stats:
            parts.append(f"{gi}:{col_path}:{lo!r}:{hi!r}")
            if col_path == date_col:
                lo_s, hi_s = str(lo), str(hi)
                date_min = lo_s if date_min is None else min(date_min, lo_s)
                date_max = hi_s if date_max is None else max(date_max, hi_s)
    return TableFingerprint(
        table=table,
        row_count=row_count,
        date_min=date_min,
        date_max=date_max,
        sample_hash=_sample_hash(parts, stride=max(1, len(parts) // 64))[:32],
    )


def _sample_hash(values, stride: int = _SAMPLE_STRIDE) -> str:
    """等距抽样哈希：首末 + 每 stride 行一行（确定性规则）。

    `values` 可为 Arrow Array/ChunkedArray（**只物化抽样行**；A-1 性能补丁：
    130 万行只取 131 个值，原实现先 `to_pylist()` 全列 ⇒ 装配期 21.11→9.71 s）
    或已物化的 list（元数据档 `_meta_fingerprint` 的字符串 parts 走逐值路径）。
    两种输入对同一列必须产出**同一哈希**（A-1-T1 守卫；`content_hash` 逐字节不变）。
    """
    import pyarrow as pa

    h = hashlib.sha256()
    n = len(values)
    if n == 0:
        return h.hexdigest()  # 与原实现一致：空列返回**未截断**哈希
    idx = sorted({0, n - 1, *range(0, n, stride)})
    vals = (
        values.take(pa.array(idx)).to_pylist()
        if hasattr(values, "take")
        else [values[i] for i in idx]
    )
    for v in vals:
        h.update(repr(v).encode("utf-8", errors="replace"))
        h.update(b"\x1f")
    return h.hexdigest()[:32]


def _year_of(stem: str) -> int | None:
    """文件标识 → 年份（by_year 布局）；single/metadata 布局 → None。"""
    return int(stem) if stem.isdigit() else None


def compute(
    tables: Sequence[str],
    root: Path,
    *,
    mode: str = "fast",
    years: Sequence[int] | None = None,
    external_sources: dict[str, str] | None = None,
) -> DataVersionFingerprint:
    """计算多表指纹。

    fast：键列（date_col+ts_code）抽样；full：全列抽样（读全列数据，慎用于大表）。

    `years`（BB-1，19 号 §39.4「性能须实测」）：仅取**区间涉及的年文件**——
    回调方按回测区间传入，避免为 3 个月的回测指纹 36 年历史（启动开销与
    语义双收益：指纹只覆盖"实际用到的数据"）。`None` = 全量（原行为）。

    `external_sources`（REQ-20261223-05）：外部源内容摘要（如解禁缓存 sha256）
    透传至返回对象；空/None 时 `digest` 与旧口径逐位一致。
    """
    if mode not in ("meta", "fast", "full"):
        raise ValueError(f"mode 须为 meta|fast|full，得 {mode!r}")
    from btf.data.core import YearTableStore

    store = YearTableStore(root)  # EX-4 完全体：**唯一 IO 出口**
    out: dict[str, TableFingerprint] = {}
    for table in tables:
        meta = TABLES.get(table)
        if meta is None:
            raise KeyError(f"表未登记: {table}")
        date_col = meta.date_col
        if mode == "meta":
            out[table] = _meta_fingerprint(table, store.file_metas(table, years=years), date_col)
            continue

        row_count = 0
        date_min: str | None = None
        date_max: str | None = None
        sample_parts: list[str] = []

        for stem in store.file_stems(table, years=years):
            year = _year_of(stem)
            schema_names = store.schema_names(table, year=year)
            if not schema_names:
                continue
            cols = [date_col, "ts_code"] if mode == "fast" else [c for c in schema_names]
            cols = [c for c in cols if c in schema_names]
            if mode == "fast" and not cols:
                cols = list(
                    schema_names
                )  # 无 date_col/ts_code 的静态表（index_classify）：回退全列抽样
            t = store.read_file(table, year=year, columns=cols or None)
            if t is None:
                continue
            row_count += t.num_rows
            if date_col is not None and date_col in t.column_names and t.num_rows:
                # T-2（19 号 §233-B/§234）：footer 统计优先（`pc.min_max` 12.1 ms/次，
                # footer 聚合 0.03–0.09 ms，94–538×）；statistics 缺失/类型非字符串/
                # 非 8 位日期 → **逐字回退**原实现（指纹字段不得静默变化）。
                bounds = store.date_bounds(table, date_col, year=year)
                if bounds is None:
                    dmin = pc.min_max(t.column(date_col))["min"].as_py()
                    dmax = pc.min_max(t.column(date_col))["max"].as_py()
                else:
                    dmin, dmax = bounds
                date_min = min(x for x in [date_min, dmin] if x is not None)
                date_max = max(x for x in [date_max, dmax] if x is not None)
            # 键列抽样：跨文件累积行号等距（按文件顺序，确定性）
            # A-1：传 Arrow 列，由 `_sample_hash` 只物化抽样行（不再整列 to_pylist）
            for c in cols:
                sample_parts.append(f"{stem}:{c}:{_sample_hash(t.column(c))}")

        sample_hash = _sample_hash(sample_parts, stride=max(1, len(sample_parts) // 64))
        out[table] = TableFingerprint(
            table=table,
            row_count=row_count,
            date_min=date_min,
            date_max=date_max,
            sample_hash=sample_hash[:32],
        )
    return DataVersionFingerprint(tables=out, external_sources=dict(external_sources or {}))
