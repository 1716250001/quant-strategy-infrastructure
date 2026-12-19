# -*- coding: utf-8 -*-
"""raw_snapshots 轮转清理 CLI（REQ-20261218-01 D1b-G4；默认 dry-run，只读）。

**规则**
- 根目录：`<--data-root>/raw_snapshots`（`--data-root` 缺省 `config.paths.DATA_ROOT`，
  即 `D:\\全量数据`；若传入路径本身以 `raw_snapshots` 结尾则直接作根）。
- 保留期：`--keep-days`，默认 `config.paths.RAW_SNAPSHOT_KEEP_DAYS`（60），范围 **30–90**
  （越界 → rc=2）。按捕获日目录 `YYYYMMDD` 判定：`dir_date < today - keep_days` 才过期。
- **删前逐文件校验 manifest**：读取 `<day>/manifest.jsonl`，对每条 `file` 校验存在/`size`/
  `sha256`（gz 文件）；任一条不符 → 该日**不删**并计入 `sha_mismatch`（rc=1）。
  manifest 缺失/损坏/无条目 → 同样视为校验失败不删（sha_mismatch += 1）。
- 默认 **dry-run**（不删）；`--apply` 才 `rmtree` 过期且校验通过的日目录，并打印清理日志。
- 输出 JSON：`{keep_days, scanned_days, expired_days, deleted_days, sha_mismatch, dry_run}`。
- 退出码：**0 正常（无 mismatch）/ 1 存在 sha 校验失败 / 2 用法·范围·IO 错**。
- 只依赖 stdlib；不触主库/备份/历史 parquet。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from datetime import date as _date, datetime, timedelta


class UsageError(ValueError):
    pass


def _cfg_paths():
    from config import paths as cfg_paths

    return cfg_paths


def _today() -> _date:
    return datetime.now().date()


def _valid_day(name: str) -> bool:
    if len(name) != 8 or not name.isdigit():
        return False
    try:
        _date(int(name[:4]), int(name[4:6]), int(name[6:8]))
    except ValueError:
        return False
    return True


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_raw_root(data_root: str | None) -> str:
    paths = _cfg_paths()
    if data_root is None:
        base = getattr(paths, "RAW_SNAPSHOTS_ROOT", None)
        if base:
            return str(base)
        return os.path.join(str(paths.DATA_ROOT), "raw_snapshots")
    base = str(data_root)
    if os.path.basename(os.path.normpath(base)) == "raw_snapshots":
        return base
    return os.path.join(base, "raw_snapshots")


def verify_day_manifest(raw_root: str, day: str) -> int:
    """校验某日 manifest：返回 mismatch 条数（0=全部通过；manifest 缺失/空/坏 → 1）。"""
    day_dir = os.path.join(raw_root, day)
    manifest_path = os.path.join(day_dir, "manifest.jsonl")
    if not os.path.isfile(manifest_path):
        return 1
    mismatches = 0
    entries = 0
    try:
        with open(manifest_path, encoding="utf-8") as fh:
            lines = [ln.strip() for ln in fh if ln.strip()]
    except OSError:
        return 1
    for line in lines:
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            mismatches += 1
            continue
        if not isinstance(item, dict) or not item.get("file"):
            mismatches += 1
            continue
        entries += 1
        rel = str(item["file"])
        fp = os.path.join(raw_root, *rel.replace("\\", "/").split("/"))
        if not os.path.isfile(fp):
            mismatches += 1
            continue
        try:
            if int(item.get("size", -1)) != os.path.getsize(fp):
                mismatches += 1
                continue
            if str(item.get("sha256")) != _sha256_file(fp):
                mismatches += 1
                continue
        except (OSError, ValueError):
            mismatches += 1
    if entries == 0 and mismatches == 0:
        return 1  # 空 manifest 视作校验失败（不删）
    return mismatches


def rotate(
    data_root: str | None,
    keep_days: int | None = None,
    *,
    apply: bool = False,
    today: _date | None = None,
) -> tuple[dict, int]:
    """执行/模拟轮转；返回 (payload, rc)。rc: 0 正常 / 1 有 sha 校验失败 / 2 IO 错。"""
    paths = _cfg_paths()
    if keep_days is None:
        keep_days = int(getattr(paths, "RAW_SNAPSHOT_KEEP_DAYS", 60))
    keep_days = int(keep_days)
    if keep_days < 30 or keep_days > 90:
        raise UsageError(f"--keep-days 须在 30–90 之间，得 {keep_days}")
    raw_root = resolve_raw_root(data_root)
    today = today or _today()
    cutoff = today - timedelta(days=keep_days)
    payload = {
        "keep_days": keep_days,
        "scanned_days": 0,
        "expired_days": 0,
        "deleted_days": 0,
        "sha_mismatch": 0,
        "dry_run": not apply,
    }
    if not os.path.isdir(raw_root):
        return payload, 0
    try:
        names = sorted(os.listdir(raw_root))
    except OSError as exc:
        raise UsageError(f"读取 raw_snapshots 失败：{exc}") from exc
    for name in names:
        full = os.path.join(raw_root, name)
        if not os.path.isdir(full) or not _valid_day(name):
            continue
        payload["scanned_days"] += 1
        day = _date(int(name[:4]), int(name[4:6]), int(name[6:8]))
        if not day < cutoff:
            continue
        payload["expired_days"] += 1
        mm = verify_day_manifest(raw_root, name)
        if mm:
            payload["sha_mismatch"] += mm
            print(
                f"[ERROR] raw_snapshot sha校验失败，未删除 {name}（mismatch={mm}）",
                file=sys.stderr,
            )
            continue
        if apply:
            try:
                shutil.rmtree(full)
            except OSError as exc:
                raise UsageError(f"删除 {name} 失败：{exc}") from exc
            payload["deleted_days"] += 1
            print(f"[i] 已清理过期 raw_snapshots 日目录：{name}")
    return payload, (1 if payload["sha_mismatch"] else 0)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="raw_snapshots 轮转清理（默认 dry-run；rc 0/1/2）")
    p.add_argument("--data-root", default=None, help="数据根（缺省 config.paths.DATA_ROOT）")
    p.add_argument("--keep-days", type=int, default=None, help="保留天数（30–90，默认 60）")
    p.add_argument("--apply", action="store_true", help="实际删除（默认只读 dry-run）")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    return p


def main(argv: list[str] | None = None) -> int:
    try:
        args = _build_parser().parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else 2
    try:
        payload, rc = rotate(
            args.data_root, args.keep_days, apply=bool(args.apply)
        )
    except UsageError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2))
    else:
        print(
            f"[{'apply' if args.apply else 'dry-run'}] keep_days={payload['keep_days']}"
            f" scanned={payload['scanned_days']} expired={payload['expired_days']}"
            f" deleted={payload['deleted_days']} sha_mismatch={payload['sha_mismatch']}"
        )
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
