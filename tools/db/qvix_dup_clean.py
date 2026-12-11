#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/db/qvix_dup_clean.py — qvix 9 张日频表历史重复日期清理（REQ-20261210-01 M3）

⛔ **默认干跑**；`--apply` 才写，且写前逐表整文件备份。
⛔ **只删白名单内的 30 条行**（03-路线图 §3.7 逐日裁定：表 + 日期 + 保留行四值 +
   删除行四值）；任一「表×日期」不符（行数≠2、保留/删除行命中≠1、数值不符）
   ⇒ **整体中止、零写入、非零退出**，不得手工编辑 parquet。
⛔ **禁止** `drop_duplicates` / `merge_append` / `alt.audit --fix-dupes`：
   本单只按裁定删行，不做无裁定批量折叠；不改列序、不改 dtype、不改数值口径。
⛔ 本工具**不触网**：源端 `k.csv` `Last-Modified` 预检由执行人按 M3 执行卡手工确认
   （须仍为 2026-11-19 08:50:18 北京；若已恢复 ⇒ 中止清理、回审查会话重新出证）。

用法（`D:\\量化策略\\代码` 下、普通终端、项目解释器）：
    _venv\\Scripts\\python.exe tools\\db\\qvix_dup_clean.py                # 干跑
    _venv\\Scripts\\python.exe tools\\db\\qvix_dup_clean.py --apply ^
        --receipt D:\\量化策略\\备份\\回执\\REQ-20261210-01-清理执行-<日期>.md

退出码：0=成功（含干跑）；2=校验失败中止（零写入）；3=写后复验失败（有备份）。
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd

from alt.config import assert_writable
from common.parquet_store import _atomic_write_parquet

ALT_ROOT_DEFAULT = r"D:\全量数据\alt_data"
BACKUP_ROOT_DEFAULT = r"D:\量化策略\备份\_deleted-归档"
PRICE_COLS = ("open", "high", "low", "close")
TOL = 1e-9
TOTAL_EXPECTED = 30

# ============================================================
# 30 条裁定白名单（03-路线图 §3.7 原样；数值顺序 O/H/L/C，None = NaN）
#   keep = 删除后留在文件中的行；drop = 本单删除的行。
#   R1 = 与源端 k.csv 同日首条一致；R4 = 两行都与源端一致但值不同 → 保留首条
#        （20261102：被删行实为 11-04 日线，有分时表 max/min 证据）。
# ============================================================
EXPECTED = [
    # —— qvix_50etf ——
    ("qvix_50etf", "20260922", (15.0, 15.0, 14.0, 14.57), (15.0, 14.0, 14.57, 103.673), "R1"),
    ("qvix_50etf", "20261019", (16.96, 17.05, 15.92, 16.11), (None, None, None, None), "R1"),
    ("qvix_50etf", "20261023", (16.34, 16.8, 16.3, 16.47), (None, None, None, None), "R1"),
    ("qvix_50etf", "20261102", (16.21, 17.48, 15.82, 15.92), (16.71, 16.86, 15.81, 15.9), "R4"),
    # —— qvix_300etf ——
    ("qvix_300etf", "20260914", (18.82, 19.0, 17.97, 17.97), (18.82, None, None, 17.97), "R1"),
    ("qvix_300etf", "20260922", (16.39, 16.75, 16.75, 16.27), (16.75, 16.27, 16.27, 105.474), "R1"),
    ("qvix_300etf", "20261019", (19.5, 19.5, 18.44, 18.71), (None, None, None, None), "R1"),
    ("qvix_300etf", "20261023", (18.12, 18.54, 18.01, 18.49), (None, None, None, None), "R1"),
    ("qvix_300etf", "20261102", (18.49, 19.15, 17.57, 17.82), (21.44, 21.61, 19.16, 19.27), "R4"),
    # —— qvix_500etf ——
    ("qvix_500etf", "20260922", (23.3, 23.8, 23.0, 23.0), (23.8, 23.0, 23.0, 28.73), "R1"),
    ("qvix_500etf", "20261019", (28.62, 29.31, 26.98, 27.47), (None, None, None, None), "R1"),
    ("qvix_500etf", "20261023", (25.84, 27.07, 25.81, 26.97), (None, None, None, None), "R1"),
    ("qvix_500etf", "20261102", (28.2, 30.13, 27.35, 27.51), (37.73, 38.27, 33.44, 33.81), "R4"),
    # —— qvix_100etf ——
    ("qvix_100etf", "20260922", (21.4, 21.6, 21.15, 21.15), (21.6, 21.15, 21.15, None), "R1"),
    ("qvix_100etf", "20261019", (30.13, 30.13, 25.87, 26.25), (None, None, None, None), "R1"),
    ("qvix_100etf", "20261023", (27.38, 27.4, 26.59, 26.82), (None, None, None, None), "R1"),
    ("qvix_100etf", "20261102", (26.35, 27.57, 26.35, 26.47), (33.74, 36.23, 24.45, 29.38), "R4"),
    # —— qvix_50index ——
    # D1 裁定：keep 行全空（与源端一致）；drop 行 close=32.0 是唯一值损失项，备份可还原。
    ("qvix_50index", "20260922", (None, None, None, None), (None, None, None, 32.0), "R1"),
    ("qvix_50index", "20261019", (None, None, None, 0.0), (None, None, None, None), "R1"),
    # —— qvix_300index ——
    ("qvix_300index", "20260922", (106.708, None, None, None), (None, None, None, None), "R1"),
    ("qvix_300index", "20261019", (None, None, None, 0.0), (None, None, None, None), "R1"),
    # —— qvix_1000index ——
    ("qvix_1000index", "20261019", (None, None, None, 0.0), (None, None, None, None), "R1"),
    # —— qvix_cyb ——
    ("qvix_cyb", "20260922", (28.73, 29.37, 27.4, 27.84), (29.37, 27.4, 27.84, 21.4), "R1"),
    ("qvix_cyb", "20261019", (51.97, 51.97, 35.49, 35.87), (None, None, None, None), "R1"),
    ("qvix_cyb", "20261023", (33.7, 34.55, 33.17, 33.43), (None, None, None, None), "R1"),
    ("qvix_cyb", "20261102", (35.84, 36.85, 34.51, 34.7), (51.86, 54.69, 41.9, 44.29), "R4"),
    # —— qvix_kcb ——
    ("qvix_kcb", "20260922", (32.0, 35.21, 31.92, 33.47), (35.21, 31.92, 33.47, None), "R1"),
    ("qvix_kcb", "20261019", (44.7, 54.3, 43.09, 44.97), (None, None, None, None), "R1"),
    ("qvix_kcb", "20261023", (41.5, 42.2, 40.99, 41.19), (None, None, None, None), "R1"),
    ("qvix_kcb", "20261102", (41.15, 42.49, 39.67, 39.72), (41.8, 61.4, 38.81, 56.88), "R4"),
]


# ============================================================
# 工具
# ============================================================
def _fmt(v) -> str:
    if v is None:
        return "NaN"
    return f"{float(v):g}"


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _cell_eq(v, exp) -> bool:
    """单元格与白名单值比较（None=NaN；数值容差 1e-9）。"""
    if exp is None:
        return bool(pd.isna(v))
    if pd.isna(v):
        return False
    return abs(float(v) - float(exp)) <= TOL


def _row_eq(df: pd.DataFrame, i, vals: tuple) -> bool:
    return all(_cell_eq(df.at[i, c], vals[k]) for k, c in enumerate(PRICE_COLS))


def _table_path(root: str, table: str) -> str:
    return os.path.join(root, table, f"{table}.parquet")


def _plan(root: str):
    """第一阶段：校验 30 条全部命中。返回 (plans, problems)。零写入。"""
    plans = []
    problems = []
    by_table: dict = {}
    for table, date, keep, drop, rule in EXPECTED:
        by_table.setdefault(table, []).append((date, keep, drop, rule))

    for table, items in by_table.items():
        path = _table_path(root, table)
        if not os.path.isfile(path):
            problems.append(f"{table}: 文件不存在 {path}")
            continue
        df = pd.read_parquet(path).reset_index(drop=True)
        missing = [c for c in ("date", *PRICE_COLS) if c not in df.columns]
        if missing:
            problems.append(f"{table}: 缺少列 {missing}（实际 {list(df.columns)}）")
            continue
        drop_idx = []
        for date, keep, drop, _rule in items:
            idx = df.index[df["date"].astype(str) == date].tolist()
            if len(idx) != 2:
                problems.append(f"{table} {date}: 行数 {len(idx)} ≠ 2（白名单裁定为恰 2 行）")
                continue
            keep_hits = [i for i in idx if _row_eq(df, i, keep)]
            drop_hits = [i for i in idx if _row_eq(df, i, drop)]
            if len(keep_hits) != 1:
                problems.append(f"{table} {date}: 保留行命中 {len(keep_hits)} ≠ 1")
                continue
            if len(drop_hits) != 1:
                problems.append(f"{table} {date}: 删除行命中 {len(drop_hits)} ≠ 1")
                continue
            if keep_hits[0] == drop_hits[0]:
                problems.append(f"{table} {date}: 保留行与删除行指向同一行")
                continue
            if drop_hits[0] in drop_idx:
                problems.append(f"{table} {date}: 删除行与其它条目重叠")
                continue
            drop_idx.append(drop_hits[0])
        plans.append({"table": table, "path": path, "df": df, "drop_idx": drop_idx, "items": items})

    n_hit = sum(len(p["drop_idx"]) for p in plans)
    if n_hit != TOTAL_EXPECTED:
        problems.append(f"命中条数 {n_hit} ≠ 白名单 {TOTAL_EXPECTED}")
    if len(plans) != len(by_table):
        problems.append(f"参与表数 {len(plans)} ≠ 白名单 {len(by_table)}")
    return plans, problems


def _verify_after(df_before: pd.DataFrame, df_after: pd.DataFrame, n_drop: int) -> list:
    """第二阶段后复验：行数=唯一日期数、日期集合未变、无同日重复、列序/dtype 不变。"""
    errs = []
    if list(df_after.columns) != list(df_before.columns):
        errs.append(f"列序变化 {list(df_before.columns)} → {list(df_after.columns)}")
    if not df_after.dtypes.equals(df_before.dtypes):
        errs.append("dtype 变化")
    if len(df_after) != len(df_before) - n_drop:
        errs.append(f"行数 {len(df_after)} ≠ {len(df_before)} - {n_drop}")
    if len(df_after) != df_after["date"].nunique():
        errs.append(f"行数 {len(df_after)} ≠ 唯一日期数 {df_after['date'].nunique()}")
    if set(df_after["date"].astype(str)) != set(df_before["date"].astype(str)):
        errs.append("日期集合变化")
    dup = int(df_after.duplicated(subset=["date"], keep=False).sum())
    if dup:
        errs.append(f"仍存在同日重复 {dup} 行")
    if not df_after["date"].is_monotonic_increasing:
        errs.append("日期非升序（原文件应已升序）")
    return errs


def run(
    root: str = ALT_ROOT_DEFAULT,
    apply: bool = False,
    backup_root: str = BACKUP_ROOT_DEFAULT,
    receipt: str | None = None,
    operator: str | None = None,
) -> int:
    """执行清理（默认干跑）。返回进程码：0 成功 / 2 校验失败（零写入）/ 3 复验失败。"""
    root = str(root)
    print("=" * 96)
    print(f"qvix 日频重复行清理  {root}{'' if apply else '  【DRY-RUN】'}")
    print("=" * 96)

    plans, problems = _plan(root)
    if problems:
        print(f"[FAIL] 白名单校验未通过（{len(problems)} 项）：")
        for p in problems:
            print(f"  - {p}")
        print("[ABORT] 整体中止：未写任何文件、未生成备份。不得手工编辑 parquet。")
        return 2

    n_all = sum(len(p["drop_idx"]) for p in plans)
    print(f"[OK] 白名单 {len(EXPECTED)} 条全部命中：{len(plans)} 表 / {n_all} 条删除行")
    for p in plans:
        df = p["df"]
        print(
            f"  {p['table']:<20} {len(df):,} → {len(df) - len(p['drop_idx']):,} 行"
            f"（删 {len(p['drop_idx'])}，唯一日期 {df['date'].nunique():,}，"
            f"max={df['date'].max()}）"
        )
        for date, keep, drop, rule in p["items"]:
            print(f"      {date} [{rule}] 删除 {_fmt_tuple(drop)}")
            print(f"             保留 {_fmt_tuple(keep)}")

    if not apply:
        print("\n[DRY-RUN] 未写任何文件。确认后加 --apply（写前自动逐表备份）。")
        print(f"[DRY-RUN] 执行时间：{datetime.now():%Y-%m-%d %H:%M:%S}")
        return 0

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = os.path.join(str(backup_root), f"{ts}-qvix日频重复行清理-备份前")
    stats = []
    deleted = []
    for p in plans:
        table, path = p["table"], p["path"]
        df = p["df"]
        before = {
            "rows": len(df),
            "uniq": int(df["date"].nunique()),
            "max": str(df["date"].max()),
            "size": os.path.getsize(path),
            "sha": _sha256(path),
        }
        bdir = os.path.join(backup_dir, table)
        os.makedirs(bdir, exist_ok=True)
        bak = os.path.join(bdir, f"{table}.parquet")
        with open(path, "rb") as src, open(bak, "wb") as dst:
            dst.write(src.read())
        if _sha256(bak) != before["sha"]:
            print(f"[FAIL] {table}: 备份 SHA256 与原件不一致 → 中止（后续表未处理）")
            return 2

        for i in p["drop_idx"]:
            deleted.append(
                {
                    "table": table,
                    "date": str(df.at[i, "date"]),
                    "vals": tuple(
                        None if pd.isna(df.at[i, c]) else float(df.at[i, c]) for c in PRICE_COLS
                    ),
                }
            )
        new = df.drop(index=p["drop_idx"]).reset_index(drop=True)
        assert_writable(path)
        schema = None
        try:
            import pyarrow.parquet as pq

            schema = pq.read_schema(path)
        except Exception:
            schema = None
        _atomic_write_parquet(new, path, schema=schema)

        after_df = pd.read_parquet(path).reset_index(drop=True)
        errs = _verify_after(df, after_df, len(p["drop_idx"]))
        if errs:
            print(f"[FAIL] {table}: 写后复验失败 {errs} → 备份在 {bak}")
            return 3
        stats.append(
            {
                "table": table,
                "before": before,
                "after": {
                    "rows": len(after_df),
                    "uniq": int(after_df["date"].nunique()),
                    "max": str(after_df["date"].max()),
                    "size": os.path.getsize(path),
                    "sha": _sha256(path),
                },
                "removed": len(p["drop_idx"]),
            }
        )
        print(
            f"  [已清理] {table}: {before['rows']:,} → {len(after_df):,} 行（删 {len(p['drop_idx'])}，"
            f"唯一日期 {int(after_df['date'].nunique()):,}，max={after_df['date'].max()}）"
        )
        print(
            f"           大小 {before['size']:,} → {os.path.getsize(path):,} B；"
            f"SHA256 {before['sha'][:12]}… → {stats[-1]['after']['sha'][:12]}…"
        )

    print()
    print(f"[OK] {len(stats)} 表 / {sum(s['removed'] for s in stats)} 条删除完成；复验通过。")
    print(f"     备份：{backup_dir}")
    print(f"     执行时间：{datetime.now():%Y-%m-%d %H:%M:%S}")

    if receipt:
        _write_receipt(str(receipt), root, backup_dir, stats, deleted, operator)
        print(f"     回执：{receipt}")
    return 0


def _fmt_tuple(vals: tuple) -> str:
    return "/".join(_fmt(v) for v in vals)


def _write_receipt(path, root, backup_dir, stats, deleted, operator):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    op = operator or os.environ.get("USERNAME") or getpass.getuser()
    lines = [
        "# REQ-20261210-01 · qvix 9 张日频表重复行清理 — 执行回执（M3）",
        "",
        f"- 执行时间：{now}",
        f"- 执行人：{op}",
        f"- 执行命令：{' '.join(sys.argv)}",
        f"- 数据根：{root}",
        "- 源端预检：本工具不触网；执行前须确认 `k.csv` `Last-Modified` 仍为 "
        "2026-11-19 08:50:18（北京），否则中止（03 §3.3）",
        "",
        "## 一、逐表前后对照",
        "",
        "| 表 | 前行数 | 后行数 | 删除 | 唯一日期 | max | 大小(前→后) | SHA256(前) | SHA256(后) |",
        "|---|---:|---:|---:|---:|---|---|---|---|",
    ]
    for s in stats:
        b, a = s["before"], s["after"]
        lines.append(
            f"| {s['table']} | {b['rows']:,} | {a['rows']:,} | {s['removed']} | "
            f"{a['uniq']:,} | {a['max']} | {b['size']:,} → {a['size']:,} | "
            f"`{b['sha'][:16]}…` | `{a['sha'][:16]}…` |"
        )
    lines += [
        "",
        "## 二、被删行明细（30 条）",
        "",
        "| # | 表 | 日期 | O | H | L | C |",
        "|---:|---|---|---:|---:|---:|---:|",
    ]
    for k, d in enumerate(deleted, 1):
        o, h, low, c = (_fmt(v) for v in d["vals"])
        lines.append(f"| {k} | {d['table']} | {d['date']} | {o} | {h} | {low} | {c} |")
    lines += [
        "",
        "## 三、备份与复验",
        "",
        f"- 备份目录：`{backup_dir}`（逐表整文件 `<table>/<table>.parquet`）",
        "- 复验：每表 行数=唯一日期数、日期集合未变、无同日重复、列序与 dtype 不变（全部通过）",
        f"- 删除行合计：{len(deleted)}（白名单 30）",
        "",
        "## 四、回退",
        "",
        "用本回执的备份目录整文件回盖 9 张 parquet（不得手工补行）；代码侧回退见 03-路线图 §九。",
        "",
    ]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="qvix 9 张日频表重复行清理（默认干跑）")
    ap.add_argument(
        "--root", default=ALT_ROOT_DEFAULT, help="alt 库根（默认 D:\\全量数据\\alt_data）"
    )
    ap.add_argument("--apply", action="store_true", help="实际写盘（写前逐表备份）")
    ap.add_argument(
        "--backup-root", default=BACKUP_ROOT_DEFAULT, help="备份根（默认 备份\\_deleted-归档）"
    )
    ap.add_argument("--receipt", default=None, help="回执 Markdown 输出路径")
    ap.add_argument("--operator", default=None, help="执行人（默认当前系统用户名）")
    a = ap.parse_args(argv)
    return run(
        root=a.root,
        apply=a.apply,
        backup_root=a.backup_root,
        receipt=a.receipt,
        operator=a.operator,
    )


if __name__ == "__main__":
    sys.exit(main())
