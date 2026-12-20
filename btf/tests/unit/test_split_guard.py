# -*- coding: utf-8 -*-
"""L1 单测：#12 三分区间守卫独立工具 check_split_guard.py（REQ-20261220-02 W2）。

覆盖 03 §3.3 契约 C1–C5 与 §3.4 验收判据 W2-T1–W2-T4：
    - 默认配置 --check-config rc=0；--json 两次逐字节一致；payload 键集合冻结；
    - 9 类非法配置 fail-loud → rc=2，stderr 报错、stdout 不含 [ok]；
    - holdout+tune/select 阻断（PARAM_ON_HOLDOUT）+ 审计幂等；
    - holdout+report_only / dev|val 任意合法 purpose 通过；
    - final_oos_once 一次性（未传 --history → rc=2；首次通过 + append-history；
      重复 → FINAL_OOS_ALREADY_CONSUMED）；
    - 记录/报告披露不一致 → DISCLOSURE_MISMATCH；缺字段/非法值 → rc=2；
    - --prereg：真实预注册文件 rc=0、篡改副本 rc=1 PREREG_SHA_MISMATCH；
    - 确定性（--json/--out 逐字节一致）、无墙钟、静态禁词 0 命中；
    - 配置值域与契约一致（prereg sha 与 approval_20261220.json 一致）。
"""

from __future__ import annotations

import ast
import copy
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

pytestmark = [pytest.mark.l1]

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
TOOL_PATH = TOOLS_DIR / "check_split_guard.py"
CONFIG_PATH = TOOLS_DIR / "split_guard.v1.json"
README_PATH = TOOLS_DIR / "README.md"
WORKSPACE_ROOT = Path(__file__).resolve().parents[4]
REAL_PREREG = (
    WORKSPACE_ROOT / "数据" / "研究缓存" / "s4_science" / "s4_new_line_preregistration.v1.json"
)
APPROVAL_JSON = WORKSPACE_ROOT / "数据" / "研究缓存" / "s4_science" / "approval_20261220.json"
AS_OF = "2026-12-20"
EXPECTED_PREREG_SHA = "a1ddc1251b1d24cd60dcc00d4b7fafea1cfdb74ea00d37c1b4c2654145c03343"


def _load_tool():
    spec = importlib.util.spec_from_file_location("btf_check_split_guard_tool", TOOL_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


TOOL = _load_tool()


def _config_payload() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def _write_json(path: Path, payload: object) -> Path:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _ranges(cfg: dict | None = None) -> dict[str, dict[str, str]]:
    payload = cfg if cfg is not None else _config_payload()
    return copy.deepcopy(payload["segments"])


def _record(
    segment: str = "dev",
    purpose: str = "tune",
    record_id: str = "rec-001",
    as_of: str = AS_OF,
    rng: dict | None = None,
) -> dict:
    segments = _ranges()
    return {
        "schema_version": "split_guard_record.v1",
        "record_id": record_id,
        "segment": segment,
        "purpose": purpose,
        "range": rng if rng is not None else segments.get(segment, segments["dev"]),
        "as_of": as_of,
    }


def _report(report_id: str = "rep-001", as_of: str = AS_OF, segments: dict | None = None) -> dict:
    return {
        "schema_version": "split_guard_report.v1",
        "report_id": report_id,
        "segments": segments if segments is not None else _ranges(),
        "as_of": as_of,
    }


def _json_stdout(capsys) -> dict:
    return json.loads(capsys.readouterr().out)


# ═════════════════════════════════════════════════════════════
class TestConfigCheck:
    def test_default_config_rc0_and_payload_shape(self, capsys):
        rc = TOOL.main(["--json"])
        assert rc == 0
        payload = _json_stdout(capsys)
        assert set(payload) == {
            "schema_version",
            "config_sha256",
            "passed",
            "codes",
            "checks",
            "as_of",
        }
        assert payload["schema_version"] == "split_guard_result.v1"
        assert payload["passed"] is True
        assert payload["codes"] == []
        assert payload["as_of"] is None
        assert payload["config_sha256"] == hashlib.sha256(CONFIG_PATH.read_bytes()).hexdigest()
        assert payload["checks"] == [{"id": "config_load", "passed": True}]

    def test_default_config_summary_has_ok_marker(self, capsys):
        rc = TOOL.main([])
        assert rc == 0
        out = capsys.readouterr().out
        assert "[ok]" in out
        assert "[fail]" not in out

    def test_explicit_check_config_same_result(self, capsys):
        assert TOOL.main(["--check-config", "--json"]) == 0
        explicit = capsys.readouterr().out
        assert TOOL.main(["--json"]) == 0
        implicit = capsys.readouterr().out
        assert explicit == implicit

    def test_json_and_out_byte_identical_twice(self, tmp_path, capsys):
        out1 = tmp_path / "r1.json"
        out2 = tmp_path / "r2.json"
        assert TOOL.main(["--out", str(out1)]) == 0
        capsys.readouterr()
        assert TOOL.main(["--out", str(out2)]) == 0
        capsys.readouterr()
        assert out1.read_bytes() == out2.read_bytes()
        expected = (
            json.dumps(
                json.loads(out1.read_text(encoding="utf-8")),
                ensure_ascii=False,
                sort_keys=True,
                indent=2,
            )
            + "\n"
        )
        assert out1.read_text(encoding="utf-8") == expected

        assert TOOL.main(["--json"]) == 0
        first = capsys.readouterr().out
        assert TOOL.main(["--json"]) == 0
        second = capsys.readouterr().out
        assert first == second
        assert json.loads(first) == json.loads(out1.read_text(encoding="utf-8"))

    def test_as_of_recorded_when_provided(self, capsys):
        assert TOOL.main(["--as-of", AS_OF, "--json"]) == 0
        payload = _json_stdout(capsys)
        assert payload["as_of"] == AS_OF

    def test_invalid_as_of_rc2(self, capsys):
        rc = TOOL.main(["--as-of", "2026/12/20"])
        assert rc == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "YYYY-MM-DD" in captured.err

    def test_config_values_match_contract(self):
        cfg = _config_payload()
        assert cfg["schema_version"] == "split_guard.v1"
        assert cfg["prereg_ref"] == {
            "path": "数据/研究缓存/s4_science/s4_new_line_preregistration.v1.json",
            "sha256": EXPECTED_PREREG_SHA,
        }
        assert cfg["consumed_gap"] == {"start": "2026-01-01", "end": "2026-12-31"}
        assert cfg["total_range"] == {"start": "2010-01-01", "end": "2028-12-31"}
        assert cfg["segments"] == {
            "dev": {"start": "2010-01-01", "end": "2022-12-31"},
            "val": {"start": "2023-01-01", "end": "2025-12-31"},
            "future_holdout": {"start": "2027-01-01", "end": "2028-12-31"},
        }

    def test_prereg_sha_matches_approval_snapshot(self):
        if not APPROVAL_JSON.exists():
            pytest.skip("approval_20261220.json 不在工作区")
        approval = json.loads(APPROVAL_JSON.read_text(encoding="utf-8"))
        assert approval["prereg_sha256"] == _config_payload()["prereg_ref"]["sha256"]


def _mutations() -> list[tuple[str, object]]:
    def drop_segment(cfg):
        del cfg["segments"]["val"]

    def add_extra_segment(cfg):
        cfg["segments"]["extra"] = {"start": "2016-01-01", "end": "2016-12-31"}

    def overlap_dev_val(cfg):
        cfg["segments"]["val"]["start"] = "2022-01-01"

    def overlap_val_holdout(cfg):
        cfg["segments"]["future_holdout"]["start"] = "2025-06-01"

    def end_before_start(cfg):
        cfg["segments"]["dev"] = {"start": "2022-01-01", "end": "2021-01-01"}

    def empty_interval(cfg):
        cfg["segments"]["val"] = {"start": "2025-12-31", "end": "2023-01-01"}

    def bad_date_format(cfg):
        cfg["segments"]["dev"]["start"] = "2010/01/01"

    def bad_calendar_date(cfg):
        cfg["segments"]["dev"]["start"] = "2010-02-30"

    def outside_total_range(cfg):
        cfg["segments"]["future_holdout"]["end"] = "2029-01-01"

    def total_range_inverted(cfg):
        cfg["total_range"] = {"start": "2028-12-31", "end": "2010-01-01"}

    def gap_overlaps_segment(cfg):
        cfg["consumed_gap"] = {"start": "2025-01-01", "end": "2026-12-31"}

    def gap_end_before_start(cfg):
        cfg["consumed_gap"] = {"start": "2026-12-31", "end": "2026-01-01"}

    def gap_bad_date(cfg):
        cfg["consumed_gap"] = {"start": "2026-13-01", "end": "2026-12-31"}

    def sha_not_hex(cfg):
        cfg["prereg_ref"]["sha256"] = "z" * 64

    def sha_uppercase(cfg):
        cfg["prereg_ref"]["sha256"] = "A" * 64

    def sha_short(cfg):
        cfg["prereg_ref"]["sha256"] = "a" * 63

    def unknown_top_key(cfg):
        cfg["unexpected"] = 1

    def wrong_schema_version(cfg):
        cfg["schema_version"] = "split_guard.v2"

    def missing_prereg_ref(cfg):
        del cfg["prereg_ref"]

    def missing_total_range(cfg):
        del cfg["total_range"]

    def missing_segments(cfg):
        del cfg["segments"]

    def missing_schema_version(cfg):
        del cfg["schema_version"]

    def missing_prereg_path(cfg):
        del cfg["prereg_ref"]["path"]

    def missing_prereg_sha(cfg):
        del cfg["prereg_ref"]["sha256"]

    def segments_not_object(cfg):
        cfg["segments"] = []

    def total_range_not_object(cfg):
        cfg["total_range"] = "2010-01-01..2028-12-31"

    def segment_not_object(cfg):
        cfg["segments"]["dev"] = ["2010-01-01", "2022-12-31"]

    return [
        ("drop_segment", drop_segment),
        ("add_extra_segment", add_extra_segment),
        ("overlap_dev_val", overlap_dev_val),
        ("overlap_val_holdout", overlap_val_holdout),
        ("end_before_start", end_before_start),
        ("empty_interval", empty_interval),
        ("bad_date_format", bad_date_format),
        ("bad_calendar_date", bad_calendar_date),
        ("outside_total_range", outside_total_range),
        ("total_range_inverted", total_range_inverted),
        ("gap_overlaps_segment", gap_overlaps_segment),
        ("gap_end_before_start", gap_end_before_start),
        ("gap_bad_date", gap_bad_date),
        ("sha_not_hex", sha_not_hex),
        ("sha_uppercase", sha_uppercase),
        ("sha_short", sha_short),
        ("unknown_top_key", unknown_top_key),
        ("wrong_schema_version", wrong_schema_version),
        ("missing_prereg_ref", missing_prereg_ref),
        ("missing_total_range", missing_total_range),
        ("missing_segments", missing_segments),
        ("missing_schema_version", missing_schema_version),
        ("missing_prereg_path", missing_prereg_path),
        ("missing_prereg_sha", missing_prereg_sha),
        ("segments_not_object", segments_not_object),
        ("total_range_not_object", total_range_not_object),
        ("segment_not_object", segment_not_object),
    ]


_MUTATIONS = _mutations()


class TestConfigFailLoud:
    @pytest.mark.parametrize("name,mutate", _MUTATIONS, ids=[m[0] for m in _MUTATIONS])
    def test_invalid_config_rc2_no_ok(self, tmp_path, capsys, name, mutate):
        cfg = _config_payload()
        mutate(cfg)
        path = _write_json(tmp_path / f"{name}.json", cfg)
        rc = TOOL.main(["--config", str(path)])
        assert rc == 2, name
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "[error]" in captured.err

    def test_invalid_config_with_json_flag_has_no_ok(self, tmp_path, capsys):
        cfg = _config_payload()
        cfg["segments"] = {}
        path = _write_json(tmp_path / "bad.json", cfg)
        rc = TOOL.main(["--config", str(path), "--json"])
        assert rc == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "[error]" in captured.err

    def test_missing_config_file_rc2(self, tmp_path, capsys):
        rc = TOOL.main(["--config", str(tmp_path / "missing.json")])
        assert rc == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "不可读" in captured.err

    def test_invalid_json_config_rc2(self, tmp_path, capsys):
        bad = tmp_path / "bad.json"
        bad.write_text("{not-json", encoding="utf-8")
        rc = TOOL.main(["--config", str(bad)])
        assert rc == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "非法 JSON" in captured.err

    def test_config_path_is_directory_rc2(self, tmp_path, capsys):
        rc = TOOL.main(["--config", str(tmp_path)])
        assert rc == 2
        assert capsys.readouterr().out == ""

    def test_config_top_level_not_object_rc2(self, tmp_path, capsys):
        path = _write_json(tmp_path / "list.json", [1, 2, 3])
        rc = TOOL.main(["--config", str(path)])
        assert rc == 2
        assert capsys.readouterr().out == ""


class TestRecordChecks:
    @pytest.mark.parametrize(
        "segment,purpose",
        [
            ("dev", "tune"),
            ("dev", "select"),
            ("val", "tune"),
            ("val", "select"),
            ("val", "report_only"),
            ("dev", "final_oos_once"),
            ("future_holdout", "report_only"),
        ],
    )
    def test_legal_combinations_rc0(self, tmp_path, capsys, segment, purpose):
        history = tmp_path / "history.jsonl"
        rec_path = _write_json(tmp_path / "rec.json", _record(segment=segment, purpose=purpose))
        rc = TOOL.main(["--check-record", str(rec_path), "--history", str(history), "--json"])
        assert rc == 0, f"{segment}+{purpose}"
        payload = json.loads(capsys.readouterr().out)
        assert payload["passed"] is True
        assert payload["codes"] == []
        assert payload["as_of"] == AS_OF

    @pytest.mark.parametrize("purpose", ["tune", "select"])
    def test_holdout_tune_or_select_blocked(self, tmp_path, capsys, purpose):
        rec_path = _write_json(
            tmp_path / "rec.json", _record(segment="future_holdout", purpose=purpose)
        )
        rc = TOOL.main(["--check-record", str(rec_path), "--json"])
        assert rc == 1
        captured = capsys.readouterr()
        payload = json.loads(captured.out)
        assert payload["passed"] is False
        assert payload["codes"] == ["PARAM_ON_HOLDOUT"]
        assert captured.err == ""

    def test_holdout_tune_audit_idempotent(self, tmp_path, capsys):
        rec_path = _write_json(
            tmp_path / "rec.json",
            _record(segment="future_holdout", purpose="tune", record_id="rec-holdout"),
        )
        audit = tmp_path / "audit.jsonl"
        rc = TOOL.main(["--check-record", str(rec_path), "--audit", str(audit)])
        assert rc == 1
        out = capsys.readouterr().out
        assert "[fail]" in out
        lines = audit.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1
        event = json.loads(lines[0])
        assert event == {
            "seq": 1,
            "event": "SPLIT_GUARD_VIOLATION",
            "code": "PARAM_ON_HOLDOUT",
            "subject_id": "rec-holdout",
            "segment": "future_holdout",
            "purpose": "tune",
            "as_of": AS_OF,
        }
        first_bytes = audit.read_bytes()
        assert TOOL.main(["--check-record", str(rec_path), "--audit", str(audit)]) == 1
        capsys.readouterr()
        assert audit.read_bytes() == first_bytes

    def test_holdout_pass_audit_event(self, tmp_path, capsys):
        rec_path = _write_json(
            tmp_path / "rec.json",
            _record(segment="future_holdout", purpose="report_only", record_id="rec-report"),
        )
        audit = tmp_path / "audit.jsonl"
        rc = TOOL.main(["--check-record", str(rec_path), "--audit", str(audit)])
        assert rc == 0
        capsys.readouterr()
        event = json.loads(audit.read_text(encoding="utf-8").splitlines()[0])
        assert event["event"] == "SPLIT_GUARD_PASS"
        assert event["code"] is None
        assert event["subject_id"] == "rec-report"
        assert event["segment"] == "future_holdout"
        assert event["purpose"] == "report_only"
        assert event["seq"] == 1

    def test_final_oos_once_consumed_once_and_append_history(self, tmp_path, capsys):
        rec_path = _write_json(
            tmp_path / "rec.json",
            _record(
                segment="future_holdout",
                purpose="final_oos_once",
                record_id="rec-final",
                as_of="2027-01-05",
            ),
        )
        history = tmp_path / "history.jsonl"
        assert (
            TOOL.main(
                [
                    "--check-record",
                    str(rec_path),
                    "--history",
                    str(history),
                    "--append-history",
                    str(history),
                    "--json",
                ]
            )
            == 0
        )
        payload = json.loads(capsys.readouterr().out)
        assert payload["passed"] is True
        assert payload["codes"] == []
        assert payload["as_of"] == "2027-01-05"
        lines = history.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1
        assert json.loads(lines[0]) == {
            "record_id": "rec-final",
            "as_of": "2027-01-05",
            "purpose": "final_oos_once",
        }
        assert history.read_bytes().endswith(b"\n")
        # 重复消费 → 拒绝 + append-only 不追加
        rc = TOOL.main(
            [
                "--check-record",
                str(rec_path),
                "--history",
                str(history),
                "--append-history",
                str(history),
                "--json",
            ]
        )
        assert rc == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["passed"] is False
        assert payload["codes"] == ["FINAL_OOS_ALREADY_CONSUMED"]
        assert len(history.read_text(encoding="utf-8").splitlines()) == 1

    def test_final_oos_once_without_history_rc2(self, tmp_path, capsys):
        rec_path = _write_json(
            tmp_path / "rec.json", _record(segment="future_holdout", purpose="final_oos_once")
        )
        rc = TOOL.main(["--check-record", str(rec_path)])
        assert rc == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "--history" in captured.err

    def test_final_oos_once_bad_history_line_rc2(self, tmp_path, capsys):
        rec_path = _write_json(
            tmp_path / "rec.json", _record(segment="future_holdout", purpose="final_oos_once")
        )
        history = tmp_path / "history.jsonl"
        history.write_text("{broken\n", encoding="utf-8")
        rc = TOOL.main(["--check-record", str(rec_path), "--history", str(history)])
        assert rc == 2
        assert capsys.readouterr().out == ""

    def test_range_mismatch_disclosure_rc1(self, tmp_path, capsys):
        bad_range = {"start": "2010-01-01", "end": "2021-12-31"}
        rec_path = _write_json(tmp_path / "rec.json", _record(rng=bad_range))
        rc = TOOL.main(["--check-record", str(rec_path), "--json"])
        assert rc == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["codes"] == ["DISCLOSURE_MISMATCH"]
        assert payload["passed"] is False
        disclosure = next(c for c in payload["checks"] if c["id"] == "range_disclosure")
        assert disclosure["passed"] is False
        assert disclosure["expected"] == {"start": "2010-01-01", "end": "2022-12-31"}
        assert disclosure["actual"] == bad_range

    def test_multi_violation_codes_fixed_order(self, tmp_path, capsys):
        bad_range = {"start": "2027-02-01", "end": "2028-12-31"}
        rec_path = _write_json(
            tmp_path / "rec.json",
            _record(segment="future_holdout", purpose="tune", rng=bad_range),
        )
        rc = TOOL.main(["--check-record", str(rec_path), "--json"])
        assert rc == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["codes"] == ["DISCLOSURE_MISMATCH", "PARAM_ON_HOLDOUT"]

    @pytest.mark.parametrize(
        "field",
        ["schema_version", "record_id", "segment", "purpose", "range", "as_of"],
    )
    def test_missing_required_field_rc2(self, tmp_path, capsys, field):
        payload = _record()
        del payload[field]
        rec_path = _write_json(tmp_path / f"rec_missing_{field}.json", payload)
        rc = TOOL.main(["--check-record", str(rec_path)])
        assert rc == 2, field
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "[error]" in captured.err

    def test_invalid_segment_or_purpose_or_schema_rc2(self, tmp_path, capsys):
        variants = [
            _record(segment="test"),
            _record(purpose="explore"),
        ]
        wrong_schema = _record()
        wrong_schema["schema_version"] = "split_guard_record.v2"
        variants.append(wrong_schema)
        for idx, payload in enumerate(variants):
            rec_path = _write_json(tmp_path / f"rec_bad_{idx}.json", payload)
            rc = TOOL.main(["--check-record", str(rec_path)])
            assert rc == 2, f"variant {idx}"
            captured = capsys.readouterr()
            assert captured.out == ""
            assert "[error]" in captured.err

    def test_missing_record_file_and_bad_json_rc2(self, tmp_path, capsys):
        rc = TOOL.main(["--check-record", str(tmp_path / "nope.json")])
        assert rc == 2
        capsys.readouterr()
        bad = tmp_path / "bad.json"
        bad.write_text("{broken", encoding="utf-8")
        rc = TOOL.main(["--check-record", str(bad)])
        assert rc == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "非法 JSON" in captured.err

    def test_record_default_writes_nothing(self, tmp_path, capsys):
        rec_path = _write_json(tmp_path / "rec.json", _record())
        before = set(tmp_path.iterdir())
        rc = TOOL.main(["--check-record", str(rec_path)])
        assert rc == 0
        capsys.readouterr()
        assert set(tmp_path.iterdir()) == before

    def test_audit_seq_increments_and_rerun_unchanged(self, tmp_path, capsys):
        rec1 = _write_json(tmp_path / "r1.json", _record(record_id="rec-1"))
        rec2 = _write_json(tmp_path / "r2.json", _record(record_id="rec-2"))
        audit = tmp_path / "audit.jsonl"
        assert TOOL.main(["--check-record", str(rec1), "--audit", str(audit)]) == 0
        capsys.readouterr()
        assert TOOL.main(["--check-record", str(rec2), "--audit", str(audit)]) == 0
        capsys.readouterr()
        events = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
        assert [e["seq"] for e in events] == [1, 2]
        assert [e["subject_id"] for e in events] == ["rec-1", "rec-2"]
        before = audit.read_bytes()
        assert TOOL.main(["--check-record", str(rec1), "--audit", str(audit)]) == 0
        capsys.readouterr()
        assert audit.read_bytes() == before

    def test_record_prereg_mismatch_code(self, tmp_path, capsys):
        prereg = tmp_path / "prereg.json"
        prereg.write_text("tampered", encoding="utf-8")
        rec_path = _write_json(tmp_path / "rec.json", _record())
        rc = TOOL.main(["--check-record", str(rec_path), "--prereg", str(prereg), "--json"])
        assert rc == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["codes"] == ["PREREG_SHA_MISMATCH"]


class TestReportChecks:
    def test_valid_report_passes_rc0(self, tmp_path, capsys):
        rep_path = _write_json(tmp_path / "rep.json", _report())
        rc = TOOL.main(["--check-report", str(rep_path)])
        assert rc == 0
        out = capsys.readouterr().out
        assert "[ok]" in out

    def test_report_mismatch_rc1_disclosure(self, tmp_path, capsys):
        segments = _ranges()
        segments["val"] = {"start": "2023-01-01", "end": "2025-06-30"}
        rep_path = _write_json(tmp_path / "rep.json", _report(segments=segments))
        rc = TOOL.main(["--check-report", str(rep_path), "--json"])
        assert rc == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["passed"] is False
        assert payload["codes"] == ["DISCLOSURE_MISMATCH"]
        disclosure = next(c for c in payload["checks"] if c["id"] == "segments_disclosure")
        assert disclosure["passed"] is False
        assert [d["segment"] for d in disclosure["diffs"]] == ["val"]

    def test_report_extra_segment_rc1_disclosure(self, tmp_path, capsys):
        segments = _ranges()
        segments["extra"] = {"start": "2016-01-01", "end": "2016-12-31"}
        rep_path = _write_json(tmp_path / "rep.json", _report(segments=segments))
        rc = TOOL.main(["--check-report", str(rep_path), "--json"])
        assert rc == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["codes"] == ["DISCLOSURE_MISMATCH"]

    @pytest.mark.parametrize("field", ["schema_version", "report_id", "segments", "as_of"])
    def test_report_missing_field_rc2(self, tmp_path, capsys, field):
        payload = _report()
        del payload[field]
        rep_path = _write_json(tmp_path / f"rep_missing_{field}.json", payload)
        rc = TOOL.main(["--check-report", str(rep_path)])
        assert rc == 2, field
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "[error]" in captured.err

    def test_report_missing_segment_key_rc2(self, tmp_path, capsys):
        segments = _ranges()
        del segments["val"]
        rep_path = _write_json(tmp_path / "rep.json", _report(segments=segments))
        rc = TOOL.main(["--check-report", str(rep_path)])
        assert rc == 2
        assert capsys.readouterr().out == ""

    def test_report_bad_date_or_schema_rc2(self, tmp_path, capsys):
        segments = _ranges()
        segments["dev"]["start"] = "2010/01/01"
        bad_date = _write_json(tmp_path / "rep_date.json", _report(segments=segments))
        rc = TOOL.main(["--check-report", str(bad_date)])
        assert rc == 2
        capsys.readouterr()
        wrong_schema = _report()
        wrong_schema["schema_version"] = "split_guard_report.v2"
        bad_schema = _write_json(tmp_path / "rep_schema.json", wrong_schema)
        rc = TOOL.main(["--check-report", str(bad_schema)])
        assert rc == 2
        assert capsys.readouterr().out == ""

    def test_report_missing_file_or_bad_json_rc2(self, tmp_path, capsys):
        rc = TOOL.main(["--check-report", str(tmp_path / "nope.json")])
        assert rc == 2
        capsys.readouterr()
        bad = tmp_path / "bad.json"
        bad.write_text("[1,2,3]", encoding="utf-8")
        rc = TOOL.main(["--check-report", str(bad)])
        assert rc == 2
        assert capsys.readouterr().out == ""

    def test_report_audit_event_and_idempotent(self, tmp_path, capsys):
        rep_path = _write_json(tmp_path / "rep.json", _report(report_id="rep-audit"))
        audit = tmp_path / "audit.jsonl"
        assert TOOL.main(["--check-report", str(rep_path), "--audit", str(audit)]) == 0
        capsys.readouterr()
        event = json.loads(audit.read_text(encoding="utf-8").splitlines()[0])
        assert event == {
            "seq": 1,
            "event": "SPLIT_GUARD_PASS",
            "code": None,
            "subject_id": "rep-audit",
            "segment": None,
            "purpose": None,
            "as_of": AS_OF,
        }
        before = audit.read_bytes()
        assert TOOL.main(["--check-report", str(rep_path), "--audit", str(audit)]) == 0
        capsys.readouterr()
        assert audit.read_bytes() == before


class TestPrereg:
    def test_prereg_real_file_pass_and_tampered_mismatch(self, tmp_path, capsys):
        if not REAL_PREREG.exists():
            pytest.skip("真实 S4 预注册文件不在工作区")
        assert TOOL.main(["--check-config", "--prereg", str(REAL_PREREG)]) == 0
        assert "[ok]" in capsys.readouterr().out
        tampered = tmp_path / "prereg_tampered.json"
        tampered.write_text(REAL_PREREG.read_text(encoding="utf-8") + " ", encoding="utf-8")
        rc = TOOL.main(["--check-config", "--prereg", str(tampered), "--json"])
        assert rc == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["passed"] is False
        assert payload["codes"] == ["PREREG_SHA_MISMATCH"]
        prereg_check = next(c for c in payload["checks"] if c["id"] == "prereg_sha")
        assert prereg_check["passed"] is False
        assert prereg_check["expected"] == EXPECTED_PREREG_SHA

    def test_prereg_missing_file_rc2(self, tmp_path, capsys):
        rc = TOOL.main(["--check-config", "--prereg", str(tmp_path / "nope.json")])
        assert rc == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "不可读" in captured.err

    def test_prereg_synthetic_config_match_and_mismatch(self, tmp_path, capsys):
        prereg = tmp_path / "prereg.json"
        prereg.write_text('{"schema_version": "s4_prereg_synth.v1"}', encoding="utf-8")
        cfg = _config_payload()
        cfg["prereg_ref"]["sha256"] = hashlib.sha256(prereg.read_bytes()).hexdigest()
        cfg_path = _write_json(tmp_path / "cfg.json", cfg)
        assert TOOL.main(["--config", str(cfg_path), "--prereg", str(prereg)]) == 0
        capsys.readouterr()
        prereg.write_text(
            '{"schema_version": "s4_prereg_synth.v1", "changed": true}', encoding="utf-8"
        )
        rc = TOOL.main(["--config", str(cfg_path), "--prereg", str(prereg), "--json"])
        assert rc == 1
        assert json.loads(capsys.readouterr().out)["codes"] == ["PREREG_SHA_MISMATCH"]


class TestCliUsageAndStatic:
    def test_conflicting_actions_rc2(self, tmp_path, capsys):
        rec_path = _write_json(tmp_path / "rec.json", _record())
        rc = TOOL.main(["--check-config", "--check-record", str(rec_path)])
        assert rc == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "[error]" in captured.err

    def test_conflicting_record_and_report_rc2(self, tmp_path, capsys):
        rec_path = _write_json(tmp_path / "rec.json", _record())
        rep_path = _write_json(tmp_path / "rep.json", _report())
        rc = TOOL.main(["--check-record", str(rec_path), "--check-report", str(rep_path)])
        assert rc == 2
        assert capsys.readouterr().out == ""

    def test_record_and_report_valid_output_shape_and_codes_order(self, tmp_path, capsys):
        rec_path = _write_json(tmp_path / "rec.json", _record())
        assert TOOL.main(["--check-record", str(rec_path), "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        ids = [c["id"] for c in payload["checks"]]
        assert ids == [
            "record_schema",
            "range_disclosure",
            "holdout_param_rule",
            "final_oos_once",
        ]
        rep_path = _write_json(tmp_path / "rep.json", _report())
        assert TOOL.main(["--check-report", str(rep_path), "--json"]) == 0
        rep_payload = json.loads(capsys.readouterr().out)
        assert [c["id"] for c in rep_payload["checks"]] == [
            "report_schema",
            "segments_disclosure",
        ]

    FORBIDDEN_TOKENS = (
        "pan" + "das",
        "sci" + "py",
        "pya" + "rrow",
        "requests",
        "urllib",
        "socket",
        "sub" + "process",
        "http" + "://",
        "https" + "://",
        "time." + "time",
        "datetime." + "now",
        "date." + "today",
        "行情",
    )

    def test_tool_source_no_forbidden_tokens(self):
        text = TOOL_PATH.read_text(encoding="utf-8").lower()
        for token in self.FORBIDDEN_TOKENS:
            assert token.lower() not in text, f"工具源码含禁用词 {token!r}"

    def test_tool_imports_only_stdlib(self):
        tree = ast.parse(TOOL_PATH.read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                assert node.module is not None
                imported.add(node.module.split(".")[0])
        assert imported <= {
            "__future__",
            "argparse",
            "hashlib",
            "json",
            "re",
            "sys",
            "datetime",
            "pathlib",
            "typing",
        }

    def test_tool_does_not_import_btf(self):
        text = TOOL_PATH.read_text(encoding="utf-8")
        assert "from btf" not in text
        assert "import btf" not in text

    def test_readme_lists_split_guard_entry(self):
        text = README_PATH.read_text(encoding="utf-8")
        assert "check_split_guard.py" in text
        assert "split_guard.v1.json" in text
        assert "独立工具" in text
