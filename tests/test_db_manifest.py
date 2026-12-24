# -*- coding: utf-8 -*-
"""REQ-20261218-01 D1a-G5：`tools/db/manifest.py`（db_manifest.v1）build/verify 测试。

覆盖：默认 16 表白名单；build 两次逐字节一致 + 字段/统计/元数据；缺失表跳过告警；
verify 一致 rc=0 / 篡改 rc=1 / 用法错·坏 manifest rc=2；`--market-dir` 快照交叉校验与
最小重建（tmp 副本）rc=0；兼容 D2 `index_weight_manifest.py` 旧条目（n_dates/n_codes）；
`--deep` pk_dup；`--as-of`/`--snapshot-id` 显式注入；忽略 mtime_ns/db_version。
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from tools.db import manifest as mf

_DAILY_ROWS = [
    {"ts_code": "000001.SZ", "trade_date": "20240102", "amount": 10.0},
    {"ts_code": "000001.SZ", "trade_date": "20240103", "amount": 11.0},
    {"ts_code": "600000.SH", "trade_date": "20240102", "amount": 20.0},
]


@pytest.fixture()
def market(tmp_path: Path) -> Path:
    root = tmp_path / "market_data"
    (root / "daily").mkdir(parents=True)
    (root / "metadata").mkdir(parents=True)
    (root / "index_weight").mkdir(parents=True)
    pq.write_table(pa.Table.from_pylist(_DAILY_ROWS), root / "daily" / "2024.parquet")
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "ts_code": "000001.SZ",
                    "name": "平安银行",
                    "list_date": "19910403",
                    "delist_date": None,
                }
            ]
        ),
        root / "metadata" / "stock_basic.parquet",
    )
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "index_code": "000300.SH",
                    "con_code": "600000.SH",
                    "trade_date": "20160129",
                    "weight": 1.5,
                },
                {
                    "index_code": "000300.SH",
                    "con_code": "000001.SZ",
                    "trade_date": "20160129",
                    "weight": 2.5,
                },
            ]
        ),
        root / "index_weight" / "index_weight.parquet",
    )
    (root / "metadata" / "db_version.json").write_text(
        json.dumps(
            {
                "version": "MD-TEST.1",
                "generated_at": "2026-01-01T00:00:00+08:00",
                "checkpoint_rev": 7,
                "tables_changed": ["daily"],
            }
        ),
        encoding="utf-8",
    )
    return root


def _build(market: Path, out: Path, *extra: str) -> int:
    return mf.main(["build", "--out", str(out), "--market-dir", str(market), *extra])


class TestBuild:
    def test_default_tables_whitelist_16(self):
        assert len(mf.DEFAULT_TABLES) == 16
        assert set(mf.DEFAULT_TABLES) == {
            "daily",
            "daily_basic",
            "adj_factor",
            "stk_limit",
            "suspend_d",
            "namechange",
            "moneyflow",
            "income",
            "balancesheet",
            "cashflow",
            "fina_indicator",
            "forecast",
            "express",
            "disclosure_date",
            "index_weight",
            "stock_basic",
        }

    def test_build_deterministic_fields_and_metadata(self, market: Path, tmp_path: Path):
        out1 = tmp_path / "m1.json"
        out2 = tmp_path / "m2.json"
        args = [
            "--tables",
            "daily,stock_basic,index_weight",
            "--as-of",
            "20240131",
            "--snapshot-id",
            "s1",
        ]
        assert _build(market, out1, *args) == 0
        assert _build(market, out2, *args) == 0
        assert out1.read_bytes() == out2.read_bytes()
        payload = json.loads(out1.read_text(encoding="utf-8"))
        assert payload["schema_version"] == "db_manifest.v1"
        assert payload["as_of"] == "20240131"
        assert payload["snapshot_id"] == "s1"
        assert payload["db_version"] == {
            "version": "MD-TEST.1",
            "generated_at": "2026-01-01T00:00:00+08:00",
            "checkpoint_rev": 7,
        }
        assert payload["missing_tables"] == []
        assert sorted(payload["tables"]) == ["daily", "index_weight", "stock_basic"]
        d = payload["tables"]["daily"]
        assert d["rows"] == 3
        assert d["date_col"] == "trade_date"
        assert d["date_min"] == "20240102" and d["date_max"] == "20240103"
        assert d["pk"] == ["ts_code", "trade_date"]
        assert d["pk_dup"] is None
        assert len(d["schema_sha256"]) == 64
        assert len(d["files"]) == 1
        f = d["files"][0]
        assert set(f) == {"path", "size", "mtime_ns", "sha256"}
        assert f["path"] == "daily/2024.parquet"
        src = market / "daily" / "2024.parquet"
        assert f["size"] == src.stat().st_size
        assert f["sha256"] == hashlib.sha256(src.read_bytes()).hexdigest()
        sb = payload["tables"]["stock_basic"]
        assert sb["date_col"] is None and sb["date_min"] is None and sb["date_max"] is None
        assert sb["pk"] is None
        assert sb["files"][0]["path"] == "metadata/stock_basic.parquet"
        iw = payload["tables"]["index_weight"]
        assert iw["pk"] == ["index_code", "con_code", "trade_date"]
        assert iw["date_min"] == "20160129" and iw["date_max"] == "20160129"

    def test_optional_fields_omitted_by_default(self, market: Path, tmp_path: Path):
        out = tmp_path / "m.json"
        assert _build(market, out, "--tables", "daily") == 0
        payload = json.loads(out.read_text(encoding="utf-8"))
        assert payload["as_of"] is None
        assert "snapshot_id" not in payload
        assert payload["missing_tables"] == []

    def test_missing_table_skipped_with_warning(self, market: Path, tmp_path: Path, capsys):
        out = tmp_path / "m.json"
        assert _build(market, out, "--tables", "daily,moneyflow") == 0
        err = capsys.readouterr().err
        assert "moneyflow" in err
        payload = json.loads(out.read_text(encoding="utf-8"))
        assert list(payload["tables"]) == ["daily"]
        assert payload["missing_tables"] == ["moneyflow"]

    def test_deep_pk_dup(self, market: Path, tmp_path: Path):
        p = market / "daily" / "2024.parquet"
        rows = [*_DAILY_ROWS, dict(_DAILY_ROWS[0], amount=99.0)]
        pq.write_table(pa.Table.from_pylist(rows), p)
        out = tmp_path / "m.json"
        assert _build(market, out, "--tables", "daily", "--deep") == 0
        payload = json.loads(out.read_text(encoding="utf-8"))
        assert payload["tables"]["daily"]["pk_dup"] == 1

    def test_missing_db_version_is_null(self, market: Path, tmp_path: Path):
        (market / "metadata" / "db_version.json").unlink()
        out = tmp_path / "m.json"
        assert _build(market, out, "--tables", "daily") == 0
        assert json.loads(out.read_text(encoding="utf-8"))["db_version"] is None

    def test_unknown_table_rc2(self, market: Path, tmp_path: Path):
        assert _build(market, tmp_path / "m.json", "--tables", "daily,bogus") == 2


class TestVerify:
    def test_verify_consistent_rc0(self, market: Path, tmp_path: Path, capsys):
        out = tmp_path / "m.json"
        assert _build(market, out, "--tables", "daily,stock_basic,index_weight") == 0
        capsys.readouterr()
        rc = mf.main(["verify", "--manifest", str(out), "--market-dir", str(market), "--json"])
        payload = json.loads(capsys.readouterr().out)
        assert rc == 0 and payload["ok"] is True and payload["n_diffs"] == 0
        assert payload["n_tables"] == 3

    def test_verify_detects_tamper_rc1(self, market: Path, tmp_path: Path, capsys):
        out = tmp_path / "m.json"
        assert _build(market, out, "--tables", "daily,index_weight") == 0
        pq.write_table(
            pa.Table.from_pylist(
                [*_DAILY_ROWS, {"ts_code": "000002.SZ", "trade_date": "20240102", "amount": 1.0}]
            ),
            market / "daily" / "2024.parquet",
        )
        capsys.readouterr()
        rc = mf.main(["verify", "--manifest", str(out), "--market-dir", str(market), "--json"])
        payload = json.loads(capsys.readouterr().out)
        assert rc == 1 and payload["ok"] is False
        assert any("rows" in d for d in payload["diffs"])
        assert any("sha256" in d for d in payload["diffs"])

    def test_verify_missing_table_rc1(self, market: Path, tmp_path: Path):
        out = tmp_path / "m.json"
        assert _build(market, out, "--tables", "daily,index_weight") == 0
        shutil.rmtree(market / "index_weight")
        assert mf.main(["verify", "--manifest", str(out), "--market-dir", str(market)]) == 1

    def test_verify_ignores_mtime_and_db_version_drift(self, market: Path, tmp_path: Path):
        out = tmp_path / "m.json"
        assert _build(market, out, "--tables", "daily") == 0
        (market / "metadata" / "db_version.json").write_text(
            json.dumps({"version": "MD-OTHER.9"}), encoding="utf-8"
        )
        pq.write_table(pa.Table.from_pylist(_DAILY_ROWS), market / "daily" / "2024.parquet")
        assert mf.main(["verify", "--manifest", str(out), "--market-dir", str(market)]) == 0

    def test_verify_snapshot_cross_check_and_minimal_rebuild(self, market: Path, tmp_path: Path):
        out = tmp_path / "m.json"
        assert _build(market, out, "--tables", "daily,stock_basic,index_weight") == 0
        snap_root = tmp_path / "snap"
        shutil.copytree(market, snap_root / "market_data")
        # --market-dir 传上级目录自动落 market_data；快照副本交叉校验 rc=0
        assert mf.main(["verify", "--manifest", str(out), "--market-dir", str(snap_root)]) == 0
        # 篡改副本 → rc=1
        pq.write_table(
            pa.Table.from_pylist(_DAILY_ROWS[:1]),
            snap_root / "market_data" / "daily" / "2024.parquet",
        )
        assert mf.main(["verify", "--manifest", str(out), "--market-dir", str(snap_root)]) == 1
        # 最小重建校验：只复制两张小表到独立目录 → build+verify rc=0
        mini = tmp_path / "mini" / "market_data"
        (mini / "daily").mkdir(parents=True)
        (mini / "metadata").mkdir(parents=True)
        shutil.copy2(market / "daily" / "2024.parquet", mini / "daily" / "2024.parquet")
        shutil.copy2(
            market / "metadata" / "stock_basic.parquet", mini / "metadata" / "stock_basic.parquet"
        )
        mini_m = tmp_path / "mini.json"
        assert _build(mini, mini_m, "--tables", "daily,stock_basic") == 0
        assert mf.main(["verify", "--manifest", str(mini_m), "--market-dir", str(mini)]) == 0

    def test_legacy_d2_index_weight_manifest_verify(self, market: Path, tmp_path: Path, capsys):
        out = tmp_path / "m.json"
        assert _build(market, out, "--tables", "index_weight") == 0
        payload = json.loads(out.read_text(encoding="utf-8"))
        entry = payload["tables"]["index_weight"]
        legacy_entry = {
            "rows": entry["rows"],
            "n_dates": 1,
            "date_min": entry["date_min"],
            "date_max": entry["date_max"],
            "n_codes": 1,
            "files": entry["files"],
            "schema_sha256": entry["schema_sha256"],
        }
        legacy = {
            "schema_version": "db_manifest.v1",
            "data_version": "MD-TEST.1",
            "tables": {"index_weight": legacy_entry},
        }
        legacy_path = tmp_path / "legacy.json"
        legacy_path.write_text(json.dumps(legacy, sort_keys=True, indent=2), encoding="utf-8")
        assert mf.main(["verify", "--manifest", str(legacy_path), "--market-dir", str(market)]) == 0
        legacy_entry["n_dates"] = 5
        legacy_path.write_text(json.dumps(legacy, sort_keys=True, indent=2), encoding="utf-8")
        capsys.readouterr()
        rc = mf.main(
            ["verify", "--manifest", str(legacy_path), "--market-dir", str(market), "--json"]
        )
        out_json = json.loads(capsys.readouterr().out)
        assert rc == 1 and any("n_dates" in d for d in out_json["diffs"])

    def test_verify_bad_or_missing_manifest_rc2(self, market: Path, tmp_path: Path):
        assert (
            mf.main(
                ["verify", "--manifest", str(tmp_path / "nope.json"), "--market-dir", str(market)]
            )
            == 2
        )
        for bad in (
            {"schema_version": "wrong", "tables": {}},
            {"schema_version": "db_manifest.v1", "tables": {}},
            {"schema_version": "db_manifest.v1", "tables": {"bogus": {}}},
        ):
            p = tmp_path / "bad.json"
            p.write_text(json.dumps(bad), encoding="utf-8")
            assert mf.main(["verify", "--manifest", str(p), "--market-dir", str(market)]) == 2


class TestCliErrors:
    def test_usage_errors_rc2(self, market: Path, tmp_path: Path):
        assert mf.main(["bogus"]) == 2
        assert mf.main(["build"]) == 2
        assert mf.main(["verify"]) == 2
        assert _build(market, tmp_path / "m.json", "--as-of", "2024-01-31") == 2
        assert (
            mf.main(
                ["build", "--out", str(tmp_path / "m.json"), "--market-dir", str(tmp_path / "nope")]
            )
            == 2
        )
