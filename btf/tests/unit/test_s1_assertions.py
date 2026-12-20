# -*- coding: utf-8 -*-
"""L1 单测：独立数据质量门禁断言（REQ-20261218-02 D3 / B2；REQ-20261220-01 C3 扩至 15 项）。

覆盖 03 §14.3 / §14.4 与 REQ-20261220-01 03 §五：
    - 15 项断言逐项正/负向（#13/#14/#15/#16/#18/#19 + #2/#10/#5/#9 +
      C3 新增 #1/#3/#4/#8/#17）；
    - 工具级：退出码 0/1/2、`--out` 两次运行逐字节一致、`--only` 子集、
      `known_gaps` sha 前后一致、缺 `--run` 时 run 作用域 6 项
      （#1/#4/#5/#8/#9/#17）=UNKNOWN（非 PASS）。
只使用 `tmp_path` 合成 fixture，不依赖真实库 / 真实 15m。
"""

from __future__ import annotations

import importlib.util
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

pytestmark = [pytest.mark.l1]

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
TOOL_PATH = TOOLS_DIR / "check_data_assertions.py"


def _load_tool():
    spec = importlib.util.spec_from_file_location("btf_check_data_assertions_tool", TOOL_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


TOOL = _load_tool()


def _write_parquet(path: Path, rows: list[dict], schema: pa.Schema | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if schema is None and not rows:
        schema = pa.schema([(c, pa.string()) for c in ("ts_code", "end_date", "ann_date")])
    table = (
        pa.Table.from_pylist(rows, schema=schema)
        if schema is not None
        else pa.Table.from_pylist(rows)
    )
    pq.write_table(table, path)


def _mk_market(tmp_path: Path, name: str = "data") -> Path:
    root = tmp_path / name
    market = root / "market_data"
    market.mkdir(parents=True, exist_ok=True)
    return root


def _mk_run(
    tmp_path: Path,
    *,
    snapshots: list[dict],
    manifest: dict | None = None,
    report: str | None = None,
) -> Path:
    run_dir = tmp_path / "run_x"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "snapshots.jsonl").write_text(
        "\n".join(json.dumps(s, ensure_ascii=False) for s in snapshots)
        + ("\n" if snapshots else ""),
        encoding="utf-8",
    )
    payload = (
        manifest
        if manifest is not None
        else {
            "run_id": "r_test",
            "config_effective": {
                "run": {"strategy_paths": []},
                "execution": {
                    "handler": "next_open",
                    "handler_params": {"volume_participation": 0.05},
                },
            },
        }
    )
    (run_dir / "manifest.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    if report is not None:
        (run_dir / "report.html").write_text(report, encoding="utf-8")
    return run_dir


# ═════════════════════════════════════════════════════════════
# #13 / #14
# ═════════════════════════════════════════════════════════════
class TestCheck13FutureView:
    def test_positive_real_accessors_pass(self):
        res = TOOL.check_13()
        assert res["id"] == "13" and res["status"] == "PASS", res["reason"]
        acc = res["evidence"]["accessors"]
        assert set(acc) == {"fundamental", "daily_basic", "moneyflow", "valuation"}
        assert all(v["identical"] is True and v["n_points"] > 0 for v in acc.values())
        assert res["evidence"]["first_diff"] is None

    def test_negative_leaky_accessor_fails(self):
        def leaky_factory(market_dir: Path):
            def _mk(name: str):
                def _view(symbol: str, as_of: str):
                    rows = [("20240102", 1.0)]
                    if "future" in str(market_dir):
                        rows.append(("20240603", 999.0))  # 未来行泄漏进 as_of 视图
                    return rows

                return _view

            return {
                name: _mk(name) for name in ("fundamental", "daily_basic", "moneyflow", "valuation")
            }

        res = TOOL.check_13(accessors_factory=leaky_factory)
        assert res["status"] == "FAIL"
        assert "泄漏" in res["reason"]
        assert res["evidence"]["first_diff"]["accessor"] in {
            "fundamental",
            "daily_basic",
            "moneyflow",
            "valuation",
        }


class TestCheck14Subset:
    def test_positive_subset(self):
        res = TOOL.check_14()
        assert res["status"] == "PASS", res["reason"]
        acc = res["evidence"]["accessors"]
        assert all(v["subset"] is True for v in acc.values())
        assert acc["daily_basic"]["n_cur_keys"] == acc["daily_basic"]["n_prev_keys"] + 1

    def test_negative_subset_violation_fails(self):
        def broken_factory(market_dir: Path):
            def _mk(name: str):
                def _view(symbol: str, as_of: str):
                    if as_of == TOOL._FIXTURE_PREV:
                        return [("20240102", 1.0), ("20240103", 2.0)]
                    return [("20240102", 1.0)]  # 前一日独有的键在当日缺失

                return _view

            return {
                name: _mk(name) for name in ("fundamental", "daily_basic", "moneyflow", "valuation")
            }

        res = TOOL.check_14(accessors_factory=broken_factory)
        assert res["status"] == "FAIL"
        assert "子集" in res["reason"]
        assert res["evidence"]["violations"]


# ═════════════════════════════════════════════════════════════
# #15 ann_date >= end_date
# ═════════════════════════════════════════════════════════════
def _fin_tables(
    market: Path,
    *,
    income: list[dict],
    balancesheet: list[dict] | None = None,
    cashflow: list[dict] | None = None,
    fina: list[dict] | None = None,
) -> None:
    _write_parquet(market / "income" / "2024.parquet", income)
    _write_parquet(market / "balancesheet" / "2024.parquet", balancesheet or [])
    _write_parquet(market / "cashflow" / "2024.parquet", cashflow or [])
    _write_parquet(market / "fina_indicator" / "2024.parquet", fina or [])


class TestCheck15NegativeLag:
    def test_registered_exceptions_allowed_pass(self, tmp_path):
        market = tmp_path / "market_data"
        _fin_tables(
            market,
            income=[
                {"ts_code": "000001.SZ", "end_date": "20231231", "ann_date": "20240401"},
                {"ts_code": "920185.BJ", "end_date": "20120930", "ann_date": "20120119"},
            ],
            balancesheet=[{"ts_code": "920185.BJ", "end_date": "20120930", "ann_date": "20120119"}],
            fina=[{"ts_code": "603400.SH", "end_date": "20260630", "ann_date": "20260422"}],
        )
        res = TOOL.check_15(market)
        assert res["status"] == "PASS", res["reason"]
        ev = res["evidence"]
        assert ev["n_allowed"] == 3 and ev["n_unregistered"] == 0
        assert ev["n_violations"] == 3 and ev["n_registered_valid"] == 3
        assert ev["tables"]["cashflow"]["violations"] == 0

    def test_unregistered_violation_fails(self, tmp_path):
        market = tmp_path / "market_data"
        _fin_tables(
            market,
            income=[{"ts_code": "000002.SZ", "end_date": "20231231", "ann_date": "20230101"}],
        )
        res = TOOL.check_15(market)
        assert res["status"] == "FAIL"
        assert res["evidence"]["n_unregistered"] == 1
        assert res["evidence"]["samples"][0]["ts_code"] == "000002.SZ"

    def test_bad_exception_status_fails(self, tmp_path):
        market = tmp_path / "market_data"
        _fin_tables(
            market,
            income=[{"ts_code": "920185.BJ", "end_date": "20120930", "ann_date": "20120119"}],
        )
        fake_cfg = SimpleNamespace(
            FINANCIAL_PIT_TABLES=("income", "balancesheet", "cashflow", "fina_indicator"),
            NEGATIVE_LAG_EXCEPTIONS=(
                {
                    "table": "income",
                    "ts_code": "920185.BJ",
                    "end_date": "20120930",
                    "ann_date": "20120119",
                    "exception_id": "X",
                    "reason": "r",
                    "status": "pending",  # 非 known_exception
                },
            ),
        )
        res = TOOL.check_15(market, table_cfg=fake_cfg)
        assert res["status"] == "FAIL"
        assert res["evidence"]["exception_problems"]

    def test_missing_exception_fields_fails(self, tmp_path):
        market = tmp_path / "market_data"
        _fin_tables(
            market,
            income=[{"ts_code": "000001.SZ", "end_date": "20231231", "ann_date": "20240401"}],
        )
        fake_cfg = SimpleNamespace(
            FINANCIAL_PIT_TABLES=("income",),
            NEGATIVE_LAG_EXCEPTIONS=(
                {"table": "income", "ts_code": "X", "end_date": "1", "ann_date": "0"},
            ),
        )
        res = TOOL.check_15(market, table_cfg=fake_cfg)
        assert res["status"] == "FAIL"
        assert any("缺字段" in p for p in res["evidence"]["exception_problems"])

    def test_missing_table_unknown(self, tmp_path):
        market = tmp_path / "market_data"
        market.mkdir(parents=True)
        res = TOOL.check_15(market)
        assert res["status"] == "UNKNOWN"
        assert res["evidence"]["missing_tables"]

    def test_missing_column_unknown(self, tmp_path):
        market = tmp_path / "market_data"
        _write_parquet(
            market / "income" / "2024.parquet", [{"ts_code": "000001.SZ", "ann_date": "20240401"}]
        )
        res = TOOL.check_15(market)
        assert res["status"] == "UNKNOWN"
        assert res["evidence"]["missing_columns"]


# ═════════════════════════════════════════════════════════════
# #16 fina_indicator revision / latest-only
# ═════════════════════════════════════════════════════════════
class TestCheck16RevisionPolicy:
    def test_default_config_pass(self):
        res = TOOL.check_16()
        assert res["status"] == "PASS", res["reason"]
        assert res["evidence"]["single_version_declared"] is True
        assert res["evidence"]["latest_by_fina_indicator"] == []

    def test_empty_policy_fails(self):
        fake = SimpleNamespace(
            REVISION_POLICY={
                "fina_indicator": "",
                "income": "x",
                "balancesheet": "x",
                "cashflow": "x",
            },
            PIT_DEDUPE={
                "fina_indicator": {"latest_by": []},
                "income": {"latest_by": ["a"]},
                "balancesheet": {"latest_by": ["a"]},
                "cashflow": {"latest_by": ["a"]},
            },
        )
        res = TOOL.check_16(table_cfg=fake)
        assert res["status"] == "FAIL"
        assert any("REVISION_POLICY" in p for p in res["evidence"]["problems"])

    def test_latest_by_non_empty_fails(self):
        fake = SimpleNamespace(
            REVISION_POLICY={
                "fina_indicator": "single",
                "income": "x",
                "balancesheet": "x",
                "cashflow": "x",
            },
            PIT_DEDUPE={
                "fina_indicator": {"latest_by": ["ann_date"]},
                "income": {"latest_by": ["a"]},
                "balancesheet": {"latest_by": ["a"]},
                "cashflow": {"latest_by": ["a"]},
            },
        )
        res = TOOL.check_16(table_cfg=fake)
        assert res["status"] == "FAIL"
        assert any("latest_by" in p for p in res["evidence"]["problems"])


# ═════════════════════════════════════════════════════════════
# #18 known_gaps registry
# ═════════════════════════════════════════════════════════════
class TestCheck18KnownGaps:
    def test_real_file_readonly_pass(self):
        res = TOOL.check_18()
        assert res["status"] == "PASS", res["reason"]
        ev = res["evidence"]
        assert ev["sha256_before"] == ev["sha256_after"]
        assert ev["sha256_unchanged"] is True
        assert ev["n_tables"] == 40
        assert ev["bucket_counts"].get("source_empty", 0) > 0

    def test_valid_synthetic_pass(self, tmp_path):
        path = tmp_path / "known_gaps.json"
        path.write_text(
            json.dumps(
                {
                    "_comment": "注释豁免",
                    "_audit": [],
                    "market_e_count": 3,
                    "fund_basic_status_nan": [],
                    "fund_daily": {
                        "A": 2,
                        "B": 1,
                        "note": "ok",
                        "source_empty": ["000001.SZ"],
                        "source_late_start": ["000002.SZ"],
                        "source_empty_count": 1,
                        "empty_as_done": True,
                    },
                    "fund_nav": {"calendar_drift_note": "无", "real_gap_backfill": []},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        res = TOOL.check_18(known_gaps_path=path)
        assert res["status"] == "PASS", res["reason"]
        assert res["evidence"]["n_tables"] == 2
        assert res["evidence"]["sha256_unchanged"] is True

    def test_duplicate_keys_fail(self, tmp_path):
        path = tmp_path / "known_gaps.json"
        path.write_text(
            '{"t1": {"A": 1, "note": "x"}, "t1": {"A": 2, "note": "y"}}', encoding="utf-8"
        )
        res = TOOL.check_18(known_gaps_path=path)
        assert res["status"] == "FAIL"
        assert "重复键" in res["reason"]

    @pytest.mark.parametrize(
        "payload",
        [
            {"t1": {"A": 1, "weird_bucket": 2, "note": "x"}},  # 非法桶
            {"t1": {"foo": 1}},  # 缺必填结构
            {"t1": {}},  # 空表条目
            {"bad_top": 123},  # 非法顶层项
            ["not", "dict"],  # 顶层非 dict
        ],
    )
    def test_bad_structure_fails(self, tmp_path, payload):
        path = tmp_path / "known_gaps.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        res = TOOL.check_18(known_gaps_path=path)
        assert res["status"] == "FAIL"

    def test_missing_file_unknown(self, tmp_path):
        res = TOOL.check_18(known_gaps_path=tmp_path / "nope.json")
        assert res["status"] == "UNKNOWN"


# ═════════════════════════════════════════════════════════════
# #2 退市/并购/借壳计数
# ═════════════════════════════════════════════════════════════
def _namechange_fixture(market: Path) -> None:
    _write_parquet(
        market / "daily" / "2024.parquet",
        [
            {"ts_code": "000001.SZ", "trade_date": "20240429"},
            {"ts_code": "000001.SZ", "trade_date": "20240430"},
            {"ts_code": "000002.SZ", "trade_date": "20240430"},
            {"ts_code": "000003.SZ", "trade_date": "20240430"},
        ],
    )
    _write_parquet(
        market / "namechange" / "2024.parquet",
        [
            {
                "ts_code": "000001.SZ",
                "name": "A退",
                "start_date": "20240601",
                "end_date": "",
                "ann_date": "20240530",
                "change_reason": "公司股票终止上市",
            },
            {
                "ts_code": "000002.SZ",
                "name": "B并",
                "start_date": "20240601",
                "end_date": "",
                "ann_date": "20240530",
                "change_reason": "重大资产重组",
            },
            {
                "ts_code": "000003.SZ",
                "name": "C壳",
                "start_date": "20240601",
                "end_date": "",
                "ann_date": "20240530",
                "change_reason": "借壳上市",
            },
            {
                "ts_code": "000004.SZ",
                "name": "D退",
                "start_date": "20240601",
                "end_date": "",
                "ann_date": "20240530",
                "change_reason": "公司退市",
            },
        ],
    )


class TestCheck2DelistMaBackdoor:
    def test_market_scope_counts_match(self, tmp_path):
        data_root = _mk_market(tmp_path)
        market = data_root / "market_data"
        _namechange_fixture(market)
        res = TOOL.check_2(market, "20240430")
        assert res["status"] == "PASS", res["reason"]
        ev = res["evidence"]
        assert ev["scope"] == "market"
        assert ev["n_candidates"] == 3  # 000004.SZ 不在候选（daily≤as_of 无此表）
        assert ev["counts"] == {"delisting": 1, "ma": 1, "backdoor": 1}
        assert len(ev["details"]) == 3
        assert ev["keywords"]["delisting"] == ["退市", "终止上市"]

    def test_run_scope_filters_to_snapshot_symbols(self, tmp_path):
        data_root = _mk_market(tmp_path)
        market = data_root / "market_data"
        _namechange_fixture(market)
        run_dir = _mk_run(
            tmp_path,
            snapshots=[
                {
                    "date": "20240430",
                    "positions_qty": {"000001.SZ": 100},
                    "weights": {"000001.SZ": 0.5, "@CASH": 0.5},
                }
            ],
        )
        res = TOOL.check_2(market, "20240430", run_dir=run_dir)
        assert res["status"] == "PASS"
        ev = res["evidence"]
        assert ev["scope"] == "run" and ev["n_candidates"] == 1
        assert ev["counts"] == {"delisting": 1, "ma": 0, "backdoor": 0}

    def test_missing_namechange_unknown(self, tmp_path):
        market = tmp_path / "market_data"
        market.mkdir(parents=True)
        res = TOOL.check_2(market, "20240430")
        assert res["status"] == "UNKNOWN"
        assert "namechange" in res["reason"]

    def test_missing_daily_market_scope_unknown(self, tmp_path):
        market = tmp_path / "market_data"
        _write_parquet(
            market / "namechange" / "2024.parquet",
            [{"ts_code": "000001.SZ", "change_reason": "退市"}],
        )
        res = TOOL.check_2(market, "20240430")
        assert res["status"] == "UNKNOWN"
        assert "daily" in res["reason"]


# ═════════════════════════════════════════════════════════════
# #10 calendar + UTC
# ═════════════════════════════════════════════════════════════
def _cal_fixture(
    market: Path, *, extra_daily_date: str | None = None, tz_col: bool = False
) -> None:
    _write_parquet(
        market / "metadata" / "trade_cal.parquet",
        [
            {"exchange": "SSE", "cal_date": "20240429", "is_open": 1},
            {"exchange": "SSE", "cal_date": "20240430", "is_open": 1},
            {"exchange": "SSE", "cal_date": "20240501", "is_open": 0},
            {"exchange": "SSE", "cal_date": "20240506", "is_open": 1},
        ],
    )
    daily = [
        {"ts_code": "000001.SZ", "trade_date": "20240429"},
        {"ts_code": "000001.SZ", "trade_date": "20240430"},
    ]
    if extra_daily_date:
        daily.append({"ts_code": "000001.SZ", "trade_date": extra_daily_date})
    if tz_col:
        schema = pa.schema(
            [
                ("ts_code", pa.string()),
                ("trade_date", pa.string()),
                ("updated_at", pa.timestamp("ns", tz="Asia/Shanghai")),
            ]
        )
        rows = [
            {
                "ts_code": r["ts_code"],
                "trade_date": r["trade_date"],
                "updated_at": datetime(2024, 4, 29, 15, 0),
            }
            for r in daily
        ]
        _write_parquet(market / "daily" / "2024.parquet", rows, schema=schema)
    else:
        _write_parquet(market / "daily" / "2024.parquet", daily)
    _write_parquet(
        market / "daily_basic" / "2024.parquet",
        [
            {"ts_code": "000001.SZ", "trade_date": "20240429"},
            {"ts_code": "000001.SZ", "trade_date": "20240430"},
        ],
    )


class TestCheck10Calendar:
    def test_aligned_pass(self, tmp_path):
        market = tmp_path / "market_data"
        _cal_fixture(market)
        res = TOOL.check_10(market, "20240430")
        assert res["status"] == "PASS", res["reason"]
        ev = res["evidence"]
        assert ev["n_open_days"] == 3
        assert ev["tables"]["daily"]["n_violations"] == 0
        assert ev["n_tz_violations"] == 0
        assert "Asia/Shanghai" in ev["timezone_statement"]

    def test_non_open_day_fails(self, tmp_path):
        market = tmp_path / "market_data"
        _cal_fixture(market, extra_daily_date="20240501")  # is_open=0
        res = TOOL.check_10(market, "20240430")
        assert res["status"] == "FAIL"
        assert res["evidence"]["tables"]["daily"]["n_violations"] == 1

    def test_tz_aware_column_fails(self, tmp_path):
        market = tmp_path / "market_data"
        _cal_fixture(market, tz_col=True)
        res = TOOL.check_10(market, "20240430")
        assert res["status"] == "FAIL"
        assert res["evidence"]["n_tz_violations"] >= 1
        assert "timestamp" in res["reason"]

    def test_missing_trade_cal_unknown(self, tmp_path):
        market = tmp_path / "market_data"
        _write_parquet(
            market / "daily" / "2024.parquet", [{"ts_code": "000001.SZ", "trade_date": "20240429"}]
        )
        _write_parquet(
            market / "daily_basic" / "2024.parquet",
            [{"ts_code": "000001.SZ", "trade_date": "20240429"}],
        )
        res = TOOL.check_10(market, "20240430")
        assert res["status"] == "UNKNOWN"
        assert "trade_cal" in res["reason"]


# ═════════════════════════════════════════════════════════════
# #5 center=True AST
# ═════════════════════════════════════════════════════════════
class TestCheck5CenterTrue:
    def _manifest(self, paths: list[str]) -> dict:
        return {"config_effective": {"run": {"strategy_paths": paths}}}

    def test_clean_strategy_pass(self, tmp_path):
        d = tmp_path / "strat"
        d.mkdir()
        (d / "s_ok.py").write_text(
            "def f(df):\n    return df.rolling(window=5, center=False).mean()\n", encoding="utf-8"
        )
        res = TOOL.check_5(tmp_path, self._manifest([str(d)]))
        assert res["status"] == "PASS", res["reason"]
        assert res["evidence"]["n_hits"] == 0

    @pytest.mark.parametrize(
        "code",
        [
            "def f(df):\n    return df.rolling(window=5, center=True).mean()\n",
            "def f(df):\n    return df.rolling(5, None, True).mean()\n",
            "def f():\n    center = True\n    return center\n",
        ],
    )
    def test_center_true_patterns_fail(self, tmp_path, code):
        d = tmp_path / "strat"
        d.mkdir()
        (d / "s_bad.py").write_text(code, encoding="utf-8")
        res = TOOL.check_5(tmp_path, self._manifest([str(d)]))
        assert res["status"] == "FAIL"
        assert res["evidence"]["n_hits"] >= 1
        assert res["evidence"]["samples"][0]["file"] == "s_bad.py"

    def test_no_run_unknown(self):
        res = TOOL.check_5(None, None)
        assert res["status"] == "UNKNOWN"
        assert res["reason"] == "no --run"


# ═════════════════════════════════════════════════════════════
# #9 VPP runtime / upper limit disclosure
# ═════════════════════════════════════════════════════════════
class TestCheck9Vpp:
    def _run(self, tmp_path, handler_params: dict | None, *, report: str | None = None) -> Path:
        manifest = {
            "run_id": "r_vpp",
            "config_effective": {
                "run": {"strategy_paths": []},
                "execution": {"handler": "next_open", "handler_params": handler_params},
            },
        }
        return _mk_run(tmp_path, snapshots=[], manifest=manifest, report=report)

    def test_compliant_run_pass(self, tmp_path):
        run_dir = self._run(
            tmp_path, {"volume_participation": 0.05}, report="<p>VPP 成交量参与率 5%</p>"
        )
        manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        res = TOOL.check_9(
            run_dir, manifest, manifest_text=(run_dir / "manifest.json").read_text(encoding="utf-8")
        )
        assert res["status"] == "PASS", res["reason"]
        ev = res["evidence"]
        assert ev["value"] == pytest.approx(0.05) and ev["within_limit"] is True
        assert ev["disclosed"] is True and "report.html" in ev["disclosure_found_in"]

    def test_over_limit_fails(self, tmp_path):
        run_dir = self._run(tmp_path, {"volume_participation": 0.35}, report="VPP")
        manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        res = TOOL.check_9(run_dir, manifest, manifest_text="")
        assert res["status"] == "FAIL"
        assert res["evidence"]["within_limit"] is False

    def test_none_value_fails(self, tmp_path):
        run_dir = self._run(tmp_path, {"volume_participation": None}, report="VPP")
        manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        res = TOOL.check_9(run_dir, manifest, manifest_text="")
        assert res["status"] == "FAIL"
        assert res["evidence"]["value"] is None

    def test_missing_disclosure_fails(self, tmp_path):
        run_dir = self._run(tmp_path, {"volume_participation": 0.05})
        manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        res = TOOL.check_9(run_dir, manifest, manifest_text="{}")
        assert res["status"] == "FAIL"
        assert "披露" in res["reason"]

    def test_no_run_unknown(self):
        res = TOOL.check_9(None, None)
        assert res["status"] == "UNKNOWN"
        assert res["reason"] == "no --run"


# ═════════════════════════════════════════════════════════════
# 工具级：退出码 / 确定性 / --only / 缺 --run UNKNOWN
# ═════════════════════════════════════════════════════════════
class TestToolCLI:
    def test_only_subset_and_byte_identical_twice(self, tmp_path):
        data_root = tmp_path / "data"
        data_root.mkdir()
        out1 = tmp_path / "out1.json"
        out2 = tmp_path / "out2.json"
        argv = ["--data-root", str(data_root), "--as-of", "20240430", "--only", "16", "--out"]
        assert TOOL.main([*argv, str(out1)]) == 0
        assert TOOL.main([*argv, str(out2)]) == 0
        assert out1.read_bytes() == out2.read_bytes()
        payload = json.loads(out1.read_text(encoding="utf-8"))
        assert set(payload) == {
            "schema_version",
            "as_of",
            "data_root",
            "results",
            "alerts",
            "whitelist",
            "notes",
            "summary",
        }
        assert payload["schema_version"] == "data_assertions.v1"
        assert payload["as_of"] == "20240430"
        assert [r["id"] for r in payload["results"]] == ["16"]
        assert payload["summary"] == {
            "n_pass": 1,
            "n_fail": 0,
            "n_unknown": 0,
            "n_skip": 0,
            "n_total": 1,
        }

    def test_fail_returns_1(self, tmp_path):
        data_root = _mk_market(tmp_path)
        market = data_root / "market_data"
        _write_parquet(
            market / "income" / "2024.parquet",
            [{"ts_code": "000002.SZ", "end_date": "20231231", "ann_date": "20230101"}],
        )
        rc = TOOL.main(["--data-root", str(data_root), "--as-of", "20240430", "--only", "15"])
        assert rc == 1

    def test_usage_errors_return_2(self, tmp_path, monkeypatch):
        data_root = _mk_market(tmp_path)
        # 未知 --only
        assert (
            TOOL.main(["--data-root", str(data_root), "--as-of", "20240430", "--only", "bogus"])
            == 2
        )
        # 非法 as-of
        assert (
            TOOL.main(["--data-root", str(data_root), "--as-of", "2024-04-30", "--only", "16"]) == 2
        )
        # --data-root 不存在
        assert (
            TOOL.main(
                ["--data-root", str(tmp_path / "nope"), "--as-of", "20240430", "--only", "16"]
            )
            == 2
        )
        # 缺 as-of 且无 trade_cal/daily → 无法推断
        assert TOOL.main(["--data-root", str(data_root), "--only", "16"]) == 2
        # --run 不存在
        assert (
            TOOL.main(
                [
                    "--data-root",
                    str(data_root),
                    "--as-of",
                    "20240430",
                    "--only",
                    "5",
                    "--run",
                    str(tmp_path / "no_run"),
                ]
            )
            == 2
        )

    def test_without_run_marks_5_and_9_unknown(self, tmp_path):
        data_root = _mk_market(tmp_path)
        payload = TOOL.run_checks(data_root=data_root, as_of="20240430", only=["5", "9"])
        by_id = {r["id"]: r for r in payload["results"]}
        assert by_id["5"]["status"] == "UNKNOWN" and by_id["5"]["reason"] == "no --run"
        assert by_id["9"]["status"] == "UNKNOWN" and by_id["9"]["reason"] == "no --run"
        assert payload["summary"]["n_pass"] == 0 and payload["summary"]["n_fail"] == 0

    def test_results_stable_order(self, tmp_path):
        data_root = _mk_market(tmp_path)
        payload = TOOL.run_checks(
            data_root=data_root, as_of="20240430", only=["18", "10", "5", "9", "16"]
        )
        ids = [r["id"] for r in payload["results"]]
        assert ids == ["5", "9", "10", "16", "18"]

    def test_known_gaps_not_modified_by_check(self):
        before = TOOL._sha256_file(TOOL._KNOWN_GAPS_PATH)
        res = TOOL.check_18()
        after = TOOL._sha256_file(TOOL._KNOWN_GAPS_PATH)
        assert before == after
        assert res["evidence"]["sha256_before"] == res["evidence"]["sha256_after"]


# ═════════════════════════════════════════════════════════════
# #19 stock_basic 退市一致性（REQ-20261218-01 D2-NF5）
# ═════════════════════════════════════════════════════════════
_STOCK_BASIC_SCHEMA = pa.schema(
    [
        ("ts_code", pa.string()),
        ("list_status", pa.string()),
        ("delist_date", pa.string()),
    ]
)


def _write_stock_basic(market: Path, rows: list[dict]) -> None:
    _write_parquet(market / "metadata" / "stock_basic.parquet", rows, schema=_STOCK_BASIC_SCHEMA)


def _write_exceptions(path: Path, entries: list[dict]) -> Path:
    path.write_text(
        json.dumps(
            {"schema_version": TOOL._EXCEPTIONS_SCHEMA_VERSION, "entries": entries},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


_EXC_VALID = {
    "id": "NF5-688496-20261219",
    "table": "stock_basic",
    "rule": "#19",
    "ts_code": "688496.SH",
    "reason": "合成注入测试",
    "review_by": "20270331",
}


class TestCheck19StockBasicDelistConsistency:
    def test_assertion_id_registered(self):
        assert "19" in TOOL.ASSERTION_IDS
        assert TOOL._META["19"][1].startswith("stock_basic")

    def test_real_db_pass_with_registered_exception(self):
        market = TOOL.default_data_root() / "market_data"
        if not (market / "metadata" / "stock_basic.parquet").is_file():
            pytest.skip("真实主库不可用")
        res = TOOL.check_19(market, "20261219")
        assert res["status"] == "PASS", res["reason"]
        ev = res["evidence"]
        assert ev["rows"] >= 5000
        assert ev["n_unregistered"] == 0
        assert ev["n_allowed"] in (0, 1)
        assert ev["list_status_counts"].get("D", 0) > 0

    def test_tmp_injected_mismatch_fails(self, tmp_path):
        market = tmp_path / "market_data"
        _write_stock_basic(
            market,
            [
                {"ts_code": "000001.SZ", "list_status": "L", "delist_date": None},
                {"ts_code": "688496.SH", "list_status": "L", "delist_date": "20261211"},
            ],
        )
        res = TOOL.check_19(market, "20261219", exceptions_path=tmp_path / "none.json")
        assert res["status"] == "FAIL"
        assert res["evidence"]["n_unregistered"] == 1
        assert res["evidence"]["samples"][0]["ts_code"] == "688496.SH"
        assert res["evidence"]["samples"][0]["kind"] == "delist_date_not_D"

    def test_tmp_exception_hit_passes(self, tmp_path):
        market = tmp_path / "market_data"
        _write_stock_basic(
            market,
            [
                {"ts_code": "000001.SZ", "list_status": "L", "delist_date": None},
                {"ts_code": "688496.SH", "list_status": "L", "delist_date": "20261211"},
            ],
        )
        exc = _write_exceptions(tmp_path / "exc.json", [_EXC_VALID])
        res = TOOL.check_19(market, "20261219", exceptions_path=exc)
        assert res["status"] == "PASS", res["reason"]
        assert res["evidence"]["n_allowed"] == 1
        assert res["evidence"]["used_exceptions"] == ["NF5-688496-20261219"]

    def test_tmp_expired_exception_fails(self, tmp_path):
        market = tmp_path / "market_data"
        _write_stock_basic(
            market,
            [
                {"ts_code": "000001.SZ", "list_status": "L", "delist_date": None},
                {"ts_code": "688496.SH", "list_status": "L", "delist_date": "20261211"},
            ],
        )
        expired = dict(_EXC_VALID, review_by="20260101")
        exc = _write_exceptions(tmp_path / "exc_exp.json", [expired])
        res = TOOL.check_19(market, "20261219", exceptions_path=exc)
        assert res["status"] == "FAIL"
        assert res["evidence"]["expired_exceptions"] == ["NF5-688496-20261219"]
        assert res["evidence"]["n_unregistered"] == 1

    def test_tmp_unused_exception_is_stale_note_not_fail(self, tmp_path):
        market = tmp_path / "market_data"
        _write_stock_basic(
            market, [{"ts_code": "000001.SZ", "list_status": "L", "delist_date": None}]
        )
        exc = _write_exceptions(tmp_path / "exc.json", [_EXC_VALID])
        res = TOOL.check_19(market, "20261219", exceptions_path=exc)
        assert res["status"] == "PASS"
        assert res["evidence"]["stale_exceptions"] == ["NF5-688496-20261219"]

    def test_tmp_d_missing_delist_date_fails(self, tmp_path):
        market = tmp_path / "market_data"
        _write_stock_basic(
            market,
            [
                {"ts_code": "000001.SZ", "list_status": "L", "delist_date": None},
                {"ts_code": "600002.SH", "list_status": "D", "delist_date": None},
            ],
        )
        res = TOOL.check_19(market, "20261219", exceptions_path=tmp_path / "none.json")
        assert res["status"] == "FAIL"
        assert res["evidence"]["samples"][0]["kind"] == "D_missing_delist_date"

    def test_tmp_missing_table_unknown(self, tmp_path):
        market = tmp_path / "market_data"
        market.mkdir(parents=True)
        res = TOOL.check_19(market, "20261219", exceptions_path=tmp_path / "none.json")
        assert res["status"] == "UNKNOWN"

    def test_tmp_missing_column_unknown(self, tmp_path):
        market = tmp_path / "market_data"
        _write_parquet(
            market / "metadata" / "stock_basic.parquet",
            [{"ts_code": "000001.SZ", "list_status": "L"}],
        )
        res = TOOL.check_19(market, "20261219", exceptions_path=tmp_path / "none.json")
        assert res["status"] == "UNKNOWN"

    def test_malformed_exception_file_rc2(self, tmp_path, monkeypatch):
        data_root = _mk_market(tmp_path)
        market = data_root / "market_data"
        _write_stock_basic(
            market, [{"ts_code": "000001.SZ", "list_status": "L", "delist_date": None}]
        )
        bad = tmp_path / "bad_exc.json"
        bad.write_text(
            json.dumps(
                {
                    "schema_version": TOOL._EXCEPTIONS_SCHEMA_VERSION,
                    "entries": [
                        {
                            "id": "X",
                            "table": "stock_basic",
                            "rule": "#19",
                            "ts_code": "000001.SZ",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(TOOL, "_EXCEPTIONS_PATH", bad)
        rc = TOOL.main(["--data-root", str(data_root), "--as-of", "20261219", "--only", "19"])
        assert rc == 2

    def test_run_checks_orders_19_after_16(self, tmp_path):
        data_root = _mk_market(tmp_path)
        payload = TOOL.run_checks(data_root=data_root, as_of="20261219", only=["19", "16"])
        assert [r["id"] for r in payload["results"]] == ["16", "19"]
        assert payload["results"][1]["status"] == "UNKNOWN"

    def test_self_test_19_cases_pass(self, capsys):
        payload = TOOL.run_self_test_19()
        assert payload["n_fail"] == 0 and payload["n_pass"] == payload["n_cases"] == 5
        assert TOOL.main(["--self-test"]) == 0
        out = capsys.readouterr().out
        assert "self-test: 5/5 pass" in out
        assert "self-test #19: 5/5 pass" in out


# ═════════════════════════════════════════════════════════════
# C3 新增：#1 PIT ST 历史口径 + 退市窗口数据面（REQ-20261220-01）
# ═════════════════════════════════════════════════════════════
_STOCK_BASIC_FULL_SCHEMA = pa.schema(
    [
        ("ts_code", pa.string()),
        ("list_date", pa.string()),
        ("delist_date", pa.string()),
        ("list_status", pa.string()),
    ]
)
_NAMECHANGE_SCHEMA = pa.schema(
    [
        ("ts_code", pa.string()),
        ("name", pa.string()),
        ("start_date", pa.string()),
        ("end_date", pa.string()),
    ]
)


def _mk_check1_fixture(
    tmp_path: Path,
    *,
    report: dict | None = None,
    st_names: tuple[str, ...] = ("ST甲", "正常乙"),
    with_stock_basic: bool = True,
    with_namechange: bool = True,
) -> tuple[Path, Path]:
    market = tmp_path / "market_data"
    market.mkdir(parents=True, exist_ok=True)
    if with_stock_basic:
        _write_parquet(
            market / "metadata" / "stock_basic.parquet",
            [
                {
                    "ts_code": "000001.SZ",
                    "list_date": "20000101",
                    "delist_date": None,
                    "list_status": "L",
                }
            ],
            schema=_STOCK_BASIC_FULL_SCHEMA,
        )
    if with_namechange:
        _write_parquet(
            market / "namechange" / "2024.parquet",
            [
                {
                    "ts_code": "000001.SZ",
                    "name": name,
                    "start_date": "20240101",
                    "end_date": "",
                }
                for name in st_names
            ],
            schema=_NAMECHANGE_SCHEMA,
        )
    run_dir = tmp_path / "run_1"
    run_dir.mkdir(parents=True, exist_ok=True)
    payload = {"st_source": "namechange", "st_pairs_count": 0} if report is None else report
    (run_dir / "data_quality_report.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    return run_dir, market


class TestCheck1PitStData:
    def test_positive_pass_and_evidence(self, tmp_path):
        run_dir, market = _mk_check1_fixture(tmp_path)
        res = TOOL.check_1(run_dir, market)
        assert res["status"] == "PASS", res["reason"]
        assert set(res["evidence"]) == {
            "st_source",
            "st_pairs_count",
            "namechange_st_rows",
            "stock_basic_columns",
        }
        assert res["evidence"]["st_source"] == "namechange"
        assert res["evidence"]["namechange_st_rows"] == 1
        assert "list_status" in res["evidence"]["stock_basic_columns"]

    @pytest.mark.parametrize(
        "report",
        [
            {"st_pairs_count": 0},
            {"st_source": "other", "st_pairs_count": 0},
            {"st_source": "namechange", "st_pairs_count": -1},
            {"st_source": "namechange", "st_pairs_count": True},
        ],
    )
    def test_negative_bad_st_report_fails(self, tmp_path, report):
        run_dir, market = _mk_check1_fixture(tmp_path, report=report)
        res = TOOL.check_1(run_dir, market)
        assert res["status"] == "FAIL"
        assert "st_" in res["reason"]

    def test_negative_no_st_rows_fails(self, tmp_path):
        run_dir, market = _mk_check1_fixture(tmp_path, st_names=("正常甲", "正常乙"))
        res = TOOL.check_1(run_dir, market)
        assert res["status"] == "FAIL"
        assert "PIT ST 历史无源" in res["reason"]

    def test_missing_stock_basic_unknown(self, tmp_path):
        run_dir, market = _mk_check1_fixture(tmp_path, with_stock_basic=False)
        res = TOOL.check_1(run_dir, market)
        assert res["status"] == "UNKNOWN"

    def test_missing_namechange_unknown(self, tmp_path):
        run_dir, market = _mk_check1_fixture(tmp_path, with_namechange=False)
        res = TOOL.check_1(run_dir, market)
        assert res["status"] == "UNKNOWN"

    def test_no_run_unknown(self):
        res = TOOL.check_1(None, Path("unused"))
        assert res["status"] == "UNKNOWN"
        assert res["reason"] == "no --run"


# ═════════════════════════════════════════════════════════════
# C3 新增：#3 数据层复权字段命名守卫
# ═════════════════════════════════════════════════════════════
_PRICE_NOMINAL = ("ts_code", "trade_date", "open", "high", "low", "close", "pre_close")
_FACTOR_COLUMNS = ("ts_code", "trade_date", "adj_factor")


def _mk_check3_fixture(
    tmp_path: Path,
    *,
    extra_columns: dict[str, list[str]] | None = None,
    skip_factor: str | None = None,
    drop_column: tuple[str, str] | None = None,
) -> Path:
    market = tmp_path / "market_data"
    for table in ("daily", "fund_daily", "index_daily"):
        cols = list(_PRICE_NOMINAL)
        if drop_column is not None and drop_column[0] == table:
            cols = [c for c in cols if c != drop_column[1]]
        cols.extend((extra_columns or {}).get(table, []))
        _write_parquet(
            market / table / "2024.parquet", [], schema=pa.schema([(c, pa.string()) for c in cols])
        )
    for table in ("adj_factor", "fund_adj"):
        if table == skip_factor:
            continue
        _write_parquet(
            market / table / "2024.parquet",
            [],
            schema=pa.schema([(c, pa.string()) for c in _FACTOR_COLUMNS]),
        )
    return market


class TestCheck3AdjustedColumnGuard:
    def test_positive_pass_and_evidence(self, tmp_path):
        market = _mk_check3_fixture(tmp_path)
        res = TOOL.check_3(market)
        assert res["status"] == "PASS", res["reason"]
        assert set(res["evidence"]) == {"tables_checked", "forbidden_hits", "factor_tables"}
        assert res["evidence"]["tables_checked"] == ["daily", "fund_daily", "index_daily"]
        assert res["evidence"]["forbidden_hits"] == []
        assert res["evidence"]["factor_tables"] == ["adj_factor", "fund_adj"]

    @pytest.mark.parametrize("bad_col", ["close_qfq", "close_fwd", "adj_close", "adjusted_close"])
    def test_negative_forbidden_adjusted_column_fails(self, tmp_path, bad_col):
        market = _mk_check3_fixture(tmp_path, extra_columns={"daily": [bad_col]})
        res = TOOL.check_3(market)
        assert res["status"] == "FAIL"
        assert res["evidence"]["forbidden_hits"][0]["table"] == "daily"
        assert res["evidence"]["forbidden_hits"][0]["column"] == bad_col
        assert "禁止落库调整后/前复权价格列" in res["reason"]

    def test_missing_factor_table_unknown(self, tmp_path):
        market = _mk_check3_fixture(tmp_path, skip_factor="adj_factor")
        res = TOOL.check_3(market)
        assert res["status"] == "UNKNOWN"
        assert "adj_factor" in res["reason"]

    def test_missing_nominal_column_unknown(self, tmp_path):
        market = _mk_check3_fixture(tmp_path, drop_column=("index_daily", "pre_close"))
        res = TOOL.check_3(market)
        assert res["status"] == "UNKNOWN"
        assert "pre_close" in res["reason"]


# ═════════════════════════════════════════════════════════════
# C3 新增：#4 研究代码 report_date 静态守卫
# ═════════════════════════════════════════════════════════════
class TestCheck4ReportDateGuard:
    def _manifest(self, paths: list[str]) -> dict:
        return {"config_effective": {"run": {"strategy_paths": paths}}}

    def test_positive_ann_date_pass(self, tmp_path):
        d = tmp_path / "strat"
        d.mkdir()
        (d / "s_ok.py").write_text(
            "def f(df, fin):\n    return df.merge(fin, on='ann_date')\n", encoding="utf-8"
        )
        res = TOOL.check_4(tmp_path, self._manifest([str(d)]))
        assert res["status"] == "PASS", res["reason"]
        assert res["evidence"]["n_hits"] == 0
        assert res["evidence"]["files_scanned"] >= 1

    @pytest.mark.parametrize(
        "code",
        [
            "def f(df, x):\n    return df.merge(x, on='report_date')\n",
            "def f(df):\n    return df['report_date']\n",
            "def f(df):\n    return df.report_date\n",
            "def f(report_date):\n    return report_date\n",
            "def f(df, x):\n    return df.merge(x, report_date='20240101')\n",
        ],
    )
    def test_negative_report_date_patterns_fail(self, tmp_path, code):
        d = tmp_path / "strat"
        d.mkdir()
        (d / "s_bad.py").write_text(code, encoding="utf-8")
        res = TOOL.check_4(tmp_path, self._manifest([str(d)]))
        assert res["status"] == "FAIL"
        assert res["evidence"]["n_hits"] >= 1
        assert res["evidence"]["samples"][0]["file"] == "s_bad.py"
        assert "禁止 report_date" in res["reason"]

    def test_syntax_error_recorded_not_fail(self, tmp_path):
        d = tmp_path / "strat"
        d.mkdir()
        (d / "s_broken.py").write_text("def f(:\n    pass\n", encoding="utf-8")
        res = TOOL.check_4(tmp_path, self._manifest([str(d)]))
        assert res["status"] == "PASS"
        assert res["evidence"]["parse_errors"]
        assert res["evidence"]["n_hits"] == 0

    def test_no_run_unknown(self):
        res = TOOL.check_4(None, None)
        assert res["status"] == "UNKNOWN"
        assert res["reason"] == "no --run"


# ═════════════════════════════════════════════════════════════
# C3 新增：#8 可交易池/限价质检披露
# ═════════════════════════════════════════════════════════════
_CLAUSE_KEYS = (
    "missing_prev_row",
    "ipo_anchor",
    "bse_segment",
    "neeq_period",
    "delisting_period",
)


def _dq_payload() -> dict:
    return {
        "ok": True,
        "rules": [
            {"rule": "CC-1", "ok": True, "findings": []},
            {"rule": "CC-2", "ok": True, "findings": []},
            {"rule": "CC-3", "ok": True, "findings": []},
            {
                "rule": "CC-5",
                "ok": True,
                "findings": [{"rule": "CC-5-NP", "n": 2}],
            },
        ],
        "extra": {
            "full_day_suspensions": 0,
            "clauses": {key: {"n": 0} for key in _CLAUSE_KEYS},
        },
    }


def _mk_check8_run(tmp_path: Path, payload: dict | None) -> Path:
    run_dir = tmp_path / "run_8"
    run_dir.mkdir(parents=True, exist_ok=True)
    if payload is not None:
        (run_dir / "data_quality_report.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
    return run_dir


class TestCheck8QualityDisclosure:
    def test_positive_pass_and_evidence(self, tmp_path):
        run_dir = _mk_check8_run(tmp_path, _dq_payload())
        res = TOOL.check_8(run_dir)
        assert res["status"] == "PASS", res["reason"]
        assert set(res["evidence"]) == {
            "ok",
            "rules_checked",
            "cc5_np_findings",
            "full_day_suspensions",
            "clauses_present",
        }
        assert res["evidence"]["ok"] is True
        assert res["evidence"]["rules_checked"] == ["CC-1", "CC-2", "CC-3", "CC-5"]
        assert res["evidence"]["cc5_np_findings"] == 1
        assert res["evidence"]["full_day_suspensions"] == 0
        assert len(res["evidence"]["clauses_present"]) == 5

    def test_negative_ok_false_fails(self, tmp_path):
        payload = _dq_payload()
        payload["ok"] = False
        res = TOOL.check_8(_mk_check8_run(tmp_path, payload))
        assert res["status"] == "FAIL"

    def test_negative_missing_cc5_fails(self, tmp_path):
        payload = _dq_payload()
        payload["rules"] = [r for r in payload["rules"] if r["rule"] != "CC-5"]
        res = TOOL.check_8(_mk_check8_run(tmp_path, payload))
        assert res["status"] == "FAIL"
        assert "CC-5" in res["reason"]

    def test_negative_cc5_blocking_finding_fails(self, tmp_path):
        payload = _dq_payload()
        payload["rules"][3]["findings"].append({"rule": "CC-5-LIMIT", "n": 1})
        res = TOOL.check_8(_mk_check8_run(tmp_path, payload))
        assert res["status"] == "FAIL"
        assert "阻断 finding" in res["reason"]

    def test_negative_missing_full_day_suspensions_fails(self, tmp_path):
        payload = _dq_payload()
        del payload["extra"]["full_day_suspensions"]
        res = TOOL.check_8(_mk_check8_run(tmp_path, payload))
        assert res["status"] == "FAIL"
        assert "full_day_suspensions" in res["reason"]

    def test_negative_missing_clause_fails(self, tmp_path):
        payload = _dq_payload()
        del payload["extra"]["clauses"]["neeq_period"]
        res = TOOL.check_8(_mk_check8_run(tmp_path, payload))
        assert res["status"] == "FAIL"
        assert "neeq_period" in res["reason"]

    def test_negative_bool_full_day_suspensions_fails(self, tmp_path):
        payload = _dq_payload()
        payload["extra"]["full_day_suspensions"] = True
        res = TOOL.check_8(_mk_check8_run(tmp_path, payload))
        assert res["status"] == "FAIL"

    def test_missing_report_fails(self, tmp_path):
        res = TOOL.check_8(_mk_check8_run(tmp_path, None))
        assert res["status"] == "FAIL"

    def test_no_run_unknown(self):
        res = TOOL.check_8(None)
        assert res["status"] == "UNKNOWN"
        assert res["reason"] == "no --run"


# ═════════════════════════════════════════════════════════════
# C3 新增：#17 run 级 data_version + 表级指纹强制断言
# ═════════════════════════════════════════════════════════════
def _dv_manifest() -> dict:
    return {
        "data_version": {
            "anchor_date": "20261130",
            "content_hash": "sha256:0123456789abcdef",
            "tables": ["daily", "adj_factor"],
            "tables_detail": {
                "daily": {
                    "table": "daily",
                    "row_count": 100,
                    "sample_hash": "a" * 16,
                    "fingerprint_version": 2,
                },
                "adj_factor": {
                    "table": "adj_factor",
                    "row_count": 50,
                    "sample_hash": "0123456789abcdef",
                    "fingerprint_version": 2,
                },
            },
        }
    }


def _mk_check17_run(tmp_path: Path, manifest: dict | None) -> Path:
    run_dir = tmp_path / "run_17"
    run_dir.mkdir(parents=True, exist_ok=True)
    if manifest is not None:
        (run_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )
    return run_dir


class TestCheck17DataVersionFingerprint:
    def test_positive_pass_and_evidence(self, tmp_path):
        run_dir = _mk_check17_run(tmp_path, _dv_manifest())
        res = TOOL.check_17(run_dir)
        assert res["status"] == "PASS", res["reason"]
        assert set(res["evidence"]) == {"anchor_date", "content_hash", "n_tables", "tables"}
        assert res["evidence"]["anchor_date"] == "20261130"
        assert res["evidence"]["n_tables"] == 2
        assert res["evidence"]["tables"] == ["daily", "adj_factor"]

    def test_negative_missing_data_version_fails(self, tmp_path):
        res = TOOL.check_17(_mk_check17_run(tmp_path, {"run_id": "r"}))
        assert res["status"] == "FAIL"

    @pytest.mark.parametrize(
        "mutate",
        [
            lambda m: m["data_version"].update({"tables": []}),
            lambda m: m["data_version"].update({"tables_detail": {}}),
            lambda m: m["data_version"]["tables_detail"]["daily"].update({"row_count": 0}),
            lambda m: m["data_version"]["tables_detail"]["daily"].update({"sample_hash": "short"}),
            lambda m: m["data_version"]["tables_detail"]["daily"].update(
                {"fingerprint_version": 1}
            ),
            lambda m: m["data_version"]["tables_detail"]["daily"].update({"table": "other"}),
            lambda m: m["data_version"].update({"anchor_date": "2026-11-30"}),
            lambda m: m["data_version"].update({"content_hash": "md5:abc"}),
        ],
    )
    def test_negative_violations_fail(self, tmp_path, mutate):
        manifest = _dv_manifest()
        mutate(manifest)
        res = TOOL.check_17(_mk_check17_run(tmp_path, manifest))
        assert res["status"] == "FAIL"

    def test_missing_manifest_file_fails(self, tmp_path):
        res = TOOL.check_17(_mk_check17_run(tmp_path, None))
        assert res["status"] == "FAIL"

    def test_no_run_unknown(self):
        res = TOOL.check_17(None)
        assert res["status"] == "UNKNOWN"
        assert res["reason"] == "no --run"


# ═════════════════════════════════════════════════════════════
# C3 工具级：15 项 ID / 无 --run 6 项 UNKNOWN / 排序 / NF5 清理
# ═════════════════════════════════════════════════════════════
class TestC3ToolWiring:
    def test_assertion_ids_and_meta_15(self):
        assert TOOL.ASSERTION_IDS == (
            "1",
            "2",
            "3",
            "4",
            "5",
            "8",
            "9",
            "10",
            "13",
            "14",
            "15",
            "16",
            "17",
            "18",
            "19",
        )
        assert len(TOOL.ASSERTION_IDS) == 15
        assert len(TOOL.ALL_IDS) == 18
        for cid in ("1", "3", "4", "8", "17"):
            assert cid in TOOL._META and TOOL._META[cid][1]

    def test_only_parses_new_ids(self):
        assert TOOL._parse_only("1,3,4,8,17") == ["1", "3", "4", "8", "17"]
        with pytest.raises(TOOL.AssertionConfigError):
            TOOL._parse_only("1,bogus")

    def test_without_run_six_run_scope_unknown(self, tmp_path):
        data_root = _mk_market(tmp_path)
        payload = TOOL.run_checks(
            data_root=data_root, as_of="20240430", only=["1", "4", "5", "8", "9", "17"]
        )
        assert payload["summary"]["n_unknown"] == 6
        assert payload["summary"]["n_pass"] == 0 and payload["summary"]["n_fail"] == 0
        for res in payload["results"]:
            assert res["status"] == "UNKNOWN" and res["reason"] == "no --run"

    def test_results_order_with_new_ids(self, tmp_path):
        data_root = _mk_market(tmp_path)
        payload = TOOL.run_checks(
            data_root=data_root, as_of="20240430", only=["17", "8", "4", "3", "1"]
        )
        assert [r["id"] for r in payload["results"]] == ["1", "3", "4", "8", "17"]

    def test_nf5_exceptions_file_cleared(self):
        payload = json.loads(TOOL._EXCEPTIONS_PATH.read_text(encoding="utf-8"))
        assert payload == {"schema_version": "data_assertions_exceptions.v1", "entries": []}
        loaded = TOOL._load_assertion_exceptions("20261220")
        assert loaded["entries"] == []
        assert loaded["effective"] == [] and loaded["expired"] == []
