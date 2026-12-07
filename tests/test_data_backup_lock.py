# -*- coding: utf-8 -*-
"""REQ-20261207-01：data_backup 备份锁判定（死 PID / 复用 / 超龄 / 损坏 / legacy / 所有权）。

隔离硬约束：MIRROR_ROOT 与 src 均指向 tmp_path，禁止触碰生产 `D:\\全量数据`；
`mirror()` 一律 `weekly=False` 提速。
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

import tools.data_backup as b


def _dead_pid() -> int:
    """取一个已退出进程的 PID（用于真实探测）。"""
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    pid = p.pid
    p.wait(timeout=30)
    return pid


@pytest.fixture
def env(tmp_path, monkeypatch):
    """受控临时根：src + MIRROR_ROOT，完全脱离生产目录。"""
    root = tmp_path / "_backup"
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.txt").write_text("hello", encoding="utf-8")
    (src / "sub").mkdir()
    (src / "sub" / "b.txt").write_text("world", encoding="utf-8")
    monkeypatch.setattr(b, "MIRROR_ROOT", root)
    return src, root


def _lock(root: Path) -> Path:
    return root / ".backup.lock"


def _alert(root: Path) -> Path:
    return root / "alerts" / f"TRAE-DATA-BACKUP-LOCK-{time.strftime('%Y%m%d')}.md"


def _write_lock(root: Path, payload, age: float = 0.0) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    lock = _lock(root)
    if isinstance(payload, dict):
        payload = json.dumps(payload, ensure_ascii=False)
    lock.write_text(payload, encoding="utf-8")
    if age:
        ts = time.time() - age
        os.utime(lock, (ts, ts))
    return lock


def _write_json_lock(root: Path, pid: int, host: str | None = None, age: float = 0.0) -> Path:
    return _write_lock(
        root,
        {
            "pid": pid,
            "host": host if host is not None else socket.gethostname(),
            "started_at": "2026-12-07T00:00:00",
            "token": "old-token",
        },
        age=age,
    )


# ── 1~5：JSON 锁的 PID 存活 / 复用 / 活锁超龄（反向）───────────────────────────
def test_dead_pid_json_lock_cleaned_and_backup_ok(env, capsys):
    src, root = env
    dead = _dead_pid()
    _write_json_lock(root, dead)
    assert b.mirror(src=src, weekly=False) == b.RC_OK
    assert not _lock(root).exists()
    text = _alert(root).read_text(encoding="utf-8")
    assert "不存在" in text and str(dead) in text
    assert "备份结果：成功（rc=0）" in text
    assert "[WARN]" in capsys.readouterr().out


def test_alive_pid_json_lock_rejected(env):
    src, root = env
    lock = _write_json_lock(root, os.getpid())
    before = lock.read_text(encoding="utf-8")
    assert b.mirror(src=src, weekly=False) == b.RC_LOCKED
    assert lock.exists() and lock.read_text(encoding="utf-8") == before
    assert not _alert(root).exists()


def test_reused_pid_old_lock_cleaned(env, monkeypatch):
    src, root = env
    monkeypatch.setattr(b, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(b, "_proc_create_time", lambda pid: time.time())
    _write_json_lock(root, 4242, age=7 * 3600)
    assert b.mirror(src=src, weekly=False) == b.RC_OK
    assert "复用" in _alert(root).read_text(encoding="utf-8")
    assert not _lock(root).exists()


def test_reused_pid_fresh_lock_rejected(env, monkeypatch):
    src, root = env
    monkeypatch.setattr(b, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(b, "_proc_create_time", lambda pid: time.time())
    _write_json_lock(root, 4242, age=3600)
    assert b.mirror(src=src, weekly=False) == b.RC_LOCKED
    assert _lock(root).exists()


def test_alive_pid_over_ttl_still_locked(env, monkeypatch):
    """G3 反向：活 PID + 超龄 → 仍 RC_LOCKED，锁保留。"""
    src, root = env
    monkeypatch.setattr(b, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(b, "_proc_create_time", lambda pid: time.time() - 10 * 3600)
    _write_json_lock(root, 4242, age=7 * 3600)
    assert b.mirror(src=src, weekly=False) == b.RC_LOCKED
    assert _lock(root).exists()
    assert not _alert(root).exists()


# ── 6~8：空锁 / 损坏锁按 TTL 分流 ─────────────────────────────────────────────
def test_empty_lock_fresh_rejected(env):
    src, root = env
    _write_lock(root, "", age=3600)
    assert b.mirror(src=src, weekly=False) == b.RC_LOCKED
    assert _lock(root).exists()


def test_empty_lock_stale_cleaned(env):
    src, root = env
    _write_lock(root, "", age=7 * 3600)
    assert b.mirror(src=src, weekly=False) == b.RC_OK
    assert "（空）" in _alert(root).read_text(encoding="utf-8")


def test_corrupt_lock_fresh_rejected_and_stale_cleaned(env):
    src, root = env
    _write_lock(root, "{not-a-json", age=3600)
    assert b.mirror(src=src, weekly=False) == b.RC_LOCKED
    assert _lock(root).exists()
    _write_lock(root, "{not-a-json", age=7 * 3600)
    assert b.mirror(src=src, weekly=False) == b.RC_OK
    assert "{not-a-json" in _alert(root).read_text(encoding="utf-8")


# ── 9~10：跨主机 / legacy ────────────────────────────────────────────────────
def test_cross_host_lock_rejected_with_alert(env):
    src, root = env
    _write_json_lock(root, os.getpid(), host="another-host-xyz")
    assert b.mirror(src=src, weekly=False) == b.RC_LOCKED
    assert _lock(root).exists()
    text = _alert(root).read_text(encoding="utf-8")
    assert "其他主机" in text and "another-host-xyz" in text


def test_legacy_dead_pid_cleaned(env):
    src, root = env
    dead = _dead_pid()
    _write_lock(root, str(dead))
    assert b.mirror(src=src, weekly=False) == b.RC_OK
    text = _alert(root).read_text(encoding="utf-8")
    assert "legacy" in text and str(dead) in text


def test_legacy_alive_pid_rejected(env):
    src, root = env
    _write_lock(root, str(os.getpid()))
    assert b.mirror(src=src, weekly=False) == b.RC_LOCKED
    assert _lock(root).exists()


def test_legacy_reused_pid_old_lock_cleaned(env, monkeypatch):
    src, root = env
    monkeypatch.setattr(b, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(b, "_proc_create_time", lambda pid: time.time())
    _write_lock(root, "4242", age=7 * 3600)
    assert b.mirror(src=src, weekly=False) == b.RC_OK
    assert "legacy" in _alert(root).read_text(encoding="utf-8")


# ── 11~13：所有权 / 告警降级 / 清锁后抢锁失败 ────────────────────────────────
def test_release_lock_keeps_foreign_token(env, capsys):
    """G7：锁被接管（pid 同、token 不同）时，finally 不得删除他人锁。"""
    _, root = env
    lock = _write_json_lock(root, os.getpid())
    b._release_lock(lock, "my-token")
    assert lock.exists()
    assert "接管" in capsys.readouterr().out


def test_alert_write_failure_degrades_but_backup_continues(env, capsys):
    src, root = env
    root.mkdir(parents=True, exist_ok=True)
    (root / "alerts").write_text("not-a-dir", encoding="utf-8")
    _write_json_lock(root, _dead_pid())
    assert b.mirror(src=src, weekly=False) == b.RC_OK
    out = capsys.readouterr().out
    assert "告警写入失败" in out and "继续备份" in out


def test_acquire_lost_after_cleanup_returns_locked(env, monkeypatch):
    src, root = env
    _write_json_lock(root, _dead_pid())
    real_acquire = b._acquire_lock
    calls = {"n": 0}

    def fake_acquire(lock, token):
        calls["n"] += 1
        if calls["n"] == 2:  # 清锁后另一进程抢先接管
            _write_json_lock(root, os.getpid())
        return real_acquire(lock, token)

    monkeypatch.setattr(b, "_acquire_lock", fake_acquire)
    assert b.mirror(src=src, weekly=False) == b.RC_LOCKED
    assert calls["n"] == 2
    assert _lock(root).exists()


# ── 14~16：隔离失败 / 同日追加 / 正常镜像与幂等 ──────────────────────────────
def test_quarantine_failure_returns_fail_with_alert(env, monkeypatch):
    src, root = env
    _write_json_lock(root, _dead_pid())

    def boom(lock, expected):
        raise OSError("隔离被占用")

    monkeypatch.setattr(b, "_quarantine_lock", boom)
    assert b.mirror(src=src, weekly=False) == b.RC_FAIL
    assert "隔离失败" in _alert(root).read_text(encoding="utf-8")


def test_stale_lock_replaced_before_quarantine_keeps_new_lock(env, monkeypatch):
    """P0-1-R 确定性用例：判定为 cleanup 后路径被换成活锁 → 不得隔离，RC_LOCKED。"""
    src, root = env
    _write_json_lock(root, _dead_pid(), age=7 * 3600)
    real_classify = b._classify_lock
    swapped = {"done": False}

    def classify_then_swap(info):
        action, reason = real_classify(info)
        if action == "cleanup" and not swapped["done"]:
            swapped["done"] = True
            _write_json_lock(root, os.getpid())  # 判定后、隔离前替换为活锁
        return action, reason

    monkeypatch.setattr(b, "_classify_lock", classify_then_swap)
    assert b.mirror(src=src, weekly=False) == b.RC_LOCKED
    payload = json.loads(_lock(root).read_text(encoding="utf-8"))
    assert payload["pid"] == os.getpid() and payload["token"] == "old-token"
    assert not list(root.glob(".backup.lock.stale-*"))
    assert "锁已变化" in _alert(root).read_text(encoding="utf-8")


def test_two_cleanups_same_day_append_alert(env):
    src, root = env
    _write_json_lock(root, _dead_pid())
    assert b.mirror(src=src, weekly=False) == b.RC_OK
    _write_json_lock(root, _dead_pid())
    assert b.mirror(src=src, weekly=False) == b.RC_EXISTS
    text = _alert(root).read_text(encoding="utf-8")
    assert text.count("备份锁判定") == 2
    assert "备份结果：成功（rc=0）" in text
    assert "备份结果：今日已存在（幂等，非错误）（rc=1）" in text


def test_normal_mirror_ok_and_idempotent(env):
    src, root = env
    assert b.mirror(src=src, weekly=False) == b.RC_OK
    day = root / "daily" / time.strftime("%Y%m%d")
    assert (day / "sha256.jsonl").is_file()
    report = (day / "BACKUP-REPORT.md").read_text(encoding="utf-8")
    assert "sha256 mismatch | 0" in report
    assert not _alert(root).exists()
    assert not _lock(root).exists()
    assert b.mirror(src=src, weekly=False) == b.RC_EXISTS
    assert not _lock(root).exists()


# ── 17~19：真实 ctypes / 读取分类 / 双进程并发（G6）───────────────────────────
def test_real_ctypes_probe():
    assert b._pid_alive(os.getpid()) is True
    created = b._proc_create_time(os.getpid())
    assert isinstance(created, float) and 0 < created <= time.time() + 5
    dead = _dead_pid()
    # 进程退出后内核对象可能短暂存在（句柄未释放），存活判定必须为 False；
    # 创建时间此时可能仍可读取，故只校验「不存在 → False」。
    assert b._pid_alive(dead) is False


def test_read_lock_kinds(tmp_path):
    lock = tmp_path / ".backup.lock"
    assert b._read_lock(lock)["kind"] == "missing"
    lock.write_text("12345", encoding="utf-8")
    info = b._read_lock(lock)
    assert info["kind"] == "legacy" and info["pid"] == 12345
    assert info["size"] > 0 and info["mtime_ns"] > 0
    lock.write_text(json.dumps({"pid": 1}), encoding="utf-8")
    assert b._read_lock(lock)["kind"] == "corrupt"
    lock.write_text(json.dumps({"pid": 1, "host": "h"}), encoding="utf-8")
    assert b._read_lock(lock)["kind"] == "json"


def test_read_lock_open_and_read_oserror_are_error_kind(tmp_path, monkeypatch):
    """P1-1-R：打开/读取抛 OSError → kind=error（03 §七 #16）。"""
    lock = tmp_path / ".backup.lock"
    lock.write_text("x", encoding="utf-8")

    def boom_open(*args, **kwargs):
        raise OSError("open boom")

    with monkeypatch.context() as m:
        m.setattr(b.os, "open", boom_open)
        info = b._read_lock(lock)
    assert info["kind"] == "error" and "stat 失败" in info["error"]

    def boom_read(fd, n):
        raise OSError("read boom")

    with monkeypatch.context() as m:
        m.setattr(b.os, "read", boom_read)
        info = b._read_lock(lock)
    assert info["kind"] == "error" and "读取失败" in info["error"]


def test_mirror_read_lock_error_returns_fail_with_alert(env, monkeypatch):
    """P1-1-R：锁读失败 → RC_FAIL + 告警（不得吞成 RC_LOCKED）。"""
    src, root = env
    _write_lock(root, "stale")

    def always_exists(lock, token):
        raise FileExistsError("busy")

    def boom_open(*args, **kwargs):
        raise OSError("open boom")

    monkeypatch.setattr(b, "_acquire_lock", always_exists)
    monkeypatch.setattr(b.os, "open", boom_open)
    assert b.mirror(src=src, weekly=False) == b.RC_FAIL
    text = _alert(root).read_text(encoding="utf-8")
    assert "stat 失败" in text and "锁判定失败" in text


_WORKER = r"""
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import tools.data_backup as b
root = Path(sys.argv[2])
b.MIRROR_ROOT = root
lock = root / ".backup.lock"
token = sys.argv[3]
try:
    b._acquire_lock(lock, token)
except FileExistsError:
    print("LOCKED", flush=True)
    sys.exit(3)
print("ACQUIRED", flush=True)
release = root / "release"
deadline = time.time() + 30
while not release.exists() and time.time() < deadline:
    time.sleep(0.05)
b._release_lock(lock, token)
print("RELEASED", flush=True)
"""


def test_two_processes_acquire_lock_exactly_one(env):
    """G6：双进程抢锁——恰好一个成功，另一个 RC_LOCKED；锁由成功者释放。"""
    _, root = env
    code_dir = str(Path(b.__file__).resolve().parents[1])
    root.mkdir(parents=True, exist_ok=True)

    def args(tag):
        return [sys.executable, "-c", _WORKER, code_dir, str(root), tag]

    holder = subprocess.Popen(
        args("child-a"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    try:
        deadline = time.time() + 20
        while time.time() < deadline and not _lock(root).exists():
            time.sleep(0.05)
        assert _lock(root).exists(), "子进程 A 未能建锁"
        loser = subprocess.run(args("child-b"), capture_output=True, text=True, timeout=60)
        assert loser.returncode == 3 and "LOCKED" in loser.stdout
        (root / "release").write_text("go", encoding="utf-8")
        out_a, err_a = holder.communicate(timeout=60)
        assert holder.returncode == 0, err_a
        assert "ACQUIRED" in out_a and "RELEASED" in out_a
        assert not _lock(root).exists()
    finally:
        if holder.poll() is None:
            holder.kill()


_STALE_RACE_WORKER = r"""
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import tools.data_backup as b
root = Path(sys.argv[2])
src = Path(sys.argv[3])
tag = sys.argv[4]
b.MIRROR_ROOT = root
(root / ("ready-" + tag)).write_text("1", encoding="utf-8")
deadline = time.time() + 30
while not (root / "go").exists() and time.time() < deadline:
    time.sleep(0.01)
rc = b.mirror(src=src, weekly=False)
print("RC=%d" % rc, flush=True)
sys.exit(rc)
"""


def test_two_processes_stale_lock_race_exactly_one_backup(env):
    """P1-3-R / G6：两进程同时从同一陈旧锁启动——恰一个 RC_OK，另一个 RC_LOCKED。"""
    src, root = env
    for i in range(100):
        (src / f"f{i:03d}.txt").write_text("x" * 65536, encoding="utf-8")
    _write_json_lock(root, _dead_pid(), age=7 * 3600)
    code_dir = str(Path(b.__file__).resolve().parents[1])
    root.mkdir(parents=True, exist_ok=True)

    def args(tag):
        return [
            sys.executable,
            "-c",
            _STALE_RACE_WORKER,
            code_dir,
            str(root),
            str(src),
            tag,
        ]

    first = subprocess.Popen(args("a"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    second = subprocess.Popen(args("b"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.time() + 30
        while time.time() < deadline and not (
            (root / "ready-a").exists() and (root / "ready-b").exists()
        ):
            time.sleep(0.02)
        assert (root / "ready-a").exists() and (root / "ready-b").exists(), "子进程未就绪"
        (root / "go").write_text("go", encoding="utf-8")
        out_a, err_a = first.communicate(timeout=120)
        out_b, err_b = second.communicate(timeout=120)
        codes = sorted([first.returncode, second.returncode])
        assert codes == [0, 3], (codes, out_a, err_a, out_b, err_b)
        assert not _lock(root).exists()
        assert not list(root.glob(".backup.lock.stale-*"))
        reports = list((root / "daily").glob("*/BACKUP-REPORT.md"))
        assert len(reports) == 1
    finally:
        for proc in (first, second):
            if proc.poll() is None:
                proc.kill()
