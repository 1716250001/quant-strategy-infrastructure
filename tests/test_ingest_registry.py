# -*- coding: utf-8 -*-
"""REQ-20261218-01 D1b-G1：ingest_registry 单元测试（tmp 隔离，零触碰 D:\\全量数据）。

覆盖：append/查询/历史 null（文件缺失或无事件）/多事件 first-last/history/严格 schema 校验/
可注入时钟（now 参数）/按 df 日期计数/白名单外忽略/写失败 WARN 不阻断/CLI rc 0/2/
stock_basic snapshot 自动挂接（仅生产路径，monkeypatch MARKET_DATA_DIR 到 tmp）。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pandas as pd
import pytest

from config import paths as cfg_paths
from tools.db import ingest_ts as it


@pytest.fixture
def reg(tmp_path, monkeypatch):
    p = tmp_path / "meta" / "ingest_registry.jsonl"
    monkeypatch.setattr(cfg_paths, "INGEST_REGISTRY_PATH", str(p))
    return p


def _fixed_now(h=12, m=0, s=0):
    return datetime(2026, 12, 19, h, m, s, tzinfo=UTC)


class TestAppendQuery:
    def test_unknown_history_when_missing_or_no_event(self, reg):
        if reg.exists():
            reg.unlink()
        res = it.query_ingest("daily", "20261219")
        assert res == {
            "table": "daily",
            "key": "20261219",
            "grain": "date",
            "status": "unknown_history",
            "ingest_ts": None,
            "first_ingest_ts": None,
            "last_ingest_ts": None,
            "source_ts": None,
            "rows_total": 0,
            "history": [],
        }
        snap = it.query_ingest("stock_basic")
        assert snap["grain"] == "snapshot" and snap["key"] == "snapshot"
        assert snap["status"] == "unknown_history"

    def test_recorded_roundtrip_and_file_schema(self, reg):
        ev = it.record_ingest_event("daily", "20261219", 5000, "daily_update", now=_fixed_now())
        assert ev is not None and ev["ingest_ts"] == "2026-12-19T12:00:00Z"
        assert ev["source_ts"] is None and ev["grain"] == "date"
        assert ev["batch_id"]
        lines = reg.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1
        stored = json.loads(lines[0])
        assert stored == ev
        assert set(stored) == {
            "schema_version",
            "table",
            "grain",
            "key",
            "rows",
            "ingest_ts",
            "source_ts",
            "batch_id",
            "command",
        }
        res = it.query_ingest("daily", "20261219")
        assert res["status"] == "recorded"
        assert res["ingest_ts"] == "2026-12-19T12:00:00Z"
        assert res["first_ingest_ts"] == res["last_ingest_ts"] == "2026-12-19T12:00:00Z"
        assert res["source_ts"] is None and res["rows_total"] == 5000
        assert len(res["history"]) == 1

    def test_multiple_events_first_last_history(self, reg):
        it.record_ingest_event("daily", "20261219", 100, "daily_update", now=_fixed_now(1))
        it.record_ingest_event(
            "daily",
            "20261219",
            50,
            "daily_update",
            now=_fixed_now(2),
            source_ts="2026-12-19T09:59:00Z",
        )
        res = it.query_ingest("daily", "20261219")
        assert res["status"] == "recorded"
        assert res["first_ingest_ts"] == "2026-12-19T01:00:00Z"
        assert res["last_ingest_ts"] == "2026-12-19T02:00:00Z"
        assert res["ingest_ts"] == "2026-12-19T02:00:00Z"
        assert res["source_ts"] == "2026-12-19T09:59:00Z"
        assert res["rows_total"] == 150
        assert len(res["history"]) == 2

    def test_snapshot_stock_basic(self, reg):
        ev = it.record_ingest_event(
            "stock_basic", "snapshot", 5928, "full_download", now=_fixed_now()
        )
        assert ev is not None and ev["grain"] == "snapshot"
        res = it.query_ingest("stock_basic")
        assert res["status"] == "recorded" and res["rows_total"] == 5928
        assert len(res["history"]) == 1


class TestValidation:
    def _valid(self):
        return {
            "schema_version": "ingest_registry.v1",
            "table": "daily",
            "grain": "date",
            "key": "20261219",
            "rows": 10,
            "ingest_ts": "2026-12-19T12:00:00Z",
            "source_ts": None,
            "batch_id": "b1",
            "command": "daily_update",
        }

    @pytest.mark.parametrize(
        ("field", "bad"),
        [
            ("schema_version", "v0"),
            ("table", "unknown_tbl"),
            ("grain", "snapshot"),
            ("key", "20261399"),
            ("key", "2026-12-19"),
            ("rows", True),
            ("rows", -1),
            ("ingest_ts", "2026-12-19 12:00:00"),
            ("source_ts", "not-a-time"),
            ("batch_id", ""),
            ("command", ""),
        ],
    )
    def test_strict_validation_rejects(self, field, bad):
        ev = self._valid()
        ev[field] = bad
        with pytest.raises(ValueError):
            it.validate_event(ev)

    def test_missing_and_extra_field_rejected(self):
        ev = self._valid()
        ev.pop("command")
        with pytest.raises(ValueError):
            it.validate_event(ev)
        ev = self._valid()
        ev["extra"] = 1
        with pytest.raises(ValueError):
            it.validate_event(ev)

    def test_append_event_rejects_and_writes_nothing(self, reg):
        bad = self._valid()
        bad["table"] = "nope"
        with pytest.raises(ValueError):
            it.append_event(bad)
        assert not reg.exists()

    def test_stock_basic_requires_snapshot_key(self):
        ev = self._valid()
        ev["table"] = "stock_basic"
        ev["grain"] = "snapshot"
        ev["key"] = "20261219"
        with pytest.raises(ValueError):
            it.validate_event(ev)


class TestDfAndErrors:
    def test_date_counts_normalize_and_record_df(self, reg):
        df = pd.DataFrame(
            {
                "ts_code": ["000001.SZ", "600000.SH", "600000.SH", "000002.SZ", "000003.SZ"],
                "trade_date": [
                    "20261218",
                    "20261219",
                    "2026-12-19",
                    datetime(2026, 12, 18),
                    None,
                ],
            }
        )
        assert it.date_counts("daily", df) == {"20261218": 2, "20261219": 2}
        evs = it.record_ingest_df("daily", df, "backfill", now=_fixed_now())
        assert len(evs) == 2
        res = it.query_ingest("daily", "20261219")
        assert res["status"] == "recorded" and res["rows_total"] == 2
        res2 = it.query_ingest("daily", "20261218")
        assert res2["rows_total"] == 2

    def test_non_whitelist_ignored_and_snapshot_df(self, reg):
        df = pd.DataFrame({"ts_code": ["000001.SZ"], "trade_date": ["20261219"]})
        assert it.record_ingest_df("dividend", df, "periodic_update") == []
        sb = pd.DataFrame({"ts_code": ["000001.SZ", "600000.SH"]})
        evs = it.record_ingest_df("stock_basic", sb, "full_download", now=_fixed_now())
        assert len(evs) == 1 and evs[0]["rows"] == 2 and evs[0]["grain"] == "snapshot"

    def test_write_failure_warns_not_raises(self, tmp_path, capsys):
        bad_dir = tmp_path / "is_a_dir"
        bad_dir.mkdir()
        assert it.record_ingest_event("daily", "20261219", 1, "x", path=str(bad_dir)) is None
        assert "WARN" in capsys.readouterr().err
        assert (
            it.record_ingest_df(
                "daily", pd.DataFrame({"trade_date": ["20261219"]}), "x", path=str(bad_dir)
            )
            == []
        )


class TestCli:
    def test_cli_unknown_history_rc0_json(self, reg, capsys):
        rc = it.main(["--table", "daily", "--date", "20261219", "--json"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0 and out["status"] == "unknown_history" and out["ingest_ts"] is None

    def test_cli_snapshot_default(self, reg, capsys):
        rc = it.main(["--table", "stock_basic", "--json"])
        out = json.loads(capsys.readouterr().out)
        assert rc == 0 and out["key"] == "snapshot" and out["grain"] == "snapshot"

    def test_cli_bad_args_rc2(self, reg, capsys):
        assert it.main(["--table", "daily"]) == 2
        assert it.main(["--table", "daily", "--date", "20261399"]) == 2
        assert it.main(["--table", "nope", "--date", "20261219"]) == 2
        assert it.main(["--table", "daily", "--date", "2026-12-19"]) == 2

    def test_cli_usage_error_parse(self, reg):
        assert it.main([]) == 2


class TestStockBasicAutoHook:
    def test_atomic_write_stock_basic_records_snapshot(self, tmp_path, monkeypatch):
        from common.parquet_store import _atomic_write_parquet

        mkt = tmp_path / "market_data"
        (mkt / "metadata").mkdir(parents=True)
        monkeypatch.setattr(cfg_paths, "MARKET_DATA_DIR", str(mkt))
        monkeypatch.setattr(cfg_paths, "INGEST_REGISTRY_PATH", str(tmp_path / "reg.jsonl"))
        sb = mkt / "metadata" / "stock_basic.parquet"
        _atomic_write_parquet(
            pd.DataFrame({"ts_code": ["000001.SZ", "600000.SH"], "name": ["A", "B"]}), str(sb)
        )
        res = it.query_ingest("stock_basic")
        assert res["status"] == "recorded"
        assert res["rows_total"] == 2
        assert res["history"][0]["command"] == "full_download"
        # 非生产 stock_basic 路径（其他目录同名文件）不记录
        other = tmp_path / "other_meta" / "stock_basic.parquet"
        other.parent.mkdir(parents=True)
        _atomic_write_parquet(pd.DataFrame({"ts_code": ["000001.SZ"]}), str(other))
        assert it.query_ingest("stock_basic")["rows_total"] == 2
