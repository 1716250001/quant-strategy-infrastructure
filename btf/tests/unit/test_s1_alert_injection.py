# -*- coding: utf-8 -*-
"""L1 单测：3 类分钟级告警合成注入（REQ-20261218-02 D3 / B2；`tools/check_data_assertions.py`）。

覆盖 03 §14.3 / §14.4：
    - alert_dup：重复主键 >1‰ 触发 / 恰 =1‰ 不触发（边界）；
    - alert_quiet：零量 K 线触发 + **15m 等价语义**（docstring / evidence / notes 三处）；
    - alert_monotonic：乱序/回退触发（同文件 + 跨分区）；
    - 干净样本不触发；白名单四元组（生效豁免 / 过期 FAIL 不豁免 / 坏四元组 rc=2）；
    - `--self-test` rc 0；同数据同参数两次 `--out` 逐字节一致。
合成注入只写 `tmp_path`。
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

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
AS_OF = "20261218"


def _write_15m(data_root: Path, part: str, rows: list[dict]) -> Path:
    d = data_root / "sina_15m" / "parquet" / "daily" / part
    d.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pylist(
        [
            {
                "code": r["code"],
                "day": r["day"],
                "volume": r["volume"],
            }
            for r in rows
        ]
    )
    path = d / "data.parquet"
    pq.write_table(table, path)
    return path


def _clean_rows() -> list[dict]:
    rows = []
    for code in ("000001.SZ", "000002.SZ"):
        for slot in ("09:45:00", "10:00:00", "10:15:00"):
            rows.append({"code": code, "day": f"2024-01-02 {slot}", "volume": 100.0})
    return rows


def _write_whitelist(tmp_path: Path, entries: list[dict], name: str = "wl.json") -> Path:
    path = tmp_path / name
    path.write_text(
        json.dumps(
            {"schema_version": "data_assertions_whitelist.v1", "entries": entries},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


# ═════════════════════════════════════════════════════════════
class TestDupAlert:
    def test_clean_sample_not_triggered(self, tmp_path):
        data_root = tmp_path / "data"
        _write_15m(data_root, "date=2024-01-02", _clean_rows())
        stats = TOOL.scan_15m_alerts(data_root, collect_all_hits=True)
        assert stats["n_rows"] == 6 and stats["n_partitions"] == 1 and stats["n_files"] == 1
        for aid in TOOL.ALERT_IDS:
            res = TOOL._alert_result(aid, stats, effective_whitelist=[], collect_all=True)
            assert res["status"] == "PASS", aid
            assert res["evidence"]["n_hits"] == 0

    def test_boundary_exactly_one_per_mille_not_triggered(self, tmp_path):
        data_root = tmp_path / "data"
        rows = [
            {"code": f"{i:06d}.SZ", "day": "2024-01-02 09:45:00", "volume": 100.0}
            for i in range(999)
        ]
        rows.append(dict(rows[0]))  # 1 条重复行 → total 1000, dup_rows 1 → 恰 1‰
        _write_15m(data_root, "date=2024-01-02", rows)
        stats = TOOL.scan_15m_alerts(data_root, collect_all_hits=True)
        assert stats["n_rows"] == 1000 and stats["dup_rows"] == 1
        res = TOOL._alert_result("alert_dup", stats, effective_whitelist=[], collect_all=True)
        assert res["status"] == "PASS"
        assert res["evidence"]["n_hits"] == 0
        assert res["evidence"]["dup_ratio"] == pytest.approx(0.001)
        assert res["evidence"]["dup_rows"] == 1

    def test_duplicate_over_threshold_triggers(self, tmp_path):
        data_root = tmp_path / "data"
        rows = [
            {"code": f"{i:06d}.SZ", "day": "2024-01-02 09:45:00", "volume": 100.0}
            for i in range(500)
        ]
        rows.append(dict(rows[0]))  # 1/501 > 1‰
        _write_15m(data_root, "date=2024-01-02", rows)
        stats = TOOL.scan_15m_alerts(data_root, collect_all_hits=True)
        assert stats["dup_rows"] == 1
        res = TOOL._alert_result("alert_dup", stats, effective_whitelist=[], collect_all=True)
        assert res["status"] == "FAIL"
        assert res["evidence"]["n_hits"] == 1
        assert res["evidence"]["samples"][0]["code"] == "000000.SZ"
        assert "1‰" in res["evidence"]["semantics"]


# ═════════════════════════════════════════════════════════════
class TestQuietAlert:
    def test_zero_volume_bar_triggers(self, tmp_path):
        data_root = tmp_path / "data"
        rows = [*_clean_rows(), {"code": "000003.SZ", "day": "2024-01-02 09:45:00", "volume": 0.0}]
        _write_15m(data_root, "date=2024-01-02", rows)
        stats = TOOL.scan_15m_alerts(data_root, collect_all_hits=True)
        res = TOOL._alert_result("alert_quiet", stats, effective_whitelist=[], collect_all=True)
        assert res["status"] == "FAIL"
        assert res["evidence"]["n_hits"] == 1
        assert res["evidence"]["samples"][0]["code"] == "000003.SZ"

    def test_clean_sample_not_triggered(self, tmp_path):
        data_root = tmp_path / "data"
        _write_15m(data_root, "date=2024-01-02", _clean_rows())
        stats = TOOL.scan_15m_alerts(data_root, collect_all_hits=True)
        res = TOOL._alert_result("alert_quiet", stats, effective_whitelist=[], collect_all=True)
        assert res["status"] == "PASS" and res["evidence"]["n_hits"] == 0

    def test_15m_equivalent_semantics_disclosed(self, tmp_path):
        # docstring / evidence / notes 三处明示
        assert "15m 等价语义" in (TOOL.__doc__ or "")
        assert "不能检测 <15 分钟静默" in (TOOL.__doc__ or "")
        data_root = tmp_path / "data"
        _write_15m(
            data_root,
            "date=2024-01-02",
            [*_clean_rows(), {"code": "000003.SZ", "day": "2024-01-02 09:45:00", "volume": 0.0}],
        )
        payload = TOOL.run_checks(data_root=data_root, as_of=AS_OF, only=["alert_quiet"])
        res = payload["results"][0]
        assert res["id"] == "alert_quiet"
        assert "15m 等价语义" in res["evidence"]["semantics"]
        assert "不能检测 <15 分钟静默" in res["evidence"]["semantics"]
        assert any("15m 等价语义" in n and "不能检测 <15 分钟静默" in n for n in payload["notes"])


# ═════════════════════════════════════════════════════════════
class TestMonotonicAlert:
    def test_out_of_order_same_file_triggers(self, tmp_path):
        data_root = tmp_path / "data"
        _write_15m(
            data_root,
            "date=2024-01-02",
            [
                {"code": "000001.SZ", "day": "2024-01-02 09:45:00", "volume": 100.0},
                {"code": "000001.SZ", "day": "2024-01-02 10:15:00", "volume": 100.0},
                {"code": "000001.SZ", "day": "2024-01-02 10:00:00", "volume": 100.0},  # 回退
            ],
        )
        stats = TOOL.scan_15m_alerts(data_root, collect_all_hits=True)
        assert stats["dup_rows"] == 0 and stats["quiet_rows"] == 0
        assert stats["mono_violations"] == 1
        res = TOOL._alert_result("alert_monotonic", stats, effective_whitelist=[], collect_all=True)
        assert res["status"] == "FAIL"
        assert res["evidence"]["n_hits"] == 1
        assert res["evidence"]["samples"][0]["day"] == "2024-01-02 10:00:00"

    def test_cross_partition_out_of_order_triggers(self, tmp_path):
        data_root = tmp_path / "data"
        # 前一分区含更晚时间戳，后一分区回退（跨分区乱序）
        _write_15m(
            data_root,
            "date=2024-01-02",
            [{"code": "000001.SZ", "day": "2024-01-03 10:00:00", "volume": 100.0}],
        )
        _write_15m(
            data_root,
            "date=2024-01-03",
            [{"code": "000001.SZ", "day": "2024-01-03 09:45:00", "volume": 100.0}],
        )
        stats = TOOL.scan_15m_alerts(data_root, collect_all_hits=True)
        assert stats["mono_violations"] == 1
        res = TOOL._alert_result("alert_monotonic", stats, effective_whitelist=[], collect_all=True)
        assert res["status"] == "FAIL"

    def test_clean_multi_partition_not_triggered(self, tmp_path):
        data_root = tmp_path / "data"
        _write_15m(data_root, "date=2024-01-02", _clean_rows())
        _write_15m(
            data_root,
            "date=2024-01-03",
            [
                {"code": "000001.SZ", "day": "2024-01-03 09:45:00", "volume": 100.0},
                {"code": "000002.SZ", "day": "2024-01-03 09:45:00", "volume": 100.0},
            ],
        )
        stats = TOOL.scan_15m_alerts(data_root, collect_all_hits=True)
        assert stats["mono_violations"] == 0 and stats["n_partitions"] == 2
        res = TOOL._alert_result("alert_monotonic", stats, effective_whitelist=[], collect_all=True)
        assert res["status"] == "PASS"


# ═════════════════════════════════════════════════════════════
class TestWhitelist:
    def _quiet_root(self, tmp_path: Path) -> Path:
        data_root = tmp_path / "data"
        _write_15m(
            data_root,
            "date=2024-01-02",
            [*_clean_rows(), {"code": "000003.SZ", "day": "2024-01-02 09:45:00", "volume": 0.0}],
        )
        return data_root

    def test_effective_entry_exempts_hit(self, tmp_path):
        data_root = self._quiet_root(tmp_path)
        wl_path = _write_whitelist(
            tmp_path,
            [
                {
                    "file": "000003.SZ",
                    "rule": "alert_quiet",
                    "reason": "停牌零量（样例）",
                    "review_by": "2026-12-31",
                }
            ],
        )
        payload = TOOL.run_checks(
            data_root=data_root, as_of=AS_OF, only=["alert_quiet"], whitelist_path=wl_path
        )
        res = payload["results"][0]
        assert res["status"] == "PASS"
        assert res["evidence"]["n_hits"] == 1 and res["evidence"]["n_whitelisted"] == 1
        assert res["evidence"]["n_unwhitelisted"] == 0
        assert len(payload["whitelist"]) == 1 and payload["whitelist"][0]["file"] == "000003.SZ"
        assert payload["summary"]["n_fail"] == 0

    def test_expired_entry_fails_and_does_not_exempt(self, tmp_path, monkeypatch):
        data_root = self._quiet_root(tmp_path)
        wl_path = _write_whitelist(
            tmp_path,
            [
                {
                    "file": "000003.SZ",
                    "rule": "alert_quiet",
                    "reason": "已过期",
                    "review_by": "2026-12-01",
                }
            ],
        )
        payload = TOOL.run_checks(
            data_root=data_root, as_of=AS_OF, only=["alert_quiet"], whitelist_path=wl_path
        )
        by_id = {r["id"]: r for r in payload["results"]}
        assert by_id["whitelist"]["status"] == "FAIL"
        assert "过期" in by_id["whitelist"]["reason"]
        assert by_id["alert_quiet"]["status"] == "FAIL"  # 过期不豁免
        assert by_id["alert_quiet"]["evidence"]["n_whitelisted"] == 0
        assert payload["whitelist"] == []
        # CLI 走默认白名单路径：monkeypatch -> rc=1
        monkeypatch.setattr(TOOL, "_WHITELIST_PATH", wl_path)
        rc = TOOL.main(["--data-root", str(data_root), "--as-of", AS_OF, "--only", "alert_quiet"])
        assert rc == 1

    @pytest.mark.parametrize(
        "entry",
        [
            {"file": "000003.SZ", "rule": "alert_quiet", "reason": "x"},  # 缺 review_by
            {"file": "", "rule": "alert_quiet", "reason": "x", "review_by": "2026-12-31"},
            {"file": "000003.SZ", "rule": "unknown_rule", "reason": "x", "review_by": "2026-12-31"},
            {"file": "000003.SZ", "rule": "alert_quiet", "reason": "x", "review_by": "2026/12/31"},
        ],
    )
    def test_bad_four_tuple_is_config_error_rc2(self, tmp_path, monkeypatch, entry):
        data_root = self._quiet_root(tmp_path)
        wl_path = _write_whitelist(tmp_path, [entry])
        with pytest.raises(TOOL.AssertionConfigError):
            TOOL._load_whitelist(AS_OF, whitelist_path=wl_path)
        monkeypatch.setattr(TOOL, "_WHITELIST_PATH", wl_path)
        rc = TOOL.main(["--data-root", str(data_root), "--as-of", AS_OF, "--only", "alert_quiet"])
        assert rc == 2


# ═════════════════════════════════════════════════════════════
class TestRunnerAndSelfTest:
    def test_missing_15m_dir_marks_alerts_unknown(self, tmp_path):
        data_root = tmp_path / "data"
        data_root.mkdir()
        payload = TOOL.run_checks(
            data_root=data_root, as_of=AS_OF, only=["alert_dup", "alert_quiet", "alert_monotonic"]
        )
        assert [r["id"] for r in payload["results"]] == [
            "alert_dup",
            "alert_monotonic",
            "alert_quiet",
        ]
        assert all(r["status"] == "UNKNOWN" for r in payload["results"])
        assert payload["summary"]["n_unknown"] == 3 and payload["summary"]["n_fail"] == 0

    def test_only_alerts_out_byte_identical_twice(self, tmp_path):
        data_root = tmp_path / "data"
        _write_15m(data_root, "date=2024-01-02", _clean_rows())
        out1 = tmp_path / "a1.json"
        out2 = tmp_path / "a2.json"
        argv = [
            "--data-root",
            str(data_root),
            "--as-of",
            AS_OF,
            "--only",
            "alert_dup,alert_quiet,alert_monotonic",
            "--out",
        ]
        assert TOOL.main([*argv, str(out1)]) == 0
        assert TOOL.main([*argv, str(out2)]) == 0
        assert out1.read_bytes() == out2.read_bytes()
        payload = json.loads(out1.read_text(encoding="utf-8"))
        assert set(payload["alerts"]) >= {"alert_dup", "alert_quiet", "alert_monotonic", "_meta"}
        meta = payload["alerts"]["_meta"]
        assert meta["n_rows"] == 6 and meta["n_partitions"] == 1 and meta["n_files"] == 1
        assert payload["summary"] == {
            "n_pass": 3,
            "n_fail": 0,
            "n_unknown": 0,
            "n_skip": 0,
            "n_total": 3,
        }

    def test_self_test_passes(self, capsys):
        payload = TOOL.run_self_test()
        assert payload["n_fail"] == 0 and payload["n_pass"] == payload["n_cases"] == 5
        names = [c["case"] for c in payload["cases"]]
        assert names == [
            "clean_sample_no_alert",
            "dup_positive",
            "quiet_positive",
            "monotonic_positive",
            "whitelist_expired_fail",
        ]
        assert TOOL.main(["--self-test"]) == 0
        out = capsys.readouterr().out
        assert "self-test: 5/5 pass" in out
        assert TOOL.main(["--self-test", "--json"]) == 0
        parsed = json.loads(capsys.readouterr().out)
        assert parsed["schema_version"] == "data_assertions.selftest.v1"
        assert parsed["n_fail"] == 0
