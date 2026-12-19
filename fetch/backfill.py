# -*- coding: utf-8 -*-
"""
fetch/backfill.py — 通用补数引擎（执行编排层）
================================================
把「有权限但未入库」的 Tushare 接口批量补进全量库。
目标清单在 config.BACKFILL_TARGETS。

本模块由原 762 行单文件拆分而来，现分三层：
  fetch/backfill_spec.py  任务规格层 —— 该拉哪些数据（纯计算，不发请求）
  fetch/backfill_io.py    IO 层     —— 怎么取、怎么存
  fetch/backfill.py       本文件    —— 执行编排 + CLI

五种取数模式(mode):
  by_code   按标的拉全序列   → 参数 ts_code=<code>        → 布局由 TABLE_DATE_COL 定
  by_date   按日拉全市场     → 参数 trade_date=<交易日>   → 按年分区大表
  by_month  按月末           → <code_param> + trade_date  → 按年分区大表
  by_range  按年区间         → start_date/end_date        → 单文件
  by_period 按报告期精确匹配 → end_date=<报告期>          → 按年分区大表
  once      一次性全量       → 无参数                     → 单文件

用法:
  python main.py backfill                          # 跑 tier A+B（默认）
  python main.py backfill --dry-run                # 只估算请求数, 不发请求
  python main.py backfill --tier A                 # 只跑 A 档
  python main.py backfill --only dividend,margin   # 只跑指定接口
  python main.py backfill --limit 20               # 每接口限量（验证/分批）
  python main.py backfill --parallel-targets 4     # 同时跑几个接口
  python -m fetch.backfill --list                  # 列出目标清单

设计要点:
  - 复用 fetch.base.fetch_codes_parallel（每接口 4 线程, 按接口限频）
  - 落盘统一走 backfill_io.save_df（按年分区 / 按标的 / 单文件 三种布局）
  - by_date 用 YearBatchWriter 批量落盘（实测比逐天写入快 17 倍）
  - 断点按 target 名独立记录；**仅"调用成功"才记**，失败留待续跑
"""

import argparse
import os
import re
import sys
import threading
import time
from datetime import datetime

import pandas as pd

from common.parquet_store import (
    YearBatchWriter,
    _atomic_write_parquet,
)
from common.paths import ensure_dir
from config import (
    API_RATE_LIMIT,
    API_RATE_LIMIT_DEFAULT,
    BACKFILL_FLUSH_CONF,
    BACKFILL_FLUSH_DEFAULT,
    BACKFILL_PAGED,
    BACKFILL_PARALLEL_TARGETS,
    BACKFILL_TARGETS,
    FETCH_MAX_WORKERS,
    FUND_CODE_PATTERN,
    MARKET_DATA_DIR,
)
from fetch.backfill_io import (  # noqa: F401
    BY_CODE_BATCH_THRESHOLD_MB,
    ByCodeBatchWriter,
    SingleBatchWriter,
    _ensure_meta,
    _pick_sort_col,
    _save_df,
    by_code_needs_batch,
    ensure_meta,
    fetch_paged_by_date,
    save_df,
    table_date_col,
    table_storage_layout,
)

# ── 从拆分后的兄弟模块 re-export，保持既有调用方（main.py / tools/db_audit.py /
#    历史脚本）的 import 路径不变 ──
from fetch.backfill_spec import (  # noqa: F401
    DAILY_ROWS,
    _truncate_to_today,
    build_tasks,
    estimate_requests,
    expected_task_count,
    month_last_trade_dates,
    month_list,
    report_periods,
    resolve_codes,
    truncate_to_today,
    year_ranges,
)
from fetch.base import (
    Checkpoint,
    FileLock,
    LockTimeout,
    RateLimiter,
    fetch_codes_parallel,  # ts_fetch: DB-R10 R10-1d
    fetch_paged_by_code,  # CC-FIX-4：by_code offset 翻页
    get_pro,
    is_possibly_truncated,  # DB-R3
    ts_call_with_retry,
    ts_fetch,
)
from fetch.raw_snapshot import capture_raw_df, is_raw_table  # D1b-G4：原始响应留档
from tools.db.ingest_ts import (  # D1b-G1：伴随元数据 ingest_registry
    date_counts,
    is_registry_table,
    record_ingest_df,
    record_ingest_event,
)


def _try_capture_raw(name, df, where, command="backfill"):
    """白名单表 raw_snapshot 捕获（fail-closed）；返回 (capture_info|None, ok_bool)。"""
    if not is_raw_table(name) or df is None or len(df) == 0:
        return None, True
    try:
        return capture_raw_df(name, df, command=command), True
    except Exception as exc:  # noqa: BLE001 —— 消息已带 raw_snapshot 前缀
        print(f"  [ERROR] raw_snapshot {name} {where}: {exc}")
        return None, False

BACKFILL_DIR_ROOT = MARKET_DATA_DIR  # 各 target 在 market_data 下建同名目录

# codes-file 模式专用独立断点（不污染主 .backfill_checkpoint.json）
CODES_CHECKPOINT_FILE = ".backfill_checkpoint_codes.json"

# ts_code 格式校验：6~7 位数字 + .SH/.SZ/.BJ
# ⭐ 2026-11-17 增补 BJ：北交所在 express 等 by_code 表里也有源端数据
#    （实证 874901.BJ 源端 1 行、库内缺），原收紧为 SH|SZ 导致该码无法补拉。
_TS_CODE_RE = re.compile(r"^\d{6,7}\.(SH|SZ|BJ)$")

# known_gaps.json 读取缓存（EE-FUND-4 G3：source_empty 注册表 fail-closed）
_KNOWN_GAPS_CACHE = None


def _load_known_gaps():
    """读取 tools/db/data/known_gaps.json（进程内缓存）。缺失/损坏返回 {}。"""
    global _KNOWN_GAPS_CACHE
    if _KNOWN_GAPS_CACHE is None:
        import json as _json

        _p = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "tools",
            "db",
            "data",
            "known_gaps.json",
        )
        try:
            with open(_p, encoding="utf-8") as _f:
                _KNOWN_GAPS_CACHE = _json.load(_f)
        except Exception as exc:
            print(
                f"[fetch.backfill] 读 known_gaps 失败（按空处理）{_p}: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            _KNOWN_GAPS_CACHE = {}
    return _KNOWN_GAPS_CACHE


def _table_source_empty_registry(name):
    """返回某表的 source_empty 注册表 set；无注册表（键不存在）返回 None。

    注意：键存在但为空列表也算「有注册表」——该表所有空码都必须留待续跑/核验，
    不得回退到「空即 done」。
    """
    kg = _load_known_gaps()
    entry = kg.get(name)
    if not isinstance(entry, dict) or "source_empty" not in entry:
        return None
    return set(entry.get("source_empty") or [])


def _is_registered_source_empty(name, code):
    """该 code 是否在表的 source_empty 注册表中（逐码核验过的源端确空）。"""
    reg = _table_source_empty_registry(name)
    return reg is not None and str(code) in reg


def _table_source_empty_dates_registry(name):
    """返回某表 source_empty_dates（**日期维度**）set；无该字段返回 None。

    ⚠ 与代码维度 `source_empty` 是**两套独立键空间**（2026-11-11 §415 A单）：
      `_is_registered_source_empty` 是裸 `str(code) in reg`，若把日期混入同一数组，
      任何一处不知前缀约定的调用点都会静默返回 False、永不命中 —— 故独立字段。
    """
    kg = _load_known_gaps()
    entry = kg.get(name)
    if not isinstance(entry, dict) or "source_empty_dates" not in entry:
        return None
    return set(str(x) for x in (entry.get("source_empty_dates") or []))


def _is_registered_source_empty_date(name, dt):
    """该日期是否在表的 source_empty_dates 注册表中（核验过的源端空日）。"""
    reg = _table_source_empty_dates_registry(name)
    return reg is not None and str(dt) in reg


def _empty_as_done(name):
    """该表是否显式保持「空即 done」（乙档待补数 / 丙档未定性）。

    仅由 `known_gaps.json` 的 `empty_as_done: true` 开启；默认 False ⇒ fail-closed。
    """
    entry = _load_known_gaps().get(name)
    return isinstance(entry, dict) and entry.get("empty_as_done") is True


# 已实证「源端 T+1 发布」的表白名单：当日空 ≠ 缺数，可记 done（次日由日更补回）。
# 证据（2026-11-11 §417 源端实测）: margin(20261111) → 0 行；margin(20261110) → 3 行。
# ⛔ 新增表必须先实测「当日 0 行 + 前一交易日有数据」，不得按接口族类推
#    （§418 F-1b：无差别豁免会把「当日锚点未发布」当成结构性空，掩盖真实延迟）。
_T1_PUBLISH_TABLES = frozenset({"margin"})

# P3-4（§455 T-1）：以下 5 张表的断点域**不在** `.backfill_checkpoint.json`
# （fund_nav → .backfill_checkpoint_codes.json，hk_daily → .alt_checkpoint.json，
#  其余 3 张 DEAD 零载体）。接线后 is_done 会返 None / mark_done 会拒写，
# 表现为「断点永远记不上、每次重拉全量且不报错」⇒ 永不解域参数（保持旧行为）。
_NON_LOCAL_DOMAIN_TABLES = frozenset(
    {
        "fund_nav",
        "hk_daily",
        "bc_bestotcqt",
        "report_rc",
        "stk_mins",
    }
)


def _ks_for(name, kind):
    """把 build_tasks 的 kind 映射成 registry 的 key_space（P3-4）。

    返回 (library, key_space)；不接线时返回 (None, None)。
    ⛔ `once` 必须传 `__whole__`（registry 没有 "once" 这个 key_space）。
    ⛔ 5 张非本地域表必须豁免，否则断点永远记不上（见常量注释）。
    """
    if name in _NON_LOCAL_DOMAIN_TABLES:
        return None, None
    ks = {
        "date": "date8",
        "code": "code",
        "range": "range8",
        "period": "period",
        "month": "month6",
        "param": "param",
        "paged": "page",
        "once": "__whole__",
    }.get(kind)
    if ks is None:  # kind == "unknown"/"need_meta"：不接线
        return None, None
    return "market_data", ks


def _is_structural_empty(name, dt):
    """「结构性空」豁免（2026-11-11 §417 F-1；§418 F-1a/F-1b 收窄）：可记 done 的空返回。

    仅两类，且都必须**可证**：
      ① 严格晚于今天：源端不可能发布未来数据 ⇒ 必然空；
      ② 恰为今天且表在 `_T1_PUBLISH_TABLES`（已实证 T+1 发布）⇒ 当日空属发布延迟。
    ⛔ 历史日一律**不**豁免（fail-closed，留待续跑）：历史上该有数据却返空
       正是要暴露的限频/重试耗尽，不能静默记 done。
    ⛔ 原「freq=week/month 且库内历史无该星期」判据已删除（§418.1 穷举证明：
       5 张周月表恒返 False，属死代码）。

    责任边界（§418 F-1d）：② 记 done 不会吞数据 —— `fetch/daily_update.py:359`
    以 `ignore_checkpoint=True` 重算缺口，右端含当日 ⇒ 次日源端发布后必然重拉。
    ⚠ 仅用于**记 done**，不写入 `source_empty_dates`（不进注册表，单独计数）。
    """
    today = datetime.now().strftime("%Y%m%d")
    if str(dt) > today:
        return True
    if str(dt) == today:
        return name in _T1_PUBLISH_TABLES
    return False


def _resolve_empty_date(name, dt, cp, struct_ct, kind=None):
    """by_date 空返回的处置：已登记空日/结构性空 ⇒ 记 done；否则留待续跑。

    抽成模块级函数是为了让处置分支可被 pytest 直接钉死（§418 F-1c），
    原来它内联在 run_target 的 on_result 闭包里，无法观测计数器。

    P3-4（§455）：`kind` 由调用方透传，用于解析断点域；None = 不接线（旧行为）。

    返回处置标签: "registered" / "structural" / "pending"
    """
    lib, ks = _ks_for(name, kind)
    if _is_registered_source_empty_date(name, dt) or _empty_as_done(name):
        cp.mark_done(name, dt, library=lib, key_space=ks)
        return "registered"
    if _is_structural_empty(name, dt):
        cp.mark_done(name, dt, library=lib, key_space=ks)
        struct_ct["n"] += 1
        return "structural"
    return "pending"


def _load_codes_file(path):
    r"""读取 --codes-file 清单（UTF-8 文本，一行一个 ts_code，# 注释，空行忽略）。

    格式非法（非 ^\d{6,7}\.(SH|SZ|BJ)$）fail-closed：报错并给出行号，返回 None（调用方
    负责 sys.exit）。
    文件不存在 → 友好错误，返回 None。
    """
    if not os.path.isfile(path):
        print(f"  [FATAL] codes-file 不存在: {path}")
        return None
    codes = []
    with open(path, encoding="utf-8") as f:
        for i, raw in enumerate(f, 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if not _TS_CODE_RE.match(line):
                print(
                    f"  [FATAL] codes-file 第 {i} 行格式非法: {line!r} "
                    f"(需匹配 ^\\d{{6,7}}\\.(SH|SZ|BJ)$)"
                )
                return None
            codes.append(line)
    print(f"  [codes-file] {path}: {len(codes)} 只")
    return codes


def _concat_pages(chunks):
    """合并分页结果并**全列去重**（分页拉取的统一收口）。

    为什么必须去重（2026-09-19 独立审查实证）:
      分页接口在翻页边界可能返回重复行（源端行为/offset 语义），而落盘路径
      `merge_append` 的**新建文件分支不判重** —— 首次建库时重复会被直接固化。
      实测：us_basic 24,256 行含 1 处真重复、slb_len_mm 55,214 行含 34 行真重复。

    为什么用**全列**去重而不是按 subset（关键，勿改）:
      只删"每一列都完全相同"的行，绝不会误删业务多行。
      若按 subset 去重则危险 —— 实测 us_basic 配置的 subset=['ts_code']，
      但该键有 55 处不重复的行（如 ABX 键下 2 行内容不同），按 subset 去重
      会静默删掉 54 行**非冗余**数据。
      本口径与 `backfill_io.fetch_paged_by_date` 一致（那里也是 drop_duplicates()）。
    """
    out = pd.concat(chunks, ignore_index=True)
    return out.drop_duplicates().reset_index(drop=True)


def _dedup_by_key(df, key, sort_col=None):
    """按 per-table 白名单 `dedup_key` 去重单次拉取结果（未配置 ⇒ 原样返回）。

    为什么要它（2026-11-08 CC-FIX-2R R6-Final）:
      stk_weekly_monthly / stk_week_month_adj 的同一 (ts_code, trade_date)
      在**重复拉取**时会返回 end_date 不同的同一行 —— end_date 是"该次查询的
      数据截止日"，不是业务字段。而 subset="*" 的全列判重认不出这种差异 ⇒
      每重拉一次就多固化一份。实证 2026.parquet 累积 5,569 组重复
      （trade_date=20261030 被三次拉取写成 end_date=20261030/20261102/20261103）。

    口径:
      - 仅对**配置了 dedup_key** 的表生效（当前两张周月线），其余表零影响
      - 配了 dedup_sort 的表（adj）按该列**降序取首**（= 保留 end_date 最大）
      - 键列缺失 ⇒ 原样返回（写入侧 upsert_by_year 会 fail-closed 上报）
    """
    if df is None or len(df) == 0 or not key:
        return df
    if any(c not in df.columns for c in key):
        return df
    if sort_col and sort_col in df.columns:
        df = df.sort_values(sort_col, ascending=False, kind="stable")
    return df.drop_duplicates(subset=list(key), keep="first").reset_index(drop=True)


def _compute_pending(
    name, conf, tasks, kind, cp, dry_run=False, force_listed=False, ignore_checkpoint=False
):
    """计算待跑任务清单（pending）与跳过数。

    从 run_target 提取，供 dry-run 分支复用（零网络）。

    过滤规则:
      - ignore_checkpoint=True: 忽略断点，全部任务视为待跑（--force 语义）。
        ⭐ 2026-11-12 CLI-1（§430.2）：把这个开关**下沉进本函数**，让
        预览（dry-run）与执行（run_target）共用同一条判断 —— 原先靠调用方
        「先把 tasks 换成全量」实现，dry-run 路径漏做 ⇒ 预览说 0、实跑拉 13。
      - force_listed=True: **完全忽略 checkpoint 与库内 present**，清单内全部计入 pending
      - by_code + by_year：读库内已有代码集合，库内已有 → 跳过
      - by_code + 单文件：{code}.parquet 存在 → 跳过
      - 其余：cp.is_done → 跳过

    Returns:
        (pending: list, skipped: int)
    """
    if ignore_checkpoint:
        return list(tasks), 0

    lib, ks = _ks_for(name, kind)

    # force_listed 语义：完全忽略 checkpoint/present，清单内全计入 pending
    if force_listed:
        return list(tasks), 0

    # once = 全量快照覆盖写（源端会回溯修订）；跳过与否由调度层 is_due(last_fetch)
    # 决定，**completed 断点不作为跳过判据**（CC-FIX-16 §0.2，§382）。
    if kind == "once":
        return list(tasks), 0

    if kind in ("month", "range"):
        pending = [
            t for t in tasks if not cp.is_done(name, f"{t[0]}|{t[1]}", library=lib, key_space=ks)
        ]
    elif kind == "code":
        pending = []
        if table_storage_layout(name) == "by_year":
            from common import reader

            try:
                present = set(reader.codes_from_store(name, root=BACKFILL_DIR_ROOT))
            except Exception as exc:
                print(
                    f"[fetch.backfill] 取库内代码集失败 {name}（按空处理）: "
                    f"{type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )
                present = set()
            for t in tasks:
                if cp.is_done(name, str(t), library=lib, key_space=ks):
                    continue
                if str(t) in present:
                    if not dry_run:
                        cp.mark_done(name, str(t), library=lib, key_space=ks)
                    continue
                pending.append(t)
        else:
            target_dir = os.path.join(BACKFILL_DIR_ROOT, name)
            for t in tasks:
                if cp.is_done(name, str(t), library=lib, key_space=ks):
                    continue
                if os.path.exists(os.path.join(target_dir, f"{t}.parquet")):
                    if not dry_run:
                        cp.mark_done(name, str(t), library=lib, key_space=ks)
                    continue
                pending.append(t)
    else:
        pending = [t for t in tasks if not cp.is_done(name, str(t), library=lib, key_space=ks)]
    return pending, len(tasks) - len(pending)


def run_target(
    pro,
    name,
    conf,
    cp,
    workers,
    dry_run=False,
    verbose=False,
    limit=None,
    date_override=None,
    ignore_checkpoint=False,
    listed_codes=None,
    force_listed=False,
    command="backfill",
):
    """执行单个 target。

    date_override:    显式指定 by_date 的待跑日期列表（每日增量用）。给定时
                      不再走 build_tasks（避免"从 start 到今天"的全量日期列表）。
    ignore_checkpoint: 忽略断点、全部重跑。每日增量对"复核窗口"内的日期需要
                      强制重拉（断点说完成也要重拉 —— 那正是为了修复
                      "断点已记但当日数据只有 130 行"这类残缺），故必须提供。
                      落盘走主键去重, 重拉幂等。
    listed_codes:     --codes-file 清单，替代 resolve_codes（by_code 专用）。
    force_listed:     --force-listed，清单内代码即使库内已有也计入 pending。
    command:          写入登记/留档的入口标识（daily_update 传 \"daily_update\"；默认 \"backfill\"）。
    """
    # codes-file 强制覆盖 mode 为 by_code：跳过 by_date/by_month 分支，走 by_code 路径
    # 这是 allow_codes_file 特例（如 fund_adj by_date 但 API 支持 ts_code 参数）
    if listed_codes is not None:
        conf = dict(conf, mode="by_code")
    mode = conf["mode"]
    desc = conf.get("desc", "")
    target_dir = os.path.join(BACKFILL_DIR_ROOT, name)
    rate = API_RATE_LIMIT.get(conf["api"], API_RATE_LIMIT_DEFAULT)
    limiter = RateLimiter()

    if date_override is not None:
        tasks, kind = list(date_override), "date"
    else:
        tasks, kind = build_tasks(name, conf, dry_run)
        # codes-file 替代 resolve_codes（绕过 fund_etf 白名单，允许 7 位码/退市码；
        # allow_codes_file 特例如 fund_adj 也在此覆盖 kind→"code"）
        if listed_codes is not None:
            tasks = list(listed_codes)
            kind = "code"

    # 前置基础表 (fx_daily 需要 fx_obasic, hk_daily 需要 hk_basic)
    if kind == "need_meta":
        need = conf.get("codes")
        if _ensure_meta(pro, limiter, need, dry_run):
            tasks, kind = build_tasks(name, conf, dry_run)
            if listed_codes is not None:
                tasks = list(listed_codes)
                kind = "code"
        if kind == "need_meta":
            print(f"  [{name}] 跳过: 前置基础表不可用 (codes={need})")
            return None

    # 过滤已完成: 断点已标记 或 (by_code) 目标文件已存在 → 跳过
    # ⭐ CLI-1：--force 的 ignore_checkpoint 也走 _compute_pending 的同一判断
    lib, ks = _ks_for(name, kind)
    pending, skipped = _compute_pending(
        name,
        conf,
        tasks,
        kind,
        cp,
        dry_run=dry_run,
        force_listed=force_listed,
        ignore_checkpoint=ignore_checkpoint,
    )
    if limit:
        pending = pending[:limit]
    est = estimate_requests(pending, conf)

    print(f"\n{'─' * 66}")
    print(f"  [{name}] {desc} | 模式={mode} | 限频={rate}/min | 并发={workers}")
    print(
        f"  任务数={len(tasks)} 待跑={len(pending)} 跳过={skipped} "
        f"| 预估请求≈{est} | 预估耗时≈{est / max(rate, 1):.1f}min"
        + (f" | 限量={limit}" if limit else "")
        + (" | force_listed" if force_listed else "")
    )
    print(f"{'─' * 66}")

    if dry_run or not pending:
        return {"name": name, "est": est, "done": 0}

    done_ct = {"n": 0}
    fail_ct = {"n": 0}  # D4/R1：逐码落盘失败计数

    # ── 批量落盘（仅对大文件表启用）──
    # 背景：by_code 模式下每标的调用一次 save_df(layout="by_year")，
    #       而 upsert_by_year 每次都对整个年度文件做读改写，
    #       成本随文件线性增长。实测 share_float（2026 文件 8MB）单次 364ms，
    #       5882 标的累计 35.7 分钟 > 限频下限 34.6 分钟 → 落盘成真瓶颈。
    #       其余 22 个 by_code 表的落盘被限频完全掩盖，故不启用（避免无谓复杂度）。
    _batch = None
    _batch_pending: dict[str, tuple[dict[str, int], str | None]] = {}
    if mode == "by_code" and not date_override and by_code_needs_batch(name, target_dir):

        def _on_batch_flushed(keys):
            for _k in keys:
                cp.mark_done(name, str(_k), library=lib, key_space=ks)
                _pend = _batch_pending.pop(str(_k), None)
                if _pend and is_registry_table(name):
                    _cnts, _bid = _pend
                    for _dk in sorted(_cnts):
                        record_ingest_event(
                            name, _dk, int(_cnts[_dk]), command, batch_id=_bid
                        )
            cp.mark_fetched(name)  # CC-FIX-7：每次 flush 记一次表级拉取时间

        _batch = ByCodeBatchWriter(
            target_dir,
            date_col=table_date_col(name),
            subset=conf.get("subset") or "*",
            sort_by=table_date_col(name),
            flush_codes=conf.get("batch_flush_codes", 500),
            flush_rows=conf.get("batch_flush_rows", 500_000),
            on_flushed=_on_batch_flushed,
            on_error=lambda _y, e: print(f"  [ERROR] 批量落盘 {name}: {str(e)[:70]}"),
        )
        print(f"  [批量落盘] {name} 年度文件已超 {BY_CODE_BATCH_THRESHOLD_MB}MB，启用累积落盘")

    def on_result(key, df, ok):
        """by_code 落盘回调(主线程串行执行)。

        ⚠ 存储布局由 TABLE_DATE_COL 决定，**不再由 mode 决定**：
          mode="by_code" 只说明"按标的逐个调接口"，不代表要写 {code}.parquet。
          17 个表(如 dividend / fund_adj / shareholder 类)磁盘已迁为按年分区，
          若这里仍写 {code}.parquet，会重新制造混合布局。

        断点纪律:
          ok=True 且非空 → 落盘 + 记断点
          ok=True 但为空 → **也记断点**（该标的确实无数据, 如未覆盖的报告期）
                           否则每次续跑都会重拉这批空结果
          ok=False(调用异常) → 不记断点, 留待下次续跑, 避免静默缺失

        ⚠ 批量模式下的断点时机:
          断点由 _batch 的 on_flushed 回调在**落盘成功后**统一标记，
          故此处不再直接 mark_done —— 保证"先落盘、后记断点"。
        """
        if ok and df is not None and not df.empty:
            _cap, _cap_ok = _try_capture_raw(name, df, f"code={key}", command)
            if not _cap_ok:
                fail_ct["n"] += 1
                return  # fail-closed：不落盘、不记断点
            ensure_dir(target_dir)
            dc = table_date_col(name)
            if dc and dc in df.columns:
                if _batch is not None:
                    _batch_pending[str(key)] = (
                        date_counts(name, df),
                        _cap["batch_id"] if _cap else None,
                    )
                    _batch.add(df, str(key))  # 累积，落盘后由回调记断点
                else:
                    # ⚠ 2026-09-22（P0）: 落盘失败（含"部分年份分区未写入"）
                    #   不得记断点，否则该标的数据永不重拉。
                    try:
                        save_df(target_dir, key, df, layout="by_year", date_col=dc)
                    except Exception as e:
                        fail_ct["n"] += 1
                        print(f"  [ERROR] {name} {key} 落盘失败，不记断点: {str(e)[:70]}")
                    else:
                        cp.mark_done(name, str(key), library=lib, key_space=ks)
                        cp.mark_fetched(name)  # CC-FIX-7：单码落盘成功（rows 未知）
                        record_ingest_df(
                            name,
                            df,
                            command,
                            batch_id=_cap["batch_id"] if _cap else None,
                        )
            else:
                # 无分区列 → 按标的单文件（仅 stock_company 这类静态元数据）
                try:
                    _atomic_write_parquet(df, os.path.join(target_dir, f"{key}.parquet"))
                except Exception as e:
                    fail_ct["n"] += 1
                    print(f"  [ERROR] {name} {key} 写文件失败，不记断点: {str(e)[:70]}")
                else:
                    cp.mark_done(name, str(key), library=lib, key_space=ks)
                    cp.mark_fetched(name, rows=len(df))  # F3/R10 + CC-FIX-7 行数
        elif ok:
            # 调用成功但无数据（EE-FUND-4 G3 三级语义）:
            # - codes-file 模式（§25 R4）：**不记断点**——逐码重拉场景下空返回
            #   可能是瞬时/源端暂未覆盖，记 done 会永不重拉。
            # - 常规 by_code + 该表有 source_empty 注册表（G3 fail-closed）：
            #   仅「逐码核验登记的源端空」记 done；**未注册空码留待续跑**
            #   （防瞬时空被静默标完成；由 check-coverage/R 门禁驱动人工核验登记）。
            # - 无注册表的表：仅 `empty_as_done=true`（乙/丙档）保持「空即 done」，
            #   其余 fail-closed（A单 2026-11-11）。
            if listed_codes is not None:
                pass
            elif _table_source_empty_registry(name) is not None:
                if _is_registered_source_empty(name, key):
                    cp.mark_done(name, str(key), library=lib, key_space=ks)
                # 未注册空码：不记断点
            else:
                # ⛔ 2026-11-11 P3-8 A单：原为无条件 mark_done（"空即 done"）——
                #    中断后会造出「断点说完成、落盘 0 条」的假绿（18 号 §411.1 实证）。
                #    现仅对显式标注 `empty_as_done` 的乙/丙档表保持原语义；
                #    其余无注册表 ⇒ fail-closed：空码不记断点，留待续跑。
                if _empty_as_done(name):
                    cp.mark_done(name, str(key), library=lib, key_space=ks)
        done_ct["n"] += 1
        if done_ct["n"] % 200 == 0:
            cp.save()

    def progress(done, tot, stat, elapsed):
        r = done / elapsed * 60 if elapsed > 0 else 0
        eta = (tot - done) / r if r > 0 else 0
        print(
            f"    {name} {done}/{tot} | 成功={stat['ok']} 空={stat['empty']} "
            f"失败={stat['fail']} | {r:.0f}/min | 剩余≈{eta:.0f}min"
        )

    if conf["mode"] == "once":
        _once = {}
        if conf.get("fields"):  # DB-R10 R10-1d：fields 透传
            _once["fields"] = conf["fields"]
        df = ts_call_with_retry(pro, conf["api"], limiter, _once, verbose=verbose)
        # ⚠ 2026-09-22 修复（P0）: 断点必须"先落盘、后记"。
        #   原实现无论 df 是否为 None 都 cp.mark_done —— 与模块 docstring
        #   「仅"调用成功"才记，失败留待续跑」直接矛盾。
        #   后果: 调用失败(限频烧穿 / 无权限 / 网络全失败)时同样落断点，
        #        而 once 模式无其它完成度信号(不落文件、audit 只能看到目录不存在)
        #        → 该表永远不会被重拉。
        if df is None:
            print(f"    {name} 调用失败，不记断点，留待续跑")
            return {"name": name, "est": est, "done": 0, "fail": 1}
        n = 0
        if not df.empty:
            ensure_dir(target_dir)
            _atomic_write_parquet(df, os.path.join(target_dir, f"{conf['api']}.parquet"))
            n = len(df)
            print(f"    {name} → {n} 行已保存")
        # 调用成功（含"确实返空"）才记断点
        # 该标记只作历史标记，**不用于跳过**（once 跳过由调度层 is_due 判定，
        # CC-FIX-16 §0.2；切勿据此提前 return，否则全量快照表永不刷新）
        cp.mark_done(name, "once", library=lib, key_space=ks)
        cp.mark_fetched(name, rows=n)  # F3/R10 + CC-FIX-7 行数
        cp.save()
        return {"name": name, "est": est, "done": n, "fail": 0}

    if conf["mode"] == "by_period":
        # 按报告期精确匹配拉取(disclosure_date 专用)
        pm = conf.get("period_param", "end_date")
        dc = conf.get("date_col", "end_date")
        cap = conf.get("cap", 0)  # 该接口的单次返回上限, 用于截断告警
        truncated = []
        n_ok = 0
        n_partial = 0
        n_fail = 0
        for i, per in enumerate(pending, 1):
            # ⚠ 不要在此 wait —— ts_call_with_retry 内部已按同速率 wait（第365行），
            #   外层再 wait 会**双重计数**：预约式限频器会连续占用两个槽位，
            #   使实际速率恒为配置值的一半（实证补库 85天/min，配置 170/min）；
            #   低限频接口更会直接阻塞：shibor_lpr(0.02/min, interval=3000s)
            #   第二次 wait 会睡满 50 分钟。
            _pp = {pm: per}
            if conf.get("fields"):  # DB-R10 R10-1d：fields 透传
                _pp["fields"] = conf["fields"]
            df = ts_call_with_retry(pro, conf["api"], limiter, _pp, verbose=verbose)
            nrow = 0 if df is None else len(df)
            if df is None:
                n_fail += 1
            if df is not None and not df.empty:
                if cap and nrow >= cap:
                    truncated.append((per, nrow))
                    # 顶到上限 → 尝试分页补齐 (若该接口在分页表中)
                    if conf["api"] in BACKFILL_PAGED:
                        # ⚠ 必须传该接口的真实入参名 pm（2026-09-19）:
                        #   disclosure_date 用 end_date；top10_holders 用 period。
                        #   默认写死 trade_date 会让参数被静默忽略
                        #   → 每页返回同样的数据（看起来"分页了"但全是重复）。
                        df2, _, _ = fetch_paged_by_date(
                            pro,
                            conf["api"],
                            limiter,
                            per,
                            verbose=verbose,
                            date_param=pm,
                            fields=conf.get("fields"),
                        )
                        if df2 is not None and len(df2) > nrow:
                            df = df2
                            truncated[-1] = (per, f"{nrow}→{len(df2)}")
                _cap, _cap_ok = _try_capture_raw(name, df, f"period={per}", command)
                if not _cap_ok:
                    n_fail += 1
                    continue  # fail-closed：不落盘、不记断点
                _save_df(
                    target_dir,
                    conf["api"],
                    df,
                    layout="by_year",
                    subset=conf.get("subset"),
                    date_col=dc,
                )
                record_ingest_df(
                    name,
                    df,
                    command,
                    batch_id=_cap["batch_id"] if _cap else None,
                    default_key=str(per),
                )
            # D4：分页补齐后仍触顶 ⇒ partial（不得记 done）
            _still_capped = bool(cap and df is not None and not df.empty and len(df) >= cap)
            if df is not None:
                if _still_capped:
                    cp.mark_partial(name, per, library=lib, key_space=ks)
                    n_partial += 1
                else:
                    cp.mark_done(name, per, library=lib, key_space=ks)
                    n_ok += 1
            print(
                f"    {name} {i}/{len(pending)} | 报告期={per} | {len(df) if df is not None else 0}行"
                + (" | ⚠ 触顶 partial" if _still_capped else "")
            )
        if n_ok:
            cp.mark_fetched(name)  # CC-FIX-7：至少一次调用成功即记拉取时间
        cp.save()
        if truncated:
            print(f"    [警告] {len(truncated)} 个报告期触及上限 {cap}: {truncated[:5]}")
            print(f"    [partial] {n_partial} 个报告期分页后仍触顶 ⇒ 下次重拉")
        # G1 计数口径（D10）：done = **实际成功数**（mark_done 的次数），
        # 不再用 len(pending)（那会把调用失败/触顶 partial 也计成完成）。
        return {"name": name, "est": est, "done": n_ok, "fail": n_fail + n_partial}

    if conf["mode"] == "by_param":
        # 按枚举参数逐个拉取 + offset 分页（fut_basic / opt_basic 专用）
        #
        # 为什么需要这个模式:
        #   这两个表既没有可用的日期维度，也不是"按标的逐个调"的形态：
        #     fut_basic 无参数调用返 10000 行（实测按交易所合计 11275）→ 静默截断
        #     opt_basic 无参数/按交易所单次返 12000 行 → 静默截断；
        #               且 trade_date 参数被**静默忽略**
        #               （实测 20260918 与 20200102 返回完全相同的 12000 行）
        #   唯一可靠的切分维度是 exchange，配合 limit/offset 分页。
        pn = conf["param_name"]
        page = conf.get("page_size", 2000)
        max_pages = conf.get("max_pages", 100)
        n_ok = 0
        n_partial = 0
        n_fail = 0
        for i, val in enumerate(pending, 1):
            chunks, offset, pages = [], 0, 0
            first_ok = False
            failed = False
            truncated = False
            while pages < max_pages:
                # 同上：wait 由 ts_call_with_retry 内部保证，勿重复
                _p = {pn: val, "limit": page, "offset": offset}
                if conf.get("fields"):  # DB-R10 R10-1d：fields 透传
                    _p["fields"] = conf["fields"]
                df = ts_call_with_retry(pro, conf["api"], limiter, _p, verbose=verbose)
                pages += 1
                if pages == 1:
                    first_ok = df is not None
                if df is None:
                    # G1 R3（D10）：分页中途失败同样是**取数失败** —— 原实现只在
                    # 首页失败时计 n_fail，中途 None 会被 break 当"末页"并
                    # mark_done，把截断数据固化成完成。现：计 fail、不落盘、不记断点。
                    failed = True
                    break
                if df.empty:
                    break
                chunks.append(df)
                if len(df) < page:  # 最后一页
                    break
                offset += page
            else:
                truncated = True  # 触及页数上限仍满页
            if failed:
                n_fail += 1
            nrow = sum(len(c) for c in chunks)
            if chunks and not failed:
                merged = _concat_pages(chunks)  # 分页去重（见 _concat_pages）
                _save_df(
                    target_dir, conf["api"], merged, layout="single", subset=conf.get("subset")
                )
            if truncated:
                # D4：页数触顶仍满页 ⇒ partial，下次重拉；不得记完成
                cp.mark_partial(name, val, library=lib, key_space=ks)
                n_partial += 1
                print(
                    f"    [{name}] {pn}={val}: 页数触顶 max_pages={max_pages} ⇒ partial（下次重拉）"
                )
            elif first_ok and not failed:  # 调用成功(含"确实无数据")→ 记断点
                cp.mark_done(name, val, library=lib, key_space=ks)
                n_ok += 1
            flag = "  [警告] 页数触顶, 标记 partial" if truncated else ""
            if failed:
                flag = "  [失败] 分页中途调用失败, 不记断点"
            print(f"    {name} {i}/{len(pending)} | {pn}={val} | {nrow}行 | 页={pages}{flag}")
        if n_ok:
            cp.mark_fetched(name)  # CC-FIX-7：至少一次调用成功即记拉取时间
        cp.save()
        # G1 计数口径（D10）：done = 实际成功数（mark_done 次数）。
        return {"name": name, "est": est, "done": n_ok, "fail": n_fail + n_partial}

    if conf["mode"] == "paged":
        # 按 limit/offset 逐页遍历（全量元数据表：us_basic / fund_manager 等）
        #
        # 为什么需要它:
        #   这类表既无日期维度、也无"枚举值"可切分，只有 offset 能翻页。
        #   单次调用会被静默截断（实测 us_basic 返 6000、真实 24256）。
        #
        # 断点三态（与 by_param 一致）:
        #   首行调用成功即记断点（包括"该页为空"——那是正常的末页）
        #   调用失败（None）不记，留待续跑
        page = conf.get("page_size", 5000)
        chunks = []
        done_pages = []  # 暂存成功页号，落盘成功后才记断点
        n_ok = 0
        n_fail = 0
        for i, pg in enumerate(pending, 1):
            # 同上：wait 由 ts_call_with_retry 内部保证，勿重复
            df = ts_call_with_retry(
                pro,
                conf["api"],
                limiter,
                {
                    "limit": page,
                    "offset": pg * page,
                    **({"fields": conf["fields"]} if conf.get("fields") else {}),
                },
                verbose=verbose,
            )
            if df is None:  # 调用失败: 不记断点
                n_fail += 1
                print(f"    {name} 第{pg}页 调用失败，留待续跑")
                continue
            n_ok += 1
            nrow = len(df)
            done_pages.append(str(pg))  # 成功（含空页）→ 暂存，不立即记
            if nrow:
                chunks.append(df)
            print(f"    {name} {i}/{len(pending)} | offset={pg * page} | {nrow} 行")
            if nrow < page:  # 不足一页 = 已到末尾
                for rest in pending[i:]:  # 剩余页不可能有数据，一并暂存
                    done_pages.append(str(rest))
                break
        # ⚠ 2026-09-22 修复（P0）: 断点必须在**落盘成功之后**才记。
        #   原实现在循环内即 mark_done，而落盘在循环之后 —— 一旦在两者之间
        #   中断（Ctrl+C / 落盘异常 / OOM / 断电），断点文件已记为"全部完成"
        #   而磁盘无数据，下次 is_done 全部命中 → 静默跳过，数据永久缺失且无告警。
        #   同文件 by_period / by_range / by_date / by_code 均为"先落盘后记"，
        #   仅 paged / once 相反，属遗漏。
        if chunks:
            try:
                merged = _concat_pages(chunks)  # 分页去重（见 _concat_pages）
                _save_df(
                    target_dir, conf["api"], merged, layout="single", subset=conf.get("subset")
                )
                print(f"    [落盘] {name} 共 {len(merged):,} 行")
            except Exception as e:
                print(f"    [ERROR] {name} 落盘失败，断点未记，留待续跑: {str(e)[:80]}")
                cp.save()
                return {"name": name, "est": est, "done": 0, "fail": n_fail + 1}
        for k in done_pages:  # 落盘成功后统一记断点
            cp.mark_done(name, k, library=lib, key_space=ks)
        if n_ok:
            cp.mark_fetched(name)  # CC-FIX-7：至少一页调用成功即记拉取时间
        cp.save()
        # G1 计数口径（D10）：done = 实际成功页数（落盘失败时已在上方返回 0）。
        return {"name": name, "est": est, "done": n_ok, "fail": n_fail}

    if conf["mode"] == "by_range":
        sp = conf.get("start_param", "start_date")
        ep = conf.get("end_param", "end_date")
        cap = conf.get("max_rows", 0)  # DB-R3
        _trunc_hard = []  # 确凿触顶（未落盘）
        _trunc_soft = []  # 仅疑似（已落盘）
        n_ok = 0
        n_fail = 0
        for i, (s, e) in enumerate(pending, 1):
            # 同上：wait 由 ts_call_with_retry 内部保证，勿重复
            _r = {sp: s, ep: e}
            if conf.get("fields"):  # DB-R10 R10-1d：fields 透传
                _r["fields"] = conf["fields"]
            df = ts_call_with_retry(pro, conf["api"], limiter, _r, verbose=verbose)
            nrow = 0 if df is None else len(df)
            if df is None:
                n_fail += 1

            # ---- DB-R3 截断检测 ----
            # 为什么要"触顶不落盘"而不是"落盘+告警"：
            #   by_range 接口（moneyflow_hsgt 等）返回**降序**，触顶拿到的是
            #   「最近 N 行」。一旦落盘，latest 就变成目标日 ⇒ 后续日更认为
            #   "已最新" ⇒ 永不再补历史段 ⇒ 永久残缺且零告警。
            #   不落盘则 latest 停在旧值，缺口每天重新暴露，可被发现。
            hard = cap > 0 and nrow == cap
            soft = (not hard) and bool(nrow) and is_possibly_truncated(nrow, cap)
            if hard:
                _trunc_hard.append((s, e, nrow, cap))
                print(
                    f"    [警告] {name} {i}/{len(pending)} | {s}~{e} | {nrow}行 "
                    f"触顶 max_rows={cap} ⇒ **未落盘、未记断点**（数据不完整）"
                )
                continue  # 不落盘、不记断点
            if soft:
                _trunc_soft.append((s, e, nrow))
            _cap = None
            if df is not None and not df.empty:
                _cap, _cap_ok = _try_capture_raw(name, df, f"range={s}~{e}", command)
                if not _cap_ok:
                    n_fail += 1
                    continue  # fail-closed：不落盘、不记断点
            if df is not None:
                n_ok += 1  # 实际成功数（触顶未落盘的已在上方 continue）

            if df is not None and not df.empty:
                _save_df(target_dir, conf["api"], df, layout="single", subset=conf.get("subset"))
                record_ingest_df(
                    name,
                    df,
                    command,
                    batch_id=_cap["batch_id"] if _cap else None,
                )
            if df is not None:  # 仅调用成功才记断点, 失败留待续跑
                # ⚠ 日更场景（date_override 非空）**不记断点**（2026-09-21）:
                #   by_range 的断点键是 "start|end"，而日更的 end 端点每天漂移
                #   → 会积累大量一次性条目（每年约 365 条/表）。
                #   日更本身是幂等的（每天重算缺口、落盘按主键去重），不依赖断点。
                if date_override is None:
                    cp.mark_done(name, f"{s}|{e}", library=lib, key_space=ks)
            flag = "  [提示] 命中常见上限特征值, 疑似截断(已落盘)" if soft else ""
            print(f"    {name} {i}/{len(pending)} | {s}~{e} | {nrow}行{flag}")
        # ---- DB-R3 汇总（末尾一次性打，避免刷屏时被忽略）----
        if _trunc_hard:
            print(f"    [警告汇总] {name} 有 {len(_trunc_hard)} 段触顶且**未落盘**：")
            for s, e, n, c in _trunc_hard:
                print(f"        {s}~{e}  {n}行 (上限 {c}) ⇒ 需人工缩小区间后重跑")
        if _trunc_soft:
            print(f"    [提示汇总] {name} 有 {len(_trunc_soft)} 段疑似截断（已落盘，请核对）：")
            for s, e, n in _trunc_soft:
                print(f"        {s}~{e}  {n}行")
        if n_ok:
            cp.mark_fetched(name)  # CC-FIX-7：至少一次调用成功即记拉取时间
        cp.save()
        # G1 计数口径（D10）：done = 实际成功段数（hard 截断段未落盘、不计数）。
        return {"name": name, "est": est, "done": n_ok, "fail": n_fail + len(_trunc_hard)}

    if conf["mode"] == "by_date":
        # 2026-09-17 优化: "按日并发 + 按年批量落盘"
        #
        # 优化前: 每天串行 → 网络往返; 且每天落盘一次, 对整年文件做
        #         read→concat→dedup→write。实测落盘成本随文件线性增长
        #         (moneyflow 82万行时单次 1.49s), 成为主瓶颈(网络的3.7倍),
        #         整体只有 33~37 天/min。
        # 优化后: worker 线程并发拉取(含该日 offset 分页);
        #         主线程累积到 YearBatchWriter, 累积 N 天后一次写入,
        #         把 N 次 O(文件大小) 的读改写降为 1 次。
        # 断点纪律: 批量落盘成功后才记断点(on_flushed 回调), 保证
        #         "先落盘、后记断点", 崩溃不会造成"断点说完成但没数据"。
        # ⚠ date_param 与 date_col 是两个不同的概念（2026-09-19 区分）:
        #   date_param = **API 入参名**（怎么请求）—— 多数接口是 "trade_date"，
        #                但 fund_div 用 "ann_date"、eco_cal 用 "date"
        #   date_col   = **返回字段名**（怎么分区）—— 多数是 "trade_date"，
        #                但 bc_otcqt 返回的是大写 "TRADE_DATE"
        #   混用会造成"参数被静默忽略、返回全表前N行"或"分区列不存在"。
        dp = conf.get("date_param", "trade_date")
        dc = conf.get("date_col") or "trade_date"
        paged = conf["api"] in BACKFILL_PAGED
        meta = {}  # {日期: (页数, 是否触顶)}
        meta_lock = threading.Lock()
        flush_conf = BACKFILL_FLUSH_CONF.get(conf["api"], BACKFILL_FLUSH_DEFAULT)
        # R6-Final（2026-11-08）：per-table 白名单。配了 dedup_key 的表按业务键
        # 落盘（替代 subset="*" 的全列判重，能吸收 end_date 变化导致的"伪新行"）；
        # 未配的表 subset/sort_by 与改前逐字一致。
        dedup_key = conf.get("dedup_key")
        dedup_sort = conf.get("dedup_sort")

        _flushed_seen = [0]
        rows_by_day: dict[str, int] = {}
        batch_by_day: dict[str, str | None] = {}

        def _on_date_flushed(done_keys, partial_keys):
            for _k in done_keys:
                cp.mark_done(name, _k, library=lib, key_space=ks)
            for _k in partial_keys:
                cp.mark_partial(name, _k, library=lib, key_space=ks)
            if is_registry_table(name):
                for _k in list(done_keys) + list(partial_keys):
                    _rows = rows_by_day.pop(str(_k), 0)
                    if _rows > 0:
                        record_ingest_event(
                            name,
                            str(_k),
                            int(_rows),
                            command,
                            batch_id=batch_by_day.pop(str(_k), None),
                        )
            if partial_keys:
                print(
                    f"    [partial] {name}: {len(partial_keys)} 天不完整"
                    f"（分页触顶，下次重拉）: {partial_keys[:5]}"
                )
            # CC-FIX-7：每次 flush 记一次拉取时间 + 本次落盘行数增量
            _n = writer.flushed_rows - _flushed_seen[0]
            _flushed_seen[0] = writer.flushed_rows
            cp.mark_fetched(name, rows=_n)

        writer = YearBatchWriter(
            target_dir,
            date_col=dc,
            subset=dedup_key or (conf.get("subset") or "*"),
            sort_by=dc,
            flush_days=flush_conf.get("days", 20),
            flush_rows=flush_conf.get("rows", 500_000),
            on_flushed=_on_date_flushed,
            on_error=lambda y, e: print(f"  [ERROR] 批量落盘 {y}: {str(e)[:70]}"),
        )

        # API 额外固定参数 —— 2026-09-20 修复:
        #   引擎的 freq（决定"日期粒度"：week/month）与接口的 freq 参数**语义一致**，
        #   故复用同一处配置（单一真源），避免又在两处各写一份而漏改。
        #   实证: stk_weekly_monthly / stk_week_month_adj / fut_weekly_monthly 的
        #         freq 是**必填**；漏传 → 每次调用抛"必填参数, freq" → 走常规退避
        #         重试(1/2/5/10/20s)，表现为「全返空 + 极慢(12天/min，正常170)」，
        #         不修会白烧 547×3 次请求且一条数据都拿不到。
        api_extra = {}
        if conf.get("freq") in ("week", "month"):
            api_extra["freq"] = conf["freq"]

        def fetch_fn(_pro, _lim, dt):
            if paged:
                df, pg, trunc = fetch_paged_by_date(
                    _pro,
                    conf["api"],
                    _lim,
                    dt,
                    verbose=verbose,
                    date_param=dp,
                    fields=conf.get("fields"),
                )
                with meta_lock:
                    meta[dt] = (pg, trunc)
                _cap, _cap_ok = _try_capture_raw(name, df, f"date={dt}", command)
                if not _cap_ok:
                    return None  # fail-closed：不落盘/不记断点
                if _cap is not None:
                    with meta_lock:
                        batch_by_day[str(dt)] = _cap["batch_id"]
                return df
            # 同上：wait 由 ts_call_with_retry 内部保证，勿重复
            params = {dp: dt}
            params.update(api_extra)
            # DB-R10 R10-1b：fields 仅在配置了才写入（未配 ⇒ 参数逐字段不变）
            if conf.get("fields"):
                params["fields"] = conf["fields"]
            df = ts_call_with_retry(_pro, conf["api"], _lim, params, verbose=verbose)
            _cap, _cap_ok = _try_capture_raw(name, df, f"date={dt}", command)
            if not _cap_ok:
                return None  # fail-closed：不落盘/不记断点
            if _cap is not None:
                with meta_lock:
                    batch_by_day[str(dt)] = _cap["batch_id"]
            return df

        # ⚠ EE-FUND-9A (2026-10-18): fund_daily by_date 入口过滤 market=O 场外码。
        #   根因: tushare fund_daily(trade_date=X) 返回全市场（含 .OF），
        #   by_date 路径不走 resolve_codes('fund_etf') 的 market=E 白名单过滤
        #   → 158008.OF 场外基金混入场内 fund_daily（与 158008.SZ 100% 重复）。
        #   治理: 仅对 fund_daily 表在读入结果后剔除 market=O 的 ts_code；
        #        .OF 场外基金在 fund_nav / fund_adj / fund_share 里合法存在，
        #        禁一律剔 .OF——精准治理点仅是「market=O 码不得进 fund_daily」。
        #   性能: fund_basic 进程内缓存（与 _KNOWN_GAPS_CACHE 同级别），
        #        仅首次读 1 次 parquet（~10ms），后续查 set O(1)。
        # ⚠ EE-FUND-9A 护栏（§42 G-9A2 P1 修死路径）:
        #   原实现写死 "代码/data/meta/fund_basic.parquet"（不存在）→ exists() 恒 False
        #   护栏永不启用。改用 config.META_DIR（= D:\全量数据\market_data\metadata）。
        _fund_daily_o_codes = None
        if conf["api"] == "fund_daily":
            from config import META_DIR as _META_DIR

            _p_fb = os.path.join(_META_DIR, "fund_basic.parquet")
            if os.path.exists(_p_fb):
                try:
                    _fb_df = pd.read_parquet(_p_fb, columns=["ts_code", "market"])
                    _fund_daily_o_codes = set(_fb_df[_fb_df["market"] == "O"]["ts_code"])
                    print(
                        f"  [护栏] fund_daily market=O 过滤启用，共 {len(_fund_daily_o_codes)} 只场外码"
                    )
                except Exception as exc:
                    print(
                        f"[fetch.backfill] 读 fund_basic 失败（关护栏）: "
                        f"{type(exc).__name__}: {exc}",
                        file=sys.stderr,
                    )
                    _fund_daily_o_codes = None

        struct_ct = {"n": 0}

        def on_result(dt, df, ok):
            if df is None:
                return  # 调用失败: 不落盘、不记断点, 留待续跑
            if df.empty:
                # ⛔ 2026-11-11 P3-8 A单：by_date 待跑清单已由 open_dates 过滤为交易日，
                #    "休市日"理由不成立；空返回更可能是限频/重试耗尽 ⇒ 仅**已登记空日**
                #    （或显式 empty_as_done 的乙/丙档表）才记 done，其余留待续跑。
                # ⭐ §417 F-1 / §418 F-1b：未来日、已实证 T+1 发布表的当日空算结构性空。
                _resolve_empty_date(name, dt, cp, struct_ct, kind=kind)
                cp.mark_fetched(name, rows=0)  # CC-FIX-7：成功但返空也要记
            else:
                # REQ-20261126-01（T4/T11）：通用 market_filter —— by_date 入口按
                #   「市场后缀 + 6 位码」双白名单过滤（抽自 fund_daily market=O 特例：
                #   按日横截面返回全市场，含本表不收录的场外/畸形码）。
                #   fund_share：源端单日含约 2.4 万只 .OF；另有 7 位分级子份额码
                #   （如 1500011.SZ），末尾也是 .SZ，仅按后缀过滤会漏放进表。
                #   ⇒ 后缀 ∈ market_filter 且完整码匹配 FUND_CODE_PATTERN（6 位 + 场内后缀）。
                #   ⚠ 仅当条目配置了 market_filter 才生效；未配的表行为逐字不变。
                _mkt = conf.get("market_filter")
                if _mkt and "ts_code" in df.columns:
                    _code = df["ts_code"].astype(str)
                    _suffix_ok = _code.str.split(".").str[-1].isin(_mkt)
                    _form_ok = _code.str.match(FUND_CODE_PATTERN)
                    _mask = _suffix_ok & _form_ok
                    _n_drop = int((~_mask).sum())
                    if _n_drop:
                        print(
                            f"  [过滤] {name} {dt}: market_filter={'/'.join(_mkt)}+6位码 "
                            f"剔除 {_n_drop} 行（场外/畸形码）"
                        )
                    df = df[_mask]
                # EE-FUND-9A: 过滤 market=O 场外码（仅 fund_daily 生效）
                if _fund_daily_o_codes is not None and "ts_code" in df.columns:
                    _mask = ~df["ts_code"].isin(_fund_daily_o_codes)
                    _n_before = len(df)
                    _n_filtered = _n_before - _mask.sum()
                    if _n_filtered > 0:
                        # 不要 print 太多日志：每个交易日平均只过滤 1 只左右（158008.OF 已删，常态 0）
                        # 但 filter 本身要做——防未来新双码混入
                        pass
                    df = df[_mask]
                if df.empty:
                    _resolve_empty_date(name, dt, cp, struct_ct, kind=kind)
                    cp.mark_fetched(name, rows=0)  # CC-FIX-7：过滤后为空同样记
                else:
                    # R6-Final：白名单表按业务键去重（adj 保留 end_date 最大行）
                    df = _dedup_by_key(df, dedup_key, dedup_sort)
                    # D4：paged 触顶的日期写入数据但记 partial，下次重拉
                    _partial = False
                    if paged:
                        with meta_lock:
                            _partial = bool(meta.get(dt, (0, False))[1])
                    if is_registry_table(name):
                        rows_by_day[str(dt)] = rows_by_day.get(str(dt), 0) + len(df)
                    writer.add(df, dt, partial=_partial)  # 累积; flush 成功后才记断点
            done_ct["n"] += 1

        def progress(done, tot, stat, elapsed):
            r = done / elapsed * 60 if elapsed > 0 else 0
            eta = (tot - done) / r if r > 0 else 0
            with meta_lock:
                pg_sum = sum(v[0] for v in meta.values())
            extra = f" | 页数={pg_sum}" if paged else ""
            print(
                f"    {name} {done}/{tot} | 成功={stat['ok']} 空={stat['empty']} "
                f"失败={stat['fail']} | {r:.0f}天/min | 剩余≈{eta:.0f}min{extra}"
            )

        stat = fetch_codes_parallel(
            pro,
            conf["api"],
            pending,
            limiter,
            fetch_fn=fetch_fn,
            max_workers=workers,
            on_result=on_result,
            progress=progress,
            progress_every=50,
            verbose=verbose,
        )
        writer.flush()  # 收尾: 落盘剩余缓冲
        cp.save()
        if struct_ct["n"]:
            print(
                f"    [结构性空] {name}: {struct_ct['n']} 天"
                f"（未来日 / 已实证 T+1 发表当日，记 done 不入注册表）"
            )

        with meta_lock:
            trunc_days = [d for d, v in meta.items() if v[1]]
        if trunc_days:
            print(f"    [警告] {len(trunc_days)} 天页数触顶, 可能仍不完整: {trunc_days[:5]}")
        ws = writer.stat()
        print(
            f"    [落盘] 批量写入 {ws['frames']} 次, 共 {ws['rows']:,} 行 "
            f"(对比逐天写入约 {len(pending)} 次)"
        )
        return {
            "name": name,
            "est": est,
            "done": stat["ok"],
            "fail": int(stat.get("fail") or 0) + int(getattr(writer, "write_fail", 0)),
        }

    # by_code / by_month: 复用并发框架
    if conf["mode"] == "by_month":
        code_param = conf["code_param"]
        date_key = "month" if code_param == "month" else "trade_date"

        def fetch_fn(_pro, _lim, pair):
            code, dval = pair
            params = {}
            if code is not None:
                params[code_param] = code
            if date_key == "month":
                params["month"] = dval[:6]
            else:
                params["trade_date"] = dval
            if conf.get("fields"):  # DB-R10 R10-1d：fields 透传
                params["fields"] = conf["fields"]
            return ts_call_with_retry(_pro, conf["api"], _lim, params, verbose=verbose)

        n_ok = 0
        m_fail = [0]
        _month_pending: dict[str, tuple[dict[str, int], str | None]] = {}

        def _on_flushed(keys):
            """落盘成功后才记断点 + 计数。"""
            nonlocal n_ok
            for k in keys:
                cp.mark_done(name, k, library=lib, key_space=ks)
                n_ok += 1
                _pend = _month_pending.pop(str(k), None)
                if _pend and is_registry_table(name):
                    _cnts, _bid = _pend
                    for _dk in sorted(_cnts):
                        record_ingest_event(
                            name, _dk, int(_cnts[_dk]), command, batch_id=_bid
                        )

        ensure_dir(target_dir)
        writer = SingleBatchWriter(
            path=os.path.join(target_dir, f"{conf['api']}.parquet"),
            subset=conf.get("subset"),
            sort_by=None,
            flush_frames=500,
            flush_rows=500_000,
            on_flushed=_on_flushed,
            on_error=lambda _k, e: print(f"  [ERROR] {name} 落盘失败: {str(e)[:70]}"),
        )

        def on_result_month(pair, df, ok):
            key = f"{pair[0]}|{pair[1]}"
            if not ok:
                done_ct["n"] += 1
                return  # 调用失败：不缓冲、不记断点
            if df is None or len(df) == 0:
                _on_flushed([key])  # 空结果：仍记断点（三态纪律）
            else:
                _cap, _cap_ok = _try_capture_raw(name, df, f"month={key}", command)
                if not _cap_ok:
                    m_fail[0] += 1
                    done_ct["n"] += 1
                    return  # fail-closed：不缓冲、不记断点
                _month_pending[key] = (
                    date_counts(name, df),
                    _cap["batch_id"] if _cap else None,
                )
                writer.add(df, key)
            done_ct["n"] += 1
            if done_ct["n"] % 50 == 0:
                cp.save()

        stat = fetch_codes_parallel(
            pro,
            conf["api"],
            pending,
            limiter,
            fetch_fn=fetch_fn,
            max_workers=workers,
            on_result=on_result_month,
            progress=progress,
            progress_every=50,
            verbose=verbose,
        )
        writer.flush()  # ⛔ 收尾必须 flush，否则尾部数据全丢
        if n_ok:
            cp.mark_fetched(name)  # CC-FIX-7：至少一次调用成功即记拉取时间
        cp.save()
        return {
            "name": name,
            "est": est,
            "done": stat["ok"],
            "fail": int(stat.get("fail") or 0)
            + int(getattr(writer, "write_fail", 0))
            + m_fail[0],
        }

    # DB-R10 R10-1d：by_code 的默认拉取走 fetch.base.ts_fetch（其 extra_params 支持
    #   透传 fields），而 fetch_codes_parallel 没有 extra_params 通道 ⇒ 仅在配置了
    #   fields 时替换为等价包装；**未配 fields 的表仍走原路径，参数逐字段不变**。
    _bc_fields = conf.get("fields")
    _bc_page = conf.get("page_size")
    _bc_fetch_fn = None
    if _bc_fields:

        def _bc_fetch_fn(_pro, _lim, code, _f=_bc_fields):
            df, _ok = ts_fetch(
                _pro,
                conf["api"],
                _lim,
                code,
                max_rows=conf.get("max_rows", 0),
                extra_params={"fields": _f},
                verbose=verbose,
            )
            # ⚠ 必须回 None：ts_fetch 失败时返回 (空 DataFrame, False)，
            #   而 fetch_codes_parallel 的判据是 `df is not None`（base.py L707）。
            #   若把空 df 直接 return，失败会被计成「空」→ on_result 的 `elif ok:`
            #   会 cp.mark_done ⇒ 失败的标被永久跳过且不报错
            #   （= 2026-09-21 修过的 P0「调用失败被统计成空」在 by_code+fields 上复发）。
            return None if not _ok else df
    elif _bc_page:
        # CC-FIX-4（2026-11-09）：share_float 等"单码可超单次硬顶"的接口，
        #   by_code 必须走 limit/offset 翻页，否则静默截断在 6,000 行。
        #   未配 page_size 的表仍走原路径（fetch_codes_parallel 默认 ts_fetch），
        #   参数与行为逐字不变。fields 与 page_size 互斥，fields 优先。
        def _bc_fetch_fn(_pro, _lim, code, _page=int(_bc_page), _max_pages=None):
            # RUFF-1 B008：默认值里调 conf.get 改为函数体内求值（行为等价：
            #   conf 在 run_target 内是闭包常量；调用方都不传该参数）
            if _max_pages is None:
                _max_pages = int(conf.get("max_pages", 20))
            return fetch_paged_by_code(
                _pro, conf["api"], _lim, code, page=_page, max_pages=_max_pages, verbose=verbose
            )

    stat = fetch_codes_parallel(
        pro,
        conf["api"],
        pending,
        limiter,
        fetch_fn=_bc_fetch_fn,
        max_workers=workers,
        max_rows=conf.get("max_rows", 0),
        on_result=on_result,
        progress=progress,
        progress_every=100,
        verbose=verbose,
    )
    if _batch is not None:
        _batch.flush()  # 收尾：落盘剩余缓冲（落盘后才记断点）
        bs = _batch.stat()
        print(
            f"    [批量落盘] {bs['frames']} 次写入, 共 {bs['rows']:,} 行 "
            f"(对比逐标的写入约 {len(pending)} 次)"
        )
    cp.save()
    return {
        "name": name,
        "est": est,
        "done": stat["ok"],
        "fail": int(stat.get("fail") or 0) + fail_ct["n"] + int(getattr(_batch, "write_fail", 0)),
    }


# ============================================================
# 主流程
# ============================================================
def _banner(msg):
    print("=" * 66)
    print(f"  {msg}")
    print("=" * 66)


def list_targets():
    """列出全部补数目标（接口/档位/模式/布局/完成度/每日更新）。

    与 db-clean --list / db-audit --list / db-migrate --list 保持一致：
    让"这个库有哪些数据、怎么拉的、拉没拉全"一屏可见。
    """
    import json as _json

    from config import DAILY_UPDATE_EXEMPT, DAILY_UPDATE_GROUPS
    from fetch.backfill_io import table_storage_layout

    # 每日更新组归属
    grp = {}
    for g, members in DAILY_UPDATE_GROUPS.items():
        for m in members:
            grp[m] = g

    # 断点完成度
    cp_path = os.path.join(MARKET_DATA_DIR, ".backfill_checkpoint.json")
    cp = {}
    if os.path.exists(cp_path):
        try:
            cp = _json.load(open(cp_path, encoding="utf-8"))
        except Exception as exc:
            print(
                f"[fetch.backfill] 读断点失败（按空处理）{cp_path}: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            cp = {}

    _banner("backfill 补数目标清单")
    print(f"  存储: {MARKET_DATA_DIR}")
    print(f"  目标数: {len(BACKFILL_TARGETS)}")
    print()
    print(f"  {'接口':20s} {'档':3s} {'模式':9s} {'布局':8s} {'断点':>8s} {'每日更新':10s} 说明")
    print("  " + "-" * 92)
    _done_mismatch = []

    for name, conf in sorted(
        BACKFILL_TARGETS.items(), key=lambda kv: (str(kv[1].get("tier", "Z")), kv[0])
    ):
        tier = conf.get("tier", "-")
        mode = conf.get("mode", "?")
        try:
            layout = table_storage_layout(name)
        except Exception as exc:
            print(
                f"[fetch.backfill] 布局探测失败 {name}（显示 ?）: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            layout = "?"
        done_raw = len(cp.get(name, {}).get("completed", []))
        done = done_raw
        # T13（REQ-20261126-01）：by_date 的“完成度”= completed ∩ expected。
        #   直接 len(completed) 会把域外日期（季末/快照日后/历史混键）算进来，
        #   造成 7,110 vs 6,945 的误导；交集口径才与“应有任务”可比。
        if conf.get("mode") == "by_date":
            try:
                _exp, _kind = expected_task_count(name, conf)
                if _kind == "date" and _exp is not None:
                    done = len(
                        {str(x) for x in cp.get(name, {}).get("completed", [])}
                        & {str(x) for x in _exp}
                    )
            except Exception as exc:
                print(
                    f"[fetch.backfill] 完成度交集计算失败 {name}（显示原始数）: "
                    f"{type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )
        # 每日更新归属（语义要区分"不适用"与"漏登"）
        if conf.get("tier") == "X" or conf.get("enabled") is False:
            daily = "⛔死结"
        elif name in grp:
            daily = grp[name]
        elif name in DAILY_UPDATE_EXEMPT:
            daily = "豁免"
        elif conf.get("mode") == "by_date" and conf.get("freq", "day") == "day":
            daily = "⚠漏登"  # 日频却无归宿 —— 异常（R10 会拦）
        elif conf.get("mode") == "by_date":
            daily = "周/月线"  # freq != day，机制上不属日更
        else:
            daily = "n/a"  # 非日更形态（by_code/once/paged 等），本就不适用
        desc = conf.get("desc", "")[:20]
        if done != done_raw:
            _done_mismatch.append(f"{name}({done_raw}→{done})")
        print(f"  {name:20s} {tier!s:3s} {mode:9s} {layout:8s} {done:8,d} {daily:10s} {desc}")

    print("  " + "-" * 92)
    _note = "  注: by_date 完成度 = completed ∩ expected（expected 按体检快照日 20261113）"
    if _done_mismatch:
        _show = ", ".join(_done_mismatch[:8]) + (
            f" ...等 {len(_done_mismatch)} 张" if len(_done_mismatch) > 8 else ""
        )
        _note += f"；已剔除域外日期: {_show}"
    print(_note)
    print("  每日更新组: " + " / ".join(f"{g}={len(m)}" for g, m in DAILY_UPDATE_GROUPS.items()))
    print(f"  豁免清单: {len(DAILY_UPDATE_EXEMPT)} 项（已在 config 注明原因）")
    print("\n  提示: 断点数为 0 但不代表未拉 —— once/single 类可能已完成（见 db-audit）")
    print("        数据新鲜度与缺口请用: python main.py freshness / db-audit --section gap")


def run_backfill(
    tiers=("A", "B"),
    only=None,
    dry_run=False,
    workers=None,
    verbose=False,
    parallel_targets=None,
    limit=None,
    force=False,
    codes_file=None,
    force_listed=False,
):
    if workers is None:
        workers = FETCH_MAX_WORKERS
    if parallel_targets is None:
        parallel_targets = BACKFILL_PARALLEL_TARGETS

    # ── O-8 硬约束：force_listed 必须带 codes-file ──
    if force_listed and not codes_file:
        print(
            "  [FATAL] --force-listed 必须与 --codes-file 联用（否则会把全库 2,963 只计入 pending）"
        )
        sys.exit(2)

    # ── codes-file 模式前置处理 ──
    listed_codes = None
    codes_sha = None
    if codes_file:
        listed_codes = _load_codes_file(codes_file)
        if listed_codes is None:
            sys.exit(2)  # 格式非法 fail-closed
        import hashlib

        with open(codes_file, "rb") as f:
            codes_sha = hashlib.sha1(f.read()).hexdigest()[:8]
        print(f"  [codes-file] sha1={codes_sha} | force_listed={force_listed}")

    _banner("通用补数 — backfill")
    print(f"  时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(
        f"  并发: 每接口 {workers} 线程 | 同时跑 {parallel_targets} 个接口 "
        f"→ 总线程 ≈ {workers * max(parallel_targets, 1)}"
    )
    print("  限频: 按接口独立(实测按接口计, 多接口可叠加)")
    print(f"  存储: {os.path.abspath(BACKFILL_DIR_ROOT)}")
    print(f"  模式: {'DRY-RUN (只估算, 不发请求)' if dry_run else '正式拉取'}")
    if force:
        print(
            "  ⚠ --force: 忽略断点与「库内已有标的」，全部重拉"
            "（用于修复「断点说完成但数据不完整」的历史遗留）"
        )
    if force_listed:
        print(
            "  ⚠ --force-listed: codes-file 清单内代码即使库内已有也计入待跑"
            "（B 类缺口补数专用，不影响断点）"
        )

    # 选中目标
    sel = []
    for name, conf in BACKFILL_TARGETS.items():
        if only and name not in only:
            continue
        if conf.get("tier") == "X" or conf.get("enabled") is False:
            if not only:
                continue
        if not only and conf.get("tier") and conf["tier"] not in tiers:
            continue
        sel.append((name, conf))

    if not sel:
        print("\n  没有匹配的目标")
        return {"fail": 0, "targets": 0, "failed": [], "dry_run": dry_run}

    # C5: codes-file 只允许 by_code 目标（或 allow_codes_file=True 特例，如 fund_adj）
    if listed_codes is not None:
        bad = [n for n, c in sel if c.get("mode") != "by_code" and not c.get("allow_codes_file")]
        if bad:
            print(f"  [FATAL] --codes-file 仅支持 by_code 目标，以下不兼容: {bad}")
            sys.exit(2)

    total_est = 0
    print(f"\n[选中目标] {len(sel)} 个")
    for name, conf in sel:
        print(f"  {name:20s} {conf.get('desc', ''):24s} tier={conf.get('tier', '-')}")

    # 断点：codes-file 用独立断点（不污染主 checkpoint）
    cp_filename = CODES_CHECKPOINT_FILE if listed_codes is not None else ".backfill_checkpoint.json"

    if dry_run:
        print(f"\n{'-' * 66}\n  请求数估算（打印 pending，非 tasks）\n{'-' * 66}")
        rows = []
        # dry-run 零网络：不传 pro，仅计算 pending
        cp = Checkpoint(MARKET_DATA_DIR, filename=cp_filename)
        for name, conf in sel:
            try:
                tasks, kind = build_tasks(name, conf, dry_run=True)
                if kind == "need_meta":
                    print(f"  {name:20s} 跳过(需先拉前置基础表)")
                    continue
                # codes-file 替代 resolve_codes
                if listed_codes is not None:
                    tasks = list(listed_codes)
                    kind = "code"
                pending, skipped = _compute_pending(
                    name,
                    conf,
                    tasks,
                    kind,
                    cp,
                    dry_run=True,
                    force_listed=force_listed,
                    ignore_checkpoint=force,
                )
                est = estimate_requests(pending, conf)
            except Exception as e:
                print(f"  {name:20s} [估算失败] {type(e).__name__}: {str(e)[:60]}")
                continue
            rate = API_RATE_LIMIT.get(conf["api"], API_RATE_LIMIT_DEFAULT)
            total_est += est
            eta_min = est / rate if rate > 0 else 0.0
            rows.append((name, len(tasks), len(pending), est, rate, eta_min))
            print(
                f"  {name:20s} 任务={len(tasks):6d} 待跑={len(pending):6d} "
                f"跳过={skipped:6d} 请求≈{est:6d} "
                f"限频={rate:g}/min 耗时≈{eta_min:6.1f}min"
            )
        serial_min = sum(r[5] for r in rows)
        par = max(parallel_targets, 1)
        print(f"\n  合计: 请求≈{total_est} 次 | 接口数={len(rows)}")
        print(f"  串行等效耗时 ≈ {serial_min:.0f} 分钟 ({serial_min / 60:.1f} 小时)")
        print(
            f"  按 {par} 接口并行 ≈ {serial_min / par:.0f} 分钟 "
            f"({serial_min / par / 60:.1f} 小时) — 上限受最慢接口 "
            f"{max((r[5] for r in rows), default=0):.0f} 分钟约束"
        )
        return {"fail": 0, "targets": len(sel), "failed": [], "dry_run": True}

    # ── 跨进程互斥（2026-11-16 P0 后加）──
    # 断点写是 cp.save() 全量覆盖，数据写是 merge_append 全文件读改写，
    # 两者都无跨进程保护（现有 threading.Lock 仅进程内有效）。双开时后写者
    # 读到旧文件 ⇒ 前者整批数据被静默覆盖，而断点两边各记 ⇒ 键数翻倍、
    # dry-run 报「待跑=0」假绿。详见 fetch/base.py:FileLock 的实证记录。
    _lock = FileLock(os.path.join(MARKET_DATA_DIR, ".backfill.lock"), timeout=0)
    try:
        _lock.acquire()
    except LockTimeout:
        # D3：FileLock 统一为超时抛 LockTimeout；整批互斥保持「立即失败」，
        # 提示人工确认（不自动删残锁）。
        print(
            f"[backfill] ⛔ 已有实例在跑（锁文件 {_lock.path}）；"
            f"确认无进程后手动删除该文件再试（删前先看 tasklist 有无 python）",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
    with _lock:
        pro = get_pro()
        print("\n[OK] Tushare Pro API 已连接")
        cp = Checkpoint(MARKET_DATA_DIR, filename=cp_filename)

        results = []
        failed_targets = []
        t_all = time.time()
        try:
            if parallel_targets and parallel_targets > 1:
                # 多接口并行: 每个 target 一个外层线程, target 内部再开 workers 个线程
                from concurrent.futures import ThreadPoolExecutor, as_completed

                print(
                    f"\n[并行模式] {parallel_targets} 个接口同时拉取"
                    + (f" | 每接口限量 {limit}" if limit else "")
                    + "\n"
                )
                with ThreadPoolExecutor(max_workers=parallel_targets) as ex:
                    futs = {
                        ex.submit(
                            run_target,
                            pro,
                            n,
                            c,
                            cp,
                            workers,
                            False,
                            verbose,
                            limit,
                            None,
                            force,
                            listed_codes,
                            force_listed,
                        ): n
                        for n, c in sel
                    }
                    for fut in as_completed(futs):
                        n = futs[fut]
                        try:
                            r = fut.result()
                            if r:
                                results.append(r)
                        except Exception as e:
                            failed_targets.append(n)
                            print(f"  [ERROR] {n}: {str(e)[:120]}")
            else:
                for name, conf in sel:
                    try:
                        r = run_target(
                            pro,
                            name,
                            conf,
                            cp,
                            workers,
                            dry_run=False,
                            verbose=verbose,
                            limit=limit,
                            ignore_checkpoint=force,
                            listed_codes=listed_codes,
                            force_listed=force_listed,
                        )
                        if r:
                            results.append(r)
                    except KeyboardInterrupt:
                        raise
                    except Exception as e:
                        failed_targets.append(name)
                        print(f"  [ERROR] {name}: {str(e)[:120]}")
        except KeyboardInterrupt:
            print("\n  [中断] 已保存断点, 下次可续跑")
        finally:
            cp.save()

    _banner("补数完成 — 汇总")
    print(f"  总耗时: {(time.time() - t_all) / 60:.1f} 分钟")
    for r in sorted(results, key=lambda x: x["name"]):
        print(f"  {r['name']:20s} 完成={r['done']}")
    print(f"  断点文件: {cp.path}")
    print("\n  提示: 重跑本命令会自动跳过已完成部分")

    # ── 库版本（08 §13.5："补数与回补同样写"；EE-D11-1 动作 A）──
    #   只在确有完成项时记（幂等重跑全跳过 ⇒ 无变更 ⇒ 不记）；best-effort。
    if not dry_run and any((r or {}).get("done") for r in results):
        try:
            from common.db_version import record as _dbv

            _dbv([r["name"] for r in results if (r or {}).get("done")], note="补数/回补")
        except Exception as e:
            print(f"  [WARN] db_version 记录失败（不影响主流程）: {str(e)[:80]}")

    # D4/R1：失败数 = 逃出 run_target 的异常 + 各 target 内部回报的 fail
    # （取数失败/落盘失败/截断 partial），CLI `_failed_count` 读 `fail`。
    inner_fail = sum(int((r or {}).get("fail") or 0) for r in results)
    total_fail = len(failed_targets) + inner_fail
    if total_fail:
        print(
            f"  [ERROR] 失败数 {total_fail}"
            f"（接口异常 {len(failed_targets)} + 内部失败 {inner_fail}）"
            f"；异常接口: {', '.join(sorted(failed_targets)) or '无'}",
            file=sys.stderr,
        )
    return {
        "fail": total_fail,
        "targets": len(sel),
        "failed": sorted(failed_targets),
        "dry_run": False,
        "done": sum(int((r or {}).get("done") or 0) for r in results),
    }


def main():
    p = argparse.ArgumentParser(description="通用补数引擎")
    p.add_argument("--tier", default="A,B", help="分档, 逗号分隔 (默认 A,B)")
    p.add_argument("--only", default=None, help="只跑指定接口, 逗号分隔")
    p.add_argument("--dry-run", action="store_true", help="只估算请求数, 不发请求")
    p.add_argument("--workers", type=int, default=None, help="每接口并发线程数 (默认4)")
    p.add_argument(
        "--parallel-targets",
        type=int,
        default=None,
        help=f"同时跑几个接口 (默认{BACKFILL_PARALLEL_TARGETS})",
    )
    p.add_argument("--verbose", action="store_true", help="打印重试日志")
    p.add_argument(
        "--limit", type=int, default=None, help="每个接口最多跑 N 个任务 (用于微量验证/分批拉取)"
    )
    p.add_argument("--list", action="store_true", help="列出目标清单后退出")
    p.add_argument(
        "--force",
        action="store_true",
        help="忽略断点与'库内已有标的'，全部重拉（修复'断点说完成但数据不完整'）",
    )
    p.add_argument(
        "--codes-file",
        default=None,
        help="代码清单文件（UTF-8，一行一个 ts_code，# 注释）。"
        "替代 resolve_codes，绕过 fund_etf 白名单；仅允许 by_code 目标",
    )
    p.add_argument(
        "--force-listed",
        action="store_true",
        help="与 --codes-file 联用：清单内代码即使库内已有也计入待跑",
    )
    args = p.parse_args()

    if args.list:
        print(f"{'接口':22s} {'说明':26s} {'模式':10s} {'tier':4s}")
        for n, c in BACKFILL_TARGETS.items():
            en = "" if c.get("enabled", True) else " [关闭]"
            print(f"{n:22s} {c.get('desc', ''):26s} {c['mode']:10s} {c.get('tier', '-'):4s}{en}")
        return

    tiers = tuple(t.strip() for t in args.tier.split(",") if t.strip())
    only = tuple(x.strip() for x in args.only.split(",")) if args.only else None
    result = run_backfill(
        tiers=tiers,
        only=only,
        dry_run=args.dry_run,
        workers=args.workers,
        verbose=args.verbose,
        parallel_targets=args.parallel_targets,
        limit=args.limit,
        force=args.force,
        codes_file=args.codes_file,
        force_listed=args.force_listed,
    )
    return 1 if int((result or {}).get("fail") or 0) > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
