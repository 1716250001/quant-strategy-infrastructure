# -*- coding: utf-8 -*-
"""L1：`IndustryLoader`（REQ-20261216-01；申万 L1 行业 PIT 装载器）单元测试。

全离线：`tmp_path` 写 `index_member_hist` / `index_classify` 单文件（pyarrow），
不触主库、不触网。
"""

from __future__ import annotations

import logging
from pathlib import Path

import btf.data.industry as industry_mod
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from btf.data.industry import (
    INDUSTRY_PIT_LEVEL,
    INDUSTRY_PIT_SW2014_OUT_MAX,
    INDUSTRY_PIT_SWITCH_DATE,
    IndustryDataError,
    IndustryLoader,
)
from btf.domain.types import TradingDate

pytestmark = [pytest.mark.l1]

HIST_COLS = ("index_code", "con_code", "in_date", "out_date", "is_new", "src_tier")
CLS_COLS = ("index_code", "industry_name", "level", "src")


def _write_single(root: Path, table: str, rows: list[dict], columns) -> None:
    folder = root / table
    folder.mkdir(parents=True, exist_ok=True)
    cols = list(columns)
    data = {c: [r.get(c) for r in rows] for c in cols}
    pq.write_table(pa.table(data), folder / f"{table}.parquet")


def _hist(index_code, con_code, in_date, out_date=None, *, is_new="Y", src_tier="L1"):
    return {
        "index_code": index_code,
        "con_code": con_code,
        "in_date": in_date,
        "out_date": out_date,
        "is_new": is_new,
        "src_tier": src_tier,
    }


def _cls(index_code, industry_name, *, src="SW2014", level="L1"):
    return {
        "index_code": index_code,
        "industry_name": industry_name,
        "level": level,
        "src": src,
    }


def _build_fixture(root: Path) -> None:
    hist = [
        # ① SW2014 闭段 + SW2021 回溯开段
        _hist("801010.SI", "000010.SZ", "19991230", "20211210", is_new="N"),
        _hist("801020.SI", "000010.SZ", "19991230", None),
        # ② 同 in_date 两活跃行 + 更早一行 → latest_in_date + index_code_asc
        _hist("801030.SI", "000020.SZ", "20150102", None),
        _hist("801020.SI", "000020.SZ", "20180102", None),
        _hist("801010.SI", "000020.SZ", "20180102", None),
        # ③ 切换后旧开区间 + SW2021 新段 → prefer_sw2021_new
        _hist("801040.SI", "000030.SZ", "20100104", None),
        _hist("801050.SI", "000030.SZ", "20211213", None),
        # 双名码跨切换日
        _hist("801030.SI", "000001.SZ", "19991230", None),
        # SW2021-only 码（切换前查询靠 fallback）
        _hist("801960.SI", "000002.SZ", "19991230", None),
        # 单段 + 退出日边界（含同码 L2 干扰行）
        _hist("801070.SI", "000040.SZ", "20200102", "20220104", is_new="N"),
        _hist("801999.SI", "000040.SZ", "20200102", None, src_tier="L2"),
    ]
    cls = []
    for code in ("801010.SI", "801020.SI", "801040.SI", "801050.SI", "801070.SI"):
        cls.append(_cls(code, f"旧{code[:6]}", src="SW2014"))
        cls.append(_cls(code, f"新{code[:6]}", src="SW2021"))
    cls += [
        _cls("801030.SI", "化工", src="SW2014"),
        _cls("801030.SI", "基础化工", src="SW2021"),
        _cls("801960.SI", "石油石化", src="SW2021"),
        _cls("801999.SI", "L2干扰", src="SW2021", level="L2"),
    ]
    _write_single(root, "index_member_hist", hist, HIST_COLS)
    _write_single(root, "index_classify", cls, CLS_COLS)


def _ymd(s: str) -> TradingDate:
    return TradingDate.from_ymd(s)


def test_constants_match():
    assert (INDUSTRY_PIT_LEVEL, INDUSTRY_PIT_SWITCH_DATE, INDUSTRY_PIT_SW2014_OUT_MAX) == (
        "L1",
        "20211213",
        "20211210",
    )


def test_construction_zero_io_cache_and_load_count(tmp_path):
    _build_fixture(tmp_path)
    loader = IndustryLoader(root=tmp_path)
    assert loader.load_count == 0
    assert loader._store is None
    assert loader("000010.SZ", _ymd("20200630")) == "旧801010"
    assert loader.load_count == 2  # hist + classify 两单文件
    assert loader.load_count == 2
    assert loader("000001.SZ", _ymd("20220630")) == "基础化工"
    assert loader.load_count == 2  # 二次调用不增长


def test_rules_coverage(tmp_path):
    _build_fixture(tmp_path)
    loader = IndustryLoader(root=tmp_path)
    # ① SW2014 闭段优先
    assert loader("000010.SZ", _ymd("20200630")) == "旧801010"
    assert loader.overlap_resolved_count == 1
    # ② latest_in_date + index_code_asc
    assert loader("000020.SZ", _ymd("20200630")) == "旧801010"
    assert loader.overlap_resolved_count == 2
    # ③ 切换后 prefer_sw2021_new
    assert loader("000030.SZ", _ymd("20220630")) == "新801050"
    assert loader.overlap_resolved_count == 3
    # 双名 src 切换
    assert loader("000001.SZ", _ymd("20100630")) == "化工"
    assert loader("000001.SZ", _ymd("20220630")) == "基础化工"
    # SW2021-only fallback
    assert loader("000002.SZ", _ymd("20100630")) == "石油石化"
    # 边界：end < in_date / == in_date / == out_date / 开区间 / 多段非重叠
    assert loader("000040.SZ", _ymd("20200101")) is None
    assert loader("000040.SZ", _ymd("20200102")) == "旧801070"
    assert loader("000040.SZ", _ymd("20220103")) == "新801070"  # >= 切换日取 SW2021 名
    assert loader("000040.SZ", _ymd("20220104")) is None  # end == out_date 已退出
    assert loader("000040.SZ", _ymd("20230101")) is None
    assert loader("000010.SZ", _ymd("20230101")) == "新801020"  # 开区间跨任意未来仍命中
    # 无 L1 记录 → None
    assert loader("920185.BJ", _ymd("20200630")) is None
    # 纯单段查询不增加 overlap_resolved_count
    before = loader.overlap_resolved_count
    assert loader("000010.SZ", _ymd("20230101")) == "新801020"
    assert loader.overlap_resolved_count == before


def test_overlap_resolved_count_and_warning_once(tmp_path, caplog):
    _build_fixture(tmp_path)
    loader = IndustryLoader(root=tmp_path)
    with caplog.at_level(logging.WARNING, logger="btf.data.industry"):
        assert loader("000010.SZ", _ymd("20200630")) == "旧801010"
        assert loader("000010.SZ", _ymd("20200601")) == "旧801010"
        assert loader("000020.SZ", _ymd("20200630")) == "旧801010"
    warns = [r for r in caplog.records if "重叠区间消歧" in r.getMessage()]
    assert len(warns) == 1  # 每实例首次披露一次
    msg = warns[0].getMessage()
    assert "000010.SZ" in msg and "prefer_sw2014_closed" in msg
    assert loader.overlap_resolved_count == 3


def test_fail_loud_missing_files(tmp_path):
    r1 = tmp_path / "r1"
    _write_single(r1, "index_classify", [_cls("801010.SI", "银行", src="SW2021")], CLS_COLS)
    with pytest.raises(IndustryDataError):
        IndustryLoader(root=r1)("000001.SZ", _ymd("20200630"))

    r2 = tmp_path / "r2"
    _write_single(
        r2,
        "index_member_hist",
        [_hist("801010.SI", "000001.SZ", "20200102", None)],
        HIST_COLS,
    )
    with pytest.raises(IndustryDataError):
        IndustryLoader(root=r2)("000001.SZ", _ymd("20200630"))


def test_fail_loud_missing_columns(tmp_path):
    r1 = tmp_path / "r1"
    _build_fixture(r1)
    cols = tuple(c for c in HIST_COLS if c != "is_new")
    _write_single(
        r1,
        "index_member_hist",
        [
            {
                "index_code": "801010.SI",
                "con_code": "000001.SZ",
                "in_date": "20200102",
                "out_date": None,
                "src_tier": "L1",
            }
        ],
        cols,
    )
    with pytest.raises(IndustryDataError, match="is_new"):
        IndustryLoader(root=r1)("000001.SZ", _ymd("20200630"))

    r2 = tmp_path / "r2"
    _build_fixture(r2)
    cls_cols = tuple(c for c in CLS_COLS if c != "level")
    _write_single(
        r2,
        "index_classify",
        [{"index_code": "801010.SI", "industry_name": "银行", "src": "SW2021"}],
        cls_cols,
    )
    with pytest.raises(IndustryDataError, match="level"):
        IndustryLoader(root=r2)("000001.SZ", _ymd("20200630"))


def test_fail_loud_invalid_dates_and_duplicate_key(tmp_path):
    # 非法 in_date
    r1 = tmp_path / "r1"
    _build_fixture(r1)
    _write_single(
        r1,
        "index_member_hist",
        [_hist("801010.SI", "000001.SZ", "20200230", None)],
        HIST_COLS,
    )
    _write_single(
        r1,
        "index_classify",
        [_cls("801010.SI", "银行", src="SW2021")],
        CLS_COLS,
    )
    with pytest.raises(IndustryDataError, match="in_date"):
        IndustryLoader(root=r1)("000001.SZ", _ymd("20200630"))

    # 非法 out_date
    r2 = tmp_path / "r2"
    _build_fixture(r2)
    _write_single(
        r2,
        "index_member_hist",
        [_hist("801010.SI", "000001.SZ", "20200102", "20201340", is_new="N")],
        HIST_COLS,
    )
    _write_single(
        r2,
        "index_classify",
        [_cls("801010.SI", "银行", src="SW2021")],
        CLS_COLS,
    )
    with pytest.raises(IndustryDataError, match="out_date"):
        IndustryLoader(root=r2)("000001.SZ", _ymd("20200630"))

    # 重复主键
    r3 = tmp_path / "r3"
    _build_fixture(r3)
    _write_single(
        r3,
        "index_member_hist",
        [
            _hist("801010.SI", "000001.SZ", "20200102", None),
            _hist("801010.SI", "000001.SZ", "20200102", None),
        ],
        HIST_COLS,
    )
    _write_single(
        r3,
        "index_classify",
        [_cls("801010.SI", "银行", src="SW2021")],
        CLS_COLS,
    )
    with pytest.raises(IndustryDataError, match="重复"):
        IndustryLoader(root=r3)("000001.SZ", _ymd("20200630"))


def test_fail_loud_unclassified_and_duplicate_classify(tmp_path):
    r1 = tmp_path / "r1"
    _build_fixture(r1)
    _write_single(
        r1,
        "index_member_hist",
        [_hist("801010.SI", "000001.SZ", "20200102", None)],
        HIST_COLS,
    )
    _write_single(
        r1,
        "index_classify",
        [_cls("801020.SI", "银行", src="SW2021")],
        CLS_COLS,
    )
    with pytest.raises(IndustryDataError, match="未分类"):
        IndustryLoader(root=r1)("000001.SZ", _ymd("20200630"))

    r2 = tmp_path / "r2"
    _build_fixture(r2)
    _write_single(
        r2,
        "index_classify",
        [
            _cls("801010.SI", "银行", src="SW2021"),
            _cls("801010.SI", "银行", src="SW2021"),
        ],
        CLS_COLS,
    )
    with pytest.raises(IndustryDataError, match="重复"):
        IndustryLoader(root=r2)("000001.SZ", _ymd("20200630"))


def test_source_text_has_no_current_snapshot_literal():
    text = Path(industry_mod.__file__).read_text(encoding="utf-8")
    forbidden = "index_member" + "_all"
    assert forbidden not in text
