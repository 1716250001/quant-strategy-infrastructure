# -*- coding: utf-8 -*-
"""中央实验台账（**REQ-20261217-01**，回测 30 条自检 #16/#17/#18/#25）。

落点：`回测产物/experiment_log/experiments.jsonl`（append-only JSONL；不写主库）。

纪律：
    1. **只追加**：本模块**不提供**删除/改写 API；每次写入一行、`flush` + `os.fsync`；
    2. **并发安全**：`O_CREAT|O_EXCL` 锁文件 + 重试（Windows WinError 32/5 既有教训）+
       陈旧锁回收（mtime 超过 `LOCK_STALE_SECONDS`）；
    3. **坏行 fail-loud**：`read_records` 任一行 JSON 非法/字段非法 ⇒ 抛 `LedgerError`
       （含行号），不得跳过；
    4. **N 口径**（写死）：
       - 狭义 `narrow` = 本策略选择过程中 `counted_in_N=true` 且 `n_scope="narrow"` 的
         `n_trials_batch` 之和（按 `strategy` 过滤）；
       - 广义 `broad` = 团队/历史累计全部 `counted_in_N=true` 且 `n_scope="broad"` 的
         `n_trials_batch` 之和（跨全部策略）；
       - `used = max(narrow, broad)`；若 `narrow + broad == 0`（或 `used < 1`）⇒ `used=None`
         （**禁止默认 N=1**），`available=False`。
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

__all__ = [
    "LEDGER_SCHEMA_VERSION",
    "LOCK_STALE_SECONDS",
    "LedgerError",
    "append_record",
    "compute_n",
    "read_records",
    "validate_record",
]

LEDGER_SCHEMA_VERSION = "experiment_log.v1"
#: 锁文件陈旧阈值（秒）：超过视为遗留锁（进程崩溃残留）并回收
LOCK_STALE_SECONDS = 60.0
#: 获取锁的超时（秒）
LOCK_TIMEOUT_SECONDS = 20.0
_TS_PAT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_REQUIRED_NONEMPTY_STR = (
    "run_id",
    "strategy",
    "params_hash",
    "command",
    "script",
    "operator",
)
_N_SCOPES = ("narrow", "broad")


class LedgerError(ValueError):
    """台账校验/读写错误（fail-loud：含行号或键名）。"""


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_record(record: Mapping[str, Any]) -> None:
    """校验单条台账记录（违反 ⇒ `LedgerError`，消息含键名）。"""
    if not isinstance(record, Mapping):
        raise LedgerError(f"台账记录须为 JSON object，得 {type(record).__name__}")
    if record.get("schema_version") != LEDGER_SCHEMA_VERSION:
        raise LedgerError(
            f"schema_version 须为 {LEDGER_SCHEMA_VERSION!r}，得 {record.get('schema_version')!r}"
        )
    ts = record.get("ts_utc")
    if not isinstance(ts, str) or not _TS_PAT.match(ts):
        raise LedgerError(f"ts_utc 须匹配 YYYY-MM-DDTHH:MM:SSZ，得 {ts!r}")
    for key in _REQUIRED_NONEMPTY_STR:
        val = record.get(key)
        if not isinstance(val, str) or not val.strip():
            raise LedgerError(f"{key} 须为非空字符串，得 {val!r}")
    if not isinstance(record.get("params"), dict):
        raise LedgerError(f"params 须为 object，得 {type(record.get('params')).__name__}")
    n_batch = record.get("n_trials_batch")
    if not _is_int(n_batch) or n_batch < 0:
        raise LedgerError(f"n_trials_batch 须为 int ≥ 0，得 {n_batch!r}")
    if not isinstance(record.get("result_summary"), dict):
        raise LedgerError(
            f"result_summary 须为 object，得 {type(record.get('result_summary')).__name__}"
        )
    if not isinstance(record.get("counted_in_N"), bool):
        raise LedgerError(f"counted_in_N 须为 bool，得 {record.get('counted_in_N')!r}")
    if record.get("n_scope") not in _N_SCOPES:
        raise LedgerError(f"n_scope 须 ∈ {_N_SCOPES}，得 {record.get('n_scope')!r}")
    if not isinstance(record.get("note"), str):
        raise LedgerError(f"note 须为 str，得 {type(record.get('note')).__name__}")


def _acquire_lock(lock_path: Path) -> None:
    """`O_CREAT|O_EXCL` 独占锁；超时/陈旧锁/Windows 竞争重试。"""
    deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            return
        except FileExistsError:
            try:
                age = time.time() - lock_path.stat().st_mtime
            except OSError:
                age = 0.0
            if age > LOCK_STALE_SECONDS:
                try:
                    os.remove(lock_path)
                except OSError:
                    pass
                continue
            if time.monotonic() >= deadline:
                raise LedgerError(
                    f"台账锁超时（{LOCK_TIMEOUT_SECONDS:.0f}s）：{lock_path}"
                ) from None
            time.sleep(0.01)
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def _release_lock(lock_path: Path) -> None:
    deadline = time.monotonic() + 2.0
    while True:
        try:
            os.remove(lock_path)
            return
        except FileNotFoundError:
            return
        except OSError:
            if time.monotonic() >= deadline:
                return
            time.sleep(0.01)


def append_record(path: str | Path, record: Mapping[str, Any]) -> dict[str, Any]:
    """追加一条台账记录（校验 → 锁 → 追加 + flush + fsync → 解锁）；返回记录本身。"""
    validate_record(record)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(dict(record), ensure_ascii=False, sort_keys=True) + "\n"
    lock_path = target.with_name(target.name + ".lock")
    _acquire_lock(lock_path)
    try:
        with target.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
    finally:
        _release_lock(lock_path)
    return dict(record)


def read_records(path: str | Path) -> list[dict[str, Any]]:
    """读取台账全部记录（不存在 ⇒ `[]`；坏行/坏 schema ⇒ `LedgerError` 含行号）。"""
    target = Path(path)
    if not target.is_file():
        return []
    with target.open(encoding="utf-8", newline="") as fh:
        raw = fh.read()
    if not raw:
        return []
    lines = raw.splitlines()
    records: list[dict[str, Any]] = []
    for lineno, line in enumerate(lines, 1):
        if not line.strip():
            raise LedgerError(f"台账第 {lineno} 行为空行（仅允许文件结尾换行）")
        try:
            data = json.loads(line)
        except json.JSONDecodeError as exc:
            raise LedgerError(f"台账第 {lineno} 行 JSON 非法：{exc}") from exc
        try:
            validate_record(data)
        except LedgerError as exc:
            raise LedgerError(f"台账第 {lineno} 行：{exc}") from exc
        records.append(data)
    return records


def compute_n(records: Sequence[Mapping[str, Any]], *, strategy: str) -> dict[str, Any]:
    """按 §3.6 口径汇总 N（narrow / broad / used / 可用性）。"""
    narrow = 0
    broad = 0
    records_for_strategy = 0
    for rec in records:
        if rec.get("strategy") == strategy:
            records_for_strategy += 1
        if rec.get("counted_in_N") is not True:
            continue
        n_batch = int(rec.get("n_trials_batch") or 0)
        scope = rec.get("n_scope")
        if scope == "narrow" and rec.get("strategy") == strategy:
            narrow += n_batch
        elif scope == "broad":
            broad += n_batch
    used: int | None = max(narrow, broad)
    if narrow + broad == 0 or used < 1:
        used = None
    return {
        "narrow": narrow,
        "broad": broad,
        "used": used,
        "records_total": len(records),
        "records_for_strategy": records_for_strategy,
        "available": used is not None,
    }
