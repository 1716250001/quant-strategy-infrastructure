# -*- coding: utf-8 -*-
"""4 张 P0 表同日冲突只读扫描（OBS-20261212-05，REQ-20261215-02）。

只读：仅 ``pd.read_parquet`` 读取 ``<root>/<table>/<table>.parquet``；
不 import ``alt``、不写任何数据文件，唯一写入为 ``--out`` 回执（Markdown）。

判定口径
--------
- 按 ``date`` 分组；
- **冲突日** = 同日行数 > 1 且该日存在 ``nunique(dropna=False) > 1`` 的列（除 ``date``）；
- **冲突列** = 该日内 ``nunique(dropna=False) > 1`` 的列（按原列序，``date`` 除外；
  null vs 值算差异，null vs null 不算）；
- **整行重复** = ``df.duplicated().sum()``（单独统计；全相同行的日期不算冲突日）。

用法
----
    python scripts/scan_dup_dates.py --out 备份/回执/REQ-...-dup-dates-YYYYMMDD.md
    python scripts/scan_dup_dates.py --root D:/全量数据/alt_data --tables all_pb_lg --out x.md

退出码：0=扫描完成且回执已写 / 2=表缺失/不可读/缺 date 列/回执写入失败（冲突是发现不是失败）
"""

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (_ROOT, os.path.join(os.path.dirname(_ROOT), "赤潮", "docs")):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)

DEFAULT_TABLES = "buffett_lg,congestion_lg,all_pb_lg,ttm_lyr_lg"


def build_parser():
    ap = argparse.ArgumentParser(description="4 张 P0 表同日冲突只读扫描（OBS-20261212-05）")
    ap.add_argument("--tables", default=DEFAULT_TABLES, help=f"逗号分隔表名，默认 {DEFAULT_TABLES}")
    ap.add_argument("--root", default=None, help="alt 库根，默认 config.ALT_DATA_DIR")
    ap.add_argument("--out", required=True, help="回执 Markdown 输出路径（必填）")
    return ap


def scan_table(table, root):
    """只读扫描单表，返回 (统计 dict, 冲突日列表)。致命错误打印 [FATAL] 并返回 (None, None)。"""
    import pandas as pd

    path = Path(root) / table / f"{table}.parquet"
    if not path.is_file():
        print(f"[FATAL] 表文件不存在: {path}", file=sys.stderr)
        return None, None
    try:
        df = pd.read_parquet(path)
    except Exception as exc:
        print(
            f"[FATAL] 表读取失败: {path}: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return None, None
    if "date" not in df.columns:
        print(f"[FATAL] 缺 date 列: {path}", file=sys.stderr)
        return None, None

    cols = [c for c in df.columns if c != "date"]
    conflicts = []
    for day, g in df.groupby("date", sort=True, dropna=False):
        if len(g) <= 1:
            continue
        cc = [c for c in cols if g[c].nunique(dropna=False) > 1]
        if cc:
            conflicts.append((str(day), len(g), cc))

    max_date = df["date"].max()
    stat = {
        "table": table,
        "rows": len(df),
        "max_date": "" if pd.isna(max_date) else str(max_date),
        "conflict_days": len(conflicts),
        "dup_rows": int(df.duplicated().sum()),
    }
    return stat, conflicts


def render_receipt(scan_day, root, stats, conflict_map):
    lines = []
    lines.append("# REQ-20261215-02 OBS-20261212-05 4 张 P0 表同日冲突只读扫描")
    lines.append("")
    lines.append(f"- 扫描日：{scan_day}")
    lines.append(f"- root：`{root}`")
    lines.append("- 只读声明：仅 `pd.read_parquet` 读取；未写任何数据文件，唯一写入为本回执。")
    lines.append("")
    lines.append("## 判定口径")
    lines.append("")
    lines.append("- 按 `date` 分组；")
    lines.append(
        "- **冲突日** = 同日行数 > 1 且存在 `nunique(dropna=False) > 1` 的列（除 `date`）；"
    )
    lines.append(
        "- **冲突列** = 该日内 `nunique(dropna=False) > 1` 的列（按原列序，`date` 除外；"
        "null vs 值算差异，null vs null 不算）；"
    )
    lines.append("- **整行重复** = `df.duplicated().sum()`（单独统计；全相同行的日期不算冲突日）。")
    lines.append("")
    lines.append("## 汇总")
    lines.append("")
    lines.append("| 表 | rows | max_date | 冲突日数 | 整行重复数 |")
    lines.append("|---|---:|---|---:|---:|")
    for s in stats:
        lines.append(
            f"| `{s['table']}` | {s['rows']} | {s['max_date']} | "
            f"{s['conflict_days']} | {s['dup_rows']} |"
        )
    lines.append(
        f"| **合计** | {sum(s['rows'] for s in stats)} | — | "
        f"{sum(s['conflict_days'] for s in stats)} | {sum(s['dup_rows'] for s in stats)} |"
    )
    lines.append("")
    lines.append("## 逐表冲突日")
    lines.append("")
    lines.append("| 表 | date | 行数 | 冲突列 |")
    lines.append("|---|---|---:|---|")
    for s in stats:
        rows = conflict_map[s["table"]]
        if not rows:
            lines.append(f"| `{s['table']}` | 无冲突日 | — | — |")
            continue
        for day, n, cc in rows:
            lines.append(f"| `{s['table']}` | {day} | {n} | {', '.join(cc)} |")
    lines.append("")
    return "\n".join(lines)


def main(argv=None):
    a = build_parser().parse_args(argv)
    tables = [t.strip() for t in a.tables.split(",") if t.strip()]
    if not tables:
        print("[FATAL] --tables 为空", file=sys.stderr)
        return 2

    root = a.root
    if root is None:
        from config import ALT_DATA_DIR

        root = ALT_DATA_DIR

    stats = []
    conflict_map = {}
    for t in tables:
        stat, conflicts = scan_table(t, root)
        if stat is None:
            return 2
        stats.append(stat)
        conflict_map[t] = conflicts

    scan_day = datetime.now().strftime("%Y%m%d")
    text = render_receipt(scan_day, root, stats, conflict_map)
    out = Path(a.out)
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    except Exception as exc:
        print(f"[FATAL] 回执写入失败: {out}: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    print(
        f"[scan_dup_dates] {len(stats)} 表，冲突日合计 "
        f"{sum(s['conflict_days'] for s in stats)}，整行重复合计 "
        f"{sum(s['dup_rows'] for s in stats)}；回执: {out}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
