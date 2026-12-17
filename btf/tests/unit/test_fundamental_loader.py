# -*- coding: utf-8 -*-
"""L1：`FundamentalPitLoader`（REQ-20261216-01；财务 PIT 装载器）单元测试。

全离线：`tmp_path` 写 `metadata/trade_cal.parquet` 与 `income` / `fina_indicator`
年文件（pyarrow），不触主库、不触网。
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from btf.data.fundamentals_pit import (
    FUNDAMENTAL_FIELDS,
    KNOWN_NEGATIVE_LAG_EXCEPTIONS,
    FundamentalDataError,
    FundamentalPitLoader,
)
from btf.domain.types import TradingDate

pytestmark = [pytest.mark.l1]

INCOME_COLUMNS = (
    "ts_code",
    "ann_date",
    "end_date",
    "report_type",
    "update_flag",
    "revenue",
    "total_revenue",
)
FINA_COLUMNS = ("ts_code", "ann_date", "end_date", "roe_yearly", "roe")


def _bdays(start: date, end: date) -> list[str]:
    out: list[str] = []
    cur = start
    while cur <= end:
        if cur.weekday() < 5:
            out.append(cur.strftime("%Y%m%d"))
        cur += timedelta(days=1)
    return out


def _write_cal(root: Path, days: list[str] | None = None) -> None:
    days = days or _bdays(date(2012, 1, 1), date(2027, 12, 31))
    meta = root / "metadata"
    meta.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.table(
            {
                "exchange": ["SSE"] * len(days),
                "cal_date": days,
                "is_open": [1] * len(days),
            }
        ),
        meta / "trade_cal.parquet",
    )


def _write_year(root: Path, table: str, year: int, rows: list[dict], columns) -> None:
    folder = root / table
    folder.mkdir(parents=True, exist_ok=True)
    cols = list(columns)
    data = {c: [r.get(c) for r in rows] for c in cols}
    pq.write_table(pa.table(data), folder / f"{year}.parquet")


def _income(ts_code, ann_date, end_date, revenue, *, report_type="1", update_flag="0"):
    return {
        "ts_code": ts_code,
        "ann_date": ann_date,
        "end_date": end_date,
        "report_type": report_type,
        "update_flag": update_flag,
        "revenue": revenue,
        "total_revenue": None,
    }


def _fina(ts_code, ann_date, end_date, roe_yearly):
    return {
        "ts_code": ts_code,
        "ann_date": ann_date,
        "end_date": end_date,
        "roe_yearly": roe_yearly,
        "roe": None,
    }


def _ymd(s: str) -> TradingDate:
    return TradingDate.from_ymd(s)


# ─────────────────────────────────────────────────────────────
# 常量 / 构造零 IO / 缓存
# ─────────────────────────────────────────────────────────────
def test_constants_whitelist_and_neg_lag_rows():
    assert FUNDAMENTAL_FIELDS["revenue"] == "income"
    assert FUNDAMENTAL_FIELDS["roe_yearly"] == "fina_indicator"
    assert set(FUNDAMENTAL_FIELDS.values()) == {"income", "fina_indicator"}
    assert len(KNOWN_NEGATIVE_LAG_EXCEPTIONS) == 3


def test_construction_zero_io_and_cache_hits(tmp_path):
    root = tmp_path / "mkt"
    _write_cal(root)
    _write_year(
        root,
        "income",
        2025,
        [
            _income("000001.SZ", "20250820", "20250630", 100.0),
            _income("000002.SZ", "20250820", "20250630", 999.0),
        ],
        INCOME_COLUMNS,
    )
    loader = FundamentalPitLoader(root=root)
    assert loader.load_count == 0
    assert loader._store is None

    pts = loader("000001.SZ", ["revenue"], "20251231")
    assert len(pts) == 1
    p = pts[0]
    assert p.end_date == _ymd("20250630")
    assert p.available_at == "20250821"  # 严格晚于 ann_date 的下一 SSE 开市日
    assert p.values == {"revenue": 100.0}
    assert loader.load_count == 2  # trade_cal + 2025 年文件

    # 同 symbol 不同 end：原始缓存命中，load_count 不增长
    assert loader("000001.SZ", ["revenue"], "20260101") == pts
    assert loader("000001.SZ", ["revenue"], "20250820") == ()  # 当日 T+0 不可见
    assert loader.load_count == 2


def test_available_at_cross_weekend(tmp_path):
    root = tmp_path / "mkt"
    _write_cal(root)
    _write_year(
        root,
        "income",
        2025,
        [_income("000001.SZ", "20250606", "20250331", 10.0)],  # 周五公告
        INCOME_COLUMNS,
    )
    loader = FundamentalPitLoader(root=root)
    assert loader("000001.SZ", ["revenue"], "20250606") == ()
    pts = loader("000001.SZ", ["revenue"], "20250609")
    assert len(pts) == 1
    assert pts[0].available_at == "20250609"


def test_args_validation(tmp_path):
    loader = FundamentalPitLoader(root=tmp_path / "mkt")
    for bad_fields in ([], "revenue", ["not_a_field"], [1], None):
        with pytest.raises(ValueError):
            loader("000001.SZ", bad_fields, "20251231")
    with pytest.raises(ValueError, match="白名单"):
        loader("000001.SZ", ["not_a_field"], "20251231")
    for bad_sym in ("", "   ", None, 123):
        with pytest.raises(ValueError):
            loader(bad_sym, ["revenue"], "20251231")
    for bad_end in (None, "", "20250230", "2025-12-31", 20251231, "2025123"):
        with pytest.raises(ValueError):
            loader("000001.SZ", ["revenue"], bad_end)


# ─────────────────────────────────────────────────────────────
# fail-loud / 负滞后 / 坏行告警
# ─────────────────────────────────────────────────────────────
def test_fail_loud_no_year_files(tmp_path):
    root = tmp_path / "mkt"
    _write_cal(root)
    loader = FundamentalPitLoader(root=root)
    with pytest.raises(FundamentalDataError, match="无年文件"):
        loader("000001.SZ", ["revenue"], "20251231")


def test_fail_loud_trade_cal_missing(tmp_path):
    root = tmp_path / "mkt"
    _write_year(
        root,
        "income",
        2025,
        [_income("000001.SZ", "20250820", "20250630", 100.0)],
        INCOME_COLUMNS,
    )
    loader = FundamentalPitLoader(root=root)
    with pytest.raises(FundamentalDataError, match="trade_cal"):
        loader("000001.SZ", ["revenue"], "20251231")


def test_fail_loud_missing_column(tmp_path):
    root = tmp_path / "mkt"
    _write_cal(root)
    cols = tuple(c for c in INCOME_COLUMNS if c != "report_type")
    _write_year(root, "income", 2025, [_income("000001.SZ", "20250820", "20250630", 100.0)], cols)
    loader = FundamentalPitLoader(root=root)
    with pytest.raises(FundamentalDataError, match="缺列"):
        loader("000001.SZ", ["revenue"], "20251231")


def test_fail_loud_fina_duplicate_key(tmp_path):
    root = tmp_path / "mkt"
    _write_cal(root)
    _write_year(
        root,
        "fina_indicator",
        2025,
        [
            _fina("000001.SZ", "20250320", "20241231", 8.0),
            _fina("000001.SZ", "20250325", "20241231", 8.1),
        ],
        FINA_COLUMNS,
    )
    loader = FundamentalPitLoader(root=root)
    with pytest.raises(FundamentalDataError, match="重复"):
        loader("000001.SZ", ["roe_yearly"], "20251231")


def test_fail_loud_fina_duplicate_key_wider_rowset(tmp_path):
    """OBS-20261217-03 / REQ-20261217-02：重复键检查覆盖全部合法 end_date 原始行。

    旧实现先跳过「ann_date 非法」行再查重 ⇒ 该重复被坏行掩盖；新口径与
    common.reader 对齐，直接 fail-loud。
    """
    root = tmp_path / "mkt"
    _write_cal(root)
    _write_year(
        root,
        "fina_indicator",
        2025,
        [
            _fina("000001.SZ", "20250320", "20241231", 8.0),
            _fina("000001.SZ", None, "20241231", 8.1),
        ],
        FINA_COLUMNS,
    )
    loader = FundamentalPitLoader(root=root)
    with pytest.raises(FundamentalDataError, match="重复"):
        loader("000001.SZ", ["roe_yearly"], "20251231")


def test_fail_loud_unregistered_negative_lag(tmp_path):
    root = tmp_path / "mkt"
    _write_cal(root)
    _write_year(
        root,
        "income",
        2025,
        [_income("000001.SZ", "20250101", "20250630", 100.0)],
        INCOME_COLUMNS,
    )
    loader = FundamentalPitLoader(root=root)
    with pytest.raises(FundamentalDataError, match="负滞后"):
        loader("000001.SZ", ["revenue"], "20251231")


def test_registered_negative_lag_excluded_silently(tmp_path):
    root = tmp_path / "mkt"
    _write_cal(root)
    _write_year(
        root,
        "income",
        2012,
        [
            _income("920185.BJ", "20120119", "20120930", 558529700.0, update_flag="0"),
            _income("920185.BJ", "20121219", "20120930", 558529700.0, update_flag="1"),
        ],
        INCOME_COLUMNS,
    )
    loader = FundamentalPitLoader(root=root)
    pts = loader("920185.BJ", ["revenue"], "20231231")
    assert len(pts) == 1
    assert pts[0].end_date == _ymd("20120930")
    assert pts[0].available_at == "20121220"  # 取正常行 ann_date=20121219 的下一开市日
    assert pts[0].values["revenue"] == pytest.approx(558529700.0)


def test_bad_rows_warn_and_excluded(tmp_path, capsys):
    root = tmp_path / "mkt"
    _write_cal(root)
    _write_year(
        root,
        "income",
        2025,
        [
            _income("000001.SZ", None, "20250630", 1.0),
            _income("000001.SZ", "20250820", "20250230", 2.0),
            _income("000001.SZ", "20250820", "20250630", 100.0),
        ],
        INCOME_COLUMNS,
    )
    loader = FundamentalPitLoader(root=root)
    pts = loader("000001.SZ", ["revenue"], "20251231")
    err = capsys.readouterr().err
    assert "[btf.fundamentals_pit]" in err
    assert "2 行" in err
    assert len(pts) == 1
    assert pts[0].values["revenue"] == 100.0


# ─────────────────────────────────────────────────────────────
# income 版本 as-of 演化 / report_type / update_flag
# ─────────────────────────────────────────────────────────────
def test_income_version_as_of_evolution(tmp_path):
    root = tmp_path / "mkt"
    _write_cal(root)
    _write_year(
        root,
        "income",
        2025,
        [
            _income("000001.SZ", "20250315", "20241231", 100.0, update_flag="0"),
            _income("000001.SZ", "20250801", "20241231", 110.0, update_flag="1"),
            _income("000001.SZ", "20250901", "20241231", 999.0, report_type="2"),
            _income("000001.SZ", "20241025", "20240930", 50.0, update_flag="9"),
            _income("000001.SZ", "20241025", "20240930", 60.0, update_flag="10"),
        ],
        INCOME_COLUMNS,
    )
    loader = FundamentalPitLoader(root=root)
    # 旧版可见、新版不可见 → 用旧版
    pts = loader("000001.SZ", ["revenue"], "20250320")
    m = {p.end_date.to_ymd(): p for p in pts}
    assert m["20241231"].available_at == "20250317"  # 2025-03-15(六) → 03-17(一)
    assert m["20241231"].values["revenue"] == 100.0
    # 新版可见 → 用新版（report_type='2' 永不参与）
    pts2 = loader("000001.SZ", ["revenue"], "20250805")
    m2 = {p.end_date.to_ymd(): p for p in pts2}
    assert m2["20241231"].available_at == "20250804"
    assert m2["20241231"].values["revenue"] == 110.0
    # 同公告日 update_flag 取数值大者（10 > 9，非字典序）
    pts3 = loader("000001.SZ", ["revenue"], "20241101")
    m3 = {p.end_date.to_ymd(): p for p in pts3}
    assert m3["20240930"].values["revenue"] == 60.0


def test_missing_value_none_preserved(tmp_path):
    root = tmp_path / "mkt"
    _write_cal(root)
    row = _income("000001.SZ", "20250820", "20250630", None)
    row["total_revenue"] = 5.0
    _write_year(root, "income", 2025, [row], INCOME_COLUMNS)
    loader = FundamentalPitLoader(root=root)
    pts = loader("000001.SZ", ["revenue", "total_revenue"], "20251231")
    assert len(pts) == 1
    assert pts[0].values == {"revenue": None, "total_revenue": 5.0}


def test_cross_table_merge_available_at_max(tmp_path):
    root = tmp_path / "mkt"
    _write_cal(root)
    _write_year(
        root,
        "income",
        2025,
        [
            _income("000001.SZ", "20250315", "20241231", 100.0),
            _income("000001.SZ", "20250425", "20250331", 30.0),
        ],
        INCOME_COLUMNS,
    )
    _write_year(
        root,
        "fina_indicator",
        2025,
        [_fina("000001.SZ", "20250320", "20241231", 8.15)],
        FINA_COLUMNS,
    )
    loader = FundamentalPitLoader(root=root)
    pts = loader("000001.SZ", ["roe_yearly", "revenue"], "20260101")
    assert [p.end_date.to_ymd() for p in pts] == ["20241231", "20250331"]
    p0, p1 = pts
    assert p0.available_at == "20250321"  # max(income 03-17, fina 03-21)
    assert p0.values == {"roe_yearly": 8.15, "revenue": 100.0}
    assert p1.available_at == "20250428"  # 2025-04-25(五) → 04-28(一)
    assert p1.values == {"roe_yearly": None, "revenue": 30.0}
    assert loader.load_count == 3  # trade_cal + income 2025 + fina 2025
