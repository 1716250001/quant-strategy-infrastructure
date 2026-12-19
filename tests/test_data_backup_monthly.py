# -*- coding: utf-8 -*-
"""REQ-20261218-01 D1a-G5：data_backup 月备（`_backup/monthly/YYYYMM`，KEEP_MONTHLY=12）。

隔离硬约束：MIRROR_ROOT / DEFAULT_ROOT 均指向 tmp_path，禁止触碰生产 `D:\\全量数据`。
覆盖：月备创建（sha256.jsonl + BACKUP-REPORT.md）、当月随每日更新、跨月新建、
保留 12 月轮转与旧月清理、mirror 集成（daily/weekly 既有行为不变）。
"""

from __future__ import annotations

import json
from datetime import datetime as real_datetime
from pathlib import Path

import pytest

import tools.data_backup as b


@pytest.fixture
def env(tmp_path, monkeypatch):
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.txt").write_text("hello", encoding="utf-8")
    (src / "sub").mkdir()
    (src / "sub" / "b.bin").write_bytes(b"\x00\x01\x02")
    root = tmp_path / "_backup"
    monkeypatch.setattr(b, "MIRROR_ROOT", root)
    monkeypatch.setattr(b, "DEFAULT_ROOT", src)
    return src, root


def _sha_rows(mdir: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in (mdir / "sha256.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_monthly_constants_and_daily_weekly_unchanged():
    assert b.KEEP_DAILY == 7 and b.KEEP_WEEKLY == 4
    assert b.KEEP_MONTHLY == 12


def test_update_monthly_creates_snapshot_with_sha_and_report(env):
    src, root = env
    stamp, removed, stats = b._update_monthly(src, "202612")
    assert stamp == "202612" and removed == []
    mdir = root / "monthly" / "202612"
    assert (mdir / "sha256.jsonl").is_file() and (mdir / "BACKUP-REPORT.md").is_file()
    rows = _sha_rows(mdir)
    assert sorted(e["rel"] for e in rows) == ["a.txt", "sub/b.bin"]
    assert all((mdir / e["rel"]).is_file() for e in rows)
    assert (mdir / "a.txt").read_text(encoding="utf-8") == "hello"
    report = (mdir / "BACKUP-REPORT.md").read_text(encoding="utf-8")
    assert "月备" in report and "202612" in report
    assert stats["files"] == 2


def test_update_monthly_refreshes_same_month_when_src_changes(env):
    src, root = env
    b._update_monthly(src, "202612")
    (src / "a.txt").write_text("hello-v2", encoding="utf-8")
    (src / "c.txt").write_text("new", encoding="utf-8")
    (src / "sub" / "b.bin").unlink()
    _, removed, _ = b._update_monthly(src, "202612")
    assert removed == []
    mdir = root / "monthly" / "202612"
    assert (mdir / "a.txt").read_text(encoding="utf-8") == "hello-v2"
    assert (mdir / "c.txt").read_text(encoding="utf-8") == "new"
    assert not (mdir / "sub" / "b.bin").exists()
    assert sorted(e["rel"] for e in _sha_rows(mdir)) == ["a.txt", "c.txt"]
    assert not (root / "monthly" / ".tmp-202612").exists()


def test_monthly_rotation_keeps_12_and_cleans_old_months(env):
    src, root = env
    months = [f"2026{m:02d}" for m in range(1, 13)] + ["202701", "202702"]
    removed_log: list[str] = []
    for m in months:
        _, removed, _ = b._update_monthly(src, m)
        removed_log.extend(removed)
    dirs = sorted(d.name for d in (root / "monthly").iterdir() if d.is_dir())
    assert len(dirs) == 12
    assert dirs[0] == "202603" and dirs[-1] == "202702"
    assert "202601" in removed_log and "202602" in removed_log
    for m in dirs:
        mdir = root / "monthly" / m
        assert (mdir / "sha256.jsonl").is_file()
        assert (mdir / "BACKUP-REPORT.md").is_file()


def test_mirror_maintains_monthly_and_keeps_daily_weekly_behavior(env, monkeypatch):
    src, root = env

    class FakeDatetime:
        @classmethod
        def now(cls):
            return real_datetime(2026, 12, 19, 12, 0, 0)

    monkeypatch.setattr(b, "datetime", FakeDatetime)
    assert b.mirror(src=src, weekly=True) == b.RC_OK
    day = root / "daily" / "20261219"
    assert (day / "sha256.jsonl").is_file() and (day / "BACKUP-REPORT.md").is_file()
    wk_name = real_datetime(2026, 12, 19).strftime("%Y%W")
    assert (root / "weekly" / wk_name).is_dir()
    mdir = root / "monthly" / "202612"
    assert (mdir / "sha256.jsonl").is_file() and (mdir / "BACKUP-REPORT.md").is_file()
    assert (mdir / "a.txt").read_text(encoding="utf-8") == "hello"
    # 同日重跑 → RC_EXISTS（幂等语义不变）
    assert b.mirror(src=src, weekly=True) == b.RC_EXISTS
