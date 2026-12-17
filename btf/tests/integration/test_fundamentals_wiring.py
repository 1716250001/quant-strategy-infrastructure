# -*- coding: utf-8 -*-
"""L2：REQ-20261216-01 三个访问器 + REQ-20261217-02 moneyflow 的引擎/装配接线。

全离线：MemoryFeed 场景 ＋ 桩 loader（不触盘）。覆盖：
- `runtime._run_engine` 构造并注入 4 个 loader（构造零 IO）；
- `Engine` → `StrategyContext` 透传；`init`/`on_open`/`on_close` 行为
  （`on_open` 当日拒、`on_close` 可、init 期 `end > run.end` 拒）；
- 既有策略不调用新访问器时零额外读盘（`load_count == 0`）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from btf.data.daily_basic import DailyBasicLoader
from btf.data.fundamentals_pit import FundamentalPitLoader
from btf.data.industry import IndustryLoader
from btf.data.memory import MemoryFeed
from btf.data.moneyflow import MoneyflowLoader
from btf.domain.types import TradingDate
from btf.engine.loop import Engine
from btf.runtime import _runtime
from btf.strategy.base import StrategyBase
from btf.strategy.context import StrategyContext

from tests.fixtures.scenarios import ALL_DATES, t_plus1_scenario

pytestmark = [pytest.mark.l2]

SYM = "000001.SZ"
D1 = ALL_DATES[0]
D_OUT = TradingDate.from_ymd("20150112")  # > ALL_DATES[-1]


def test_run_engine_constructs_and_injects_three_loaders(monkeypatch):
    captured: dict = {}

    class _FakeEngine:
        def __init__(self, feed, strategy, **kwargs):
            captured.update(kwargs)

        def run(self):
            return "stub-run"

    monkeypatch.setattr(_runtime, "Engine", _FakeEngine)
    rt = _runtime.BTFRuntime()
    rt.config = {"run": {"period": {"start": "20150105", "end": "20150109"}}}
    rt.feed = MemoryFeed([])
    rt.strategy = StrategyBase()
    assert rt._run_engine(None) == "stub-run"
    for key, cls in (
        ("fundamental_loader", FundamentalPitLoader),
        ("daily_basic_loader", DailyBasicLoader),
        ("moneyflow_loader", MoneyflowLoader),
        ("industry_loader", IndustryLoader),
    ):
        loader = captured.get(key)
        assert isinstance(loader, cls), key
        assert callable(loader)
        assert loader.load_count == 0  # 构造零 IO


class _FundStub:
    def __init__(self):
        self.calls = []

    def __call__(self, symbol, fields, end_ymd):
        self.calls.append((symbol, tuple(fields), end_ymd))
        return (
            SimpleNamespace(
                end_date=TradingDate.from_ymd("20141231"),
                available_at="20150301",
                values={f: 1.0 for f in fields},
            ),
        )


class _DbStub:
    def __init__(self):
        self.calls = []

    def __call__(self, symbol, field):
        self.calls.append((symbol, field))
        return ((ALL_DATES[0], ALL_DATES[1]), (1.0, 2.0))


class _MfStub:
    def __init__(self):
        self.calls = []

    def __call__(self, symbol, field):
        self.calls.append((symbol, field))
        return ((ALL_DATES[0], ALL_DATES[1]), (1.0, 2.0))


class _IndStub:
    def __init__(self):
        self.calls = []

    def __call__(self, symbol, end):
        self.calls.append((symbol, end))
        return "银行"


class _ProbeStrategy(StrategyBase):
    def __init__(self):
        self.init_ok = False
        self.open_blocked = 0
        self.close_counts: list[tuple[int, int, int, str]] = []

    def init(self, ctx: StrategyContext) -> None:
        out = ctx.fundamental_history(SYM, ALL_DATES[-1], 1, ["revenue"])
        assert out == [(TradingDate.from_ymd("20141231"), {"revenue": 1.0})]
        assert ctx.industry(SYM, ALL_DATES[-1]) == "银行"
        with pytest.raises(RuntimeError, match="超过回测区间终点"):
            ctx.industry(SYM, D_OUT)
        self.init_ok = True

    def on_open(self, ctx: StrategyContext, date: TradingDate) -> None:
        with pytest.raises(RuntimeError, match="前视封堵"):
            ctx.fundamental_history(SYM, date, 1, ["revenue"])
        with pytest.raises(RuntimeError, match="前视封堵"):
            ctx.daily_basic_history(SYM, date, 1)
        with pytest.raises(RuntimeError, match="前视封堵"):
            ctx.moneyflow_history(SYM, date, 1)
        with pytest.raises(RuntimeError, match="前视封堵"):
            ctx.industry(SYM, date)
        self.open_blocked += 1

    def on_close(self, ctx: StrategyContext, date: TradingDate) -> None:
        fund = ctx.fundamental_history(SYM, date, 5, ["revenue"])
        db = ctx.daily_basic_history(SYM, date, 5)
        mf = ctx.moneyflow_history(SYM, date, 5)
        ind = ctx.industry(SYM, date)
        self.close_counts.append((len(fund), len(db), len(mf), ind))


def test_engine_ctx_guards_with_injected_loaders():
    sc = t_plus1_scenario()
    strategy = _ProbeStrategy()
    fund = _FundStub()
    db = _DbStub()
    mf = _MfStub()
    ind = _IndStub()
    engine = Engine(
        sc.feed,
        strategy,
        start=D1,
        end=ALL_DATES[-1],
        initial_cash=100_000.0,
        instruments=sc.instruments,
        fundamental_loader=fund,
        daily_basic_loader=db,
        moneyflow_loader=mf,
        industry_loader=ind,
    )
    engine.run()
    assert strategy.init_ok is True
    assert strategy.open_blocked == len(ALL_DATES)
    assert len(strategy.close_counts) == len(ALL_DATES)
    # 首日 close：db 只有 D1/D2 中 <= D1 的点；末日起 2 个点
    assert strategy.close_counts[0] == (1, 1, 1, "银行")
    assert strategy.close_counts[-1] == (1, 2, 2, "银行")
    assert len(fund.calls) == 1 + len(ALL_DATES)
    assert len(db.calls) == len(ALL_DATES)
    assert len(mf.calls) == len(ALL_DATES)
    assert len(ind.calls) == 1 + len(ALL_DATES)  # init(1) + 每日 close(1)


def test_unused_accessors_zero_io(tmp_path):
    """既有策略不调用新访问器 ⇒ 4 loader 构造后零读盘。"""
    sc = t_plus1_scenario()
    fund = FundamentalPitLoader(root=tmp_path / "mkt")
    db = DailyBasicLoader(root=tmp_path / "mkt")
    mf = MoneyflowLoader(root=tmp_path / "mkt")
    ind = IndustryLoader(root=tmp_path / "mkt")
    engine = Engine(
        sc.feed,
        StrategyBase(),
        start=D1,
        end=ALL_DATES[-1],
        initial_cash=100_000.0,
        instruments=sc.instruments,
        fundamental_loader=fund,
        daily_basic_loader=db,
        moneyflow_loader=mf,
        industry_loader=ind,
    )
    engine.run()
    assert fund.load_count == 0
    assert db.load_count == 0
    assert mf.load_count == 0
    assert ind.load_count == 0
