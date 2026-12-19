# -*- coding: utf-8 -*-
"""D2-NF6 单测：`tools/db/index_weight_manifest.py`（build/verify，db_manifest.v1）。

覆盖：build 两次逐字节一致；schema 字段齐全；verify 一致 rc=0；篡改副本 rc=1；
缺文件/用法错/坏 manifest rc=2；verify 忽略 mtime_ns / data_version；
`--data-root` 传上级数据目录可自动落 `market_data`。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from tools.db import index_weight_manifest as iwm

ROWS = [
    {"index_code": "000300.SH", "con_code": "600000.SH", "trade_date": "20160129", "weight": 1.5},
    {"index_code": "000300.SH", "con_code": "000001.SZ", "trade_date": "20160129", "weight": 2.5},
    {"index_code": "000300.SH", "con_code": "600000.SH", "trade_date": "20160229", "weight": 1.2},
    {"index_code": "000905.SH", "con_code": "000001.SZ", "trade_date": "20160229", "weight": 0.8},
]


@pytest.fixture()
def market(tmp_path: Path) -> Path:
    root = tmp_path / "market_data"
    (root / "index_weight").mkdir(parents=True)
    (root / "metadata").mkdir(parents=True)
    pq.write_table(pa.Table.from_pylist(ROWS), root / "index_weight" / "index_weight.parquet")
    (root / "metadata" / "db_version.json").write_text(
        json.dumps({"version": "MD-TEST.1", "generated_at": "2026-01-01T00:00:00+08:00"}),
        encoding="utf-8",
    )
    return root


def _build(market: Path, out: Path, *extra: str) -> int:
    return iwm.main(["build", "--out", str(out), "--data-root", str(market), *extra])


class TestBuild:
    def test_build_deterministic_and_schema_fields(self, market: Path, tmp_path: Path):
        out1 = tmp_path / "m1.json"
        out2 = tmp_path / "m2.json"
        assert _build(market, out1) == 0
        assert _build(market, out2) == 0
        assert out1.read_bytes() == out2.read_bytes()
        payload = json.loads(out1.read_text(encoding="utf-8"))
        assert payload["schema_version"] == "db_manifest.v1"
        assert payload["data_version"] == "MD-TEST.1"
        assert "generated_at" not in payload
        assert set(payload["tables"]) == {"index_weight"}
        entry = payload["tables"]["index_weight"]
        assert set(entry) == {
            "rows",
            "n_dates",
            "date_min",
            "date_max",
            "n_codes",
            "files",
            "schema_sha256",
        }
        assert entry["rows"] == 4
        assert entry["n_dates"] == 2
        assert entry["date_min"] == "20160129"
        assert entry["date_max"] == "20160229"
        assert entry["n_codes"] == 2
        assert len(entry["schema_sha256"]) == 64
        assert len(entry["files"]) == 1
        f = entry["files"][0]
        assert set(f) == {"path", "size", "mtime_ns", "sha256"}
        assert f["path"] == "index_weight/index_weight.parquet"
        src = market / "index_weight" / "index_weight.parquet"
        assert f["size"] == src.stat().st_size
        assert f["mtime_ns"] == src.stat().st_mtime_ns
        assert f["sha256"] == hashlib.sha256(src.read_bytes()).hexdigest()

    def test_generated_at_only_when_explicit(self, market: Path, tmp_path: Path):
        out = tmp_path / "m.json"
        assert _build(market, out, "--generated-at", "2026-12-19T00:00:00Z") == 0
        payload = json.loads(out.read_text(encoding="utf-8"))
        assert payload["generated_at"] == "2026-12-19T00:00:00Z"

    def test_data_root_parent_auto_resolves(self, market: Path, tmp_path: Path):
        out_parent = tmp_path / "parent.json"
        out_market = tmp_path / "market.json"
        assert iwm.main(["build", "--out", str(out_parent), "--data-root", str(tmp_path)]) == 0
        assert _build(market, out_market) == 0
        assert out_parent.read_bytes() == out_market.read_bytes()


class TestVerify:
    def test_verify_consistent_rc0(self, market: Path, tmp_path: Path):
        out = tmp_path / "m.json"
        assert _build(market, out) == 0
        assert (
            iwm.main(
                ["verify", "--manifest", str(out), "--data-root", str(market), "--json"]
            )
            == 0
        )

    def test_verify_detects_value_tamper_rc1(self, market: Path, tmp_path: Path, capsys):
        out = tmp_path / "m.json"
        assert _build(market, out) == 0
        copy = tmp_path / "copy"
        (copy / "index_weight").mkdir(parents=True)
        tampered = [dict(r) for r in ROWS]
        tampered[0]["weight"] = 9.99
        pq.write_table(
            pa.Table.from_pylist(tampered), copy / "index_weight" / "index_weight.parquet"
        )
        capsys.readouterr()
        rc = iwm.main(
            ["verify", "--manifest", str(out), "--data-root", str(copy), "--json"]
        )
        payload = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert payload["ok"] is False and payload["n_diffs"] >= 1
        assert any("sha256" in d for d in payload["diffs"])

    def test_verify_detects_row_added_rc1(self, market: Path, tmp_path: Path, capsys):
        out = tmp_path / "m.json"
        assert _build(market, out) == 0
        copy = tmp_path / "copy"
        (copy / "index_weight").mkdir(parents=True)
        extra = [
            *ROWS,
            {
                "index_code": "000905.SH",
                "con_code": "600000.SH",
                "trade_date": "20160229",
                "weight": 0.1,
            },
        ]
        pq.write_table(pa.Table.from_pylist(extra), copy / "index_weight" / "index_weight.parquet")
        capsys.readouterr()
        rc = iwm.main(["verify", "--manifest", str(out), "--data-root", str(copy), "--json"])
        payload = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert any("rows" in d for d in payload["diffs"])

    def test_verify_ignores_mtime_and_data_version(self, market: Path, tmp_path: Path):
        out = tmp_path / "m.json"
        assert _build(market, out) == 0
        # 改 db_version（其他表变更导致漂移）与重写同内容 parquet（mtime 变）→ 仍 rc=0
        (market / "metadata" / "db_version.json").write_text(
            json.dumps({"version": "MD-20261220.9"}), encoding="utf-8"
        )
        pq.write_table(
            pa.Table.from_pylist(ROWS), market / "index_weight" / "index_weight.parquet"
        )
        assert iwm.main(["verify", "--manifest", str(out), "--data-root", str(market)]) == 0

    def test_verify_missing_or_bad_manifest_rc2(self, market: Path, tmp_path: Path):
        out = tmp_path / "m.json"
        assert _build(market, out) == 0
        assert (
            iwm.main(
                ["verify", "--manifest", str(tmp_path / "nope.json"), "--data-root", str(market)]
            )
            == 2
        )
        bad = tmp_path / "bad.json"
        bad.write_text('{"schema_version": "wrong", "tables": {}}', encoding="utf-8")
        assert (
            iwm.main(["verify", "--manifest", str(bad), "--data-root", str(market)]) == 2
        )

    def test_build_missing_parquet_rc2(self, tmp_path: Path):
        assert (
            iwm.main(
                ["build", "--out", str(tmp_path / "m.json"), "--data-root", str(tmp_path / "nope")]
            )
            == 2
        )

    def test_usage_error_rc2(self):
        assert iwm.main(["bogus"]) == 2
        assert iwm.main(["build"]) == 2
        assert iwm.main(["verify"]) == 2
