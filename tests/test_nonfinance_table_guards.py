# -*- coding: utf-8 -*-
"""D2 非财务表边界守卫（REQ-20261218-01 NF1/NF3/NF4；root tests）。

覆盖：
  - NF1 `SNAPSHOT_ONLY_TABLES = ("index_member_all",)` 常量 + btf/common 无消费；
  - NF4 `DEPRECATED_TABLES = ("share_float",)` 常量 + btf/common.reader 无读取；
  - NF3 `suspend_timing` 口径 docstring/文档（99.58%）+ S/R/盘中行为回归；
  - 05-数据架构文档标注（snapshot_only / DEPRECATED_TABLES / 99.58%）。
"""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from btf.data.core import YearTableStore
from btf.data.quality import _full_day_suspensions
from config.tables import DEPRECATED_TABLES, SNAPSHOT_ONLY_TABLES

CODE_ROOT = Path(__file__).resolve().parents[1]
BTF_PKG = CODE_ROOT / "btf" / "btf"
DOC_05 = CODE_ROOT / "docs" / "代码架构" / "全量数据库架构" / "05-数据架构与数据集体系.md"


def test_snapshot_only_and_deprecated_constants():
    assert SNAPSHOT_ONLY_TABLES == ("index_member_all",)
    assert DEPRECATED_TABLES == ("share_float",)
    assert not set(SNAPSHOT_ONLY_TABLES) & set(DEPRECATED_TABLES)


def test_btf_has_no_deprecated_or_snapshot_only_consumption():
    for py in sorted(BTF_PKG.rglob("*.py")):
        text = py.read_text(encoding="utf-8")
        assert "share_float" not in text, f"btf 源码出现 share_float 引用：{py}"
        if "index_member_all" in text:
            rel = py.relative_to(BTF_PKG).as_posix()
            assert rel == "analytics/selfcheck.py", f"btf 源码消费 index_member_all：{rel}"
            assert '"index_member_all": "not_wired"' in text


def test_reader_has_no_deprecated_or_snapshot_only_accessor():
    reader = (CODE_ROOT / "common" / "reader.py").read_text(encoding="utf-8")
    assert "share_float" not in reader
    assert "index_member_all" not in reader


def test_full_day_suspension_rule_behavior(tmp_path: Path):
    """NF3 行为回归：仅 S 且 timing 空 = 全日停牌；R/盘中停牌不判停牌。"""
    root = tmp_path / "market"
    tdir = root / "suspend_d"
    tdir.mkdir(parents=True)
    rows = [
        {
            "ts_code": "600000.SH",
            "trade_date": "20240102",
            "suspend_type": "S",
            "suspend_timing": None,
        },
        {
            "ts_code": "000001.SZ",
            "trade_date": "20240102",
            "suspend_type": "S",
            "suspend_timing": "",
        },
        {
            "ts_code": "000002.SZ",
            "trade_date": "20240102",
            "suspend_type": "S",
            "suspend_timing": "09:30-10:30",
        },
        {
            "ts_code": "000003.SZ",
            "trade_date": "20240102",
            "suspend_type": "R",
            "suspend_timing": None,
        },
    ]
    pq.write_table(pa.Table.from_pylist(rows), tdir / "2024.parquet")
    store = YearTableStore(root)
    got = _full_day_suspensions(store, "20240102", "20240102", None)
    assert got == {("600000.SH", "20240102"), ("000001.SZ", "20240102")}


def test_suspend_timing_docstring_and_docs_guard():
    doc = _full_day_suspensions.__doc__ or ""
    assert "99.58%" in doc
    assert "仅 `suspend_type` S/R 可用" in doc
    assert "不得用 `timing` 做盘中判断" in doc
    assert "99.58%" in DOC_05.read_text(encoding="utf-8")


def test_architecture_05_doc_annotations():
    text = DOC_05.read_text(encoding="utf-8")
    assert "snapshot_only" in text
    assert "index_member_all" in text
    assert "DEPRECATED_TABLES" in text
    assert "share_float" in text
