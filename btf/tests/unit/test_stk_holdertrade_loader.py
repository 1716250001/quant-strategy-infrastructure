# -*- coding: utf-8 -*-
"""REQ-20261222-01 W3：`StkHoldertradeLoader` + `StrategyContext.holder_trade_events` 测试。

- l1 离线（U8）：`tmp_path` 夹具（pyarrow），不触主库、不触网；
- l2 真实只读（U7，`@pytest.mark.l2` + skipif 主库不可用）：2015/2020/2022/2025
  事件多行 parity（含 300999.SZ @20220609 438 行、2020 300575.SZ @20200411 84 行、
  2015 600794.SH @20150312 50 行）；`change_ratio`/`total_share` null→None；
  原始值不内置 fallback；`available_at = ann_date + 1 SSE 交易日`；
  `holder_type='G'` + `in_de='IN'` 过滤（2025 年全表 639 行）。
"""

from __future__ import annotations

import bisect
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from btf.config.paths import MARKET_DATA_DIR
from btf.data.stk_holdertrade import (
    HOLDER_TRADE_COLUMNS,
    HOLDER_TRADE_VALUE_FIELDS,
    HOLDER_TYPES,
    IN_DE_VALUES,
    HolderTradeEvent,
    StkHoldertradeDataError,
    StkHoldertradeLoader,
)
from btf.data.tables_meta import STK_HOLDERTRADE, TABLES, Layout
from btf.domain.types import TradingDate
from btf.strategy.context import StrategyContext

SYM = "000001.SZ"
D1 = TradingDate.from_ymd("20150105")
D2 = TradingDate.from_ymd("20150106")
D3 = TradingDate.from_ymd("20150107")
D5 = TradingDate.from_ymd("20150109")
D_OUT = TradingDate.from_ymd("20150112")

ROOT = Path(MARKET_DATA_DIR)
requires_holder = pytest.mark.skipif(
    not (ROOT / "stk_holdertrade").is_dir()
    or not (ROOT / "metadata" / "trade_cal.parquet").is_file(),
    reason=f"主库不可用: {ROOT / 'stk_holdertrade'}",
)

COLUMNS = ("ts_code", "ann_date", *HOLDER_TRADE_COLUMNS)


def _write_trade_cal(root: Path, days: list[str], *, exchange: str = "SSE") -> None:
    folder = root / "metadata"
    folder.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.table(
            {
                "exchange": [exchange] * len(days),
                "cal_date": list(days),
                "is_open": [1] * len(days),
            }
        ),
        folder / "trade_cal.parquet",
    )


def _write_year(root: Path, year: int, rows: list[dict], columns=COLUMNS) -> None:
    folder = root / "stk_holdertrade"
    folder.mkdir(parents=True, exist_ok=True)
    cols = list(columns)
    data = {c: [r.get(c) for r in rows] for c in cols}
    pq.write_table(pa.table(data), folder / f"{year}.parquet")


def _row(
    code,
    ann_date,
    holder_name="张三",
    holder_type="G",
    in_de="IN",
    change_vol=100.0,
    change_ratio=0.1,
    after_share=1000.0,
    after_ratio=1.0,
    avg_price=10.0,
    total_share=10000.0,
    **overrides,
):
    base = {
        "ts_code": code,
        "ann_date": ann_date,
        "holder_name": holder_name,
        "holder_type": holder_type,
        "in_de": in_de,
        "change_vol": change_vol,
        "change_ratio": change_ratio,
        "after_share": after_share,
        "after_ratio": after_ratio,
        "avg_price": avg_price,
        "total_share": total_share,
    }
    base.update(overrides)
    return base


# ============================================================
# l1 离线（U8）
# ============================================================
@pytest.mark.l1
def test_constants_and_table_registration():
    assert HOLDER_TYPES == ("C", "G", "P")
    assert IN_DE_VALUES == ("IN", "DE")
    assert HOLDER_TRADE_VALUE_FIELDS == (
        "change_vol",
        "change_ratio",
        "after_share",
        "after_ratio",
        "avg_price",
        "total_share",
    )
    assert HOLDER_TRADE_COLUMNS == (
        "holder_name",
        "holder_type",
        "in_de",
        *HOLDER_TRADE_VALUE_FIELDS,
    )
    meta = TABLES["stk_holdertrade"]
    assert meta is STK_HOLDERTRADE
    assert meta.layout is Layout.BY_YEAR
    assert meta.date_col == "ann_date"
    assert meta.start == "19940810"
    assert meta.pk == ("ts_code", "ann_date")


@pytest.mark.l1
def test_multirow_pit_filter_and_raw_values(tmp_path):
    _write_trade_cal(tmp_path, ["20250102", "20250103", "20250106", "20250107"])
    _write_year(
        tmp_path,
        2025,
        [
            _row("000002.SZ", "20250102", change_vol=999.0),  # 干扰行
            _row(
                SYM,
                "20250102",
                holder_name="甲",
                holder_type="G",
                in_de="IN",
                change_vol=100.0,
                change_ratio=0.0002,
                after_share=1000.0,
                after_ratio=1.0,
                avg_price=None,
                total_share=500000.0,
            ),
            _row(
                SYM,
                "20250102",
                holder_name="乙",
                holder_type="P",
                in_de="DE",
                change_vol=300.0,
                change_ratio=None,
                after_share=None,
                after_ratio=None,
                avg_price=11.5,
                total_share=0.0,
            ),  # 同 (ts_code,ann_date) 第 2 行：事件多行不聚合
            _row(SYM, "20250103", holder_name="  ", holder_type="C", in_de="IN"),
        ],
    )
    loader = StkHoldertradeLoader(root=tmp_path)
    assert loader.load_count == 0
    assert loader._open_days is None
    assert loader._store is None

    events = loader(SYM)
    assert len(events) == 3
    # PIT：ann_date 下一 SSE 交易日；稳定排序 (available_at, ann_date)
    assert [e.ann_date.to_ymd() for e in events] == ["20250102", "20250102", "20250103"]
    assert [e.available_at for e in events] == ["20250103", "20250103", "20250106"]
    assert [e.holder_name for e in events] == ["甲", "乙", None]
    assert [e.holder_type for e in events] == ["G", "P", "C"]
    assert [e.in_de for e in events] == ["IN", "DE", "IN"]
    # 原始值纪律：change_ratio=0.0002 原值（无 fallback）；缺值 None 保留行位；0 保留
    assert events[0].change_ratio == 0.0002
    assert events[0].avg_price is None
    assert events[0].total_share == 500000.0
    assert events[1].change_ratio is None
    assert events[1].total_share == 0.0
    # load_count：trade_cal 1 + 2025 年文件 1
    assert loader.load_count == 2
    assert loader(SYM) == events
    assert loader.load_count == 2  # 同键二次调用零 IO

    # 过滤：holder_type / in_de（None=不过滤）
    g_only = loader(SYM, holder_type="G")
    assert [(e.holder_name, e.holder_type) for e in g_only] == [("甲", "G")]
    de_only = loader(SYM, in_de="DE")
    assert [(e.holder_name, e.in_de) for e in de_only] == [("乙", "DE")]
    assert loader(SYM, holder_type="G", in_de="DE") == ()
    assert loader("510300.SH") == ()


@pytest.mark.l1
def test_validation_value_errors(tmp_path):
    loader = StkHoldertradeLoader(root=tmp_path)
    for bad_sym in ("", "   ", None, 123):
        with pytest.raises(ValueError):
            loader(bad_sym)
    with pytest.raises(ValueError, match="holder_type"):
        loader(SYM, holder_type="X")
    with pytest.raises(ValueError, match="in_de"):
        loader(SYM, in_de="BUY")


@pytest.mark.l1
def test_fail_loud_trade_cal_missing_or_bad(tmp_path):
    # 缺 trade_cal 文件
    with pytest.raises(StkHoldertradeDataError, match="trade_cal"):
        StkHoldertradeLoader(root=tmp_path / "no_cal")(SYM)

    # trade_cal 缺列
    root2 = tmp_path / "bad_cols"
    folder = root2 / "metadata"
    folder.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.table({"exchange": ["SSE"], "cal_date": ["20250102"]}), folder / "trade_cal.parquet"
    )
    with pytest.raises(StkHoldertradeDataError, match="缺列"):
        StkHoldertradeLoader(root=root2)(SYM)

    # trade_cal 无 SSE 开市日
    root3 = tmp_path / "no_sse"
    _write_trade_cal(root3, ["20250102"], exchange="SZSE")
    with pytest.raises(StkHoldertradeDataError, match="无 SSE 开市日"):
        StkHoldertradeLoader(root=root3)(SYM)


@pytest.mark.l1
def test_fail_loud_no_year_files(tmp_path):
    _write_trade_cal(tmp_path, ["20250102", "20250103"])
    with pytest.raises(StkHoldertradeDataError, match="无年文件"):
        StkHoldertradeLoader(root=tmp_path)(SYM)


@pytest.mark.l1
def test_fail_loud_missing_column(tmp_path):
    _write_trade_cal(tmp_path, ["20250102", "20250103"])
    cols = tuple(c for c in COLUMNS if c != "change_ratio")
    _write_year(tmp_path, 2025, [_row(SYM, "20250102")], columns=cols)
    with pytest.raises(StkHoldertradeDataError, match="change_ratio"):
        StkHoldertradeLoader(root=tmp_path)(SYM)


@pytest.mark.l1
def test_fail_loud_invalid_enum_date_and_no_next_open_day(tmp_path):
    days = ["20250102", "20250103", "20250106"]

    root1 = tmp_path / "bad_ht"
    _write_trade_cal(root1, days)
    _write_year(root1, 2025, [_row(SYM, "20250102", holder_type="X")])
    with pytest.raises(StkHoldertradeDataError, match="holder_type"):
        StkHoldertradeLoader(root=root1)(SYM)

    root2 = tmp_path / "bad_in_de"
    _write_trade_cal(root2, days)
    _write_year(root2, 2025, [_row(SYM, "20250102", in_de="XX")])
    with pytest.raises(StkHoldertradeDataError, match="in_de"):
        StkHoldertradeLoader(root=root2)(SYM)

    root3 = tmp_path / "bad_date"
    _write_trade_cal(root3, days)
    _write_year(root3, 2025, [_row(SYM, "20251340")])
    with pytest.raises(StkHoldertradeDataError, match="ann_date"):
        StkHoldertradeLoader(root=root3)(SYM)

    root4 = tmp_path / "year_mismatch"
    _write_trade_cal(root4, days)
    _write_year(root4, 2025, [_row(SYM, "20240102")])
    with pytest.raises(StkHoldertradeDataError, match="ann_date"):
        StkHoldertradeLoader(root=root4)(SYM)

    # ann_date 落在 trade_cal 最后开市日 → 无下一 SSE 开市日
    root5 = tmp_path / "no_next"
    _write_trade_cal(root5, days)
    _write_year(root5, 2025, [_row(SYM, "20250106")])
    with pytest.raises(StkHoldertradeDataError, match="无下一 SSE 开市日"):
        StkHoldertradeLoader(root=root5)(SYM)


@pytest.mark.l1
def test_fail_loud_empty_or_other_ts_code_via_stub():
    cal = pa.table(
        {
            "exchange": ["SSE", "SSE"],
            "cal_date": ["20250102", "20250103"],
            "is_open": [1, 1],
        }
    )
    year_table = pa.table(
        {
            "ts_code": ["000002.SZ"],
            "ann_date": ["20250102"],
            "holder_name": ["甲"],
            "holder_type": ["G"],
            "in_de": ["IN"],
            "change_vol": [100.0],
            "change_ratio": [0.1],
            "after_share": [1000.0],
            "after_ratio": [1.0],
            "avg_price": [10.0],
            "total_share": [10000.0],
        }
    )

    class _StubStore:
        def __init__(self, table):
            self.root = Path("stub")
            self.table = table
            self.calls = []
            self.schema_calls = 0

        def read_file(self, table_name, *, year=None, columns=None):
            assert table_name == "trade_cal"
            return cal.select(list(columns))

        def file_stems(self, table_name, *, years=None):
            assert table_name == "stk_holdertrade"
            return ["2025"]

        def schema_names(self, table_name, *, year=None):
            self.schema_calls += 1
            return list(self.table.column_names)

        def read_year_where(self, table_name, year, columns, key_values):
            self.calls.append((table_name, year, tuple(columns), tuple(key_values)))
            return self.table.select(list(columns))

    store = _StubStore(year_table)
    loader = StkHoldertradeLoader(store=store)
    with pytest.raises(StkHoldertradeDataError, match="ts_code"):
        loader(SYM)
    expected_cols = ("ts_code", "ann_date", *HOLDER_TRADE_COLUMNS)
    assert store.calls == [("stk_holdertrade", 2025, expected_cols, (SYM,))]
    assert store.schema_calls == 0  # 正常路径不前置 schema_names
    assert loader.load_count == 2  # trade_cal 1 + 年文件 1

    # 空 ts_code 同样 fail-loud
    empty_table = pa.table(
        {
            "ts_code": ["  "],
            "ann_date": ["20250102"],
            "holder_name": ["甲"],
            "holder_type": ["G"],
            "in_de": ["IN"],
            "change_vol": [100.0],
            "change_ratio": [0.1],
            "after_share": [1000.0],
            "after_ratio": [1.0],
            "avg_price": [10.0],
            "total_share": [10000.0],
        }
    )
    with pytest.raises(StkHoldertradeDataError, match="ts_code"):
        StkHoldertradeLoader(store=_StubStore(empty_table))(SYM)


class _EventRecorder:
    def __init__(self, events=()):
        self.events = tuple(events)
        self.calls = []

    def __call__(self, symbol, *, holder_type=None, in_de=None):
        self.calls.append((symbol, holder_type, in_de))
        return self.events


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
        holder_trade_loader=loader,
    )
    ctx._set_phase(phase)
    return ctx


def _event(ann: TradingDate, avail: str, name: str = "甲", **overrides) -> HolderTradeEvent:
    base = dict(
        ann_date=ann,
        available_at=avail,
        holder_name=name,
        holder_type="G",
        in_de="IN",
        change_vol=1.0,
        change_ratio=None,
        after_share=2.0,
        after_ratio=3.0,
        avg_price=None,
        total_share=4.0,
    )
    base.update(overrides)
    return HolderTradeEvent(**base)


@pytest.mark.l1
def test_ctx_guards_pit_visibility_and_payload():
    # 未注入 → fail-loud
    with pytest.raises(RuntimeError, match="holder_trade_loader"):
        _ctx(now=D2, loader=None).holder_trade_events(SYM, D2, 3)

    events = (
        _event(D1, "20150106", "甲"),  # D1 公告 → 下一交易日 D2 可见
        _event(D2, "20150107", "乙", holder_type="P", in_de="DE"),
        _event(D3, "20150108", "丙", holder_name=None),
    )
    loader = _EventRecorder(events)
    # _guard_end：end > now 任何阶段拒；on_open 且 end==now 拒；on_close 可
    with pytest.raises(RuntimeError, match="前视封堵"):
        _ctx(now=D2, loader=loader).holder_trade_events(SYM, D3, 3)
    with pytest.raises(RuntimeError, match="前视封堵"):
        _ctx(now=D2, phase="open", loader=loader).holder_trade_events(SYM, D2, 3)
    # _guard_run_end：init 期 now=None，end > run.end 一律拒
    with pytest.raises(RuntimeError, match="超过回测区间终点"):
        _ctx(now=None, loader=loader).holder_trade_events(SYM, D_OUT, 3)

    # PIT 可见性：ann_date 当日不可见、下一 SSE 开市日可见
    assert _ctx(now=D1, loader=loader).holder_trade_events(SYM, D1, 3) == []
    out_d2 = _ctx(now=D2, loader=loader).holder_trade_events(SYM, D2, 3)
    assert out_d2 == [
        (
            D1,
            {
                "available_at": "20150106",
                "holder_name": "甲",
                "holder_type": "G",
                "in_de": "IN",
                "change_vol": 1.0,
                "change_ratio": None,
                "after_share": 2.0,
                "after_ratio": 3.0,
                "avg_price": None,
                "total_share": 4.0,
            },
        )
    ]
    out_d3 = _ctx(now=D3, loader=loader).holder_trade_events(SYM, D3, 3)
    assert [d for d, _ in out_d3] == [D1, D2]
    # n_bars = 事件条数（非交易日数）：末 2 条
    out_last2 = _ctx(now=D5, loader=loader).holder_trade_events(SYM, D5, 2)
    assert [d for d, _ in out_last2] == [D2, D3]
    assert out_last2[-1][1]["holder_name"] is None

    # n_bars <= 0 → [] 且不触 loader
    loader2 = _EventRecorder(events)
    ctx2 = _ctx(now=D5, loader=loader2)
    assert ctx2.holder_trade_events(SYM, D5, 0) == []
    assert ctx2.holder_trade_events(SYM, D5, -1) == []
    assert loader2.calls == []

    # 过滤参数透传；无可见事件 → []
    loader3 = _EventRecorder(events)
    ctx3 = _ctx(now=D5, loader=loader3)
    ctx3.holder_trade_events(SYM, D5, 1, holder_type="G", in_de="IN")
    assert loader3.calls == [(SYM, "G", "IN")]
    assert _ctx(now=D5, loader=_EventRecorder(())).holder_trade_events(SYM, D5, 5) == []

    # 非法枚举（loader 层 ValueError，先于 IO）
    bad_loader = StkHoldertradeLoader(root=Path("unused"))
    with pytest.raises(ValueError, match="holder_type"):
        _ctx(now=D5, loader=bad_loader).holder_trade_events(SYM, D5, 1, holder_type="X")
    with pytest.raises(ValueError, match="in_de"):
        _ctx(now=D5, loader=bad_loader).holder_trade_events(SYM, D5, 1, in_de="BUY")


# ============================================================
# l2 真实只读（U7）
# ============================================================
def _read_open_days(root: Path) -> list[str]:
    table = pq.read_table(
        root / "metadata" / "trade_cal.parquet",
        columns=["exchange", "cal_date", "is_open"],
    )
    days = set()
    for ex, cal, op in zip(
        table.column("exchange").to_pylist(),
        table.column("cal_date").to_pylist(),
        table.column("is_open").to_pylist(),
        strict=True,
    ):
        if str(ex).strip() == "SSE" and int(op) == 1:
            days.add(str(cal).strip())
    return sorted(days)


def _expected_year_events(root: Path, year: int, symbol: str, open_days: list[str]):
    table = pq.read_table(
        root / "stk_holdertrade" / f"{year}.parquet",
        columns=list(COLUMNS),
        filters=[("ts_code", "in", [symbol])],
    )
    rows = table.to_pylist()
    out = []
    for row in rows:
        if str(row["ts_code"]).strip() != symbol:
            continue
        ann = str(row["ann_date"]).strip()
        pos = bisect.bisect_right(open_days, ann)
        avail = open_days[pos] if pos < len(open_days) else None
        out.append(
            (
                ann,
                avail,
                row["holder_name"],
                row["holder_type"],
                row["in_de"],
                row["change_vol"],
                row["change_ratio"],
                row["after_share"],
                row["after_ratio"],
                row["avg_price"],
                row["total_share"],
            )
        )
    # 稳定排序 (available_at, ann_date)（Python sort 稳定，保留原始行序）
    out.sort(key=lambda r: (r[1], r[0]))
    return out


def _event_tuple(e: HolderTradeEvent):
    return (
        e.ann_date.to_ymd(),
        e.available_at,
        e.holder_name,
        e.holder_type,
        e.in_de,
        e.change_vol,
        e.change_ratio,
        e.after_share,
        e.after_ratio,
        e.avg_price,
        e.total_share,
    )


def _assert_event_rows_equal(got, exp):
    assert len(got) == len(exp)
    for g, e in zip(got, exp, strict=True):
        assert g[:5] == e[:5]
        for gv, ev in zip(g[5:], e[5:], strict=True):
            if ev is None:
                assert gv is None
            else:
                assert gv == pytest.approx(float(ev), rel=1e-12, abs=1e-12)


@pytest.mark.l2
@requires_holder
def test_u7_real_multirow_event_parity_2015_2020_2022_2025():
    open_days = _read_open_days(ROOT)
    loader = StkHoldertradeLoader(root=ROOT)
    samples = (
        (2015, "600794.SH", "20150312", 50),
        (2020, "300575.SZ", "20200411", 84),
        (2022, "300999.SZ", "20220609", 438),
        (2025, "603978.SH", "20250101", 1),
    )
    for year, sym, day, day_count in samples:
        events = loader(sym)
        got = [_event_tuple(e) for e in events if e.ann_date.to_ymd().startswith(str(year))]
        exp = _expected_year_events(ROOT, year, sym, open_days)
        _assert_event_rows_equal(got, exp)
        # 重复键日多行全部保留（不聚合、不去重）
        day_rows = [r for r in got if r[0] == day]
        assert len(day_rows) == day_count, (year, sym, day)

    # 2015 600794.SH @20150312：avg_price 全 null→None；原始值 change_ratio=0.028 保留
    ev15 = [e for e in loader("600794.SH") if e.ann_date.to_ymd() == "20150312"]
    assert len(ev15) == 50
    assert all(e.avg_price is None for e in ev15)
    assert ev15[0].change_ratio == pytest.approx(0.028)
    assert ev15[0].available_at == "20150313"

    # 2020 300575.SZ @20200411：after_share 82 null / after_ratio 83 null / total_share 84 null
    ev20 = [e for e in loader("300575.SZ") if e.ann_date.to_ymd() == "20200411"]
    assert len(ev20) == 84
    assert sum(1 for e in ev20 if e.after_share is None) == 82
    assert sum(1 for e in ev20 if e.after_ratio is None) == 83
    assert sum(1 for e in ev20 if e.avg_price is None) == 84
    assert sum(1 for e in ev20 if e.total_share is None) == 84

    # 2022 300999.SZ @20220609：438 行；原始值 change_ratio=0.0002（无 fallback）；total_share None
    ev22 = [e for e in loader("300999.SZ") if e.ann_date.to_ymd() == "20220609"]
    assert len(ev22) == 438
    assert ev22[0].holder_name == "王争"
    assert ev22[0].change_vol == pytest.approx(1200.0)
    assert ev22[0].change_ratio == pytest.approx(0.0002)
    assert ev22[0].total_share is None
    assert ev22[0].available_at == "20220610"  # ann_date 下一 SSE 交易日

    # 2025 603978.SH @20250101（元旦休市，下一 SSE 开市日 20250102）
    ev25 = [e for e in loader("603978.SH") if e.ann_date.to_ymd() == "20250101"]
    assert len(ev25) == 1
    assert ev25[0].holder_type == "G" and ev25[0].in_de == "IN"
    assert ev25[0].change_ratio == pytest.approx(0.1528)
    assert ev25[0].total_share == pytest.approx(36864974.0)
    assert ev25[0].available_at == "20250102"

    # 过滤：2020 300575.SZ @20200411 的 G+IN = 48 行
    gin20 = [
        e
        for e in loader("300575.SZ", holder_type="G", in_de="IN")
        if e.ann_date.to_ymd() == "20200411"
    ]
    assert len(gin20) == 48
    assert all(e.holder_type == "G" and e.in_de == "IN" for e in gin20)

    # 2025 全表 G+IN = 639 行；抽样 000426.SZ @20250102（after_share null→None 保留）
    t25 = pq.read_table(
        ROOT / "stk_holdertrade" / "2025.parquet",
        columns=["holder_type", "in_de"],
    )
    n_gin = sum(
        1
        for ht, d in zip(
            t25.column("holder_type").to_pylist(),
            t25.column("in_de").to_pylist(),
            strict=True,
        )
        if ht == "G" and d == "IN"
    )
    assert n_gin == 639
    gin25 = [
        e
        for e in loader("000426.SZ", holder_type="G", in_de="IN")
        if e.ann_date.to_ymd() == "20250102"
    ]
    assert len(gin25) == 1
    assert gin25[0].holder_name == "孙凯"
    assert gin25[0].after_share is None
    assert gin25[0].avg_price == pytest.approx(11.61)
    assert gin25[0].total_share == pytest.approx(200000.0)

    # 2025 920229.BJ @20250425：change_ratio null→None（不内置 fallback 计算）
    ev920 = [e for e in loader("920229.BJ") if e.ann_date.to_ymd() == "20250425"]
    assert len(ev920) == 2
    assert all(e.change_ratio is None for e in ev920)
    assert sorted(e.change_vol for e in ev920) == [100.0, 1350000.0]
