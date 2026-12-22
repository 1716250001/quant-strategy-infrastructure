# -*- coding: utf-8 -*-
"""REQ-20261222-01 W2：`TopListLoader` + `StrategyContext.top_list_history` 测试。

- l1 离线（U6）：`tmp_path` 夹具（pyarrow），不触主库、不触网；
- l2 真实只读（U5，`@pytest.mark.l2` + skipif 主库不可用）：2010/2020/2025 抽样
  与直接读 parquet 按 `(ts_code, trade_date)` 求和逐位一致；含重复键日
  2010-01-05 `200596.SZ`、2025-01-02 `000759.SZ`；含 `net_amount` null 组→None
  保留行位（2019 `200018.SZ` 全 null 组、2020 `300313.SZ` 部分 null 组）。
"""

from __future__ import annotations

import math
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from btf.config.paths import MARKET_DATA_DIR
from btf.data.tables_meta import TABLES, TOP_LIST, Layout
from btf.data.top_list import TOP_LIST_FIELDS, TopListDataError, TopListLoader
from btf.domain.types import TradingDate
from btf.strategy.context import StrategyContext

SYM = "000001.SZ"
D1 = TradingDate.from_ymd("20150105")
D2 = TradingDate.from_ymd("20150106")
D3 = TradingDate.from_ymd("20150107")
D5 = TradingDate.from_ymd("20150109")
D_OUT = TradingDate.from_ymd("20150112")

ROOT = Path(MARKET_DATA_DIR)
requires_top_list = pytest.mark.skipif(
    not (ROOT / "top_list").is_dir(),
    reason=f"主库不可用: {ROOT / 'top_list'}",
)

COLUMNS = ("ts_code", "trade_date", *TOP_LIST_FIELDS)


def _write_year(root: Path, year: int, rows: list[dict], columns=COLUMNS) -> None:
    folder = root / "top_list"
    folder.mkdir(parents=True, exist_ok=True)
    cols = list(columns)
    data = {c: [r.get(c) for r in rows] for c in cols}
    pq.write_table(pa.table(data), folder / f"{year}.parquet")


def _row(
    code,
    day,
    net_amount=1.0,
    l_buy=10.0,
    l_sell=9.0,
    l_amount=19.0,
    amount=100.0,
    **overrides,
):
    base = {
        "ts_code": code,
        "trade_date": day,
        "net_amount": net_amount,
        "l_buy": l_buy,
        "l_sell": l_sell,
        "l_amount": l_amount,
        "amount": amount,
    }
    base.update(overrides)
    return base


# ============================================================
# l1 离线（U6）
# ============================================================
@pytest.mark.l1
def test_constants_and_table_registration():
    assert TOP_LIST_FIELDS == ("net_amount", "l_buy", "l_sell", "l_amount", "amount")
    meta = TABLES["top_list"]
    assert meta is TOP_LIST
    assert meta.layout is Layout.BY_YEAR
    assert meta.date_col == "trade_date"
    assert meta.start == "20080102"
    assert meta.pk == ("ts_code", "trade_date")


@pytest.mark.l1
def test_aggregation_duplicate_reason_rows_and_null_groups(tmp_path):
    """同 (ts_code,trade_date) 多 reason 多行求和；全 null 组→None 保留行位。"""
    _write_year(
        tmp_path,
        2025,
        [
            _row("000002.SZ", "20250102", net_amount=77.0),  # 干扰行
            _row(SYM, "20250103", net_amount=2.5),  # 乱序写入
            _row(SYM, "20250102", net_amount=10.0),
            _row(SYM, "20250102", net_amount=2.5),  # 重复键：求和 12.5
            _row(SYM, "20250106", net_amount=1.0),
            _row(SYM, "20250106", net_amount=None),  # 部分 null：跳过求和 → 1.0
            _row(SYM, "20250107", net_amount=None),
            _row(SYM, "20250107", net_amount=None),  # 全 null 组：None 保留行位
        ],
    )
    loader = TopListLoader(root=tmp_path)
    dates, values = loader(SYM, "net_amount")
    assert [d.to_ymd() for d in dates] == ["20250102", "20250103", "20250106", "20250107"]
    assert values == (12.5, 2.5, 1.0, None)
    # 重复键不 fail-loud（求和）
    assert loader(SYM, "l_buy") == (
        dates,
        (20.0, 10.0, 20.0, 20.0),
    )


@pytest.mark.l1
def test_zero_negative_and_nonfinite_values(tmp_path):
    _write_year(
        tmp_path,
        2025,
        [
            _row(SYM, "20250102", net_amount=0.0),
            _row(SYM, "20250103", net_amount=-3.5),
            _row(SYM, "20250106", net_amount=float("nan")),
            _row(SYM, "20250107", net_amount=float("inf")),
        ],
    )
    loader = TopListLoader(root=tmp_path)
    dates, values = loader(SYM, "net_amount")
    assert [d.to_ymd() for d in dates] == ["20250102", "20250103", "20250106", "20250107"]
    assert values == (0.0, -3.5, None, None)  # 0/负值不剔除；非有限按 None


@pytest.mark.l1
def test_construction_zero_io_and_cache_hits(tmp_path):
    _write_year(tmp_path, 2024, [_row(SYM, "20240102", net_amount=1.0)])
    _write_year(tmp_path, 2025, [_row(SYM, "20250102", net_amount=2.0)])
    loader = TopListLoader(root=tmp_path)
    assert loader.load_count == 0
    assert loader._store is None
    dates, values = loader(SYM, "net_amount")
    assert [d.to_ymd() for d in dates] == ["20240102", "20250102"]
    assert values == (1.0, 2.0)
    assert loader.load_count == 2
    assert loader(SYM, "net_amount") == (dates, values)
    assert loader.load_count == 2  # 二次调用零 IO
    assert loader._store is not None


@pytest.mark.l1
def test_field_whitelist_and_symbol_validation(tmp_path):
    loader = TopListLoader(root=tmp_path)
    for bad in ("close", "net_rate", "amount_rate", "reason", "", None):
        with pytest.raises(ValueError, match="白名单"):
            loader(SYM, bad)
    for bad_sym in ("", "   ", None, 123):
        with pytest.raises(ValueError):
            loader(bad_sym, "net_amount")


@pytest.mark.l1
def test_fail_loud_no_year_files(tmp_path):
    loader = TopListLoader(root=tmp_path)
    with pytest.raises(TopListDataError, match="无年文件"):
        loader(SYM, "net_amount")


@pytest.mark.l1
def test_fail_loud_missing_column(tmp_path):
    cols = tuple(c for c in COLUMNS if c != "net_amount")
    _write_year(tmp_path, 2025, [_row(SYM, "20250102")], columns=cols)
    loader = TopListLoader(root=tmp_path)
    with pytest.raises(TopListDataError, match="net_amount"):
        loader(SYM, "net_amount")


@pytest.mark.l1
def test_fail_loud_invalid_date_and_year_mismatch(tmp_path):
    root1 = tmp_path / "bad_date"
    _write_year(root1, 2025, [_row(SYM, "20251340")])
    with pytest.raises(TopListDataError, match="trade_date"):
        TopListLoader(root=root1)(SYM, "net_amount")

    root2 = tmp_path / "year_mismatch"
    _write_year(root2, 2025, [_row(SYM, "20240102")])
    with pytest.raises(TopListDataError, match="trade_date"):
        TopListLoader(root=root2)(SYM, "net_amount")


@pytest.mark.l1
def test_fail_loud_empty_or_other_ts_code_via_stub():
    table = pa.table(
        {
            "ts_code": ["000002.SZ"],
            "trade_date": ["20250102"],
            "net_amount": [1.0],
        }
    )

    class _StubStore:
        def __init__(self):
            self.root = Path("stub")
            self.calls = []
            self.schema_calls = 0

        def file_stems(self, table_name, *, years=None):
            assert table_name == "top_list"
            return ["2025"]

        def schema_names(self, table_name, *, year=None):
            self.schema_calls += 1
            return list(table.column_names)

        def read_year_where(self, table_name, year, columns, key_values):
            self.calls.append((table_name, year, tuple(columns), tuple(key_values)))
            return table.select(list(columns))

    store = _StubStore()
    loader = TopListLoader(store=store)
    with pytest.raises(TopListDataError, match="ts_code"):
        loader(SYM, "net_amount")
    assert store.calls == [("top_list", 2025, ("ts_code", "trade_date", "net_amount"), (SYM,))]
    assert store.schema_calls == 0  # 正常路径不前置 schema_names

    # 空 ts_code 同样 fail-loud
    empty_table = pa.table({"ts_code": ["  "], "trade_date": ["20250102"], "net_amount": [1.0]})

    class _EmptyStore(_StubStore):
        def read_year_where(self, table_name, year, columns, key_values):
            return empty_table.select(list(columns))

    with pytest.raises(TopListDataError, match="ts_code"):
        TopListLoader(store=_EmptyStore())(SYM, "net_amount")


class _SeriesRecorder:
    def __init__(self, series=((), ())):
        self.series = series
        self.calls = []

    def __call__(self, symbol, field):
        self.calls.append((symbol, field))
        return self.series


def _ctx(*, now, phase="close", start=D1, end=D5, loader=None):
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
        top_list_loader=loader,
    )
    ctx._set_phase(phase)
    return ctx


@pytest.mark.l1
def test_ctx_guards_order_and_slicing():
    # 未注入 → fail-loud
    with pytest.raises(RuntimeError, match="top_list_loader"):
        _ctx(now=D2, loader=None).top_list_history(SYM, D2, 3)

    loader = _SeriesRecorder(((D1, D2, D3), (1.0, None, 3.0)))
    # _guard_end：end > now 任何阶段拒；on_open 且 end==now 拒；on_close 可
    with pytest.raises(RuntimeError, match="前视封堵"):
        _ctx(now=D2, loader=loader).top_list_history(SYM, D3, 3)
    with pytest.raises(RuntimeError, match="前视封堵"):
        _ctx(now=D2, phase="open", loader=loader).top_list_history(SYM, D2, 3)
    out = _ctx(now=D2, phase="close", loader=loader).top_list_history(SYM, D2, 3)
    assert out == [(D1, 1.0), (D2, None)]
    # 缺值 (date, None) 保留行位；n_bars 截断最近 n 条
    assert _ctx(now=D3, loader=loader).top_list_history(SYM, D3, 1) == [(D3, 3.0)]
    assert _ctx(now=D3, loader=loader).top_list_history(SYM, D3, 2) == [(D2, None), (D3, 3.0)]

    # _guard_run_end：init 期 now=None，end > run.end 一律拒
    with pytest.raises(RuntimeError, match="超过回测区间终点"):
        _ctx(now=None, loader=loader).top_list_history(SYM, D_OUT, 3)
    assert _ctx(now=None, loader=loader).top_list_history(SYM, D5, 3) == [
        (D1, 1.0),
        (D2, None),
        (D3, 3.0),
    ]

    # n_bars <= 0 → [] 且不触 loader
    loader2 = _SeriesRecorder(((D1,), (1.0,)))
    ctx = _ctx(now=D2, loader=loader2)
    assert ctx.top_list_history(SYM, D2, 0) == []
    assert ctx.top_list_history(SYM, D2, -1) == []
    assert loader2.calls == []

    # 默认 field="net_amount"；显式 field 透传；无上榜 → []
    loader3 = _SeriesRecorder(((D1,), (1.5,)))
    ctx3 = _ctx(now=D2, loader=loader3)
    ctx3.top_list_history(SYM, D2, 1)
    ctx3.top_list_history(SYM, D2, 1, field="l_buy")
    assert loader3.calls == [(SYM, "net_amount"), (SYM, "l_buy")]
    assert _ctx(now=D2, loader=_SeriesRecorder(((), ()))).top_list_history("510300.SH", D2, 5) == []

    # 白名单校验（loader 层 ValueError）
    with pytest.raises(ValueError, match="白名单"):
        _ctx(now=D2, loader=TopListLoader(root=Path("unused"))).top_list_history(
            SYM, D2, 3, field="close"
        )


# ============================================================
# l2 真实只读（U5）
# ============================================================
def _expected_from_parquet(root: Path, year: int, symbol: str, field: str):
    table = pq.read_table(
        root / "top_list" / f"{year}.parquet",
        columns=["ts_code", "trade_date", field],
        filters=[("ts_code", "in", [symbol])],
    )
    grouped: dict[str, list] = {}
    for code, day, value in zip(
        table.column("ts_code").to_pylist(),
        table.column("trade_date").to_pylist(),
        table.column(field).to_pylist(),
        strict=True,
    ):
        if str(code).strip() != symbol:
            continue
        d = str(day).strip()
        v = None if value is None else float(value)
        if v is not None and not math.isfinite(v):
            v = None
        slot = grouped.get(d)
        if slot is None:
            grouped[d] = [v, v is not None]
        elif v is not None:
            slot[0] = v if slot[0] is None else slot[0] + v
            slot[1] = True
    return [(d, grouped[d][0] if grouped[d][1] else None) for d in sorted(grouped)]


def _assert_series_close(got, exp):
    assert [d for d, _ in got] == [d for d, _ in exp]
    for (_, gv), (_, ev) in zip(got, exp, strict=True):
        if ev is None:
            assert gv is None
        else:
            assert gv == pytest.approx(ev, rel=1e-12, abs=1e-9)


@pytest.mark.l2
@requires_top_list
def test_u5_real_aggregation_parity_2010_2020_2025():
    loader = TopListLoader(root=ROOT)
    # 2010：重复键日 2010-01-05 200596.SZ（2 行 net 6,251,334.89 + 21,982,531.74）
    d10, v10 = loader("200596.SZ", "net_amount")
    got10 = [
        (d.to_ymd(), v) for d, v in zip(d10, v10, strict=True) if d.to_ymd().startswith("2010")
    ]
    _assert_series_close(got10, _expected_from_parquet(ROOT, 2010, "200596.SZ", "net_amount"))
    assert dict(got10)["20100105"] == pytest.approx(6251334.89 + 21982531.74, rel=1e-12)
    # l_buy 同步抽样（同重复键日两行求和）
    d10b, v10b = loader("200596.SZ", "l_buy")
    got10b = [
        (d.to_ymd(), v) for d, v in zip(d10b, v10b, strict=True) if d.to_ymd().startswith("2010")
    ]
    _assert_series_close(got10b, _expected_from_parquet(ROOT, 2010, "200596.SZ", "l_buy"))
    assert dict(got10b)["20100105"] == pytest.approx(9889957.23 + 32762465.04, rel=1e-12)

    # 2020：部分 null 组 300313.SZ @20200827（7 行含 1 行 null → 跳过求和）
    d20, v20 = loader("300313.SZ", "net_amount")
    got20 = [
        (d.to_ymd(), v) for d, v in zip(d20, v20, strict=True) if d.to_ymd().startswith("2020")
    ]
    _assert_series_close(got20, _expected_from_parquet(ROOT, 2020, "300313.SZ", "net_amount"))
    assert dict(got20)["20200827"] is not None

    # 2025：重复键日 2025-01-02 000759.SZ（2 行 net -47,286,703.45 + -151,510,561.23）
    d25, v25 = loader("000759.SZ", "net_amount")
    got25 = [
        (d.to_ymd(), v) for d, v in zip(d25, v25, strict=True) if d.to_ymd().startswith("2025")
    ]
    _assert_series_close(got25, _expected_from_parquet(ROOT, 2025, "000759.SZ", "net_amount"))
    assert dict(got25)["20250102"] == pytest.approx(-47286703.45 + -151510561.23, rel=1e-12)

    # 2019：全 null 组 200018.SZ @20191125/@20191126 → None 保留行位
    d19, v19 = loader("200018.SZ", "net_amount")
    m19 = {d.to_ymd(): v for d, v in zip(d19, v19, strict=True)}
    assert "20191125" in m19 and m19["20191125"] is None
    assert "20191126" in m19 and m19["20191126"] is None
    got19 = [
        (d.to_ymd(), v) for d, v in zip(d19, v19, strict=True) if d.to_ymd().startswith("2019")
    ]
    _assert_series_close(got19, _expected_from_parquet(ROOT, 2019, "200018.SZ", "net_amount"))
