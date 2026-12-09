# -*- coding: utf-8 -*-
"""基金 source_empty / source_late_start 注册表对账（CC-FIX-1 / §320 F1；REQ-20261208-01）。

判定**与 R17/R19/R20 同源**：直接调 `check_coverage.check_fund_history` 的
`stale_registered` / `stale_late`，不另写一套规则。

清理来源白名单（REQ-20261208-01 03 路线图 P0-1，不得扩展）：
  1. `stale`：库内已有数据仍登记 `source_empty`；
  2. `stale_late`：登记 `source_late_start` 但当前 gap ≤30d；
  3. 反证条目：在 `source_empty_evidence`、不在 `source_empty`、且 `probe_rows > 0`。
`probe_rows == 0`（或缺失）却未登记的 evidence 条目 → fail loud（AssertionError，不写盘）。

禁止：evidence → registry 自动补齐、按表整删、触碰 `source_empty_ranges` /
`source_empty_evidence_new` / `real_gap_backfill`。

用法：
  python main.py db stale-fix            # 干跑：只列差异
  python main.py db stale-fix --apply    # 清理 stale / stale_late / 反证（自备份）
"""

import datetime
import json
import os
import shutil

import config

KG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "db", "data", "known_gaps.json"
)
TABLES = ("fund_daily", "fund_nav", "fund_adj", "fund_share")


def _load_kg():
    with open(KG_PATH, encoding="utf-8") as f:
        return json.load(f)


def detect():
    """返回 [{table, stale, stale_late, evidence}]（evidence 为反证条目）。"""
    from tools.check_coverage import check_fund_history

    counter = scan_counter_evidence(_load_kg())
    out = []
    for t in TABLES:
        _rc, det = check_fund_history(strict=True, return_detail=True, scope=t)
        d = det.get(t, {})
        out.append(
            {
                "table": t,
                "stale": list(d.get("stale_registered") or []),
                "stale_late": list(d.get("stale_late") or []),
                "evidence": list(counter.get(t, [])),
            }
        )
    return out


def _ev_items(ev):
    """evidence 两种形态归一化为 [(code, payload)]：
    dict{code:...}（fund_daily/nav/adj）与 list[{ts_code:...}]（fund_share）。
    """
    if isinstance(ev, dict):
        return [(str(k), v) for k, v in ev.items() if isinstance(v, dict)]
    out = []
    for x in ev or []:
        if not isinstance(x, dict):
            continue
        code = x.get("ts_code") or x.get("code")
        if code:
            out.append((str(code), x))
    return out


def _ev_codes(ev):
    return {c for c, _ in _ev_items(ev)}


def _probe_rows(ev):
    try:
        return int(ev.get("probe_rows"))
    except (TypeError, ValueError):
        return 0


def scan_counter_evidence(kg):
    """只读扫描反证条目：在 evidence、不在 source_empty、且 probe_rows>0。

    返回 {table: [{code, probe_rows}]}；probe_rows==0/缺失的未登记条目不在此列
    （由 apply_fix 的 fail-loud 分支拒绝处理）。
    """
    out = {}
    for t in TABLES:
        entry = kg.get(t)
        if not isinstance(entry, dict):
            continue
        reg = {str(c) for c in entry.get("source_empty") or []}
        rows = [
            {"code": code, "probe_rows": _probe_rows(ev)}
            for code, ev in _ev_items(entry.get("source_empty_evidence"))
            if code not in reg and _probe_rows(ev) > 0
        ]
        if rows:
            out[t] = rows
    return out


def _counter_codes(entry, table):
    """返回反证码；`probe_rows==0`（或缺失）却未登记 → AssertionError（不写盘）。"""
    reg = {str(c) for c in entry.get("source_empty") or []}
    counter, bad = [], []
    for code, ev in _ev_items(entry.get("source_empty_evidence")):
        if code in reg:
            continue
        if _probe_rows(ev) > 0:
            counter.append(code)
        else:
            bad.append(code)
    assert not bad, (
        f"{table} evidence 有 {len(bad)} 个 probe_rows==0（或缺失）却未登记 source_empty 的条目，"
        f"不得自动删除，须人工核验: {sorted(bad)[:5]}"
    )
    return set(counter)


def _sync_invariants(kg, table):
    """单表不变量：source_empty 与 evidence 逐码相等；count（若有）等于长度。"""
    reg = set(map(str, kg[table].get("source_empty", [])))
    assert reg == _ev_codes(kg[table].get("source_empty_evidence", {})), f"{table} 注册表/证据错位"
    if "source_empty_count" in kg[table]:
        assert kg[table]["source_empty_count"] == len(reg), (
            f"{table} source_empty_count={kg[table]['source_empty_count']} != {len(reg)}"
        )


def _drop_evidence(entry, codes):
    """从 source_empty_evidence 删除指定码（兼容 dict / list 两种形态）。"""
    ev = entry.get("source_empty_evidence")
    if isinstance(ev, dict):
        for c in codes:
            ev.pop(c, None)
    elif isinstance(ev, list):
        entry["source_empty_evidence"] = [
            x
            for x in ev
            if not (
                isinstance(x, dict) and str(x.get("ts_code") or x.get("code")) in codes
            )
        ]


def _drop_late_evidence(entry, codes):
    """从 source_late_start_evidence 删除指定码（兼容 dict / list；键不存在则跳过）。"""
    ev = entry.get("source_late_start_evidence")
    if isinstance(ev, dict):
        for c in codes:
            ev.pop(c, None)
    elif isinstance(ev, list):
        entry["source_late_start_evidence"] = [
            x
            for x in ev
            if not (
                isinstance(x, dict) and str(x.get("ts_code") or x.get("code")) in codes
            )
        ]


def apply_fix(det, backup_dir=None, verbose=True):
    """按 detect 结果清理反证 / stale / stale_late；先备份，原子写入；返回回执 dict。"""
    kg = _load_kg()
    det_map = {x["table"]: x for x in det}
    info = {}
    for t in TABLES:
        entry = kg.get(t)
        if not isinstance(entry, dict):
            continue
        counter = _counter_codes(entry, t)
        stale = set(map(str, (det_map.get(t) or {}).get("stale") or []))
        late = set(map(str, (det_map.get(t) or {}).get("stale_late") or []))
        before = len(entry.get("source_empty") or [])
        late_before = len(entry.get("source_late_start") or [])
        stale &= {str(c) for c in entry.get("source_empty") or []}
        late &= {str(c) for c in entry.get("source_late_start") or []}

        # ① 反证：先删 evidence 恢复逐码相等，再走严格断言
        if counter:
            _drop_evidence(entry, counter)
        _sync_invariants(kg, t)
        # ② stale：注册表与 evidence 同删
        if stale:
            entry["source_empty"] = [
                c for c in entry.get("source_empty") or [] if str(c) not in stale
            ]
            _drop_evidence(entry, stale)
        # ③ stale_late：注册表与 late evidence 同删
        if late:
            entry["source_late_start"] = [
                c for c in entry.get("source_late_start") or [] if str(c) not in late
            ]
            _drop_late_evidence(entry, late)
        # ④ 既有 count 键同步（不新增键）
        if "source_empty_count" in entry:
            entry["source_empty_count"] = len(entry.get("source_empty") or [])
        _sync_invariants(kg, t)

        if counter or stale or late:
            info[t] = {
                "removed": sorted(stale),
                "before": before,
                "after": len(entry.get("source_empty") or []),
                "evidence_removed": sorted(counter),
                "late_removed": sorted(late),
                "late_before": late_before,
                "late_after": len(entry.get("source_late_start") or []),
            }
    if not info:
        return {"changed": False, "backup": None, "tables": {}}

    backup_dir = backup_dir or os.path.join(
        config.PROJECT_DIR,
        "备份",
        "归档文件",
        f"bak-{datetime.datetime.now().strftime('%Y%m%d')}-pre-stale-fix",
    )
    os.makedirs(backup_dir, exist_ok=True)
    bak = os.path.join(backup_dir, "known_gaps.json")
    shutil.copy2(KG_PATH, bak)

    tmp = KG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(kg, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, KG_PATH)
    if verbose:
        for t, v in info.items():
            print(
                f"  {t}: source_empty {v['before']} → {v['after']}（删 {len(v['removed'])}）"
                f" | late {v['late_before']} → {v['late_after']}（删 {len(v['late_removed'])}）"
                f" | 反证 {len(v['evidence_removed'])}"
            )
        print(f"  备份: {bak}")
    return {"changed": True, "backup": bak, "tables": info}
