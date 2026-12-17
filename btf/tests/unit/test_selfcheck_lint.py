# -*- coding: utf-8 -*-
"""静态 lint 单测（T6/#3/#9/#10/#13：禁用写法必检出、合规样本 0 误报、白名单、扫描根）。"""

from __future__ import annotations

import pytest
from btf.analytics import selfcheck as sc
from btf.app.services import collect_lint_sources

pytestmark = [pytest.mark.l1]

BAD_SAMPLE = """\
import numpy as np
from sklearn.preprocessing import StandardScaler


def bad(df):
    a = df["x"].mean()
    s = StandardScaler()
    s.fit(a)
    w = winsorize(a)
    r = df["x"].rolling(5).mean()
    f = df["x"].fillna(method="bfill")
    g = df["x"].ffill()
    h = df.adj_close
    return a, w, r, f, g, h
"""

GOOD_SAMPLE = """\
import numpy as np


def ok(df):
    a = df.rolling(20, min_periods=20).mean()
    b = df.expanding(min_periods=5).std()
    c = df.groupby("date")["x"].transform("mean")
    w = df["x"].iloc[-20:]
    d = w.mean()
    wins = df["x"][df["x"] > 0]
    e = wins.mean()
    losses = -df["x"][df["x"] < 0]
    f = losses.mean()
    g = float(np.std(w, ddof=1))
    return a, b, c, d, e, f, g
"""


def _rules(findings):
    return {f["rule"] for f in findings}


def _payload(**overrides):
    base = {
        "run_id": "r1",
        "as_of": "2026-12-17",
        "manifest": {
            "config_effective": {
                "run": {"strategy": "m:C", "strategy_paths": ["x"], "price_view": "nominal"}
            }
        },
        "metrics": {},
        "snapshots": [],
        "fills": [],
        "trades": [],
        "events": [],
        "n": {
            "narrow": 0,
            "broad": 0,
            "used": None,
            "records_total": 0,
            "records_for_strategy": 0,
            "available": False,
        },
        "ledger_error": None,
        "junit": [],
        "junit_errors": [],
        "evidence": {},
        "evidence_files": [],
        "signoffs": [],
        "sources": {"strategy/m.py": GOOD_SAMPLE},
        "scan": {"scanned_files": 1, "strategy_source_missing": False},
        "whitelist": {
            "source": "tools/selfcheck_whitelist.json",
            "ok": True,
            "data": {"schema_version": "selfcheck_whitelist.v1", "entries": []},
            "error": "",
        },
    }
    base.update(overrides)
    return base


class TestLintRules:
    def test_bad_sample_triggers_all_rule_families(self):
        findings = sc.lint_sources({"strategy/bad.py": BAD_SAMPLE})
        assert {
            "FULL_SAMPLE_STAT",
            "SCALER_FIT",
            "WINSORIZE_FULL",
            "ROLLING_NO_MIN_PERIODS",
            "BFILL_FFILL",
            "ADJ_PRICE_FIELD",
        } <= _rules(findings)

    def test_window_and_slice_sample_has_zero_false_positive(self):
        assert sc.lint_sources({"strategy/good.py": GOOD_SAMPLE}) == []

    def test_fillna_backfill_and_pad_detected(self):
        for method in ("bfill", "backfill", "ffill", "pad"):
            src = f'def f(df):\n    return df["x"].fillna(method="{method}")\n'
            assert "BFILL_FFILL" in _rules(sc.lint_sources({"strategy/x.py": src})), method

    def test_comments_and_strings_not_matched(self):
        src = (
            "# df.mean() StandardScaler() rolling(5) bfill adj_close\n"
            'TEXT = "df.mean() winsorize adj_factor"\n'
        )
        assert sc.lint_sources({"strategy/c.py": src}) == []

    def test_adj_price_rule_scoped_to_strategy_sources_not_core(self):
        src = "def f(df):\n    return df.adj_factor\n"
        assert "ADJ_PRICE_FIELD" not in _rules(sc.lint_sources({"btf/data/adjust.py": src}))
        assert "ADJ_PRICE_FIELD" in _rules(sc.lint_sources({"strategy/s.py": src}))
        assert "ADJ_PRICE_FIELD" in _rules(sc.lint_sources({"examples/ex.py": src}))

    def test_parse_error_is_a_finding_not_skipped(self):
        findings = sc.lint_sources({"strategy/broken.py": "def f(:\n"})
        assert findings and findings[0]["rule"] == "PARSE_ERROR"

    def test_real_btf_package_baseline_zero_findings(self):
        sources, scan = collect_lint_sources({})
        assert scan["strategy_source_missing"] is True
        assert scan["scanned_files"] > 50
        assert sc.lint_sources(sources) == []


class TestCrossSectionAndMinPeriods:
    """#10 required test：跨截面按日标准化 / expanding 显式 min_periods 夹具。"""

    @staticmethod
    def _cross_section_zscore(rows):
        """按日单独标准化（不使用全样本均值/方差）。"""
        by_date = {}
        for date, sym, value in rows:
            by_date.setdefault(date, []).append((sym, value))
        out = {}
        for date, pairs in by_date.items():
            vals = [v for _, v in pairs]
            mean = sum(vals) / len(vals)
            var = sum((v - mean) ** 2 for v in vals) / len(vals)
            sd = var**0.5
            for sym, v in pairs:
                out[(date, sym)] = (v - mean) / sd if sd > 0 else 0.0
        return out

    @staticmethod
    def _expanding_mean(values, min_periods):
        out = []
        for i in range(len(values)):
            window = values[: i + 1]
            if len(window) < min_periods:
                out.append(None)
            else:
                out.append(sum(window) / len(window))
        return out

    def test_cross_section_standardization_and_expanding_min_periods(self):
        rows = [
            ("2026-01-05", "A", 1.0),
            ("2026-01-05", "B", 3.0),
            ("2026-01-06", "A", 2.0),
            ("2026-01-06", "B", 6.0),
        ]
        z = self._cross_section_zscore(rows)
        assert z[("2026-01-05", "A")] == pytest.approx(-1.0)
        assert z[("2026-01-05", "B")] == pytest.approx(1.0)
        assert z[("2026-01-06", "A")] == pytest.approx(-1.0)
        exp = self._expanding_mean([1.0, 2.0, 3.0, 4.0], min_periods=3)
        assert exp[:2] == [None, None]
        assert exp[2] == pytest.approx(2.0) and exp[3] == pytest.approx(2.5)
        compliant = (
            "def f(df):\n"
            '    z = df.groupby("date")["x"].transform("mean")\n'
            "    e = df.expanding(min_periods=5).mean()\n"
            "    return z, e\n"
        )
        assert sc.lint_sources({"strategy/ok.py": compliant}) == []
        missing = 'def f(df):\n    return df.groupby("date")["x"].rolling(5).mean()\n'
        assert "ROLLING_NO_MIN_PERIODS" in _rules(sc.lint_sources({"strategy/bad.py": missing}))


class TestWhitelistAndSources:
    def _wl(self, entries):
        return {
            "source": "evidence/lint_whitelist.json",
            "ok": True,
            "data": {"schema_version": "selfcheck_whitelist.v1", "entries": entries},
            "error": "",
        }

    def test_whitelist_active_entry_exempts_finding(self):
        payload = _payload(
            sources={"strategy/bad.py": 'def f(df):\n    return df["x"].mean()\n'},
            whitelist=self._wl(
                [
                    {
                        "file": "strategy/bad.py",
                        "rule": "FULL_SAMPLE_STAT",
                        "reason": "已评审：因果 expanding",
                        "expires": "2027-06-30",
                    }
                ]
            ),
        )
        item9 = sc.evaluate(payload)["items"][8]
        assert item9["status"] == "PASS"
        assert item9["metrics"]["whitelist_applied"]
        assert item9["metrics"]["whitelist_expired"] == []

    def test_expired_whitelist_does_not_exempt(self):
        payload = _payload(
            sources={"strategy/bad.py": 'def f(df):\n    return df["x"].mean()\n'},
            whitelist=self._wl(
                [
                    {
                        "file": "strategy/bad.py",
                        "rule": "FULL_SAMPLE_STAT",
                        "reason": "过期",
                        "expires": "2026-12-16",
                    }
                ]
            ),
        )
        item9 = sc.evaluate(payload)["items"][8]
        assert item9["status"] == "FAIL"
        assert item9["reason_code"] == "lint_findings"
        assert item9["metrics"]["whitelist_expired"]

    def test_invalid_whitelist_entry_is_global_error(self):
        payload = _payload(whitelist=self._wl([{"file": "a.py", "rule": "FULL_SAMPLE_STAT"}]))
        report = sc.evaluate(payload)
        assert report["errors"]
        assert sc.exit_code(report) == 1

    def test_unknown_rule_warning_recorded(self):
        payload = _payload(
            whitelist=self._wl(
                [
                    {
                        "file": "strategy/m.py",
                        "rule": "MADE_UP_RULE",
                        "reason": "x",
                        "expires": "2027-01-01",
                    }
                ]
            )
        )
        item9 = sc.evaluate(payload)["items"][8]
        assert item9["status"] == "PASS"
        assert item9["metrics"]["whitelist_warnings"]

    def test_strategy_source_missing_fails_lint_items(self):
        payload = _payload(scan={"scanned_files": 90, "strategy_source_missing": True})
        report = sc.evaluate(payload)
        for idx in (2, 8, 9, 12):  # #3/#9/#10/#13
            assert report["items"][idx]["reason_code"] in (
                "strategy_source_missing",
                "missing_evidence",
            )
        assert report["items"][8]["reason_code"] == "strategy_source_missing"

    def test_zero_scanned_files_fails(self):
        payload = _payload(
            sources={},
            scan={"scanned_files": 0, "strategy_source_missing": False},
        )
        item9 = sc.evaluate(payload)["items"][8]
        assert item9["status"] == "FAIL"
        assert item9["reason_code"] == "no_source_scanned"

    def test_fill_policy_none_passes_without_signoff(self):
        payload = _payload(
            evidence={
                "fill_policy.json": {
                    "ok": True,
                    "error": "",
                    "data": {
                        "schema_version": "fill_policy.v1",
                        "policy": "none",
                        "scope": "全区间无填充",
                        "covers_future_observations": False,
                        "reason": "",
                    },
                }
            }
        )
        item13 = sc.evaluate(payload)["items"][12]
        assert item13["status"] == "PASS"

    def test_collect_lint_sources_scans_strategy_and_excludes_tests_tools(self, tmp_path):
        pkg = tmp_path / "pkg"
        (pkg / "btf").mkdir(parents=True)
        (pkg / "btf" / "core.py").write_text("X = 1\n", encoding="utf-8")
        for skipped in ("tests", "tools", "benchmarks", "__pycache__", "btf_datasets"):
            d = pkg / skipped
            d.mkdir()
            (d / "bad.py").write_text('def f(df):\n    return df["x"].mean()\n', encoding="utf-8")
        strat = tmp_path / "strat"
        (strat / "acme").mkdir(parents=True)
        (strat / "acme" / "mod.py").write_text(
            'def f(df):\n    return df["x"].mean()\n', encoding="utf-8"
        )
        sources, scan = collect_lint_sources(
            {"strategy": "acme.mod:Alpha", "strategy_paths": [str(strat)]},
            package_root=pkg,
        )
        assert set(sources) == {"btf/core.py", "strategy/acme/mod.py"}
        assert scan == {
            "scanned_files": 2,
            "strategy_files": 1,
            "strategy_source_missing": False,
        }

    def test_collect_lint_sources_missing_strategy_flags(self, tmp_path):
        pkg = tmp_path / "pkg"
        (pkg / "btf").mkdir(parents=True)
        (pkg / "btf" / "core.py").write_text("X = 1\n", encoding="utf-8")
        sources, scan = collect_lint_sources(
            {"strategy": "acme.mod:Alpha", "strategy_paths": [str(tmp_path / "nope")]},
            package_root=pkg,
        )
        assert "strategy/acme/mod.py" not in sources
        assert scan["strategy_source_missing"] is True
