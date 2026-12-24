# -*- coding: utf-8 -*-
"""U3-E：`MarginLoader` + `StrategyContext.margin_history` 测试（REQ-20261223-05）。

- l1 离线（E-1～E-4）：`tmp_path` 夹具（pyarrow），不触主库、不触网；
- l2 真实只读（E-5，`@pytest.mark.l2` + skipif 主库不可用）：`margin_detail`
  15 分区 2012–2026；`000001.SZ @20261222` 锚点（rqye/rzye）；`510050.SH`
  （ETF）非空且与源 parquet 逐值 ≤1e-12；行数/最大日期动态对拍不硬编码。
"""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from btf.config.paths import MARKET_DATA_DIR
from btf.data.margin import (
    MARGIN_FIELDS,
    UNIT_FACTORS,
    MarginDataError,
    MarginLoader,
)
from btf.data.tables_meta import MARGIN, TABLES
from btf.domain.types import TradingDate
from btf.strategy.context import StrategyContext

SYM = "000001.SZ"
D1 = TradingDate.from_ymd("20250102")
D2 = TradingDate.from_ymd("20250103")
D_OUT = TradingDate.from_ymd("20250106")

ROOT = Path(MARKET_DATA_DIR)
requires_margin = pytest.mark.skipif(
    not (ROOT / "margin_detail").is_dir(),
    reason=f"主库不可用: {ROOT / 'margin_detail'}",
)

COLUMNS = ("ts_code", "trade_date", *MARGIN_FIELDS)


def _write_year(root: Path, year: int, rows: list[dict], columns=COLUMNS) -> None:
    folder = root / "margin_detail"
    folder.mkdir(parents=True, exist_ok=True)
    cols = list(columns)
    data = {c: [r.get(c) for r in rows] for c in cols}
    pq.write_table(pa.table(data), folder / f"{year}.parquet")


def _row(code, day, value=1.0, **overrides):
    base = {
        "ts_code": code,
        "trade_date": day,
        **{f: value for f in MARGIN_FIELDS},
    }
    base.update(overrides)
    return base


# ============================================================
# E-1：常量 / 表登记
# ============================================================
@pytest.mark.l1
def test_e1_constants_and_table_meta():
    assert MARGIN_FIELDS == (
        "rzye",
        "rqye",
        "rzmre",
        "rqyl",
        "rzche",
        "rqchl",
        "rqmcl",
        "rzrqye",
    )
    assert len(MARGIN_FIELDS) == 8
    assert UNIT_FACTORS == {c.field: c.factor for c in MARGIN.conversions}
    assert UNIT_FACTORS == {}  # 原值无换算
    assert MARGIN.name == "margin_detail"
    assert MARGIN.start == "20120104"
    assert len(TABLES) == 27
    assert "margin_detail" in TABLES


# ============================================================
# E-2：合成读取 / 切片 / 缺失
# ============================================================
@pytest.mark.l1
def test_e2_synthetic_read_slice_and_missing(tmp_path):
    _write_year(
        tmp_path,
        2025,
        [
            _row("000002.SZ", "20250102", value=9.9),  # 干扰行
            _row(
                SYM,
                "20250103",
                value=-3.0,
                **{f: -3.0 for f in MARGIN_FIELDS},
            ),
            _row(
                SYM,
                "20250102",
                value=0.0,
                **{"rqye": None, "rzye": 0.0},
            ),
        ],
    )
    loader = MarginLoader(root=tmp_path)
    dates, values = loader(SYM, "rqye")
    assert [d.to_ymd() for d in dates] == ["20250102", "20250103"]
    assert values == (None, -3.0)  # 缺值 None 保留行位；0/负不剔除；原值无换算
    # 白名单 8 字段均可读且原值
    for f in MARGIN_FIELDS:
        d, v = loader(SYM, f)
        assert [x.to_ymd() for x in d] == ["20250102", "20250103"]
        assert len(v) == 2
    _, rzy = loader(SYM, "rzye")
    assert rzy[0] == 0.0  # 0 不剔除
    # 无该 symbol 行 → ((), ())
    assert loader("510050.SH", "rqye") == ((), ())


# ============================================================
# E-3：fail-loud / 零 IO / 不 import
# ============================================================
@pytest.mark.l1
def test_e3_construction_zero_io_and_cache(tmp_path):
    _write_year(tmp_path, 2025, [_row(SYM, "20250102")])
    loader = MarginLoader(root=tmp_path)
    assert loader.load_count == 0
    assert loader._store is None
    loader(SYM, "rqye")
    assert loader.load_count == 1
    loader(SYM, "rqye")
    assert loader.load_count == 1
    # 换字段：每个字段独立缓存，二次同键零 IO
    loader(SYM, "rzye")
    assert loader.load_count == 2
    loader(SYM, "rzye")
    assert loader.load_count == 2


@pytest.mark.l1
def test_e3_field_whitelist_and_symbol_validation(tmp_path):
    loader = MarginLoader(root=tmp_path)
    for bad in ("close", "rqye__x", "", None):
        with pytest.raises(ValueError, match="白名单"):
            loader(SYM, bad)
    for bad_sym in ("", "   ", None, 123):
        with pytest.raises(ValueError):
            loader(bad_sym, "rqye")


@pytest.mark.l1
def test_e3_fail_loud_no_year_files(tmp_path):
    loader = MarginLoader(root=tmp_path)
    with pytest.raises(MarginDataError, match="无年文件"):
        loader(SYM, "rqye")


@pytest.mark.l1
def test_e3_fail_loud_missing_column(tmp_path):
    cols = tuple(c for c in COLUMNS if c != "rqye")
    _write_year(tmp_path, 2025, [_row(SYM, "20250102")], columns=cols)
    loader = MarginLoader(root=tmp_path)
    with pytest.raises(MarginDataError, match="rqye"):
        loader(SYM, "rqye")


@pytest.mark.l1
def test_e3_fail_loud_duplicate_trade_date(tmp_path):
    _write_year(
        tmp_path,
        2025,
        [_row(SYM, "20250102"), _row(SYM, "20250102", value=11.0)],
    )
    loader = MarginLoader(root=tmp_path)
    with pytest.raises(MarginDataError, match="重复"):
        loader(SYM, "rqye")


@pytest.mark.l1
def test_e3_fail_loud_invalid_trade_date(tmp_path):
    for bad_day in ("20251340", "2025010", "2025-01-02", "2025010a"):
        _write_year(tmp_path, 2025, [_row(SYM, bad_day)])
        loader = MarginLoader(root=tmp_path)
        with pytest.raises(MarginDataError, match="trade_date"):
            loader(SYM, "rqye")


@pytest.mark.l1
def test_e3_fail_loud_trade_date_year_mismatch(tmp_path):
    # 年文件 stem=2025，行日期却在 2024 → fail-loud（禁止跨文件错位）
    _write_year(tmp_path, 2025, [_row(SYM, "20240102")])
    loader = MarginLoader(root=tmp_path)
    with pytest.raises(MarginDataError, match="不一致"):
        loader(SYM, "rqye")


@pytest.mark.l1
def test_e3_fail_loud_empty_or_foreign_ts_code(tmp_path):
    table = pa.table(
        {
            "ts_code": [SYM, ""],
            "trade_date": ["20250102", "20250103"],
            "rqye": [1.0, 2.0],
        }
    )

    class _StubStore:
        def __init__(self, tbl):
            self.root = Path("stub")
            self.tbl = tbl

        def file_stems(self, table_name, *, years=None):
            assert table_name == "margin_detail"
            return ["2025"]

        def schema_names(self, table_name, *, year=None):
            return list(self.tbl.column_names)

        def read_year_where(self, table_name, year, columns, key_values):
            return self.tbl.select(list(columns))

    loader = MarginLoader(store=_StubStore(table))
    with pytest.raises(MarginDataError, match="ts_code"):
        loader(SYM, "rqye")


@pytest.mark.l1
def test_e3_predicate_pushdown_and_zero_schema_call(tmp_path):
    table = pa.table(
        {
            "ts_code": [SYM, "000002.SZ"],
            "trade_date": ["20250102", "20250102"],
            "rqye": [5.0, 9.0],
        }
    )

    class _StubStore:
        def __init__(self):
            self.root = Path("stub")
            self.calls = []
            self.schema_calls = 0

        def file_stems(self, table_name, *, years=None):
            assert table_name == "margin_detail"
            return ["2025"]

        def schema_names(self, table_name, *, year=None):
            self.schema_calls += 1
            return list(table.column_names)

        def read_year_where(self, table_name, year, columns, key_values):
            self.calls.append((table_name, year, tuple(columns), tuple(key_values)))
            mask = [c in key_values for c in table.column("ts_code").to_pylist()]
            return table.select(list(columns)).filter(pa.array(mask))

    store = _StubStore()
    loader = MarginLoader(store=store)
    dates, values = loader(SYM, "rqye")
    assert [d.to_ymd() for d in dates] == ["20250102"]
    assert values == (5.0,)
    assert store.calls == [("margin_detail", 2025, ("ts_code", "trade_date", "rqye"), (SYM,))]
    assert store.schema_calls == 0
    assert loader.load_count == 1


@pytest.mark.l1
def test_e3_source_no_pandas_scipy_or_direct_io():
    src = (Path(__file__).resolve().parents[2] / "btf" / "data" / "margin.py").read_text(
        encoding="utf-8"
    )
    for forbidden in ("pandas", "scipy", "pyarrow.parquet", "parquet_reader"):
        assert forbidden not in src, forbidden


# ============================================================
# E-4：ctx `margin_history` 守卫
# ============================================================
class _SeriesRecorder:
    def __init__(self, series=((), ())):
        self.series = series
        self.calls = []

    def __call__(self, symbol, field):
        self.calls.append((symbol, field))
        if field not in MARGIN_FIELDS:
            raise ValueError(f"margin 字段 {field!r} 不在白名单 {MARGIN_FIELDS}")
        return self.series


def _ctx(*, now, phase="close", start=D1, end=D2, loader=None):
    ctx = StrategyContext(
        now=lambda: now,
        portfolio=None,
        data={},
        states={},
        history_loader=lambda s: [],
        on_submit_target=lambda t: None,
        on_submit_order=lambda o: None,
        start=start,
        end=end,
        margin_loader=loader,
    )
    ctx._set_phase(phase)
    return ctx


@pytest.mark.l1
def test_e4_ctx_margin_history_guards_and_slicing():
    with pytest.raises(RuntimeError, match="margin_loader"):
        _ctx(now=D2, loader=None).margin_history(SYM, D2, 3)

    loader = _SeriesRecorder(((D1, D2), (1.0, None)))
    with pytest.raises(RuntimeError, match="前视封堵"):
        _ctx(now=D2, loader=loader).margin_history(SYM, D_OUT, 3)
    with pytest.raises(RuntimeError, match="前视封堵"):
        _ctx(now=D2, phase="open", loader=loader).margin_history(SYM, D2, 3)
    out = _ctx(now=D2, phase="close", loader=loader).margin_history(SYM, D2, 2)
    assert out == [(D1, 1.0), (D2, None)]
    assert _ctx(now=D2, loader=loader).margin_history(SYM, D2, 1) == [(D2, None)]
    # n_bars <= 0 → [] 且不触 loader
    loader2 = _SeriesRecorder(((D1,), (1.0,)))
    ctx2 = _ctx(now=D2, loader=loader2)
    assert ctx2.margin_history(SYM, D2, 0) == []
    assert ctx2.margin_history(SYM, D2, -2) == []
    assert loader2.calls == []
    # 默认 field="rqye"；显式 field 透传
    loader3 = _SeriesRecorder(((D1,), (1.5,)))
    ctx3 = _ctx(now=D2, loader=loader3)
    ctx3.margin_history(SYM, D2, 1)
    ctx3.margin_history(SYM, D2, 1, field="rzye")
    assert loader3.calls == [(SYM, "rqye"), (SYM, "rzye")]
    # 无该 symbol → []
    assert _ctx(now=D2, loader=_SeriesRecorder(((), ()))).margin_history("510050.SH", D2, 5) == []
    # 白名单校验（loader 层 ValueError）
    with pytest.raises(ValueError, match="白名单"):
        _ctx(now=D2, loader=loader).margin_history(SYM, D2, 1, field="close")
    # _guard_run_end：init 期 now=None，end > run.end 拒
    with pytest.raises(RuntimeError, match="超过回测区间终点"):
        _ctx(now=None, loader=loader).margin_history(SYM, D_OUT, 1)


# ============================================================
# E-5：真实只读 parity（l2 + skipif）
# ============================================================
def _direct_series(root: Path, symbol: str, field: str):
    rows = []
    folder = root / "margin_detail"
    for year in sorted(int(p.stem) for p in folder.glob("*.parquet")):
        table = pq.read_table(
            folder / f"{year}.parquet",
            columns=["ts_code", "trade_date", field],
            filters=[("ts_code", "in", [symbol])],
        )
        rows.extend(
            zip(
                table.column("trade_date").to_pylist(),
                table.column(field).to_pylist(),
                strict=True,
            )
        )
    rows.sort(key=lambda item: item[0])
    return rows


@pytest.mark.l2
@requires_margin
def test_e5_real_readonly_parity():
    folder = ROOT / "margin_detail"
    stems = sorted(p.stem for p in folder.glob("*.parquet"))
    assert stems == [str(y) for y in range(2012, 2027)]  # 15 分区 2012–2026
    loader = MarginLoader(root=ROOT)

    # 锚点：000001.SZ @20261222 rqye / rzye
    d_rq, v_rq = loader("000001.SZ", "rqye")
    m_rq = {d.to_ymd(): v for d, v in zip(d_rq, v_rq, strict=True)}
    assert m_rq["20261222"] == 229346009.0
    d_rz, v_rz = loader("000001.SZ", "rzye")
    m_rz = {d.to_ymd(): v for d, v in zip(d_rz, v_rz, strict=True)}
    assert m_rz["20261222"] == 4199992899.0

    # 动态对拍：全序列长度/最大日期与直接读 parquet 一致（不硬编码行数/最大日期）
    direct = _direct_series(ROOT, "000001.SZ", "rqye")
    assert len(d_rq) == len(direct)
    assert d_rq[-1].to_ymd() == max(day for day, _ in direct)
    for val, (_day, raw) in zip(v_rq, direct, strict=True):
        assert val == (None if raw is None else pytest.approx(raw, rel=1e-12))

    # ETF：510050.SH 非空且与源 parquet 逐值 ≤1e-12（缺失 None 保持）
    for field in ("rqye", "rzye"):
        d_etf, v_etf = loader("510050.SH", field)
        direct_etf = _direct_series(ROOT, "510050.SH", field)
        assert len(d_etf) > 0
        assert [d.to_ymd() for d in d_etf] == [day for day, _ in direct_etf]
        for val, (_, raw) in zip(v_etf, direct_etf, strict=True):
            if raw is None:
                assert val is None
            else:
                assert val == pytest.approx(raw, rel=1e-12)
