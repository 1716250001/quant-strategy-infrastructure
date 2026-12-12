# -*- coding: utf-8 -*-
"""指数权重注入集成测试（REQ-20261212-01）。

T11 L4 真数据：hs300 2019H1 逐月键 Σ=1 且与直读快照复算逐键一致
T12 L4 首月无键（PIT 正确行为）；201602 权重 == 20160129 快照复算（A5）
T13 runtime 注入：`source=index` + 声明两参 ⇒ 权重非 None 且同一对象
T14 兼容：老策略（仅 `index_universe`）行为不变；`source=explicit` 下
    声明新参的策略收到默认 `None`（不 TypeError）
T15 装配披露：逐月 7 字段可解析 + 汇总行在位
"""

from __future__ import annotations

import re
from pathlib import Path

import pyarrow.compute as pc
import pyarrow.parquet as pq
import pytest
from btf.config.paths import MARKET_DATA_DIR
from btf.data.index_universe import IndexUniverseProvider

ROOT = Path(MARKET_DATA_DIR)
IW = ROOT / "index_weight" / "index_weight.parquet"

requires_mainlib = pytest.mark.skipif(not IW.is_file(), reason=f"index_weight 不可用: {IW}")

HS300 = "000300.SH"


def _raw_weights(index_code: str, snapshot: str) -> dict[str, float]:
    """直读主库单快照并独立复算 `w/Σw`（与 provider 无共享代码）。"""
    t = pq.read_table(IW, columns=["index_code", "con_code", "trade_date", "weight"])
    t = t.filter(pc.equal(t.column("index_code"), index_code))
    t = t.filter(pc.equal(t.column("trade_date"), snapshot))
    raw = dict(
        zip(
            t.column("con_code").to_pylist(),
            t.column("weight").to_pylist(),
            strict=True,
        )
    )
    valid = {c: w for c, w in raw.items() if w is not None and w > 0}
    total = 0.0
    for con in sorted(valid):
        total += float(valid[con])
    return {con: float(valid[con]) / total for con in sorted(valid)}


def _config(*, strategy: str, universe: dict, start: str, end: str) -> dict:
    return {
        "schema_version": "backtest.v1",
        "run": {
            "strategy": strategy,
            "params": {},
            "universe": universe,
            "period": {"start": start, "end": end},
            "initial_cash": 1_000_000.0,
        },
        "data": {"feed": "tushare_parquet", "feed_params": {"root": str(ROOT)}},
        # X-7（Q1=A）：显式声明无风控裸奔（默认层已拒绝空链）
        "risk": {"rules": [], "allow_empty_chain": True},
        "execution": {"handler": "next_open", "cost_model": "zero", "rebalancer": "full"},
    }


def _index_config(strategy: str = "tests.fixtures.monthly_weighted:MonthlyWeighted") -> dict:
    return _config(
        strategy=strategy,
        universe={"source": "index", "index": "hs300"},
        start="2019-01-01",
        end="2019-06-30",
    )


@pytest.mark.l4
@requires_mainlib
class TestRealData:
    def test_t11_hs300_2019h1_normalized_and_matches_recompute(self):
        """T11：6 键；每键 Σ=1（≤1e-9）；每键 == 直读同快照复算；每键 300 行。"""
        provider = IndexUniverseProvider(ROOT)
        weights, meta = provider.monthly_weights(HS300, "20190101", "20190630")
        assert set(weights) == {f"2019{m:02d}" for m in range(1, 7)}
        assert [row["month"] for row in meta] == sorted(weights)
        snapshots = provider.snapshots(HS300)
        for month in sorted(weights):
            prior = [d for d in snapshots if d < f"{month}01"][-1]
            got = weights[month]
            assert len(got) == 300, month
            total = 0.0
            for con in sorted(got):
                total += got[con]
            assert abs(total - 1.0) <= 1e-9, month
            assert got == _raw_weights(HS300, prior), month

    def test_t12_first_month_has_no_key_and_201602_uses_20160129(self):
        """T12：201601 无键（PIT 正确行为）；201602 == 直读 20160129 复算。"""
        provider = IndexUniverseProvider(ROOT)
        weights, meta = provider.monthly_weights(HS300, "20160101", "20160229")
        assert "201601" not in weights
        assert {row["month"]: row["snapshot"] for row in meta}["201601"] == "-"
        assert weights["201602"] == _raw_weights(HS300, "20160129")


@pytest.mark.l2
class TestRuntimeInjection:
    """runtime 注入面（真数据 root；缺失主库 ⇒ skip）。"""

    @requires_mainlib
    def test_t13_both_params_injected_same_object(self):
        """T13：权重非 None 且为注入的同一对象；老参仍注入。"""
        from btf.runtime import BTFRuntime

        rt = BTFRuntime().load_config(_index_config())
        rt.build()
        assert rt.index_universe_weights is not None
        assert isinstance(rt.index_universe_weights, dict)
        assert set(rt.index_universe_weights) == {f"2019{m:02d}" for m in range(1, 7)}
        assert rt.strategy._received is rt.index_universe_weights
        assert rt.strategy._index_universe is rt.index_universe

    @requires_mainlib
    def test_t14_old_strategy_unaffected_and_explicit_defaults_none(self):
        """T14：老策略不注入新参；explicit 下声明新参 ⇒ 默认 None（不 TypeError）。"""
        from btf.runtime import BTFRuntime

        old = BTFRuntime().load_config(
            _index_config("tests.fixtures.monthly_equal:MonthlyEqualWeight")
        )
        old.build()
        # 老策略只声明 index_universe：新属性存在但不注入，行为不变
        assert old.index_universe_weights is not None
        assert not hasattr(old.strategy, "_received")
        assert old.strategy._index_universe is old.index_universe

        explicit = BTFRuntime().load_config(
            _config(
                strategy="tests.fixtures.monthly_weighted:MonthlyWeighted",
                universe={"source": "explicit", "symbols": ["000001.SZ"]},
                start="2019-01-02",
                end="2019-01-31",
            )
        )
        explicit.build()
        assert explicit.index_universe_weights is None
        assert explicit.strategy._received is None

    @requires_mainlib
    def test_t15_assembly_notes_disclosure(self):
        """T15：逐月 7 字段行可解析 + 汇总行在位。"""
        from btf.runtime import BTFRuntime

        rt = BTFRuntime().load_config(_index_config())
        rt.build()
        notes = rt.assembly_notes
        row_pat = re.compile(
            r"^index_weight 000300\.SH 201901: snapshot=20181228 rows=300 "
            r"valid_rows=300 raw_sum=\d+\.\d{6} codes_rows=300 dropped=0$"
        )
        assert any(row_pat.match(n) for n in notes), [n for n in notes if "index_weight" in n]
        # 七字段逐项可解析（month/snapshot/rows/valid_rows/raw_sum/codes_rows/dropped）
        full_pat = re.compile(
            r"^index_weight (\S+) (\d{6}): snapshot=(\S+) rows=(\d+) "
            r"valid_rows=(\d+) raw_sum=([\d.]+) codes_rows=(\d+) dropped=(\d+)$"
        )
        parsed = [m for n in notes if (m := full_pat.match(n))]
        assert len(parsed) == 6  # 逐月一条（201901–201906）
        summary_pat = re.compile(
            r"^指数权重注入：000300\.SH 6/6 个月键（首 201901 末 201906；无键月 0 个）$"
        )
        assert any(summary_pat.match(n) for n in notes), [n for n in notes if "指数权重" in n]
