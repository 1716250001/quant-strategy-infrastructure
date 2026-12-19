# -*- coding: utf-8 -*-
"""L1 单测：S0 口径收口（**REQ-20261218-02 D1 / B1**）。

覆盖：
    B1-1 默认值单源（`btf.config.defaults`）+ `RunManifest` 生效字段回填/
         序列化/旧产物缺键兼容（分析：252/0.0；退市残值：carry）；
    B1-2 报告「假设与披露」新增固定行（年化基数/Rf/Sharpe 样本口径/退市残值/
         订单类型/成本拆分）——仅新 run（`manifest.analysis is not None`）；
    B1-3 成本三项拆分（显性费用/价内滑点/总成本；占 NAV 与成交额）确定性纯函数
         及与 fills 独立复算一致（误差 < 0.01% NAV）；
    B1-4 订单类型披露行（MARKET 唯一支持；LIMIT 一律拒 limit_unsupported）。
"""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from btf.analytics.metrics import DEFAULT_ANNUALIZATION as METRICS_ANN
from btf.analytics.metrics import DEFAULT_RISK_FREE
from btf.app.services import (
    assemble_assumptions,
    compute_cost_split,
    s0_disclosure_rows,
)
from btf.config.defaults import (
    DEFAULT_ANNUALIZATION,
    DEFAULT_DELISTED_SETTLEMENT,
    DEFAULT_RISK_FREE_RATE,
)
from btf.experiment.manifest import (
    RunManifest,
    config_hash_of,
    effective_config,
)
from btf.experiment.store import RunBundle, SnapshotRecord
from btf.viz.report import Assumptions, ReportBuilder

pytestmark = [pytest.mark.l1]

CONFIG = {
    "schema_version": "backtest.v1",
    "run": {
        "strategy": "m:S",
        "period": {"start": "2015-01-05", "end": "2015-01-09"},
        "initial_cash": 1_000_000,
    },
    "data": {"feed": "memory"},
}


def _snapshots() -> list[SnapshotRecord]:
    navs = [1_000_000.0, 1_010_000.0, 1_005_000.0, 1_010_000.0]
    out = []
    for i, (d, tv) in enumerate(
        zip(["20150105", "20150106", "20150107", "20150108"], navs, strict=True)
    ):
        out.append(
            SnapshotRecord(
                date=d,
                cash=10_000.0,
                market_value=tv - 10_000.0,
                total_value=tv,
                daily_return=0.0 if i == 0 else tv / navs[i - 1] - 1.0,
                cumulative_return=tv / navs[0] - 1.0,
                drawdown=0.0,
                weights={"000001.SZ": 0.9},
                positions_qty={"000001.SZ": 100},
            )
        )
    return out


def _fills() -> list[dict]:
    return [
        {
            "fill_id": "F1",
            "symbol": "000001.SZ",
            "side": "buy",
            "qty": 1_000,
            "price": 10.02,
            "ref_price": 10.0,
            "fee": {"commission": 5.0, "stamp_duty": 0.0, "transfer_fee": 0.1, "total": 5.1},
        },
        {
            "fill_id": "F2",
            "symbol": "000001.SZ",
            "side": "sell",
            "qty": 500,
            "price": 9.98,
            "ref_price": 10.0,
            "fee": {"commission": 5.0, "stamp_duty": 2.5, "transfer_fee": 0.05, "total": 7.55},
        },
    ]


def _bundle(manifest: RunManifest, fills=None) -> RunBundle:
    return RunBundle(
        manifest=manifest,
        metrics={"n_fills": float(len(fills if fills is not None else _fills()))},
        snapshots=_snapshots(),
        trades=[],
        fills=_fills() if fills is None else fills,
        rejections=[],
    )


# ═════════════════════════════════════════════════════════════
# B1-1 默认值单源 + manifest 生效字段
# ═════════════════════════════════════════════════════════════
class TestDefaultsSingleSource:
    def test_values(self):
        assert DEFAULT_ANNUALIZATION == 252
        assert DEFAULT_RISK_FREE_RATE == 0.0
        assert DEFAULT_DELISTED_SETTLEMENT == "carry"

    def test_metrics_reexports_defaults(self):
        """metrics 再导出名与 defaults 单源同值（下游 import 路径不变）。"""
        assert METRICS_ANN == DEFAULT_ANNUALIZATION
        assert DEFAULT_RISK_FREE == DEFAULT_RISK_FREE_RATE


class TestManifestEffectiveFields:
    def test_backfill_defaults(self):
        m = RunManifest.skeleton(CONFIG)
        assert m.analysis == {"annualization_factor": 252, "risk_free_rate": 0.0}
        assert m.delisted_settlement == "carry"
        assert m.config_effective["analysis"] == m.analysis
        assert m.config_effective["run"]["delisted_settlement"] == "carry"
        # config_hash 取生效配置（回填后），非入参裸配置
        assert m.config_hash == config_hash_of(effective_config(CONFIG))
        assert m.config_hash != config_hash_of(CONFIG)

    def test_explicit_values_preserved_and_other_analysis_keys_kept(self):
        cfg = {
            **CONFIG,
            "run": {**CONFIG["run"], "delisted_settlement": "writeoff"},
            "analysis": {
                "annualization_factor": 244,
                "risk_free_rate": 0.02,
                "metrics": ["sharpe_ratio"],
            },
        }
        m = RunManifest.skeleton(cfg)
        assert m.analysis == {
            "annualization_factor": 244,
            "risk_free_rate": 0.02,
            "metrics": ["sharpe_ratio"],
        }
        assert m.delisted_settlement == "writeoff"
        assert m.config_effective["run"]["delisted_settlement"] == "writeoff"
        assert m.config_effective["analysis"]["metrics"] == ["sharpe_ratio"]

    def test_input_config_not_mutated(self):
        cfg = json.loads(json.dumps(CONFIG))
        snapshot = json.loads(json.dumps(CONFIG))
        RunManifest.skeleton(cfg)
        assert cfg == snapshot  # 浅拷贝后新建嵌套 dict，不改调用方入参

    def test_to_dict_always_writes_keys_and_roundtrip(self):
        m = RunManifest.skeleton(CONFIG)
        d = m.to_dict()
        assert "analysis" in d and d["analysis"] == m.analysis
        assert "delisted_settlement" in d and d["delisted_settlement"] == "carry"
        back = RunManifest.from_dict(json.loads(json.dumps(d)))
        assert back == m

    def test_old_product_missing_keys_reads_none(self):
        """旧产物缺 analysis/delisted_settlement 键 ⇒ 读回 None（按默认语义解释）。"""
        d = RunManifest.skeleton(CONFIG).to_dict()
        d.pop("analysis")
        d.pop("delisted_settlement")
        old = RunManifest.from_dict(d)
        assert old.analysis is None
        assert old.delisted_settlement is None
        # 显式 null 与缺键同义（旧读取语义）
        d["analysis"] = None
        d["delisted_settlement"] = None
        old2 = RunManifest.from_dict(d)
        assert old2.analysis is None and old2.delisted_settlement is None


# ═════════════════════════════════════════════════════════════
# B1-3 成本三项拆分
# ═════════════════════════════════════════════════════════════
class TestCostSplit:
    def test_hand_calc_and_independent_recompute(self):
        bundle = _bundle(RunManifest.skeleton(CONFIG))
        split = compute_cost_split(bundle)
        fills = bundle.fills
        # 独立复算（不复用被测实现）
        fees = sum(f["fee"]["total"] for f in fills)
        impact = sum(
            f["qty"] * (f["price"] - f["ref_price"]) * (-1 if f["side"] == "sell" else 1)
            for f in fills
        )
        turnover = sum(f["qty"] * f["price"] for f in fills)
        mean_nav = sum(s.total_value for s in bundle.snapshots) / len(bundle.snapshots)
        assert split["total_fees"] == pytest.approx(fees, abs=1e-9)
        # 买：1000×(10.02−10.0)=20.0；卖：(9.98−10.0)×(−1)×500=10.0 → 30.0
        assert impact == pytest.approx(30.0, abs=1e-9)
        assert split["impact_cost"] == pytest.approx(impact, abs=1e-9)
        assert split["total_cost"] == pytest.approx(fees + impact, abs=1e-9)
        assert split["turnover"] == pytest.approx(turnover, abs=1e-9)
        assert split["mean_nav"] == pytest.approx(mean_nav, abs=1e-9)
        assert split["fee_ratio_explicit"] == pytest.approx(fees / mean_nav, abs=1e-12)
        assert split["slippage_ratio"] == pytest.approx(impact / mean_nav, abs=1e-12)
        assert split["total_cost_ratio"] == pytest.approx((fees + impact) / mean_nav, abs=1e-12)
        assert split["fee_to_turnover"] == pytest.approx(fees / turnover, abs=1e-12)
        assert split["slippage_to_turnover"] == pytest.approx(impact / turnover, abs=1e-12)
        assert split["total_cost_to_turnover"] == pytest.approx(
            (fees + impact) / turnover, abs=1e-12
        )
        # T1 口径：复算误差 < 0.01% NAV
        assert abs(split["total_cost_ratio"] - (fees + impact) / mean_nav) < 1e-4
        # 与 FeeRatio 同源：fee_ratio_explicit == Σfee / mean_nav（12.65 元…）
        assert fees == pytest.approx(12.65, abs=1e-9)
        assert split["fee_ratio_explicit"] == pytest.approx(12.65 / mean_nav, abs=1e-12)

    def test_missing_ref_price_marks_na_but_reports_available(self):
        fills = _fills()
        fills[1]["ref_price"] = None  # 旧产物一笔缺 ref_price
        bundle = _bundle(RunManifest.skeleton(CONFIG), fills=fills)
        split = compute_cost_split(bundle)
        assert split["n_fills"] == 2
        assert split["n_impact_available"] == 1
        assert split["impact_cost"] is None  # 不可得 → N/A（不静默当 0）
        assert split["slippage_ratio"] is None
        assert split["total_cost"] is None
        assert split["total_cost_ratio"] is None
        assert split["impact_cost_available"] == pytest.approx(20.0, abs=1e-9)
        assert split["fee_ratio_explicit"] is not None  # 显性费用仍可得

    def test_empty_fills_and_no_snapshots(self):
        m = RunManifest.skeleton(CONFIG)
        empty = _bundle(m, fills=[])
        split = compute_cost_split(empty)
        assert split["n_fills"] == 0
        assert split["total_fees"] == 0.0 and split["impact_cost"] == 0.0
        assert split["total_cost"] == 0.0
        assert split["fee_ratio_explicit"] == 0.0
        assert split["total_cost_ratio"] == 0.0
        no_nav = replace(empty, snapshots=[])
        split2 = compute_cost_split(no_nav)
        assert split2["mean_nav"] is None
        assert split2["fee_ratio_explicit"] is None
        assert split2["total_cost_ratio"] is None

    def test_supports_object_fills_and_snapshots(self):
        """对象形态（Fill/Fee/SnapshotRecord 兼容）——与 dict 形态同源。"""

        class _F:
            price = 10.02
            qty = 1_000
            ref_price = 10.0
            side = SimpleNamespace(value="buy")
            fee = SimpleNamespace(total=5.1)

        bundle = SimpleNamespace(fills=[_F()], snapshots=_snapshots())
        split = compute_cost_split(bundle)
        assert split["total_fees"] == pytest.approx(5.1)
        assert split["impact_cost"] == pytest.approx(20.0)
        assert split["total_cost"] == pytest.approx(25.1)


# ═════════════════════════════════════════════════════════════
# B1-2 披露行（仅新 run）
# ═════════════════════════════════════════════════════════════
class TestS0DisclosureRows:
    def test_old_run_returns_empty(self):
        old = RunManifest(run_id="old_run", status="COMPLETED", config_effective={})
        assert old.analysis is None
        assert s0_disclosure_rows(_bundle(old)) == ()

    def test_new_run_rows_content(self):
        bundle = _bundle(RunManifest.skeleton(CONFIG))
        rows = s0_disclosure_rows(bundle)
        assert rows and all(isinstance(r, tuple) and len(r) == 2 for r in rows)
        joined = "\n".join(f"{k} | {v}" for k, v in rows)
        assert "年化基数（annualization_factor）" in joined and "252" in joined
        assert "无风险利率（Rf）" in joined and "0.0" in joined and "(1+rf)^(1/f)−1" in joined
        assert "Sharpe 样本口径" in joined and "all_effective_days" in joined
        assert "退市残值口径（delisted_settlement）" in joined and "carry" in joined
        assert "订单类型" in joined and "limit_unsupported" in joined
        split = compute_cost_split(bundle)
        assert "fee_ratio_explicit" in joined
        assert f"{split['fee_ratio_explicit']:.6f}（占平均 NAV）" in joined
        assert f"{split['total_cost_ratio']:.6f}（占平均 NAV）" in joined
        assert f"{split['total_cost']:,.2f} 元" in joined

    def test_missing_ref_price_row_is_na(self):
        fills = _fills()
        fills[0]["ref_price"] = None
        bundle = _bundle(RunManifest.skeleton(CONFIG), fills=fills)
        rows = s0_disclosure_rows(bundle)
        joined = "\n".join(f"{k} | {v}" for k, v in rows)
        assert "N/A（2 笔中 1 笔有 ref_price" in joined
        assert "缺 ref_price 不可得，不臆造" in joined

    def test_explicit_delisted_settlement_in_row(self):
        cfg = {**CONFIG, "run": {**CONFIG["run"], "delisted_settlement": "writeoff_at_delist"}}
        rows = s0_disclosure_rows(_bundle(RunManifest.skeleton(cfg)))
        joined = "\n".join(v for _k, v in rows)
        assert "writeoff_at_delist" in joined

    def test_assemble_assumptions_gates_on_analysis(self):
        """`assemble_assumptions` 仅新 run 注入 disclosure；旧 run/manifest 无 analysis ⇒ ()。"""
        store = SimpleNamespace(events_sampled=lambda run_id: False)
        old_bundle = SimpleNamespace(
            manifest=SimpleNamespace(
                run_id="old",
                rules_version="none",
                rules_overrides=(),
                config_effective={"execution": {"handler": "next_open"}},
            )
        )
        assert assemble_assumptions(store, old_bundle).disclosure == ()

        new_bundle = _bundle(RunManifest.skeleton(CONFIG))
        new_bundle = replace(new_bundle, manifest=replace(new_bundle.manifest, run_id="new"))
        got = assemble_assumptions(store, new_bundle)
        assert len(got.disclosure) >= 8


class TestReportRenderingGating:
    def _html(self, bundle, assumptions) -> str:
        return ReportBuilder(bundle, assumptions).build()

    def test_old_run_html_has_no_new_disclosure(self):
        old = RunManifest(run_id="old_run", status="COMPLETED", config_effective={})
        html = self._html(_bundle(old), Assumptions())
        assert "S0 口径与成本披露" not in html
        # disclosure 空元组 = 默认值 ⇒ 与显式空注入逐字节一致
        html2 = self._html(_bundle(old), Assumptions(disclosure=()))
        assert html == html2

    def test_new_run_html_renders_rows_idempotently(self):
        bundle = _bundle(RunManifest.skeleton(CONFIG))
        rows = s0_disclosure_rows(bundle)
        builder = ReportBuilder(bundle, Assumptions(disclosure=rows))
        html = builder.build()
        assert "S0 口径与成本披露" in html
        assert "年化基数（annualization_factor）" in html
        assert "退市残值口径（delisted_settlement）" in html
        assert "订单类型" in html and "limit_unsupported" in html
        assert "占平均 NAV" in html and "占成交额" in html
        assert builder.build() == html  # 幂等

    def test_disclosure_values_escaped(self):
        bundle = _bundle(RunManifest.skeleton(CONFIG))
        rows = (("项目<probe>", "<script>alert(1)</script>"),)
        html = self._html(bundle, Assumptions(disclosure=rows))
        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
