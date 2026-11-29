# -*- coding: utf-8 -*-
"""
fetch/fund_nav_update.py — 基金净值增量更新 (fund_nav)
======================================================
按 nav_date 回溯拉取最近 N 个交易日的全市场基金净值
（场外 .OF + 场内 ETF/LOF），写入 fund_nav/{YYYY}.parquet（按年分区）。

设计原理:
  - fund_nav 的日期列是 nav_date，按年分区，行级主键 (ts_code, nav_date)
  - 「首次收录」判定：fund_nav 已迁为按年分区，无法再用
    "{ts_code}.parquet 是否存在" 判断，改为查库内近两年出现的代码集合
  - 基金净值 T 日约 20:00 后才陆续公布（QDII/货基更晚），
    17:30 主流程运行时当日净值尚未齐全，因此每次回溯拉取
    最近 N 个交易日，自动补上延迟公布与漏拉的数据（不丢数）
  - tushare fund_nav 单次返回上限 5000 行，全市场一天
    15000+ 条，需 limit/offset 分页

用法:
  python -m fetch.fund_nav_update                 # 回溯最近5个交易日
  python -m fetch.fund_nav_update --days 10       # 回溯10个交易日
  python -m fetch.fund_nav_update --dry-run       # 空跑，只统计不写入
"""

import argparse
import os
import sys
import time
from datetime import datetime

import pandas as pd

from common import reader
from common.calendar import recent_trade_dates
from common.parquet_store import list_parquet_files, upsert_by_year
from config import (
    FUND_NAV_DIR,
    FUND_NAV_LOOKBACK_DAYS,
    FUND_NAV_PAGE_SIZE,
    FUND_NAV_PUBLISH_CUTOFF,
    INTRADAY_RATE_INTERVAL,
    META_DIR,
)
from fetch.base import (
    RateLimiter,
    ensure_dir,
    get_pro,
    ts_call_with_retry,
    ts_fetch,
)

# D4：单日分页上限（全市场 1.5 万+ 条 / 5000 一页，正常 4 页左右；
# 触顶说明数据量异常或接口忽略 offset，必须 partial 重拉而非记完成）。
FUND_NAV_MAX_PAGES = 20


def _known_codes(recent_years=2):
    """库内近 N 年出现过的基金代码（轻量：只读最近几个年份文件的 ts_code 列）。

    用途: 判断"首次收录"。历史实现靠判断 {ts_code}.parquet 是否存在，
    全库改为按年分区后该判据不再成立。用"近两年文件里是否出现过"近似，
    对判断新收录已足够（新入库的基金必不在近两年文件中）。
    """
    files = sorted(list_parquet_files(FUND_NAV_DIR))[-recent_years:]
    codes = set()
    for f in files:
        try:
            s = pd.read_parquet(os.path.join(FUND_NAV_DIR, f), columns=["ts_code"])["ts_code"]
            codes.update(s.dropna().unique().tolist())
        except Exception:
            pass
    return codes


# ============================================================
# 交易日历
# ============================================================


def get_recent_trade_dates(n, end_date=None):
    """
    从本地 trade_cal 取最近 n 个交易日 (升序)。

    注意: trade_cal 覆盖到 2030 年，含未来交易日，
    必须以"今天"为上限，否则会取到未来日期。

    实现已统一至 common.calendar.recent_trade_dates。
    """
    return recent_trade_dates(n, end_date=end_date)


# ============================================================
# 分页拉取
# ============================================================


def fetch_nav_by_date(pro, limiter, nav_date, page_size=FUND_NAV_PAGE_SIZE, max_pages=20):
    """按 nav_date 分页拉取全市场净值（单次上限 5000 行）。

    返回 ``(df, pages, truncated, first_ok)``：
      - `df is None`：**首页调用失败**（限频/网络/无权限）；
      - `df` 为空 DataFrame：调用成功但源端无数据；
      - `truncated=True`：达到 `max_pages` 仍满页 ⇒ 该日不完整，调用方
        不得记完成（D4：截断 → partial/failed，下次重拉）。

    `first_ok` 用于区分「首页失败」与「成功但空」，避免把两者都当无数据。
    """
    chunks = []
    offset = 0
    pages = 0
    first_ok = False
    while pages < max(int(max_pages), 1):
        params = {"nav_date": nav_date, "limit": page_size, "offset": offset}
        df = ts_call_with_retry(pro, "fund_nav", limiter, params)
        pages += 1
        if pages == 1:
            first_ok = df is not None
        if df is None or df.empty:
            break
        chunks.append(df)
        if len(df) < page_size:
            break
        offset += page_size

    truncated = bool(chunks) and pages >= max(int(max_pages), 1) and len(chunks[-1]) >= page_size
    if not chunks:
        return (pd.DataFrame() if first_ok else None), pages, False, first_ok
    return (pd.concat(chunks, ignore_index=True), pages, truncated, True)


def fetch_nav_full_history(pro, limiter, ts_code, max_rows=FUND_NAV_PAGE_SIZE):
    """
    按 ts_code 拉取单只基金的全历史净值（含 5000 行截断续拉）。
    用于首次收录某只基金时补全历史，避免只留下窗口内的几天数据。
    """
    df, ok = ts_fetch(pro, "fund_nav", limiter, ts_code, max_rows=max_rows)
    if not ok or df is None or df.empty:
        return pd.DataFrame()
    return df


def load_of_scope():
    """
    加载允许收录的场外基金代码集合。

    收录口径（固定规则）:
      - 场外 .OF: 仅 股票型 + 混合型（与既有分析口径一致）
      - 场内 .SH/.SZ/.BJ: 全部收录（ETF/LOF 净值，可用于折溢价）

    返回:
        set of ts_code（仅含允许的场外代码；场内不在此集合限制范围内）
        若元数据缺失则返回 None（表示不做过滤）
    """
    fb_path = os.path.join(META_DIR, "fund_basic.parquet")
    if not os.path.exists(fb_path):
        print("  [WARN] fund_basic.parquet 不存在，跳过口径过滤")
        return None
    fb = pd.read_parquet(fb_path, columns=["ts_code", "fund_type"])
    fb = fb.drop_duplicates(subset="ts_code")
    is_of = fb["ts_code"].str.endswith(".OF")
    ok = is_of & fb["fund_type"].isin(["股票型", "混合型"])
    return set(fb.loc[ok, "ts_code"])


def _in_scope(ts_code, allowed_of):
    """判断代码是否在收录口径内（场内全部；场外需在 allowed_of 中）"""
    if not ts_code.endswith(".OF"):
        return True
    if allowed_of is None:
        return True
    return ts_code in allowed_of


# ============================================================
# 最新日「待发布」判定（R2303）
# ============================================================
_CUTOFF_WARNED = False


def _now():
    """当前时间（模块级，供测试 monkeypatch）。"""
    return datetime.now()


def _is_pending_latest(d, first_ok, is_latest, now=None):
    """最新交易日的空返回是否属于「源端尚未发布」（pending）。

    判据（四重限定，缺一不可）：
      - 仅回溯窗口**最后一日**：历史日空返回一律计失败（次日自然升级）；
      - `first_ok=True`：首页调用失败必须计失败，不能被 pending 吞掉；
      - 该日 == 今天：`--date` 指定历史日时不适用；
      - 当前时刻早于 `FUND_NAV_PUBLISH_CUTOFF`（默认 20:30）。

    配置解析失败 ⇒ 打印一次告警并返回 False（退化为「永不 pending」）。
    """
    global _CUTOFF_WARNED
    if not is_latest or not first_ok:
        return False
    now = now or _now()
    if str(d) != now.strftime("%Y%m%d"):
        return False
    try:
        cutoff = datetime.strptime(str(FUND_NAV_PUBLISH_CUTOFF), "%H:%M")
    except (TypeError, ValueError):
        if not _CUTOFF_WARNED:
            _CUTOFF_WARNED = True
            print(
                f"  [WARN] FUND_NAV_PUBLISH_CUTOFF={FUND_NAV_PUBLISH_CUTOFF!r} "
                f"无法解析为 HH:MM → pending 判定已禁用（最新日空返回按失败处理）"
            )
        return False
    return (now.hour * 60 + now.minute) < (cutoff.hour * 60 + cutoff.minute)


# ============================================================
# 主流程
# ============================================================


def run_fund_nav_update(dry_run=False, lookback_days=None, end_date=None):
    """
    fund_nav 增量更新主流程。

    参数:
        dry_run: 空跑模式，只拉取统计不写入
        lookback_days: 回溯交易日数 (默认 config.FUND_NAV_LOOKBACK_DAYS)
        end_date: 回溯截止日 YYYYMMDD (默认: 最新)

    返回:
        dict：`{"fail", "ok", "failed_days", "partial_days", "pending_days",
        "day_status", "rows", "partitions", "dry_run"}`；`fail>0` 由 CLI 转
        rc=1（D4/F1）。`failed_days` = 交易日 None/空返回；`partial_days` =
        分页触顶；`pending_days` = 最新交易日空返回且当前时刻早于发布阈值
        （源端尚未发布，不计 fail，下次运行自动重拉）。
    """
    if lookback_days is None:
        lookback_days = FUND_NAV_LOOKBACK_DAYS

    print("=" * 60)
    print("  基金净值增量更新 (fund_nav)")
    print(f"  时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"  存储: {os.path.abspath(FUND_NAV_DIR)}")
    if dry_run:
        print("  模式: DRY-RUN (只统计不写入)")
    print("=" * 60)

    ensure_dir(FUND_NAV_DIR)

    dates = get_recent_trade_dates(lookback_days, end_date)
    if not dates:
        print("  [ERROR] 未取到交易日，请检查 metadata/trade_cal.parquet")
        return {
            "fail": 1,
            "ok": 0,
            "failed_days": [],
            "partial_days": [],
            "pending_days": [],
            "day_status": {},
            "rows": 0,
            "partitions": 0,
            "dry_run": dry_run,
            "error": "no_trade_dates",
        }
    print(f"  回溯窗口: 最近 {len(dates)} 个交易日 ({dates[0]} ~ {dates[-1]})")

    pro = get_pro()
    limiter = RateLimiter(
        rate_per_min=int(60.0 / INTRADAY_RATE_INTERVAL),
        daily_limit=90000,
    )

    # ---- 拉取回溯窗口内所有净值（D4：逐日状态 + max_pages）----
    chunks = []
    day_status = {}
    failed_days, partial_days, pending_days = [], [], []
    for i, d in enumerate(dates):
        df, pages, truncated, first_ok = fetch_nav_by_date(
            pro, limiter, d, max_pages=FUND_NAV_MAX_PAGES
        )
        if df is None or df.empty:
            # R2303：最新交易日 + 首页成功 + 空 + 未到发布阈值 ⇒ pending，
            # 不计失败；其余空返回一律 failed（历史日次日会自动升级）。
            if _is_pending_latest(d, first_ok, i == len(dates) - 1):
                day_status[d] = "pending"
                pending_days.append(d)
                print(
                    f"  [{i + 1}/{len(dates)}] {d}: pending"
                    f"（源端未发布，阈值 {FUND_NAV_PUBLISH_CUTOFF}）"
                )
                continue
            reason = "调用失败" if not first_ok else "空返回"
            day_status[d] = "failed"
            failed_days.append(d)
            print(f"  [{i + 1}/{len(dates)}] {d}: failed（{reason}，pages={pages}）")
            continue
        if truncated:
            day_status[d] = "partial"
            partial_days.append(d)
            print(
                f"  [{i + 1}/{len(dates)}] {d}: {len(df)}行 "
                f"（⚠ 分页触顶 max_pages={FUND_NAV_MAX_PAGES}，下次重拉）"
            )
        else:
            day_status[d] = "ok"
            codes = df["ts_code"].fillna("")
            n_of = int(codes.str.endswith(".OF").sum())
            print(
                f"  [{i + 1}/{len(dates)}] {d}: {len(df)}行 "
                f"(场外{n_of} / 场内{len(df) - n_of}，pages={pages})"
            )
        chunks.append(df)

    if not chunks:
        print("\n  [WARN] 回溯窗口内未拉取到任何净值数据")
        fail = len(failed_days) + len(partial_days)
        return {
            "fail": fail,
            "ok": len(dates) - len(failed_days) - len(partial_days) - len(pending_days),
            "failed_days": failed_days,
            "partial_days": partial_days,
            "pending_days": pending_days,
            "day_status": day_status,
            "rows": 0,
            "partitions": 0,
            "dry_run": dry_run,
        }

    alldf = pd.concat(chunks, ignore_index=True)
    alldf = alldf.drop_duplicates(subset=["ts_code", "nav_date"], keep="last")

    # 口径过滤: 场外仅股票型+混合型, 场内全部
    allowed_of = load_of_scope()
    if allowed_of is not None:
        before = len(alldf)
        mask = (~alldf["ts_code"].str.endswith(".OF")) | alldf["ts_code"].isin(allowed_of)
        alldf = alldf[mask]
        dropped = before - len(alldf)
        if dropped:
            n_of = int(alldf["ts_code"].str.endswith(".OF").sum())
            print(
                f"  口径过滤: 剔除 {dropped} 行 (场外非股票型/混合型) | 保留 场外{n_of} / 场内{len(alldf) - n_of}"
            )

    n_codes = alldf["ts_code"].nunique()
    print(f"\n  合计: {len(alldf)}行 | {n_codes}只基金")
    print(f"  请求统计: {limiter.status_str()}")

    if dry_run:
        print("\n  [DRY-RUN] 跳过写入")
        return {
            "fail": len(failed_days) + len(partial_days),
            "ok": len(dates) - len(failed_days) - len(partial_days) - len(pending_days),
            "failed_days": failed_days,
            "partial_days": partial_days,
            "pending_days": pending_days,
            "day_status": day_status,
            "rows": 0,
            "partitions": 0,
            "dry_run": True,
        }

    # ---- 落盘：按年分区写入 ----
    # fund_nav 已迁移为 by_year 布局，不能再按 ts_code 拆文件
    # （旧写法会在年度目录里生成数万个小文件，并把布局探测打回 by_code）。
    print("\n  写入 fund_nav/ (按年分区) ...")
    t0 = time.time()

    # 首次收录的基金：补拉全历史，避免只留窗口内几天
    known = _known_codes()
    new_codes = sorted(set(alldf["ts_code"].unique()) - known)
    if new_codes:
        print(f"  首次收录 {len(new_codes)} 只，补拉全历史...")
        hist_frames = []
        for i, code in enumerate(new_codes):
            if (i + 1) % 200 == 0:
                print(f"    [{i + 1}/{len(new_codes)}] 已补 {len(hist_frames)} 只")
            hist = fetch_nav_full_history(pro, limiter, code)
            if hist is not None and not hist.empty:
                hist_frames.append(hist)
        if hist_frames:
            alldf = pd.concat([alldf, *hist_frames], ignore_index=True)
            alldf = alldf.drop_duplicates(subset=["ts_code", "nav_date"], keep="last")

    stat = upsert_by_year(
        alldf,
        FUND_NAV_DIR,
        date_col="nav_date",
        subset=["ts_code", "nav_date"],
        sort_by="nav_date",
        on_error=lambda y, e: print(f"    [ERROR] 分区 {y}: {e}"),
    )
    elapsed = time.time() - t0
    new_rows = stat["added"]
    updated = stat["partitions"]
    new_files = len(new_codes)
    part_fail = stat["fail"]
    fail = len(failed_days) + len(partial_days) + part_fail
    print(f"\n{'=' * 60}")
    print("  基金净值更新完成 — 统计报告")
    print(f"{'=' * 60}")
    print(f"  回溯窗口:       {dates[0]} ~ {dates[-1]} ({len(dates)}个交易日)")
    print(f"  拉取数据:       {len(alldf)}行 / {n_codes}只")
    print(f"  写入年份分区:   {updated} 个 (首次收录 {new_files} 只)")
    print(
        f"  失败日:         {len(failed_days) + len(partial_days)}"
        f"（失败={len(failed_days)} 截断={len(partial_days)}）"
    )
    if failed_days:
        print(f"    失败日: {failed_days[:5]}")
    if partial_days:
        print(f"    截断日: {partial_days[:5]}")
    print(f"  待发布日:       {len(pending_days)}（源端未发布，不计失败）")
    if pending_days:
        print(f"    待发布日: {pending_days[:5]}")
    print(f"  失败分区:       {part_fail}")
    print(f"  新增行数:       {new_rows}")
    print(f"  总请求:         {limiter.total_requests}")
    print(f"  耗时:           {elapsed:.1f}s")
    print(f"{'=' * 60}")

    return {
        "fail": fail,
        "ok": len(dates) - len(failed_days) - len(partial_days) - len(pending_days),
        "failed_days": failed_days,
        "partial_days": partial_days,
        "pending_days": pending_days,
        "day_status": day_status,
        "rows": new_rows,
        "partitions": updated,
        "partition_fail": part_fail,
        "new_codes": new_files,
        "dry_run": False,
    }


# ============================================================
# 历史回补 (repair)
# ============================================================


def repair_incomplete(threshold=5, dry_run=False, limit=None):
    """
    扫描 fund_nav 目录，对行数 <= threshold 的文件按 ts_code 补拉全历史。

    用途: 修复首次收录时只写入窗口数据、造成历史缺失的文件。

    参数:
        threshold: 行数阈值，<= 该值的文件视为不完整
        dry_run: 空跑模式
        limit: 限制本次处理数量 (调试用)

    返回:
        dict：`{"fail", "fixed", "rows", "targets", "dry_run"}`；`fail>0`
        由 CLI 转 rc=1（D4/F1）。
    """
    print("=" * 60)
    print("  基金净值历史回补 (repair)")
    print(f"  时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"  阈值: 行数 <= {threshold}")
    if dry_run:
        print("  模式: DRY-RUN (只统计不写入)")
    print("=" * 60)

    ensure_dir(FUND_NAV_DIR)
    # 按年分区后无"文件"概念，改为统计库内每只基金的行数（按年文件累加）
    counts = {}
    for _year, path in reader.iter_year_files("fund_nav"):
        try:
            s = pd.read_parquet(path, columns=["ts_code"])["ts_code"]
            for code, n in s.value_counts().items():
                counts[code] = counts.get(code, 0) + int(n)
        except Exception as exc:
            print(
                f"[fetch.fund_nav_update] 读分片失败 {path}: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            continue
    print(f"  扫描完成: 库内 {len(counts)} 只基金")

    allowed_of = load_of_scope()
    targets = sorted(c for c, n in counts.items() if n <= threshold and _in_scope(c, allowed_of))

    print(f"  待回补: {len(targets)} 只")
    if not targets:
        print("  无需回补")
        return {"fail": 0, "fixed": 0, "rows": 0, "targets": 0, "dry_run": dry_run}

    if limit:
        targets = targets[:limit]
        print(f"  限制本次处理: {len(targets)} 只")

    if dry_run:
        print(f"  [DRY-RUN] 预计请求 {len(targets)} 次")
        return {"fail": 0, "fixed": 0, "rows": 0, "targets": len(targets), "dry_run": True}

    pro = get_pro()
    limiter = RateLimiter(
        rate_per_min=int(60.0 / INTRADAY_RATE_INTERVAL),
        daily_limit=90000,
    )

    t0 = time.time()
    fixed = 0
    fail = 0
    added = 0
    for i, ts_code in enumerate(targets):
        if (i + 1) % 200 == 0 or i == 0:
            print(
                f"    [{i + 1}/{len(targets)}] 已回补={fixed} 新增行={added} | {time.time() - t0:.0f}s"
            )

        hist = fetch_nav_full_history(pro, limiter, ts_code)
        if hist is None or hist.empty:
            fail += 1
            continue

        try:
            stat = upsert_by_year(
                hist,
                FUND_NAV_DIR,
                date_col="nav_date",
                subset=["ts_code", "nav_date"],
                sort_by="nav_date",
                on_error=lambda y, e: print(f"    [ERROR] {y}: {e}"),
            )
            # D4/R2：分区写失败必须计入 fail（成功分区照常计 added/fixed）
            fail += int(stat.get("fail") or 0)
            if stat["added"] > 0:
                added += stat["added"]
                fixed += 1
        except Exception as e:
            print(f"    [ERROR] {ts_code}: {e}")
            fail += 1

    elapsed = time.time() - t0
    print(f"\n{'=' * 60}")
    print("  历史回补完成 — 统计报告")
    print(f"{'=' * 60}")
    print(f"  修复文件:   {fixed}")
    print(f"  失败:       {fail}")
    print(f"  新增历史行: {added}")
    print(f"  总请求:     {limiter.total_requests}")
    print(f"  耗时:       {elapsed / 60:.1f}min")
    print(f"{'=' * 60}")

    return {"fail": fail, "fixed": fixed, "rows": added, "targets": len(targets), "dry_run": False}


# ============================================================
# CLI入口
# ============================================================


def main():
    parser = argparse.ArgumentParser(description="基金净值增量更新 (回溯最近N个交易日，自动补漏)")
    parser.add_argument("--days", type=int, default=None, help="回溯交易日数 (默认5)")
    parser.add_argument("--date", default=None, help="回溯截止日 YYYYMMDD (默认最新)")
    parser.add_argument("--dry-run", action="store_true", help="空跑模式，只统计不写入")
    parser.add_argument(
        "--repair", action="store_true", help="历史回补模式: 对行数过少的文件按代码补拉全历史"
    )
    parser.add_argument("--repair-threshold", type=int, default=5, help="回补阈值(行数)，默认5")
    parser.add_argument("--limit", type=int, default=None, help="限制处理数量 (调试/分批用)")
    args = parser.parse_args()

    if args.repair:
        result = repair_incomplete(
            threshold=args.repair_threshold,
            dry_run=args.dry_run,
            limit=args.limit,
        )
    else:
        result = run_fund_nav_update(
            dry_run=args.dry_run,
            lookback_days=args.days,
            end_date=args.date.replace("-", "") if args.date else None,
        )
    return 1 if int((result or {}).get("fail") or 0) > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
