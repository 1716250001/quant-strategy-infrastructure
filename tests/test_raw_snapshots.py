# -*- coding: utf-8 -*-
"""REQ-20261218-01 D1b-G4：raw_snapshots 捕获 / fail-closed / 轮转测试（tmp 隔离）。

覆盖：gzip 写 + manifest sha256/rows/size/captured_at + 解压回读；白名单外不采集；
batch_id/captured_at 可注入时钟确定性；捕获失败 RawSnapshotError（raw_snapshot: 前缀，
manifest 失败清理 gz）；轮转保留边界（keep-days 当天边界、过期清理、dry-run 不删、--apply 删）；
sha 校验失败/缺 manifest 不删且 rc=1；keep-days 越界 rc=2；financial4 中央挂接
（upsert_by_year）捕获 + 失败 fail-closed（不写归一化 parquet）。
"""

from __future__ import annotations

import gzip
import hashlib
import json
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest

from common.parquet_store import upsert_by_year
from config import paths as cfg_paths
from fetch import raw_snapshot as rs
from tools.db import ingest_ts as it
from tools.db import raw_snapshots_rotate as rot


@pytest.fixture
def env(tmp_path, monkeypatch):
    raw = tmp_path / "raw_snapshots"
    mkt = tmp_path / "market_data"
    mkt.mkdir()
    monkeypatch.setattr(cfg_paths, "RAW_SNAPSHOTS_ROOT", str(raw))
    monkeypatch.setattr(cfg_paths, "MARKET_DATA_DIR", str(mkt))
    monkeypatch.setattr(cfg_paths, "INGEST_REGISTRY_PATH", str(tmp_path / "reg.jsonl"))
    monkeypatch.setattr(cfg_paths, "RAW_SNAPSHOT_KEEP_DAYS", 60)
    return raw, mkt


def _df():
    return pd.DataFrame(
        [
            {"ts_code": "000001.SZ", "end_date": "20260930", "value": 1.5, "note": "a"},
            {"ts_code": "600000.SH", "end_date": "20260930", "value": float("nan"), "note": None},
            {"ts_code": "000001.SZ", "end_date": "20260630", "value": 2.0, "note": "b"},
        ],
        columns=["ts_code", "end_date", "value", "note"],
    )


class TestCapture:
    def test_gzip_manifest_sha_rows_and_roundtrip(self, env):
        raw, _ = env
        now = datetime(2026, 12, 19, 10, 0, 0, tzinfo=UTC)
        info = rs.capture_raw_df("income", _df(), now=now, command="test")
        assert info is not None and info["rows"] == 3
        assert info["table"] == "income" and info["captured_at"] == "2026-12-19T10:00:00Z"
        assert info["date"] == "20261219"
        rel = info["file"]
        assert rel == f"20261219/income/{info['batch_id']}.jsonl.gz"
        fp = raw / rel
        assert fp.is_file()
        data = fp.read_bytes()
        assert info["size"] == len(data)
        assert info["sha256"] == hashlib.sha256(data).hexdigest()
        lines = gzip.decompress(data).decode("utf-8").splitlines()
        assert len(lines) == 3
        rows = [json.loads(x) for x in lines]
        assert list(rows[0]) == ["ts_code", "end_date", "value", "note"]
        assert rows[0] == {
            "ts_code": "000001.SZ",
            "end_date": "20260930",
            "value": 1.5,
            "note": "a",
        }
        assert rows[1]["value"] is None  # NaN → null（合法 JSON）
        manifest_lines = (
            (raw / "20261219" / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
        )
        m = json.loads(manifest_lines[-1])
        assert m == {
            "file": rel,
            "table": "income",
            "rows": 3,
            "sha256": info["sha256"],
            "size": info["size"],
            "captured_at": "2026-12-19T10:00:00Z",
        }

    def test_deterministic_batch_id_and_gzip(self, env):
        raw, _ = env
        now = datetime(2026, 12, 19, 10, 0, 0, tzinfo=UTC)
        a = rs.capture_raw_df("forecast", _df(), now=now)
        b = rs.capture_raw_df("forecast", _df(), now=now)
        assert a["batch_id"] == b["batch_id"]
        assert a["sha256"] == b["sha256"]
        assert raw.joinpath(a["file"]).read_bytes() == raw.joinpath(b["file"]).read_bytes()

    def test_non_whitelist_or_empty_not_captured(self, env):
        raw, _ = env
        assert rs.capture_raw_df("daily", _df(), now=datetime(2026, 12, 19)) is None
        assert rs.capture_raw_df("income", pd.DataFrame(), now=datetime(2026, 12, 19)) is None
        assert not raw.exists()

    def test_capture_failure_raises_with_prefix(self, tmp_path, monkeypatch):
        blocker = tmp_path / "raw_is_a_file"
        blocker.write_text("x", encoding="utf-8")
        monkeypatch.setattr(cfg_paths, "RAW_SNAPSHOTS_ROOT", str(blocker))
        with pytest.raises(rs.RawSnapshotError) as ei:
            rs.capture_raw_df("income", _df(), now=datetime(2026, 12, 19))
        assert str(ei.value).startswith("raw_snapshot:")

    def test_manifest_failure_cleans_orphan_gz(self, env):
        raw, _ = env
        day_dir = raw / "20261219"
        (day_dir / "manifest.jsonl").mkdir(parents=True)  # manifest 为目录 → 追加失败
        with pytest.raises(rs.RawSnapshotError):
            rs.capture_raw_df("income", _df(), now=datetime(2026, 12, 19))
        gz_files = (
            list((day_dir / "income").glob("*.jsonl.gz")) if (day_dir / "income").is_dir() else []
        )
        assert gz_files == []


class TestRotate:
    def _make_day(self, raw: Path, day: str, table: str = "income"):
        now = datetime(int(day[:4]), int(day[4:6]), int(day[6:8]), 10, 0, 0)
        info = rs.capture_raw_df(table, _df(), now=now)
        return info

    def test_keep_days_boundary_dry_run_and_apply(self, env):
        raw, _ = env
        data_root = raw.parent
        self._make_day(raw, "20261019")  # 61 天前 → 过期
        self._make_day(raw, "20261020")  # 恰 60 天 → 保留（< cutoff 才过期）
        payload, rc = rot.rotate(str(data_root), 60, apply=False, today=date(2026, 12, 19))
        assert rc == 0
        assert payload == {
            "keep_days": 60,
            "scanned_days": 2,
            "expired_days": 1,
            "deleted_days": 0,
            "sha_mismatch": 0,
            "dry_run": True,
        }
        assert (raw / "20261019").is_dir() and (raw / "20261020").is_dir()
        payload, rc = rot.rotate(str(data_root), 60, apply=True, today=date(2026, 12, 19))
        assert rc == 0 and payload["deleted_days"] == 1 and payload["dry_run"] is False
        assert not (raw / "20261019").exists()
        assert (raw / "20261020").is_dir()

    def test_sha_mismatch_not_deleted_rc1(self, env):
        raw, _ = env
        data_root = raw.parent
        info = self._make_day(raw, "20261019")
        fp = raw / info["file"]
        fp.write_bytes(fp.read_bytes() + b"x")  # 篡改 gz
        payload, rc = rot.rotate(str(data_root), 60, apply=True, today=date(2026, 12, 19))
        assert rc == 1 and payload["sha_mismatch"] >= 1 and payload["deleted_days"] == 0
        assert (raw / "20261019").is_dir()

    def test_missing_manifest_not_deleted_rc1(self, env):
        raw, _ = env
        data_root = raw.parent
        self._make_day(raw, "20261019")
        (raw / "20261019" / "manifest.jsonl").unlink()
        payload, rc = rot.rotate(str(data_root), 60, apply=True, today=date(2026, 12, 19))
        assert rc == 1 and payload["sha_mismatch"] == 1 and payload["deleted_days"] == 0
        assert (raw / "20261019").is_dir()

    def test_keep_days_range_and_cli(self, env, capsys):
        raw, _ = env
        data_root = raw.parent
        with pytest.raises(rot.UsageError):
            rot.rotate(str(data_root), 29)
        with pytest.raises(rot.UsageError):
            rot.rotate(str(data_root), 91)
        assert rot.main(["--data-root", str(data_root), "--keep-days", "29", "--json"]) == 2
        assert rot.main(["--data-root", str(data_root), "--keep-days", "30", "--json"]) == 0
        capsys.readouterr()
        rc = rot.main(["--data-root", str(data_root), "--json"])
        payload = json.loads(capsys.readouterr().out)
        assert rc == 0 and payload["keep_days"] == 60 and payload["dry_run"] is True

    def test_cli_missing_root_rc0_zero_payload(self, tmp_path, capsys):
        rc = rot.main(["--data-root", str(tmp_path / "empty"), "--json"])
        payload = json.loads(capsys.readouterr().out)
        assert rc == 0 and payload["scanned_days"] == 0 and payload["deleted_days"] == 0


class TestFinancialAutoHook:
    def test_upsert_by_year_captures_financial_and_records_registry(self, env):
        raw, mkt = env
        df = pd.DataFrame(
            [
                {"ts_code": "000001.SZ", "end_date": "20260930", "revenue": 1.0},
                {"ts_code": "000001.SZ", "end_date": "20260630", "revenue": 2.0},
            ]
        )
        r = upsert_by_year(
            df,
            str(mkt / "income"),
            date_col="end_date",
            subset=["ts_code", "end_date"],
            sort_by="end_date",
        )
        assert r["fail"] == 0
        gz = list(raw.glob("*/income/*.jsonl.gz"))
        assert len(gz) == 1
        info = it.query_ingest("income", "20260930")
        assert info["status"] == "recorded" and info["history"][0]["command"] == "full_download"
        assert it.query_ingest("income", "20260630")["status"] == "recorded"
        # 非 financial 白名单表经 upsert_by_year 不触发 raw 采集
        upsert_by_year(
            pd.DataFrame({"ts_code": ["000001.SZ"], "end_date": ["20260930"], "x": [1]}),
            str(mkt / "forecast"),
            date_col="end_date",
            subset=["ts_code", "end_date"],
        )
        assert list(raw.glob("*/forecast/*.jsonl.gz")) == []

    def test_financial_capture_failure_fail_closed_no_parquet(self, env, tmp_path):
        _, mkt = env
        blocker = tmp_path / "raw_blocked"
        blocker.write_text("x", encoding="utf-8")
        cfg_paths.RAW_SNAPSHOTS_ROOT = str(blocker)  # type: ignore[misc]
        df = pd.DataFrame([{"ts_code": "000001.SZ", "end_date": "20260930", "revenue": 1.0}])
        with pytest.raises(rs.RawSnapshotError):
            upsert_by_year(
                df,
                str(mkt / "balancesheet"),
                date_col="end_date",
                subset=["ts_code", "end_date"],
                sort_by="end_date",
            )
        assert not (mkt / "balancesheet").exists()
