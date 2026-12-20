# -*- coding: utf-8 -*-
"""REQ-20261215-02 U1–U6：`reader.codes_from_store` single 分支 + `verify_landed --root`。

全部 fixture 落 tmp_path；唯一真实只读用例 U6 标 ``slow``。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

import common.reader as reader

_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = _ROOT / "scripts" / "verify_landed.py"


def _write(path: Path, df: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path)


def _run_verify(root: Path, table: str, codes_file: Path, *extra: str):
    env = {**os.environ, "PYTHONUTF8": "1"}
    return subprocess.run(
        [
            sys.executable,
            str(_SCRIPT),
            "--table",
            table,
            "--codes-file",
            str(codes_file),
            "--root",
            str(root),
            *extra,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        cwd=str(_ROOT),
    )


def _write_codes(path: Path, codes: list[str]) -> Path:
    path.write_text("\n".join(codes) + "\n", encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _clean_reader_cache():
    reader.clear_cache()
    yield
    reader.clear_cache()


def test_u1_single_ts_code(tmp_path):
    root = tmp_path / "store"
    _write(
        root / "margin" / "margin.parquet",
        pd.DataFrame(
            {
                "ts_code": ["600000.SH", "000001.SZ", "600000.SH"],
                "trade_date": ["20260101", "20260101", "20260102"],
            }
        ),
    )
    assert reader.detect_layout("margin", root=str(root)) == "single"
    assert reader.has_code_column("margin", root=str(root)) is True
    assert reader.codes_from_store("margin", root=str(root)) == ["000001.SZ", "600000.SH"]


def test_u2_single_index_code(tmp_path):
    root = tmp_path / "store"
    _write(
        root / "index_weight" / "index_weight.parquet",
        pd.DataFrame(
            {
                "index_code": ["000905.SH", "000300.SH", "000300.SH"],
                "trade_date": ["20260101", "20260101", "20260102"],
            }
        ),
    )
    assert reader.single_code_col("index_weight") == "index_code"
    assert reader.detect_layout("index_weight", root=str(root)) == "single"
    assert reader.has_code_column("index_weight", root=str(root)) is True
    assert reader.codes_from_store("index_weight", root=str(root)) == [
        "000300.SH",
        "000905.SH",
    ]


def test_u3_single_no_code_column(tmp_path):
    root = tmp_path / "store"
    _write(
        root / "cn_cpi" / "cn_cpi.parquet",
        pd.DataFrame({"date": ["20260101", "20260201"], "value": [1.5, 1.6]}),
    )
    assert reader.has_code_column("cn_cpi", root=str(root)) is False
    assert reader.codes_from_store("cn_cpi", root=str(root)) == []


def test_u4_by_year_by_code_and_multi_file_single(tmp_path):
    root = tmp_path / "store"
    _write(
        root / "daily" / "2025.parquet",
        pd.DataFrame({"ts_code": ["600000.SH", "000001.SZ"], "trade_date": ["20251231"] * 2}),
    )
    _write(
        root / "daily" / "2026.parquet",
        pd.DataFrame({"ts_code": ["600000.SH", "300750.SZ"], "trade_date": ["20260102"] * 2}),
    )
    assert reader.detect_layout("daily", root=str(root)) == "by_year"
    assert reader.codes_from_store("daily", root=str(root)) == [
        "000001.SZ",
        "300750.SZ",
        "600000.SH",
    ]

    _write(
        root / "custom" / "600000.SH.parquet",
        pd.DataFrame({"ts_code": ["600000.SH"], "trade_date": ["20260102"]}),
    )
    _write(
        root / "custom" / "000001.SZ.parquet",
        pd.DataFrame({"ts_code": ["000001.SZ"], "trade_date": ["20260102"]}),
    )
    assert reader.detect_layout("custom", root=str(root)) == "by_code"
    assert reader.codes_from_store("custom", root=str(root)) == ["000001.SZ", "600000.SH"]

    # 多文件 single（derived 形态：文件名不等于表名，取并集）
    _write(
        root / "derived" / "fund_basic_patch.parquet",
        pd.DataFrame({"ts_code": ["510050.SH"], "trade_date": ["20260102"]}),
    )
    _write(
        root / "derived" / "x.parquet",
        pd.DataFrame({"ts_code": ["510300.SH"], "trade_date": ["20260102"]}),
    )
    assert reader.detect_layout("derived", root=str(root)) == "single"
    assert reader.codes_from_store("derived", root=str(root)) == ["510050.SH", "510300.SH"]


def test_u4b_year_file_corrupt_warns_stderr(tmp_path, capsys):
    root = tmp_path / "store"
    _write(
        root / "moneyflow" / "2025.parquet",
        pd.DataFrame({"ts_code": ["600000.SH"], "trade_date": ["20251231"]}),
    )
    bad = root / "moneyflow" / "2026.parquet"
    bad.write_bytes(b"not a parquet file")
    got = reader._codes_from_year_files("moneyflow", root=str(root))
    err = capsys.readouterr().err
    assert got == ["600000.SH"]
    assert "[WARN]" in err and "2026.parquet" in err


def _make_store(tmp_path: Path) -> Path:
    root = tmp_path / "store"
    _write(
        root / "margin" / "margin.parquet",
        pd.DataFrame({"ts_code": ["600000.SH", "000001.SZ"], "trade_date": ["20260102"] * 2}),
    )
    _write(
        root / "index_weight" / "index_weight.parquet",
        pd.DataFrame({"index_code": ["000300.SH", "000905.SH"], "trade_date": ["20260102"] * 2}),
    )
    _write(
        root / "cn_cpi" / "cn_cpi.parquet",
        pd.DataFrame({"date": ["20260101", "20260201"], "value": [1.5, 1.6]}),
    )
    _write(
        root / "daily" / "2025.parquet",
        pd.DataFrame({"ts_code": ["600000.SH"], "trade_date": ["20251231"]}),
    )
    _write(
        root / "daily" / "2026.parquet",
        pd.DataFrame({"ts_code": ["000001.SZ"], "trade_date": ["20260102"]}),
    )
    _write(
        root / "byc" / "600000.SH.parquet",
        pd.DataFrame({"ts_code": ["600000.SH"], "trade_date": ["20260102"]}),
    )
    return root


def test_u5_verify_landed_single_and_root(tmp_path):
    root = _make_store(tmp_path)

    # single ts_code：2 码全命中 → rc=0，--json 4 键
    c2 = _write_codes(tmp_path / "c2.txt", ["600000.SH", "000001.SZ"])
    r = _run_verify(root, "margin", c2, "--json")
    assert r.returncode == 0, r.stderr
    payload = json.loads(r.stdout)
    assert set(payload) == {"table", "total", "landed", "missing"}
    assert payload == {"table": "margin", "total": 2, "landed": 2, "missing": []}

    # 清单多 1 码 → rc=1
    c3 = _write_codes(tmp_path / "c3.txt", ["600000.SH", "000001.SZ", "300750.SZ"])
    r = _run_verify(root, "margin", c3, "--json")
    assert r.returncode == 1, r.stderr
    payload = json.loads(r.stdout)
    assert payload["missing"] == ["300750.SZ"]

    # 表目录缺失 → rc=2，FATAL 仅 stderr，stdout 无 JSON
    r = _run_verify(root, "no_such_table", c2, "--json")
    assert r.returncode == 2
    assert "[FATAL]" in r.stderr
    assert r.stdout.strip() == ""

    # 无码 single → rc=2
    r = _run_verify(root, "cn_cpi", c2, "--json")
    assert r.returncode == 2
    assert "[FATAL]" in r.stderr and "无代码列" in r.stderr
    assert r.stdout.strip() == ""

    # single index_code：2 码全命中 → rc=0
    ci = _write_codes(tmp_path / "ci.txt", ["000300.SH", "000905.SH"])
    r = _run_verify(root, "index_weight", ci, "--json")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["landed"] == 2

    # by_year fixture：rc=0 / rc=1 不变
    cd = _write_codes(tmp_path / "cd.txt", ["600000.SH", "000001.SZ"])
    r = _run_verify(root, "daily", cd, "--json")
    assert r.returncode == 0, r.stderr
    cd_miss = _write_codes(tmp_path / "cd_miss.txt", ["600000.SH", "999999.SZ"])
    r = _run_verify(root, "daily", cd_miss, "--json")
    assert r.returncode == 1, r.stderr
    assert json.loads(r.stdout)["missing"] == ["999999.SZ"]

    # by_code fixture：rc=0 / rc=1 不变
    cb = _write_codes(tmp_path / "cb.txt", ["600000.SH"])
    assert _run_verify(root, "byc", cb, "--json").returncode == 0
    cb_miss = _write_codes(tmp_path / "cb_miss.txt", ["600000.SH", "000001.SZ"])
    r = _run_verify(root, "byc", cb_miss, "--json")
    assert r.returncode == 1, r.stderr


@pytest.mark.slow
def test_u6_real_index_weight_slow(tmp_path):
    """真实只读：index_weight（single，index_code 列）含 000300.SH → rc=0。"""
    codes_file = _write_codes(tmp_path / "iw.txt", ["000300.SH"])
    env = {**os.environ, "PYTHONUTF8": "1"}
    r = subprocess.run(
        [
            sys.executable,
            str(_SCRIPT),
            "--table",
            "index_weight",
            "--codes-file",
            str(codes_file),
            "--json",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        cwd=str(_ROOT),
    )
    assert r.returncode == 0, r.stderr
    payload = json.loads(r.stdout)
    assert payload["missing"] == []
    assert payload["landed"] >= 1
