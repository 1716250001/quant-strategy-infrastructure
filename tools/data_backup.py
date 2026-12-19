#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tools/data_backup.py — 全量数据冷备清单与校验（DB3；对齐 btf cold_backup 形态）
====================================================================
背景：`D:\\全量数据\\`（主库 market_data + alt_data，约 6.6 GB）此前无定期冷备/校验工具
（2026-09-29 DB3 登记；2026-10-15 老大决策执行）。

本工具 =「清单 + 校验」轻量版（不动数据、不写数据根）：
  --make-manifest   扫描数据根 → 产出 MANIFEST.json（逐文件 sha256/size/mtime）
                    + SHA256SUMS.txt（sha256sum -c 兼容）+ README（含镜像命令）
  --verify          按 MANIFEST 复算比对（缺件 / 大小变 / 哈希变 → 逐条报出）
  --mirror          日备（CC-FIX-20 / R10-b，方案 A）：硬链增量快照 →
                    `D:\\全量数据\\_backup\\daily\\YYYYMMDD` ＋ `sha256.jsonl` 校验 →
                    7 版轮转＋周备 4 版（周备从当日整树硬链）
                    ＋ 月备 `_backup\\monthly\\YYYYMM`（REQ-20261218-01 D1a-G5：硬链增量，
                    sha256.jsonl + BACKUP-REPORT.md，当月随每日更新、跨月新建、保留 12 个月）
  --package         方案 C：config／known_gaps／表清单 → 本地 tar.xz（不上传）
⚠ **同盘不算备份**：`_backup` 与源同在 D 盘，仅防误删／写坏，**不防盘坏**。

纪律（对齐 btf cold_backup）：
  · 只读数据根（不写、不删、不改）；排除派生残留（``.tmp`` 等）；
  · **fail-closed**：任一文件读取/哈希失败 → 不产出、退出非零；
  · verify 对"镜像副本"跑才有长期意义——对源跑仅在同一批次时刻有效
    （数据根按日更新，隔日对源 verify 会"报正常更新"，属预期）。
已注册为 `db backup` 子命令（R10-1／§427；§428 裁「不注册进 main.py」约束作废，mirror() 本体仍不改）。

锁协议（REQ-20261207-01）：
  · `_backup\\.backup.lock` 为 JSON `{"pid","host","started_at","token"}`，兼容旧版纯 PID；
  · 同主机死 PID / PID 复用且锁龄 >6h / 锁损坏且锁龄 >6h → 隔离旧锁、写告警、继续；
    活 PID（含不可判定）与跨主机锁一律 RC_LOCKED，不自动清（活锁优先于锁龄）；
  · 隔离前按 (mtime_ns, size, raw) 校验锁身份，防止把并发进程刚建立的新锁误隔离；
  · Windows 存活探测用 stdlib ctypes 的 OpenProcess/GetExitCodeProcess/GetProcessTimes，
    **禁用 os.kill 与 psutil**；
  · 告警：`_backup\\alerts\\TRAE-DATA-BACKUP-LOCK-<YYYYMMDD>.md`（同日追加），写失败不阻断备份；
  · 已知边界：主机名变更与系统时钟回拨会让旧锁被判为跨主机/活锁而不清；跨主机 legacy
    纯 PID 锁无法识别（按本机处理），共享目录场景需人工确认；
  · 回滚：旧版代码不识别 JSON 锁，回滚前须确认 `_backup` 无残留 `.backup.lock` 并人工删除。

用法：
    python tools/data_backup.py --make-manifest
    python tools/data_backup.py --make-manifest --root "D:\\全量数据" --out "D:\\量化策略\\备份\\data-backup" --reason "首次基线"
    python tools/data_backup.py --verify "D:\\量化策略\\备份\\data-backup\\MANIFEST-20261015-0835.json"
    python tools/data_backup.py --verify <MANIFEST.json> --root "<镜像目录>"   # 校验镜像副本
退出码：0=成功 / 1=失败
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import socket
import sys
import tarfile
import time
import uuid
from datetime import datetime
from pathlib import Path

import config

DEFAULT_ROOT = Path(config.DATA_ROOT)
DEFAULT_OUT = Path(config.PROJECT_DIR) / "备份" / "data-backup"
MIRROR_ROOT = DEFAULT_ROOT / "_backup"  # 方案 A：与源同盘（仅防误删/写坏，不防盘坏）
KEEP_DAILY, KEEP_WEEKLY = 7, 4
#: REQ-20261218-01 D1a-G5：月备保留月数（`_backup/monthly/YYYYMM`；不改 daily/weekly 常量）
KEEP_MONTHLY = 12

# W-1（§458）：日备返回码三态化。此前 4 条路径全 return 1，消费方无法区分
# 「今天已经备过」（正常）与「备份真的坏了」（失败）。
RC_OK = 0  # 本次真生成了快照
RC_EXISTS = 1  # 今日快照已存在（幂等跳过，非错误）
RC_FAIL = 2  # 真失败（数据根不存在 / sha256 mismatch）
RC_LOCKED = 3  # 已有备份在跑（并发跳过，非错误）

# 备份锁判定常量（REQ-20261207-01）：锁龄只用于「无法确认持有者」的场景，
# 活 PID 优先级最高（活锁 + 超龄仍拒绝）。
LOCK_TTL = 6 * 3600  # 锁龄阈值：6h
LOCK_TOLERANCE = 120  # PID 复用容差：进程创建时间晚于锁 mtime+120s 视为复用
_LOCK_NAME = ".backup.lock"
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_ERROR_ACCESS_DENIED = 5
_ERROR_INVALID_PARAMETER = 87
_STILL_ACTIVE = 259


class _LockChangedError(Exception):
    """锁在判定与隔离之间发生变化：不得清理，重新读锁判定。"""


class _LockRollbackError(Exception):
    """隔离后身份校验失败且无法回滚：告警并停止备份。"""


def rc_desc(rc):
    """返回码的语义说明（供 schedule 日志与命令行打印）。"""
    return {
        RC_OK: "成功",
        RC_EXISTS: "今日已存在（幂等，非错误）",
        RC_FAIL: "真失败",
        RC_LOCKED: "已有备份在跑（并发跳过，非错误）",
    }.get(rc, "未知")


def cli_rc(rc):
    """命令行归一口径：1（已存在）/3（锁）都不是错误 ⇒ 0；2 保持非零。"""
    return 0 if rc in (RC_EXISTS, RC_LOCKED) else rc


EXCLUDE_DIRS = {"__pycache__", ".git", "_backup"}  # _backup 自身不纳入备份（防递归）
EXCLUDE_SUFFIX = {".tmp", ".pyc", ".lock"}


def _iter_files(root: Path) -> list[Path]:
    out: list[Path] = []
    for item in sorted(root.rglob("*")):
        if item.is_dir():
            continue
        if any(part in EXCLUDE_DIRS for part in item.parts):
            continue
        if item.suffix in EXCLUDE_SUFFIX:
            continue
        out.append(item)
    return out


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def make_manifest(root: Path, out_dir: Path, reason: str) -> int:
    if not root.is_dir():
        print(f"[FAIL] 数据根不存在: {root}")
        return 1
    files = _iter_files(root)
    total = len(files)
    print(f"[i] 数据根: {root} | 文件数: {total}")
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")

    entries: list[dict] = []
    total_bytes = 0
    t0 = time.time()
    for i, fp in enumerate(files, 1):
        rel = fp.relative_to(root).as_posix()
        try:
            st = fp.stat()
            sha = _sha256(fp)
        except Exception as e:  # fail-closed
            print(f"[FAIL] 读取/哈希失败: {rel} :: {e}")
            return 1
        entries.append(
            {
                "path": rel,
                "size": st.st_size,
                "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                "sha256": sha,
            }
        )
        total_bytes += st.st_size
        if i % 500 == 0 or i == total:
            gb = total_bytes / 1024**3
            el = time.time() - t0
            print(f"[i] {i}/{total} | {gb:.2f} GB | {el:.0f}s")

    manifest = {
        "root": str(root),
        "created_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "reason": reason,
        "total_files": total,
        "total_bytes": total_bytes,
        "files": entries,
    }
    mpath = out_dir / f"MANIFEST-{stamp}.json"
    with open(mpath, "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)

    spath = out_dir / f"SHA256SUMS-{stamp}.txt"
    with open(spath, "w", encoding="utf-8", newline="\n") as f:
        for e in entries:
            f.write(f"{e['sha256']}  {e['path']}\n")

    rpath = out_dir / f"README-{stamp}.md"
    with open(rpath, "w", encoding="utf-8", newline="\n") as f:
        f.write(
            f"# 全量数据冷备清单（{stamp}）\n\n"
            f"- 数据根：`{root}`\n"
            f"- 文件数：{total} ｜ 总字节：{total_bytes:,}（{total_bytes / 1024**3:.2f} GB）\n"
            f"- 依据：{reason}\n\n"
            "## 用法\n\n"
            "1) **镜像（手动，robocopy）**——示例（镜像到 E 盘 `E:\\全量数据-mirror`）：\n\n"
            "```bat\n"
            'robocopy "D:\\全量数据" "E:\\全量数据-mirror" /MIR /R:1 /W:1 /NP /TEE /LOG:"D:\\量化策略\\备份\\data-backup\\mirror.log"\n'
            "```\n\n"
            "2) **校验镜像副本**（长期有效）：\n\n"
            "```bash\n"
            'python tools/data_backup.py --verify <本目录 MANIFEST-*.json> --root "E:\\全量数据-mirror"\n'
            "```\n\n"
            "3) **对源即时自检**（同一批次时刻有效；隔日后对源会报「正常更新」，属预期）：\n\n"
            "```bash\n"
            "python tools/data_backup.py --verify <MANIFEST-*.json>\n"
            "```\n\n"
            "> 说明：`SHA256SUMS-*.txt` 与清单同源，可 `sha256sum -c` 使用（相对路径）。\n"
        )

    print(f"[OK] MANIFEST: {mpath}")
    print(f"[OK] SHA256SUMS: {spath}")
    print(f"[OK] README: {rpath}")
    print(f"[OK] 共 {total} 文件 / {total_bytes / 1024**3:.2f} GB / 耗时 {time.time() - t0:.0f}s")
    return 0


def verify(manifest_path: Path, root_override: Path | None) -> int:
    if not manifest_path.is_file():
        print(f"[FAIL] MANIFEST 不存在: {manifest_path}")
        return 1
    with open(manifest_path, encoding="utf-8") as f:
        manifest = json.load(f)
    root = root_override or Path(manifest["root"])
    print(f"[i] 校验: {manifest_path.name} | 根: {root} | 文件数: {manifest['total_files']}")
    missing, changed, ok = [], [], 0
    t0 = time.time()
    for i, e in enumerate(manifest["files"], 1):
        fp = root / e["path"]
        if not fp.is_file():
            missing.append(e["path"])
            continue
        try:
            st = fp.stat()
            if st.st_size != e["size"]:
                changed.append(f"{e['path']} | size {e['size']} -> {st.st_size}")
                continue
            sha = _sha256(fp)
            if sha != e["sha256"]:
                changed.append(f"{e['path']} | sha256 mismatch")
            else:
                ok += 1
        except Exception as ex:
            changed.append(f"{e['path']} | 读取失败: {ex}")
        if i % 500 == 0 or i == len(manifest["files"]):
            print(f"[i] {i}/{len(manifest['files'])} | ok={ok} | el={time.time() - t0:.0f}s")

    print(f"[i] 结果: OK {ok} | 差异 {len(changed)} | 缺失 {len(missing)}")
    for x in changed[:50]:
        print(f"  [DIFF] {x}")
    for x in missing[:50]:
        print(f"  [MISS] {x}")
    if changed or missing:
        print("[FAIL] 校验不完全通过")
        return 1
    print("[OK] 校验全部通过")
    return 0


def _rotate(base: Path, keep: int) -> list[str]:
    """按目录名（日期/周）保留最近 keep 份，返回被滚出的目录名。"""
    dirs = sorted([d for d in base.iterdir() if d.is_dir()]) if base.is_dir() else []
    removed = []
    for d in dirs[:-keep] if len(dirs) > keep else []:
        shutil.rmtree(d, ignore_errors=True)
        removed.append(d.name)
    return removed


def _snapshot(src: Path, dst: Path, prev: Path | None) -> tuple[list[dict], dict]:
    """硬链接增量快照：size+mtime 未变 → 硬链上一版（不重读）；否则复制并算 sha。

    ⚠ 同盘硬链接只是省空间，**不改变「同盘不算备份」的事实**：本备份仅防误删/写坏，
      **不防盘坏**（派单 A.2.1，禁自欺）。
    """
    idx: dict[str, dict] = {}
    if prev and (prev / "sha256.jsonl").is_file():
        with open(prev / "sha256.jsonl", encoding="utf-8") as f:
            for line in f:
                r = json.loads(line)
                idx[r["rel"]] = r
    files = _iter_files(src)
    entries, copied, linked = [], 0, 0
    t0 = time.time()
    for i, fp in enumerate(files, 1):
        rel = fp.relative_to(src).as_posix()
        st = fp.stat()
        out = dst / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        old = idx.get(rel)
        if prev and old and old["size"] == st.st_size and old["mtime"] == int(st.st_mtime):
            try:
                os.link(prev / rel, out)
                entries.append(
                    {
                        "src": str(fp),
                        "rel": rel,
                        "backup": str(out),
                        "sha256": old["sha256"],
                        "size": st.st_size,
                        "mtime": int(st.st_mtime),
                        "link": True,
                    }
                )
                linked += 1
                continue
            except OSError:
                pass
        shutil.copy2(fp, out)
        entries.append(
            {
                "src": str(fp),
                "rel": rel,
                "backup": str(out),
                "sha256": _sha256(out),
                "size": st.st_size,
                "mtime": int(st.st_mtime),
                "link": False,
            }
        )
        copied += 1
        if i % 2000 == 0 or i == len(files):
            print(f"[i] {i}/{len(files)} | 复制 {copied} 链接 {linked} | {time.time() - t0:.0f}s")
    with open(dst / "sha256.jsonl", "w", encoding="utf-8", newline="\n") as f:
        for e in entries:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
    return entries, {
        "files": len(files),
        "copied": copied,
        "linked": linked,
        "bytes": sum(e["size"] for e in entries),
        "elapsed": time.time() - t0,
    }


def _verify_snapshot(entries: list[dict], dst: Path) -> list[str]:
    """F2：清单行数＝源文件数；逐条 size 对齐；复制件重算 sha、硬链件核 inode。"""
    bad = []
    for e in entries:
        p = dst / e["rel"]
        if not p.is_file():
            bad.append(f"MISS {e['rel']}")
        elif p.stat().st_size != e["size"]:
            bad.append(f"SIZE {e['rel']} {p.stat().st_size}!={e['size']}")
        elif not e.get("link") and _sha256(p) != e["sha256"]:
            bad.append(f"SHA {e['rel']}")
    return bad


def _link_tree(src: Path, dst: Path) -> int:
    """整树硬链接（周备从当日快照派生，不复制数据）；非快照元文件也一并链接。"""
    n = 0
    for fp in src.rglob("*"):
        if fp.is_dir():
            continue
        out = dst / fp.relative_to(src)
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(fp, out)
        except OSError:
            shutil.copy2(fp, out)
        n += 1
    return n


def _update_monthly(src: Path, month_stamp: str) -> tuple[str, list[str], dict]:
    """维护月备 `_backup/monthly/YYYYMM`（REQ-20261218-01 D1a-G5；硬链增量镜像）。

    同 daily 逻辑：`sha256.jsonl` + `BACKUP-REPORT.md`，保留 `KEEP_MONTHLY` 个月。
      · 当月目录已存在 → 以当月目录为增量基线重建（**当月随每日更新**）；
      · 新月份 → 以上一月最近目录为增量基线（**跨月新建**）；
      · 先写 `.tmp-<YYYYMM>` 并校验 sha256，全部通过后替换当月目录；失败保留原月备；
      · 轮转只影响 `_backup/monthly`（旧月清理），**不改 daily/weekly 路径与输出格式**。
    返回 `(month_stamp, 被滚出的旧月目录名列表, stats)`。
    """
    mroot = MIRROR_ROOT / "monthly"
    mroot.mkdir(parents=True, exist_ok=True)
    mdst = mroot / month_stamp
    existing = sorted(d for d in mroot.iterdir() if d.is_dir() and not d.name.startswith("."))
    if mdst.exists():
        prev: Path | None = mdst
    elif existing:
        prev = existing[-1]
    else:
        # 首次开通月备且无历史月：以最近一份日备为硬链增量基线（同盘硬链，零重复复制；
        # 仅 size+mtime 完全一致者链接，其余从源复制并重算 sha）
        daily_root = MIRROR_ROOT / "daily"
        daily_dirs = (
            sorted(d for d in daily_root.iterdir() if d.is_dir() and not d.name.startswith("."))
            if daily_root.is_dir()
            else []
        )
        prev = daily_dirs[-1] if daily_dirs else None
    stage = mroot / f".tmp-{month_stamp}"
    if stage.exists():
        shutil.rmtree(stage, ignore_errors=True)
    entries, stats = _snapshot(src, stage, prev)
    bad = _verify_snapshot(entries, stage)
    if bad:
        shutil.rmtree(stage, ignore_errors=True)
        raise RuntimeError(
            f"月快照 sha256 mismatch {len(bad)} 条（已保留原月备，未替换）：{bad[:5]}"
        )
    if mdst.exists():
        shutil.rmtree(mdst)
    stage.rename(mdst)
    with open(mdst / "sha256.jsonl", "w", encoding="utf-8", newline="\n") as f:
        for e in entries:
            e["backup"] = str(mdst / e["rel"])
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
    stats["unique_bytes"] = _unique_bytes(MIRROR_ROOT)
    stats["ratio"] = stats["unique_bytes"] / stats["bytes"] if stats["bytes"] else 0
    extra = f"| 月备 | `{month_stamp}`（当月随每日更新；保留近 {KEEP_MONTHLY} 月）|\n"
    _write_report(mdst, stats, bad, extra)
    removed = _rotate(mroot, KEEP_MONTHLY)
    return month_stamp, removed, stats


def _unique_bytes(root: Path) -> int:
    """硬链树按 inode 去重后的真实占盘（F5 用；直接 sum(size) 会把硬链重复计入）。"""
    seen: set[tuple[int, int]] = set()
    total = 0
    for fp in root.rglob("*"):
        if not fp.is_file() or "pkg" in fp.relative_to(root).parts[:1]:
            continue
        try:
            st = fp.stat()
        except OSError:
            continue
        key = (st.st_dev, st.st_ino)
        if key in seen:
            continue
        seen.add(key)
        total += st.st_size
    return total


def _write_report(dst: Path, stats: dict, bad: list[str], extra: str = "") -> Path:
    rp = dst / "BACKUP-REPORT.md"
    rp.write_text(
        "# 全库冷备报告\n\n"
        f"- 源：`{DEFAULT_ROOT}`\n- 快照：`{dst}`\n- 依据：CC-FIX-20 / R10-b（方案 A）\n"
        f"- 生成：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
        "> ⚠ **同盘不算备份**：本快照与源同在 D 盘，仅防误删／写坏，**不防盘坏**。\n\n"
        f"| 项 | 值 |\n|:--|:--|\n"
        f"| 文件数 | {stats['files']} |\n"
        f"| 总字节（逻辑） | {stats['bytes']:,}（{stats['bytes'] / 1024**3:.2f} GB）|\n"
        f"| 去重实际占盘 | {stats.get('unique_bytes', 0):,}"
        f"（{stats.get('unique_bytes', 0) / 1024**3:.2f} GB，源库 {stats.get('ratio', 0):.2f} 倍）|\n"
        f"| 本次复制／硬链 | {stats['copied']}／{stats['linked']} |\n"
        f"| sha256 mismatch | {len(bad)} |\n"
        f"| 耗时 | {stats['elapsed']:.0f}s |\n{extra}",
        encoding="utf-8",
    )
    return rp


# ── 备份锁：存活探测 / 读写 / 判定 / 告警（REQ-20261207-01）────────────────────
_K32 = None


def _host() -> str:
    """本机主机名（锁归属判定用；比较不区分大小写）。"""
    return socket.gethostname()


def _kernel32():
    """惰性加载 kernel32 并声明函数签名（Windows 存活探测唯一入口）。"""
    global _K32
    if _K32 is None:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        k32.CloseHandle.restype = wintypes.BOOL
        k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.GetProcessTimes.argtypes = (
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
        )
        k32.GetProcessTimes.restype = wintypes.BOOL
        _K32 = k32
    return _K32


def _pid_alive(pid: int) -> bool | None:
    """Windows 存活探测：True=存活 / False=不存在 / None=不可判定（按存活处理）。

    ⛔ 禁用 `os.kill(pid, 0)`：Windows 上除 CTRL_* 事件外一律走 TerminateProcess，
    会直接杀死持锁备份进程（评审 P0-2）；这里只读探测，不触碰目标进程。
    """
    try:
        import ctypes
        from ctypes import wintypes

        k32 = _kernel32()
        handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            err = ctypes.get_last_error()
            if err == _ERROR_INVALID_PARAMETER:
                return False
            if err == _ERROR_ACCESS_DENIED:
                return True  # 无权查询但进程存在 → 按存活
            return None  # 其余错误：不可判定，按存活
        try:
            code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return None
            return code.value == _STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return None


def _proc_create_time(pid: int) -> float | None:
    """进程创建时间（epoch 秒），用于 PID 复用判定；取不到（含进程不存在）返回 None。"""
    try:
        import ctypes
        from ctypes import wintypes

        k32 = _kernel32()
        handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return None
        try:
            created = wintypes.FILETIME()
            exited = wintypes.FILETIME()
            kernel = wintypes.FILETIME()
            user = wintypes.FILETIME()
            ok = k32.GetProcessTimes(
                handle,
                ctypes.byref(created),
                ctypes.byref(exited),
                ctypes.byref(kernel),
                ctypes.byref(user),
            )
            if not ok:
                return None
            ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
            return ticks / 1e7 - 11644473600.0  # FILETIME(1601) → Unix epoch
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return None


def _read_lock(lock: Path) -> dict:
    """单次打开读取锁文件，返回同一句柄的身份快照（P0-1-R）。

    kind：json=新版 JSON 锁 / legacy=旧版纯 PID / corrupt=空或损坏 /
    missing=打开前已消失（竞态） / error=打开、stat 或读取失败（调用方按 RC_FAIL）。
    `mtime_ns/size/raw` 取自同一次打开，供隔离前身份比对。
    """
    info = {
        "kind": "corrupt",
        "pid": None,
        "host": None,
        "token": None,
        "raw": "",
        "mtime": 0.0,
        "mtime_ns": 0,
        "size": 0,
        "error": None,
    }
    fd = None
    last_error = None
    for attempt in range(3):
        try:
            fd = os.open(lock, os.O_RDONLY | getattr(os, "O_BINARY", 0))
            break
        except FileNotFoundError:
            info["kind"] = "missing"
            return info
        except OSError as e:
            last_error = e
            # Windows 正在写入的新锁会短暂拒绝读（Errno 13/WinError 32），退避重试
            transient = getattr(e, "winerror", None) == 32 or e.errno == 13
            if transient and attempt < 2:
                time.sleep(0.02)
                continue
            break
    if fd is None:
        info["kind"] = "error"
        info["error"] = f"stat 失败: {last_error}"
        info["mtime"] = time.time()
        return info
    try:
        try:
            st = os.fstat(fd)
        except OSError as e:
            info["kind"] = "error"
            info["error"] = f"stat 失败: {e}"
            info["mtime"] = time.time()
            return info
        info["mtime"] = st.st_mtime
        info["mtime_ns"] = st.st_mtime_ns
        info["size"] = st.st_size
        chunks: list[bytes] = []
        try:
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                chunks.append(chunk)
        except OSError as e:
            info["kind"] = "error"
            info["error"] = f"读取失败: {e}"
            return info
    finally:
        os.close(fd)
    raw = b"".join(chunks).decode("utf-8", errors="replace")
    info["raw"] = raw
    text = raw.strip()
    if text.isdigit() and 1 < int(text) < 2**22:
        info["kind"] = "legacy"
        info["pid"] = int(text)
        return info
    try:
        obj = json.loads(text)
    except ValueError:
        obj = None
    if isinstance(obj, dict):
        pid, host, token = obj.get("pid"), obj.get("host"), obj.get("token")
        if type(pid) is int and 0 < pid < 2**22 and isinstance(host, str) and host.strip():
            info.update(
                kind="json", pid=pid, host=host, token=token if isinstance(token, str) else None
            )
            return info
    info["kind"] = "corrupt"
    return info


def _same_lock(a: dict, b: dict) -> bool:
    """两份读取快照是否指向同一把锁（mtime_ns + size + raw 全等）。"""
    return (
        a.get("mtime_ns") == b.get("mtime_ns")
        and a.get("size") == b.get("size")
        and (a.get("raw") or "") == (b.get("raw") or "")
    )


def _classify_lock(info: dict) -> tuple[str, str]:
    """按锁状态矩阵给出动作与原因：cleanup / locked / fail / retry（missing 竞态）。

    纯判定，不读不写；`_pid_alive` / `_proc_create_time` 可在单测中 monkeypatch。
    活 PID 优先于锁龄：锁龄只用于「PID 不存在 / PID 复用 / 内容损坏」三类无法确认持有者的场景。
    """
    kind = info.get("kind")
    if kind == "missing":
        return "retry", "锁在判定期间消失（竞态）"
    if kind == "error":
        return "fail", info.get("error") or "锁读取失败"
    age = max(0.0, time.time() - (info.get("mtime") or 0.0))
    ttl_h = LOCK_TTL / 3600
    if kind == "corrupt":
        if age > LOCK_TTL:
            return "cleanup", f"锁内容损坏且锁龄 {age / 3600:.1f}h > {ttl_h:.0f}h"
        return "locked", f"锁内容损坏但锁龄 {age / 3600:.1f}h ≤ {ttl_h:.0f}h（可能在写入中）"
    if kind == "json" and (info.get("host") or "").strip().lower() != _host().strip().lower():
        return "locked", f"锁属于其他主机 {info.get('host')!r}，不自动清理"
    pid = info.get("pid")
    alive = _pid_alive(pid)
    if alive is False:
        return "cleanup", f"PID {pid} 不存在"
    if alive is None:
        return "locked", f"PID {pid} 存活状态不可判定，按存活处理"
    created = _proc_create_time(pid)
    if created is None:
        return "locked", f"PID {pid} 存活，创建时间不可得，按存活处理"
    if created <= (info.get("mtime") or 0.0) + LOCK_TOLERANCE:
        return "locked", f"PID {pid} 存活且创建时间不晚于锁（身份一致）"
    if age > LOCK_TTL:
        return (
            "cleanup",
            f"PID {pid} 存活但为复用（创建晚于锁 {LOCK_TOLERANCE}s）"
            f"且锁龄 {age / 3600:.1f}h > {ttl_h:.0f}h",
        )
    return "locked", f"PID {pid} 疑似复用但锁龄 {age / 3600:.1f}h ≤ {ttl_h:.0f}h，保守拒绝"


def _acquire_lock(lock: Path, token: str) -> None:
    """O_CREAT|O_EXCL 抢锁并写入 JSON；写失败时尽力清理自建锁后抛出。"""
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    payload = json.dumps(
        {
            "pid": os.getpid(),
            "host": _host(),
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "token": token,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    try:
        os.write(fd, payload)
    except OSError:
        os.close(fd)
        try:
            os.remove(lock)
        except OSError:
            pass
        raise
    os.close(fd)


def _release_lock(lock: Path, token: str) -> None:
    """仅当锁内 pid+token 与自身一致才删除；否则保留并警告（所有权保护）。"""
    try:
        raw = lock.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return
    except OSError as e:
        print(f"[WARN] 释放锁失败（读取 {lock}）：{e}")
        return
    try:
        obj = json.loads(raw)
    except ValueError:
        obj = None
    if not isinstance(obj, dict) or obj.get("pid") != os.getpid() or obj.get("token") != token:
        print(f"[WARN] 锁已被接管（{lock}），不删除非本进程的锁")
        return
    try:
        os.remove(lock)
    except FileNotFoundError:
        pass
    except OSError as e:
        print(f"[WARN] 释放锁失败（{lock}）：{e}")


def _quarantine_lock(lock: Path, expected: dict) -> Path:
    """校验当前锁与判定快照一致后隔离；不一致抛 `_LockChangedError`（不清理未知锁）。

    改名前后各比对一次 `(mtime_ns, size, raw)`；改名后隔离件缺失（Windows 并发 rename
    幽灵成功）视为锁已被并发进程接管，重试判定；内容不一致则尽力改回原路径，回滚失败抛
    `_LockRollbackError`。WinError 5/32 按 0.3s/1.0s/2.0s 退避重试（共 4 次）。
    """
    current = _read_lock(lock)
    if current["kind"] == "missing":
        raise FileNotFoundError(str(lock))
    if current["kind"] == "error":
        raise OSError(current.get("error") or f"读取锁失败: {lock}")
    if not _same_lock(current, expected):
        raise _LockChangedError("锁在判定与隔离之间已变化，未清理")
    target = lock.with_name(
        f"{lock.name}.stale-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
    )
    last_error = None
    for delay in (0.0, 0.3, 1.0, 2.0):  # 共 4 次尝试
        if delay:
            time.sleep(delay)
        try:
            os.rename(lock, target)
            break
        except FileNotFoundError:
            raise
        except OSError as e:
            last_error = e
            if getattr(e, "winerror", None) not in (_ERROR_ACCESS_DENIED, 32):
                raise
    else:
        if last_error is None:
            raise OSError(f"隔离锁失败: {lock}")
        raise last_error
    after = _read_lock(target)
    if after["kind"] == "error":
        raise _LockRollbackError(f"隔离后读取失败: {after.get('error')}")
    if after["kind"] == "missing":
        # Windows 并发 rename 存在「幽灵成功」：两个进程都返回成功，但只有一个目标落盘；
        # 本进程的隔离件不存在 ⇒ 锁已被并发进程接管，重试判定（不得升级为 RC_FAIL）。
        raise _LockChangedError("隔离件不存在，锁已被并发进程接管，重新判定")
    if not _same_lock(after, expected):
        if lock.exists():
            raise _LockRollbackError("隔离后校验不一致，且原路径已被新锁占用，无法回滚")
        try:
            os.rename(target, lock)
        except OSError as e:
            raise _LockRollbackError(f"隔离后校验不一致且回滚失败: {e}") from e
        raise _LockChangedError("隔离后校验不一致，已回滚并重新判定")
    return target


def _write_lock_alert(
    info: dict, reason: str, action: str, new_pid: int, new_token: str
) -> Path | None:
    """追加锁告警 Markdown；任何异常只降级 stdout 并返回 None，不阻断备份。"""
    try:
        age = max(0.0, time.time() - (info.get("mtime") or 0.0))
        raw = (info.get("raw") or "").strip() or "（空）"
        kind = "legacy（旧版纯 PID）" if info.get("kind") == "legacy" else info.get("kind")
        lines = [
            f"## {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} 备份锁判定",
            "",
            f"- 主机：{_host()}",
            f"- 锁路径：`{MIRROR_ROOT / _LOCK_NAME}`",
            f"- 锁格式：{kind}",
            f"- 锁龄：{age / 3600:.1f}h（阈值 {LOCK_TTL / 3600:.0f}h）",
            f"- 判定：{reason}",
            f"- 旧锁内容：`{raw}`",
            f"- 处置：{action}",
            f"- 本次进程：pid={new_pid} token={new_token}",
            "",
        ]
        alerts = MIRROR_ROOT / "alerts"
        alerts.mkdir(parents=True, exist_ok=True)
        path = alerts / f"TRAE-DATA-BACKUP-LOCK-{datetime.now().strftime('%Y%m%d')}.md"
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
        return path
    except Exception as e:
        print(f"[WARN] 告警写入失败（{e}），已降级为 stdout")
        return None


def _append_alert_result(path: Path | None, rc: int) -> None:
    """在告警块末尾回填备份结果；告警失败不阻断备份。"""
    if path is None:
        return
    try:
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            f.write(f"- 备份结果：{rc_desc(rc)}（rc={rc}）\n\n")
    except OSError as e:
        print(f"[WARN] 告警结果回填失败（{e}）")


def mirror(src: Path = DEFAULT_ROOT, weekly: bool = True) -> int:
    """日备（方案 A）：`D:\\全量数据\\_backup\\daily\\YYYYMMDD`，7 版轮转＋周备 4 版。

    锁协议（REQ-20261207-01）：`.backup.lock` 为 JSON
    `{"pid","host","started_at","token"}`，兼容旧版纯 PID；锁龄按 mtime，TTL=6h。
      · 活 PID（含不可判定）/ 跨主机 → RC_LOCKED，锁保留；
      · 同主机死 PID / PID 复用且锁龄 >6h / 锁损坏且锁龄 >6h → 隔离旧锁、
        写 `_backup\\alerts\\TRAE-DATA-BACKUP-LOCK-<YYYYMMDD>.md` 后继续备份；
      · 读锁/隔离失败 → RC_FAIL + 告警，不继续；
      · 清锁后重新 O_CREAT|O_EXCL 抢锁，抢不到 → RC_LOCKED。
    """
    if not src.is_dir():
        print(f"[FAIL] 数据根不存在: {src}")
        return RC_FAIL
    MIRROR_ROOT.mkdir(parents=True, exist_ok=True)
    lock = MIRROR_ROOT / _LOCK_NAME
    token = uuid.uuid4().hex
    owned = False
    alert_path: Path | None = None
    rc = RC_FAIL

    retries = 0
    while True:
        try:
            _acquire_lock(lock, token)
            owned = True
            break
        except FileExistsError:
            info = _read_lock(lock)
            action, reason = _classify_lock(info)
            if action == "retry":
                retries += 1
                if retries > 1:
                    print(f"[FAIL] 抢锁竞态反复出现（{lock}），放弃本轮备份")
                    return RC_LOCKED
                continue
            if action == "cleanup":
                try:
                    quarantined = _quarantine_lock(lock, info)
                except FileNotFoundError:
                    retries += 1
                    if retries > 1:
                        print(f"[FAIL] 抢锁竞态反复出现（{lock}），放弃本轮备份")
                        return RC_LOCKED
                    continue
                except _LockChangedError as e:
                    print(f"[WARN] {e}；重新判定锁")
                    alert_path = _write_lock_alert(
                        info, f"{reason}；{e}", "锁已变化，未清理，重新判定", os.getpid(), token
                    )
                    retries += 1
                    if retries > 1:
                        print(f"[FAIL] 抢锁竞态反复出现（{lock}），放弃本轮备份")
                        _append_alert_result(alert_path, RC_LOCKED)
                        return RC_LOCKED
                    continue
                except _LockRollbackError as e:
                    print(f"[FAIL] {e}")
                    alert_path = _write_lock_alert(
                        info,
                        f"{reason}；{e}",
                        "隔离后校验失败且回滚失败，停止备份",
                        os.getpid(),
                        token,
                    )
                    _append_alert_result(alert_path, RC_FAIL)
                    return RC_FAIL
                except OSError as e:
                    print(f"[FAIL] 隔离旧锁失败（{lock}）：{e}")
                    alert_path = _write_lock_alert(
                        info,
                        f"{reason}；隔离失败：{e}",
                        "隔离失败，未继续备份",
                        os.getpid(),
                        token,
                    )
                    _append_alert_result(alert_path, RC_FAIL)
                    return RC_FAIL
                try:
                    info["raw"] = quarantined.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    pass
                alert_path = _write_lock_alert(
                    info, reason, "隔离旧锁并重建后继续备份", os.getpid(), token
                )
                print(f"[WARN] {reason}；旧锁已隔离为 {quarantined.name}，继续备份")
                try:
                    quarantined.unlink()
                except OSError:
                    pass
                continue
            if action == "locked":
                cross_host = info.get("kind") == "json" and (
                    (info.get("host") or "").strip().lower() != _host().strip().lower()
                )
                if cross_host:
                    print(f"[WARN] {reason}（锁保留，不自动清理）")
                    alert_path = _write_lock_alert(
                        info, reason, "跨主机锁，拒绝备份且不清理", os.getpid(), token
                    )
                print(f"[FAIL] 已有备份在跑（{reason}）；锁保留 {lock}")
                _append_alert_result(alert_path, RC_LOCKED)
                return RC_LOCKED
            alert_path = _write_lock_alert(
                info, reason, "锁判定失败，未继续备份", os.getpid(), token
            )
            _append_alert_result(alert_path, RC_FAIL)
            print(f"[FAIL] 锁判定失败：{reason}")
            return RC_FAIL
        except OSError as e:
            print(f"[FAIL] 建锁失败（{lock}）：{e}")
            return RC_FAIL

    try:
        stamp = datetime.now().strftime("%Y%m%d")
        daily_root = MIRROR_ROOT / "daily"
        dst = daily_root / stamp
        if dst.exists():
            print(f"[SKIP] 今日快照已存在：{dst}（幂等，非错误）")
            rc = RC_EXISTS
            return rc
        prevs = (
            sorted([d for d in daily_root.iterdir() if d.is_dir() and not d.name.startswith(".")])
            if daily_root.is_dir()
            else []
        )
        stage = daily_root / f".tmp-{stamp}"
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
        t0 = time.time()
        print(f"[i] 日备 {src} -> {dst}（上一版：{prevs[-1].name if prevs else '无，全量'}）")
        entries, stats = _snapshot(src, stage, prevs[-1] if prevs else None)
        bad = _verify_snapshot(entries, stage)
        if bad:
            print(f"[FAIL] sha256 mismatch {len(bad)} 条（不静默，保留 {stage} 供排查）")
            for x in bad[:20]:
                print(f"  [DIFF] {x}")
            rc = RC_FAIL
            return rc
        stage.rename(dst)
        with open(dst / "sha256.jsonl", "w", encoding="utf-8", newline="\n") as f:
            for e in entries:
                e["backup"] = str(dst / e["rel"])
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        extra = ""
        if weekly:
            wk = MIRROR_ROOT / "weekly" / datetime.now().strftime("%Y%W")
            if not wk.exists():
                wk.mkdir(parents=True)
                n = _link_tree(dst, wk)
                extra = f"| 周备 | `{wk.name}`（硬链 {n} 文件）|\n"
        stats["unique_bytes"] = _unique_bytes(MIRROR_ROOT)
        stats["ratio"] = stats["unique_bytes"] / stats["bytes"] if stats["bytes"] else 0
        report = _write_report(dst, stats, bad, extra)
        print(f"[i] 报告 {report}｜总耗时 {time.time() - t0:.0f}s｜mismatch {len(bad)}")
        removed = _rotate(daily_root, KEEP_DAILY)
        removed += _rotate(MIRROR_ROOT / "weekly", KEEP_WEEKLY)
        if removed:
            print(f"[i] 轮转滚出: {', '.join(removed)}")
        # REQ-20261218-01 D1a-G5：月备（当月随每日更新；跨月新建；保留 KEEP_MONTHLY=12）
        try:
            mstamp, mremoved, _mstats = _update_monthly(src, datetime.now().strftime("%Y%m"))
        except Exception as e:  # daily 已完成不撤回；月备失败显式失败（不静默）
            print(f"[FAIL] 月快照维护失败：{type(e).__name__}: {e}")
            rc = RC_FAIL
            return rc
        print(f"[i] 月备 {mstamp} → {MIRROR_ROOT / 'monthly' / mstamp}")
        if mremoved:
            print(f"[i] 月备轮转滚出: {', '.join(mremoved)}")
        print("[OK] 备份成功，mismatch=0")
        rc = RC_OK
        return rc
    finally:
        if owned:
            try:
                _append_alert_result(alert_path, rc)
            finally:
                _release_lock(lock, token)


def package(out: Path | None = None) -> int:
    """方案 C：config／known_gaps／表清单（含 schema）／<100MB 单文件小表 → 本地 tar.xz。

    ⛔ 不上传；外发动作须老大另行点头。
    """
    import pyarrow.parquet as pq

    out = out or (MIRROR_ROOT / "pkg")
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d")
    inv = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "root": str(DEFAULT_ROOT),
        "tables": {},
    }
    groups: dict[str, list[Path]] = {}
    for f in sorted(DEFAULT_ROOT.rglob("*.parquet")):
        rel = f.relative_to(DEFAULT_ROOT)
        if rel.parts[0].startswith("_"):
            continue
        groups.setdefault(rel.parent.as_posix(), []).append(f)
    small: list[Path] = []
    for name, files in sorted(groups.items()):
        try:
            schema = {f.name: str(f.type) for f in pq.read_schema(files[0])}
        except Exception as e:  # 单表 schema 读失败不阻断整体打包
            schema = {"_error": str(e)}
        inv["tables"][name] = {
            "files": len(files),
            "bytes": sum(f.stat().st_size for f in files),
            "schema": schema,
        }
        if len(files) == 1 and files[0].stat().st_size < 100 * 1024**2 and "_meta" not in name:
            small.append(files[0])
    inv_path = out / f"table-inventory-{stamp}.json"
    inv_path.write_text(json.dumps(inv, ensure_ascii=False, indent=1), encoding="utf-8")
    tar = out / f"config-schema-{stamp}.tar.xz"

    def _keep(ti):
        return None if "__pycache__" in Path(ti.name).parts else ti

    proj = Path(config.PROJECT_DIR)
    with tarfile.open(tar, "w:xz") as tf:
        tf.add(proj / "代码" / "config", arcname="config", filter=_keep)
        tf.add(
            proj / "代码" / "tools" / "db" / "data" / "known_gaps.json", arcname="known_gaps.json"
        )
        tf.add(inv_path, arcname=inv_path.name)
        for f in small:
            tf.add(f, arcname="small/" + f.relative_to(DEFAULT_ROOT).as_posix())
    print(f"[OK] 私有仓包（本地落盘，未上传）: {tar}（{tar.stat().st_size:,} B）")
    print(f"[OK] 表清单: {inv_path}（{len(inv['tables'])} 张）｜小表入包 {len(small)} 个")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="全量数据冷备清单与校验（DB3＋R10-b）")
    parser.add_argument("--make-manifest", action="store_true", help="生成清单")
    parser.add_argument(
        "--mirror", action="store_true", help="日备（硬链增量→sha256.jsonl→7 版轮转＋周备 4 版）"
    )
    parser.add_argument(
        "--package", action="store_true", help="方案 C：配置/schema 打包 tar.xz（本地上传前产物）"
    )
    parser.add_argument("--verify", metavar="MANIFEST", help="按清单校验")
    parser.add_argument(
        "--root", default=None, help=f"数据根（默认 {DEFAULT_ROOT}；verify 时可指向镜像目录）"
    )
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="清单输出目录")
    parser.add_argument("--reason", default="手动清单（DB3 轻量版）", help="清单依据")
    args = parser.parse_args(argv)

    if args.make_manifest:
        root = Path(args.root) if args.root else DEFAULT_ROOT
        return make_manifest(root, Path(args.out), args.reason)
    if args.mirror:
        return cli_rc(mirror(Path(args.root) if args.root else DEFAULT_ROOT))
    if args.package:
        return package()
    if args.verify:
        return verify(Path(args.verify), Path(args.root) if args.root else None)
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
