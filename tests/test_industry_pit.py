# -*- coding: utf-8 -*-
"""REQ-20261216-01 IND1-IND10：申万 L1 行业 PIT 读取器（`read_industry_pit`）测试。

fixture 全部写 tmp_path；真实只读用例（IND2-IND5）标 @pytest.mark.slow。
不写 D:\\全量数据。
"""

import os
from pathlib import Path

import pandas as pd
import pytest

import config
from common import reader

HIST_SCHEMA = {
    "index_code": "string",
    "con_code": "string",
    "in_date": "string",
    "out_date": "string",
    "is_new": "string",
    "src_tier": "string",
}
CLS_SCHEMA = {
    "index_code": "string",
    "industry_name": "string",
    "level": "string",
    "src": "string",
}


def _write_single(root, table, rows, schema):
    tdir = Path(root) / table
    tdir.mkdir(parents=True, exist_ok=True)
    cols = list(schema)
    if rows:
        df = pd.DataFrame(rows)
        for c in cols:
            if c not in df.columns:
                df[c] = pd.NA
        df = df[cols]
        for c, dt in schema.items():
            df[c] = df[c].astype(dt)
    else:
        df = pd.DataFrame({c: pd.Series(dtype=dt) for c, dt in schema.items()})
    df.to_parquet(tdir / f"{table}.parquet", index=False)


def _hist_row(index_code, con_code, in_date, out_date=None, *, is_new="N", src_tier="L1"):
    return {
        "index_code": index_code,
        "con_code": con_code,
        "in_date": in_date,
        "out_date": out_date,
        "is_new": is_new,
        "src_tier": src_tier,
    }


def _cls_row(index_code, industry_name, *, level="L1", src="SW2014"):
    return {
        "index_code": index_code,
        "industry_name": industry_name,
        "level": level,
        "src": src,
    }


def _write_valid_industry(root):
    _write_single(
        root,
        "index_member_hist",
        [_hist_row("801010.SI", "000001.SZ", "20200102", None, is_new="Y")],
        HIST_SCHEMA,
    )
    _write_single(
        root,
        "index_classify",
        [_cls_row("801010.SI", "银行", src="SW2021")],
        CLS_SCHEMA,
    )


# ============================================================
# IND1：参数校验
# ============================================================
def test_ind1_args_validation(tmp_path):
    with pytest.raises(ValueError):
        reader.read_industry_pit("", "20200101", root=str(tmp_path))
    for bad_code in ("   ", None, 123):
        with pytest.raises(ValueError):
            reader.read_industry_pit(bad_code, "20200101", root=str(tmp_path))
    for bad_end in (
        None,
        "",
        "2020010",
        "202001010",
        "20201340",
        "20200230",
        "2020-01-01",
        20200101,
    ):
        with pytest.raises(ValueError):
            reader.read_industry_pit("000001.SZ", bad_end, root=str(tmp_path))


# ============================================================
# IND2-IND4：真实只读锚点（slow）
# ============================================================
@pytest.mark.slow
def test_ind2_real_000001_boundary():
    assert reader.read_industry_pit("000001.SZ", "20140220") is None
    m = reader.read_industry_pit("000001.SZ", "20140221")
    assert m is not None
    assert isinstance(m, reader.IndustryMatch)
    assert (m.ts_code, m.end) == ("000001.SZ", "20140221")
    assert m.index_code == "801780.SI"
    assert m.industry_name == "银行"
    assert m.name_src == "SW2014"
    assert m.n_active == 1
    assert m.rule == "single"


@pytest.mark.slow
def test_ind3_real_000005_overlaps():
    m = reader.read_industry_pit("000005.SZ", "20100630")
    assert m is not None
    assert (m.index_code, m.industry_name, m.n_active) == ("801180.SI", "房地产", 2)
    assert m.rule == "prefer_sw2014_closed"
    assert m.name_src == "SW2014"

    m = reader.read_industry_pit("000005.SZ", "20180629")
    assert m is not None
    assert (m.index_code, m.industry_name, m.n_active) == ("801160.SI", "公用事业", 2)
    assert m.rule == "prefer_sw2014_closed"

    m = reader.read_industry_pit("000005.SZ", "20220630")
    assert m is not None
    assert (m.index_code, m.industry_name, m.rule) == ("801970.SI", "环保", "single")

    assert reader.read_industry_pit("000005.SZ", "20240425") is None  # end == out_date
    assert reader.read_industry_pit("000005.SZ", "20240426") is None


@pytest.mark.slow
def test_ind4_real_more_anchors():
    m = reader.read_industry_pit("000059.SZ", "20201231")
    assert m is not None
    assert (m.index_code, m.industry_name, m.name_src) == ("801030.SI", "化工", "SW2014")
    assert m.rule == "prefer_sw2014_closed"

    m = reader.read_industry_pit("000059.SZ", "20220104")
    assert m is not None
    assert (m.index_code, m.industry_name, m.rule) == ("801960.SI", "石油石化", "single")

    assert reader.read_industry_pit("603400.SH", "20250626") is None
    m = reader.read_industry_pit("603400.SH", "20250627")
    assert m is not None
    assert (m.index_code, m.industry_name, m.rule) == ("801890.SI", "机械设备", "single")

    assert reader.read_industry_pit("920185.BJ", "20260630") is None


@pytest.mark.slow
def test_ind5_real_double_l1_20201231():
    hist = pd.read_parquet(
        os.path.join(
            config.MARKET_DATA_DIR, "index_member_hist", "index_member_hist.parquet"
        )
    )
    l1 = hist[hist["src_tier"] == "L1"]
    out = l1["out_date"].fillna("99999999").astype(str)
    active = l1[(l1["in_date"].astype(str) <= "20201231") & (out > "20201231")]
    counts = active.groupby("con_code").size()
    codes = sorted(counts[counts == 2].index.tolist())
    assert len(codes) == 135
    src_counts = {"SW2014": 0, "SW2021": 0}
    sw2021_fallback = []
    for code in codes:
        m = reader.read_industry_pit(code, "20201231")
        assert m is not None, code
        assert m.n_active == 2, code
        assert m.rule != "single", code
        assert "prefer_sw2014_closed" in m.rule, (code, m.rule)
        assert m.industry_name, code
        assert m.name_src in src_counts, (code, m.name_src)
        src_counts[m.name_src] += 1
        if m.name_src != "SW2014":
            sw2021_fallback.append((code, m.index_code, m.industry_name))
    # 实数据披露：134 只取 SW2014 名；唯一 1 只所选闭段 index_code 仅 SW2021 有名称
    # （002648.SZ → 801960.SI，SW2021 独有码），按 §3.3.1 名称 fallback 规则得 SW2021
    assert src_counts == {"SW2014": 134, "SW2021": 1}
    assert sw2021_fallback == [("002648.SZ", "801960.SI", "石油石化")]


# ============================================================
# IND6：fixture 边界语义
# ============================================================
def test_ind6_fixture_boundaries(tmp_path):
    root = tmp_path / "mkt"
    _write_single(
        root,
        "index_member_hist",
        [
            _hist_row("801010.SI", "000001.SZ", "20200102", "20220104", is_new="N"),
            _hist_row("801020.SI", "000002.SZ", "20200102", None, is_new="Y"),
        ],
        HIST_SCHEMA,
    )
    _write_single(
        root,
        "index_classify",
        [
            _cls_row("801010.SI", "农林牧渔", src="SW2014"),
            _cls_row("801020.SI", "银行", src="SW2021"),
        ],
        CLS_SCHEMA,
    )
    assert reader.read_industry_pit("000001.SZ", "20200101", root=str(root)) is None
    m = reader.read_industry_pit("000001.SZ", "20200102", root=str(root))
    assert m is not None
    assert (m.index_code, m.industry_name, m.rule, m.n_active) == (
        "801010.SI",
        "农林牧渔",
        "single",
        1,
    )
    m_last = reader.read_industry_pit("000001.SZ", "20220103", root=str(root))
    assert m_last is not None and m_last.index_code == "801010.SI"
    assert reader.read_industry_pit("000001.SZ", "20220104", root=str(root)) is None
    # 开区间
    m_open = reader.read_industry_pit("000002.SZ", "20301231", root=str(root))
    assert m_open is not None
    assert (m_open.index_code, m_open.name_src) == ("801020.SI", "SW2021")


# ============================================================
# IND7：fixture 重叠消歧
# ============================================================
def test_ind7_fixture_overlap_disambiguation(tmp_path):
    root = tmp_path / "mkt"
    _write_single(
        root,
        "index_member_hist",
        [
            # ① SW2014 闭段 + SW2021 回溯开段
            _hist_row("801010.SI", "000010.SZ", "19991230", "20211210", is_new="N"),
            _hist_row("801020.SI", "000010.SZ", "19991230", None, is_new="Y"),
            # ② 同 in_date 两活跃行 + 更早一行 → latest_in_date + index_code_asc
            _hist_row("801030.SI", "000020.SZ", "20150102", None, is_new="Y"),
            _hist_row("801020.SI", "000020.SZ", "20180102", None, is_new="Y"),
            _hist_row("801010.SI", "000020.SZ", "20180102", None, is_new="Y"),
            # ③ 切换后旧开区间 + SW2021 新段 → prefer_sw2021_new
            _hist_row("801040.SI", "000030.SZ", "20100104", None, is_new="Y"),
            _hist_row("801050.SI", "000030.SZ", "20211213", None, is_new="Y"),
        ],
        HIST_SCHEMA,
    )
    cls_rows = []
    for code in ("801010.SI", "801020.SI", "801030.SI", "801040.SI", "801050.SI"):
        cls_rows.append(_cls_row(code, f"行业{code[:6]}", src="SW2014"))
        cls_rows.append(_cls_row(code, f"行业{code[:6]}", src="SW2021"))
    _write_single(root, "index_classify", cls_rows, CLS_SCHEMA)

    m1 = reader.read_industry_pit("000010.SZ", "20200630", root=str(root))
    assert m1 is not None
    assert (m1.index_code, m1.n_active, m1.name_src) == ("801010.SI", 2, "SW2014")
    assert m1.rule == "prefer_sw2014_closed"

    m2 = reader.read_industry_pit("000020.SZ", "20200630", root=str(root))
    assert m2 is not None
    assert (m2.index_code, m2.n_active) == ("801010.SI", 3)
    assert m2.rule == "latest_in_date+index_code_asc"

    m3 = reader.read_industry_pit("000030.SZ", "20220630", root=str(root))
    assert m3 is not None
    assert (m3.index_code, m3.n_active, m3.name_src) == ("801050.SI", 2, "SW2021")
    assert m3.rule == "prefer_sw2021_new"


# ============================================================
# IND8：fixture 名称 src 消歧
# ============================================================
def test_ind8_fixture_name_src_disambiguation(tmp_path):
    root = tmp_path / "mkt"
    _write_single(
        root,
        "index_member_hist",
        [
            _hist_row("801030.SI", "000001.SZ", "19991230", None, is_new="Y"),
            _hist_row("801960.SI", "000002.SZ", "19991230", None, is_new="Y"),
        ],
        HIST_SCHEMA,
    )
    _write_single(
        root,
        "index_classify",
        [
            _cls_row("801030.SI", "化工", src="SW2014"),
            _cls_row("801030.SI", "基础化工", src="SW2021"),
            _cls_row("801960.SI", "石油石化", src="SW2021"),
        ],
        CLS_SCHEMA,
    )
    m1 = reader.read_industry_pit("000001.SZ", "20100630", root=str(root))
    assert m1 is not None and (m1.industry_name, m1.name_src) == ("化工", "SW2014")
    m2 = reader.read_industry_pit("000001.SZ", "20220630", root=str(root))
    assert m2 is not None and (m2.industry_name, m2.name_src) == ("基础化工", "SW2021")
    m3 = reader.read_industry_pit("000002.SZ", "20100630", root=str(root))
    assert m3 is not None and (m3.industry_name, m3.name_src) == ("石油石化", "SW2021")


# ============================================================
# IND9：fixture fail-loud
# ============================================================
def test_ind9_fail_loud(tmp_path):
    # 缺 hist 文件
    r = tmp_path / "r1"
    _write_single(
        r, "index_classify", [_cls_row("801010.SI", "银行", src="SW2021")], CLS_SCHEMA
    )
    with pytest.raises(reader.IndustryDataError):
        reader.read_industry_pit("000001.SZ", "20200630", root=str(r))

    # 缺 classify 文件
    r = tmp_path / "r2"
    _write_valid_industry(r)
    (r / "index_classify" / "index_classify.parquet").unlink()
    with pytest.raises(reader.IndustryDataError):
        reader.read_industry_pit("000001.SZ", "20200630", root=str(r))

    # hist 缺列
    r = tmp_path / "r3"
    _write_valid_industry(r)
    _write_single(
        r,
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
        {k: v for k, v in HIST_SCHEMA.items() if k != "is_new"},
    )
    with pytest.raises(reader.IndustryDataError, match="is_new"):
        reader.read_industry_pit("000001.SZ", "20200630", root=str(r))

    # classify 缺列
    r = tmp_path / "r4"
    _write_valid_industry(r)
    _write_single(
        r,
        "index_classify",
        [{"index_code": "801010.SI", "industry_name": "银行", "src": "SW2021"}],
        {k: v for k, v in CLS_SCHEMA.items() if k != "level"},
    )
    with pytest.raises(reader.IndustryDataError, match="level"):
        reader.read_industry_pit("000001.SZ", "20200630", root=str(r))

    # 非法 in_date
    r = tmp_path / "r5"
    _write_valid_industry(r)
    _write_single(
        r,
        "index_member_hist",
        [_hist_row("801010.SI", "000001.SZ", "20200230", None, is_new="Y")],
        HIST_SCHEMA,
    )
    with pytest.raises(reader.IndustryDataError, match="in_date"):
        reader.read_industry_pit("000001.SZ", "20200630", root=str(r))

    # 非法 out_date
    r = tmp_path / "r6"
    _write_valid_industry(r)
    _write_single(
        r,
        "index_member_hist",
        [_hist_row("801010.SI", "000001.SZ", "20200102", "20201340", is_new="N")],
        HIST_SCHEMA,
    )
    with pytest.raises(reader.IndustryDataError, match="out_date"):
        reader.read_industry_pit("000001.SZ", "20200630", root=str(r))

    # 重复主键 (index_code, con_code, in_date)
    r = tmp_path / "r7"
    _write_valid_industry(r)
    _write_single(
        r,
        "index_member_hist",
        [
            _hist_row("801010.SI", "000001.SZ", "20200102", None, is_new="Y"),
            _hist_row("801010.SI", "000001.SZ", "20200102", None, is_new="Y"),
        ],
        HIST_SCHEMA,
    )
    with pytest.raises(reader.IndustryDataError, match="重复"):
        reader.read_industry_pit("000001.SZ", "20200630", root=str(r))

    # member 引用未分类 index_code
    r = tmp_path / "r8"
    _write_valid_industry(r)
    _write_single(
        r,
        "index_classify",
        [_cls_row("801020.SI", "银行", src="SW2021")],
        CLS_SCHEMA,
    )
    with pytest.raises(reader.IndustryDataError, match="未分类"):
        reader.read_industry_pit("000001.SZ", "20200630", root=str(r))

    # classify 同 (index_code, src) 双行
    r = tmp_path / "r9"
    _write_valid_industry(r)
    _write_single(
        r,
        "index_classify",
        [
            _cls_row("801010.SI", "银行", src="SW2021"),
            _cls_row("801010.SI", "银行", src="SW2021"),
        ],
        CLS_SCHEMA,
    )
    with pytest.raises(reader.IndustryDataError, match="重复"):
        reader.read_industry_pit("000001.SZ", "20200630", root=str(r))


# ============================================================
# IND10：物理约束
# ============================================================
def test_ind10_physical_constraints():
    repo = Path(__file__).resolve().parents[1]
    reader_src = (repo / "common" / "reader.py").read_text(encoding="utf-8")
    industry_src = (repo / "btf" / "btf" / "data" / "industry.py").read_text(encoding="utf-8")
    forbidden = "index_member" + "_all"
    assert forbidden not in reader_src
    assert forbidden not in industry_src
    assert config.INDUSTRY_PIT_LEVEL == "L1"
    assert config.INDUSTRY_PIT_SWITCH_DATE == "20211213"
    assert config.INDUSTRY_PIT_SW2014_OUT_MAX == "20211210"
