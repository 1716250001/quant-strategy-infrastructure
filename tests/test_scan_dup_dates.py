# -*- coding: utf-8 -*-
"""REQ-20261215-02 V1–V3：`scripts/scan_dup_dates.py` 只读冲突日扫描。

全部 fixture 落 tmp_path；校验只读（文件 sha256/size/mtime 不变、除 --out 外无新文件）。
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pandas as pd

_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = _ROOT / "scripts" / "scan_dup_dates.py"


def _write(path: Path, df: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path)


def _run(*args: str):
    env = {**os.environ, "PYTHONUTF8": "1"}
    return subprocess.run(
        [sys.executable, str(_SCRIPT), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        cwd=str(_ROOT),
    )


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_v1_conflict_days_and_columns(tmp_path):
    root = tmp_path / "alt"
    _write(
        root / "clean_lg" / "clean_lg.parquet",
        pd.DataFrame({"date": ["20260101", "20260102"], "value": [1.0, 2.0]}),
    )
    _write(
        root / "dup_lg" / "dup_lg.parquet",
        pd.DataFrame(
            {
                "date": ["20260101", "20260101", "20260102", "20260102", "20260103"],
                "value": [1.0, 2.0, None, 3.0, 4.0],
                "tag": ["A", "A", "B", "B", "C"],
                "same": [0, 0, 0, 0, 0],
            }
        ),
    )
    out = tmp_path / "out" / "r.md"
    r = _run(
        "--tables",
        "clean_lg,dup_lg",
        "--root",
        str(root),
        "--out",
        str(out),
    )
    assert r.returncode == 0, r.stderr
    assert out.is_file()
    text = out.read_text(encoding="utf-8")
    # 汇总表：clean_lg 无冲突；dup_lg 2 冲突日 / 整行重复 0
    assert "| `clean_lg` | 2 | 20260102 | 0 | 0 |" in text
    assert "| `dup_lg` | 5 | 20260103 | 2 | 0 |" in text
    assert "| **合计** | 7 | — | 2 | 0 |" in text
    # 逐冲突日：值 vs 值（20260101）与 null vs 值（20260102）均只冲突 value 列
    assert "| `clean_lg` | 无冲突日 | — | — |" in text
    assert "| `dup_lg` | 20260101 | 2 | value |" in text
    assert "| `dup_lg` | 20260102 | 2 | value |" in text
    # 干净日期 20260103 不在冲突日表
    assert "| `dup_lg` | 20260103 |" not in text
    assert "## 判定口径" in text
    assert "只读声明" in text


def test_v1b_full_row_duplicates_not_conflict_day(tmp_path):
    root = tmp_path / "alt"
    _write(
        root / "same_lg" / "same_lg.parquet",
        pd.DataFrame(
            {
                "date": ["20260104", "20260104", "20260105"],
                "value": [1.0, 1.0, 2.0],
            }
        ),
    )
    out = tmp_path / "r.md"
    r = _run("--tables", "same_lg", "--root", str(root), "--out", str(out))
    assert r.returncode == 0, r.stderr
    text = out.read_text(encoding="utf-8")
    # 全相同行日期不计入冲突日；整行重复单独计 1
    assert "| `same_lg` | 3 | 20260105 | 0 | 1 |" in text
    assert "| **合计** | 3 | — | 0 | 1 |" in text
    assert "| `same_lg` | 无冲突日 | — | — |" in text


def test_v2_missing_corrupt_and_nodate_rc2_no_receipt(tmp_path):
    root = tmp_path / "alt"
    _write(
        root / "clean_lg" / "clean_lg.parquet",
        pd.DataFrame({"date": ["20260101"], "value": [1.0]}),
    )
    bad = root / "bad_lg" / "bad_lg.parquet"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_bytes(b"not a parquet file")
    _write(
        root / "nodate_lg" / "nodate_lg.parquet",
        pd.DataFrame({"value": [1.0, 2.0]}),
    )

    # 缺表（且前表已扫完）→ rc=2、回执不写
    out1 = tmp_path / "r1.md"
    r = _run("--tables", "clean_lg,missing_lg", "--root", str(root), "--out", str(out1))
    assert r.returncode == 2
    assert "[FATAL]" in r.stderr and "missing_lg" in r.stderr
    assert not out1.exists()

    # 损坏 parquet → rc=2、回执不写
    out2 = tmp_path / "r2.md"
    r = _run("--tables", "bad_lg", "--root", str(root), "--out", str(out2))
    assert r.returncode == 2
    assert "[FATAL]" in r.stderr
    assert not out2.exists()

    # 缺 date 列 → rc=2、回执不写
    out3 = tmp_path / "r3.md"
    r = _run("--tables", "nodate_lg", "--root", str(root), "--out", str(out3))
    assert r.returncode == 2
    assert "[FATAL]" in r.stderr and "date" in r.stderr
    assert not out3.exists()


def test_v3_read_only_and_only_receipt_written(tmp_path):
    root = tmp_path / "alt"
    _write(
        root / "dup_lg" / "dup_lg.parquet",
        pd.DataFrame(
            {
                "date": ["20260101", "20260101", "20260102"],
                "value": [1.0, 2.0, 3.0],
            }
        ),
    )
    before = {
        p: (p.stat().st_size, p.stat().st_mtime_ns, _sha(p)) for p in root.rglob("*") if p.is_file()
    }
    before_files = {p for p in tmp_path.rglob("*") if p.is_file()}

    out = tmp_path / "receipt" / "r.md"
    r = _run("--tables", "dup_lg", "--root", str(root), "--out", str(out))
    assert r.returncode == 0, r.stderr

    after = {
        p: (p.stat().st_size, p.stat().st_mtime_ns, _sha(p)) for p in root.rglob("*") if p.is_file()
    }
    assert after == before
    after_files = {p for p in tmp_path.rglob("*") if p.is_file()}
    assert after_files - before_files == {out}
