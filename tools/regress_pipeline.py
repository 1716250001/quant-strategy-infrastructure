# -*- coding: utf-8 -*-
"""
tools/regress_pipeline.py — 回归测试（改造不破坏既有流水线）
==============================================================
盘后流水线固定三步（fetch → fix_and_resonance → gen_split_v3_reports）已于
2026-09-24/25 归档，相应死命令入口随 2026-09-30 P1-1 删除；R5 改为验证归档件
在位于收编后的活入口（leverage / etf-flow）。
日常更新链路: gap-update / intraday-update / fund-nav / redtide-supply / download-cb

测试项（全部只读或 dry-run, 不改数据、不消耗额度）:
  R1 CLI 注册完整 (main.py 各子命令 --help)
  R2 每日增量引擎的缺口计算 (fetch.daily_update)
  R3 限频器按接口生效
  R4 fund_nav / redtide_supply 模块可导入
  R5 盘后三步关键模块可导入
  R6 限频行为核对
  R7 废弃引擎守卫 (旧模块必须硬拦, 不得静默跑错)
  R8 全库布局一致性 (不应再有 by_code 表, 除刻意的 stock_company; 不应有混合布局)
  R9 存储布局期望 与 写入器守卫
  R10 每日更新清单完整性 (BACKFILL_TARGETS ↔ DAILY_UPDATE_GROUPS)
  R11 配置完整性 (条目数/关键常量/判重主键/组结构/键名有效性/正反向覆盖)
  R12 缺口分析口径一致性 (任务计算必须单一真源)
  R13 by_code 截断防护 (服务端上限可能 < 配置值)
  R14 联查层契约 (alt ↔ 主库: 告警/方向/列名/日期列)
  R15 权限漏网监控 (无权限不重试 / 判据不误伤 / 清单交叉验证)
  R16 dry-run 零副作用 (元数据段零请求零写入 —— 2026-09-29 fund_basic 事故防再犯)

用法:
  python main.py regress        # 统一入口
  python -m tools.regress_pipeline

何时跑: 改动数据层 / 存储布局 / 每日更新链路之后。
"""

import io
import os
import re
import subprocess
import sys

# 代码根目录（供 sys.path 与子进程 cwd 使用）
CODE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CODE_DIR not in sys.path:
    sys.path.insert(0, CODE_DIR)

import config  # noqa: E402

SEP = "=" * 72
PY = sys.executable
passed, failed = [], []


_quiet = False


def _say(msg):
    """输出（适配 Windows GBK 控制台）

    2026-09-30 修复: 原实现把文本 utf-8 编解码一圈后原样 print —— 等于没降级，
    遇到 GBK 无法编码的字符（如 R14 标题的 ↔）依然抛 UnicodeEncodeError 中断回归。
    新实现按 stdout 实际编码降级: 不可编码字符替换为 '?'，输出永不抛异常。

    2026-09-30 P3: --json 模式置 _quiet=True，逐项日志静音，只留最终结果 JSON。
    """
    if _quiet:
        return
    stream = sys.stdout
    try:
        stream.write(msg + "\n")
    except UnicodeEncodeError:
        enc = getattr(stream, "encoding", None) or "utf-8"
        stream.write(msg.encode(enc, errors="replace").decode(enc, errors="replace") + "\n")


def check(name, fn):
    try:
        detail = fn()
        passed.append(name)
        _say(f"  [通过] {name} {detail or ''}")
    except Exception as e:
        failed.append((name, str(e)[:160]))
        _say(f"  [失败] {name} → {str(e)[:160]}")


# ============================================================
# R10 扩面（REQ-20261126-01 T7）：归宿判定与承载方实证（T8）
# ============================================================
#: EXCLUDED 中「由 X 通道承载」的条目 → 承载方代码文件（相对代码根）。
#: T8 要求逐条断言承载方真的引用该表；新增此类理由必须先在此登记路径。
EXCLUDED_CARRIER_CHECKS = {
    "fund_nav": "fetch/fund_nav_update.py",
}


def check_excluded_carriers(excluded, code_root):
    """T8：`EXCLUDED` 里“由 X 通道承载”的条目，X 必须真实引用该表。

    返回问题清单（空 = 通过）。判据：
      ① 理由含“承载” → 必须在 EXCLUDED_CARRIER_CHECKS 登记承载方路径；
      ② 承载方文件必须存在；
      ③ 文件全文必须出现该表名（实证引用，不靠口头声明）。
    """
    problems = []
    for name, reason in excluded.items():
        if "承载" not in str(reason):
            continue
        rel = EXCLUDED_CARRIER_CHECKS.get(name)
        if not rel:
            problems.append(f"{name}(未登记承载方路径)")
            continue
        path = os.path.join(code_root, rel)
        if not os.path.isfile(path):
            problems.append(f"{name}(承载方文件不存在 {rel})")
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except Exception as exc:
            problems.append(f"{name}(读取承载方失败 {type(exc).__name__})")
            continue
        if name not in text:
            problems.append(f"{name}({rel} 未引用该表)")
    return problems


def r10_dispositions(
    backfill_targets, daily_extra, daily_groups, exempt, periodic, schedule, excluded
):
    """R10 扩面：每张「按日/按区间/按代码」表必须明确归宿（T7）。

    归宿 = 日更组 / 周期更新通道 / 日更豁免 / 周期排班 / EXCLUDED。
    返回 (cand, orphans)。抽成纯函数以便负例测试（不依赖真实配置）。

    ⚠ by_code 表此前**完全不在断言视野**（2026-11-28 fund_share 事故的制度盲区）：
      它既不是 by_date/by_range，也不一定在日更组，于是“无归宿”可以长期静默。
    """
    in_group = {}
    for g, members in daily_groups.items():
        for m in members:
            in_group[m] = g

    daily_modes = ("by_date", "by_range", "by_code")
    cand = {}
    for src, tag in ((daily_extra, "EXTRA"), (backfill_targets, "BACKFILL")):
        for name, conf in src.items():
            if conf.get("mode") in daily_modes or name in in_group:
                cand[name] = {
                    "mode": conf.get("mode"),
                    "freq": conf.get("freq", "day"),
                    "src": tag,
                    "tier": conf.get("tier"),
                    "enabled": conf.get("enabled", True),
                }

    orphans = []
    for name, info in cand.items():
        if info["freq"] != "day":
            continue  # 周/月线机制豁免
        if info["tier"] == "X" or info["enabled"] is False:
            continue  # 死结接口机制豁免
        if name in in_group:
            continue
        if name in exempt or name in periodic or name in schedule:
            continue
        # R5：EXCLUDED 的**理由为空不算归宿**（防 {"x": ""}/{"x": None} 冒充“已定性”）。
        if name in excluded and excluded[name] is not None and str(excluded[name]).strip():
            continue
        orphans.append(f"{name}(tier={info['tier'] or '-'},mode={info['mode']})")
    return cand, orphans


# ============================================================
# C-3（18 号 §421）：known_gaps 登记 × 库内实据 双向断言
# ============================================================
# 为什么需要（§414.4 实证）：R20 原本只查 `source_empty_count == len(...)` 的自洽性，
# 只要「删登记 + 同步改 count」就能全绿 —— 删对删错没人拦。
# 现补两条**数据侧**断言：
#   正向：登记的码/日期，库内必须**确实无数据**（有数据 ⇒ 登记该清了）；
#   反向：历史范围内「断点已 done 但库内无数据」的日期必须已登记
#         （防 A 型「空即 done」造成的静默漏登记；etf_limit 2019 整段缺失即此型）。
# 基线常量只作**下界**（登记只增不减）：少于此数必是整键/批量误删。
# ⚠ 若确需清登记（库内补到数据），须同步下调本基线并经老大批 —— 这是有意的摩擦力。
SOURCE_EMPTY_FLOOR = {
    # 2026-11-12 下调（数据侧清登记，逐码验过库内已有数据）：
    #   fund_daily 173→171 / fund_adj 180→178（180107.SZ、508605.SH 已到数）
    #   fund_nav   61→59 （562710.SH、588560.SH 已到数）
    # 2026-11-18 两次下调（老大批准）：
    #   ① 2336→2330：6 个码（001228/001233/001259/301176/301237.SZ、601916.SH）
    #      库内均已有数据（2026 年各 1–3 行），源端由空变有数、登记该清。
    #   ② 2330→2327：本轮补数写入 301658.SZ/688665.SH/688835.SH（3/1/2 行）后
    #      登记过期，同步清理（备份 备份/归档文件/known-gaps-pledge-clean-*）。
    #   fund_share 保持 131（清 3 个后实际 134，仍高于下限，无需改）。
    # 2026-11-18 补数后批量下调（老大批准，逐表按「登记∩磁盘」实清）：
    #   repurchase 2280→2228（清 38）｜pledge_stat 1458→1440（清 12）
    #   stk_holdertrade 611→310（清 214）｜share_float 352→347（清 5）
    #   均因本轮补数把源端有数的码写进库，登记过期；备份见
    #   备份/归档文件/known-gaps-stale-clean-20261118-190329/
    # 2026-12-08 REQ-20261208-01 下调（用户批准原文「批准下调」）：
    #   fund 四表按当日干跑 S 桶实测下调（清登记 28/8/28/27）：
    #   fund_daily 171→148 / fund_nav 59→56 / fund_adj 178→155 / fund_share 131→107。
    #   依据：备份 备份/归档文件/bak-20261208-pre-stale-fix（sha256 259f63ce…5ec92）；
    #   后续只增不减。
    # 2026-12-09 REQ-20261208-01 P0-6（用户批准原文「路径 A：本单扩展（推荐）」）：
    #   share_float 清 1 个 stale 登记（688635.SH 库内 9,575 行，ann_date 20261120），
    #   347→346；后续只增不减。
    "fund_daily": 148,
    "fund_nav": 56,
    "fund_adj": 155,
    "fund_share": 107,
    "pledge_detail": 2327,
    "repurchase": 2228,
    "express": 1562,
    "pledge_stat": 1440,
    "stk_holdertrade": 310,
    "share_float": 346,
}
SOURCE_EMPTY_DATES_FLOOR = {
    # REQ-20261126-01 T12（2026-11-28）：fund_share 1998-03-30~2005-12-20
    #   共 1,536 天源端确空（B1 逐日探针 1,536/1,536 全 0 行 + 83 只基金全历史交叉验证）。
    "fund_share": 1536,
    "block_trade": 356,
    "ggt_top10": 134,
    "hsgt_top10": 102,
    "hk_hold": 72,
    "fx_daily": 23,
    "sz_daily_info": 6,
    "suspend_d": 5,
    "fut_daily": 3,
    "fut_mapping": 2,
    "eco_cal": 2,
    "bc_otcqt": 1,
    "sge_daily": 1,
}


def registry_vs_disk_assert(kg, root, conf_of, cp, floors_empty=None, floors_dates=None):
    """校验 known_gaps 登记与库内实据的双向一致性（C-3 §421）。

    kg        : known_gaps.json 内容
    root      : 数据根（MARKET_DATA_DIR）
    conf_of   : name → 该表配置（BACKFILL_TARGETS / DAILY_UPDATE_EXTRA）
    cp        : .backfill_checkpoint.json 内容
    返回摘要字符串；任一违反即 AssertionError（由 check() 记为失败）。
    """
    import glob as _glob

    import pandas as _pd

    from config import TABLE_DATE_COL as _TDC

    fe = SOURCE_EMPTY_FLOOR if floors_empty is None else floors_empty
    fd = SOURCE_EMPTY_DATES_FLOOR if floors_dates is None else floors_dates

    unreadable: list[str] = []

    def _codes(t):
        out = set()
        for fp in _glob.glob(os.path.join(root, t, "*.parquet")):
            try:
                out |= set(_pd.read_parquet(fp, columns=["ts_code"])["ts_code"].astype(str))
            except Exception as exc:
                # K 档（§451）：静默 continue 会让代码集偏少 ⇒ source_empty 误判为源端真空。
                unreadable.append(fp)
                print(f"[regress] 分片读取失败 {fp}: {type(exc).__name__}: {exc}", file=sys.stderr)
                continue
        return out

    def _dates(t, dc):
        out = set()
        for fp in _glob.glob(os.path.join(root, t, "*.parquet")):
            try:
                out |= set(_pd.read_parquet(fp, columns=[dc])[dc].astype(str))
            except Exception as exc:
                unreadable.append(fp)
                print(f"[regress] 分片读取失败 {fp}: {type(exc).__name__}: {exc}", file=sys.stderr)
                continue
        return out

    n_c = n_d = 0
    for t, entry in kg.items():
        if not isinstance(entry, dict):
            continue
        if "source_empty" in entry:
            reg = {str(x) for x in entry.get("source_empty") or []}
            n_c += len(reg)
            floor = fe.get(t, 0)
            assert len(reg) >= floor, (
                f"{t}.source_empty={len(reg)} < 基线 {floor}"
                f"（整键/批量误删？清登记须同步下调基线并经批）"
            )
            if reg:
                bad = sorted(reg & _codes(t))
                assert not bad, (
                    f"{t}.source_empty 有 {len(bad)} 个码库内已有数据却仍登记"
                    f"（应清登记，否则 R17 口径失真）: {bad[:5]}"
                )
        if "source_empty_dates" in entry:
            reg = {str(x) for x in entry.get("source_empty_dates") or []}
            n_d += len(reg)
            floor = fd.get(t, 0)
            assert len(reg) >= floor, (
                f"{t}.source_empty_dates={len(reg)} < 基线 {floor}（整键/批量误删？）"
            )
            conf = conf_of(t) or {}
            dc = conf.get("date_col") or _TDC.get(t) or "trade_date"
            disk = _dates(t, dc)
            bad = sorted(reg & disk)
            assert not bad, (
                f"{t}.source_empty_dates 有 {len(bad)} 天库内已有数据却仍登记: {bad[:5]}"
            )
            # 反向：历史范围内「done 且无数据」必须已登记
            #   （> 磁盘最大日期 的 done 属在途/旧版假绿，日更会自愈，不计入）
            if conf and disk and not entry.get("empty_as_done"):
                from fetch.backfill_spec import expected_task_count

                exp = {str(x) for x in (expected_task_count(t, conf)[0] or [])}
                done = {str(x) for x in cp.get(t, {}).get("completed", [])}
                dmax = max(disk)
                rev = sorted(x for x in ((exp & done) - disk) - reg if x < dmax)
                assert not rev, (
                    f"{t}.source_empty_dates 漏登记 {len(rev)} 天"
                    f"（断点 done 但库内无数据）: {rev[:5]}"
                )

    # 基线表整键消失（连字段都没了）也必须红 —— 上面循环看不到的删除
    for t, f in fe.items():
        assert f == 0 or (isinstance(kg.get(t), dict) and "source_empty" in kg[t]), (
            f"{t}.source_empty 键整段消失（基线 {f} 条）"
        )
    for t, f in fd.items():
        assert f == 0 or (isinstance(kg.get(t), dict) and "source_empty_dates" in kg[t]), (
            f"{t}.source_empty_dates 键整段消失（基线 {f} 天）"
        )

    if unreadable:
        print(
            f"[regress] ⚠ {len(unreadable)} 个分片读取失败"
            f"（代码/日期集偏少，source_empty 可能误判为源端真空）",
            file=sys.stderr,
        )
    return f"source_empty {n_c:,} 码 + source_empty_dates {n_d:,} 天 双向断言通过" + (
        f" | ⚠ {len(unreadable)} 分片读取失败" if unreadable else ""
    )


def run(verbose=True, as_json=False):
    """执行全部回归检查。返回 (passed_n, failed_n)。

    as_json: 逐项日志静音，仅 stdout 输出最终结果 JSON
             （CLI --json；2026-09-30 P3 统一，退出码语义不变）。
    """
    global passed, failed, _quiet
    passed, failed = [], []
    _quiet = bool(as_json)
    try:
        _run_all()
    finally:
        _quiet = False
    if as_json:
        from common.jsonio import print_json

        print_json(
            {
                "passed": len(passed),
                "failed": len(failed),
                "ok": not failed,
                "passed_items": list(passed),
                "failed_items": [{"name": n, "error": e} for n, e in failed],
            },
            indent=1,
        )
    elif verbose:
        _say(f"\n{SEP}")
        _say(f"  回归结果: 通过 {len(passed)} 项, 失败 {len(failed)} 项")
        if failed:
            for n, e in failed:
                _say(f"    [失败] {n}: {e}")
        else:
            _say("  全部通过 — 盘后流水线与存储布局均正常")
        _say(SEP)
    return len(passed), len(failed)


def _run_all():
    """实际检查体"""

    _say(SEP)
    _say("  回归测试 — 盘后流水线 + 按年分区改造")
    _say(SEP)

    # ------------------------------------------------------------
    # R1 CLI 注册
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R1 CLI 子命令注册\n{SEP}")

    def _run_cli(args):
        return subprocess.run(
            [PY, "main.py", *args],
            cwd=CODE_DIR,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    def _registered_commands():
        """取 main.py 已注册的全部子命令（动态，避免硬编码清单漏登）。

        ⚠ 为什么动态取（2026-09-19 审查）:
          原实现硬编码 17 个命令名的 must 清单。新增 freshness / peek /
          doctor / ckpt / daily-report 后**清单没跟着更新** —— 与 R10 同类的
          "两个本该联动的结构各管一摊"：命令注册表（main.build_parser）与
          回归白名单（本文件）不联动，命令被误删/改名时回归不会报警。
          改为直接从 build_parser() 取全集；"必须存在"只保留核心清单。
        """
        from main import build_parser

        parser = build_parser()
        try:
            sp = parser._subparsers._group_actions[0]
            return sorted(sp.choices.keys())
        except Exception as exc:
            print(
                f"[regress] 从 build_parser 取子命令失败，回退解析 --help: "
                f"{type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            # 兜底：解析 --help 文本中的 {a,b,c}
            r = _run_cli(["--help"])
            m = re.search(r"\{([a-z0-9_\-,]+)\}", r.stdout)
            return sorted(x for x in m.group(1).split(",") if x) if m else []

    def r1():
        subs = _registered_commands()
        assert len(subs) >= 20, f"子命令数异常偏少（{len(subs)}）—— 注册表疑似被误改: {subs}"
        must = [
            "gap-update",
            "intraday-update",
            "fund-nav",
            "redtide-supply",
            "download-full",
            "download-cb",
            "backfill",
            "check-coverage",
            "db-clean",
            "db-audit",
            "db-schema",
            "db-report",
            "db-migrate",
            "regress",
            # 2026-09-19 审查补充的速查/运维命令（原先不在白名单内）
            "freshness",
            "peek",
            "doctor",
            "ckpt",
            # 2026-09-30 P1-1：fetch/report/all/fix-resonance/daily-report/
            # wind-index/scan-divergence/divergence-trigger/monitor 死命令
            # 已删（--help 只剩活命令）；leverage/etf-flow 收编为正式入口
            # 2026-11-05 W5：qidian/qidian-legacy 随 strategies 归档删除入口
            "leverage",
            "etf-flow",
        ]
        missing = [m for m in must if m not in subs]
        assert not missing, f"缺失核心子命令: {missing}"
        return f"(动态取到 {len(subs)} 个子命令, 关键 {len(must)} 个齐全)"

    def r1f():
        """速查/运维类命令的参数齐全性（2026-09-19 审查补充）。

        这几个命令是"少跑 db-audit 4 分钟"的日常入口，参数被误删不会有
        任何其它测试发现 —— 单独逐一 --help 验证。
        """
        specs = {
            "freshness": ("--all", "--stale", "--json"),
            "peek": ("--code", "--date", "--rows", "--cols"),
            "doctor": ("--network", "--json"),
            "ckpt": ("--show", "--fix", "--clear", "--table", "--dry-run", "--execute"),
            "backfill": ("--list", "--only", "--tier", "--dry-run"),
            # 2026-09-30 P1-1 收编入口（daily-report 死命令已删）
            "leverage": (),
            "etf-flow": (),
        }
        for cmd, flags in specs.items():
            r = _run_cli([cmd, "--help"])
            assert r.returncode == 0, f"{cmd} --help 退出码 {r.returncode}"
            for f in flags:
                assert f in r.stdout, f"{cmd} 的 {f} 未注册"
        return f"({len(specs)} 个速查类命令参数齐全)"

    def r1b():
        r = _run_cli(["download-full", "--help"])
        for f in ("--workers", "--phase", "--reset", "--dry-run"):
            assert f in r.stdout, f"{f} 丢失"
        return "(download-full 参数齐全)"

    def r1c():
        r = _run_cli(["download-cb", "--help"])
        for f in ("--workers", "--reset", "--dry-run"):
            assert f in r.stdout, f"{f} 丢失"
        return "(download-cb 参数齐全)"

    def r1d():
        r = _run_cli(["gap-update", "--help"])
        for f in ("--date", "--dry-run", "--group", "--lookback", "--only"):
            assert f in r.stdout, f"{f} 未注册"
        return "(gap-update: --date/--dry-run/--group/--lookback/--only 齐全)"

    def r1e():
        r = _run_cli(["intraday-update", "--help"])
        for f in ("--date", "--dry-run"):
            assert f in r.stdout, f"{f} 未注册"
        return "(intraday-update 参数齐全)"

    check("main.py 子命令注册完整", r1)
    check("download-full --help", r1b)
    check("download-cb --help", r1c)
    check("gap-update --help", r1d)
    check("intraday-update --help", r1e)
    check("速查类命令参数齐全", r1f)

    # ------------------------------------------------------------
    # R2 每日增量引擎缺口计算（只读，不发请求）
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R2 每日增量引擎缺口计算 (只读)\n{SEP}")

    def r2a():
        """组展开 + 配置齐全。

        ⚠ 不硬编码接口数量（曾写 `== 19`，使得每次新增接口都要改断言，
          属脆弱测试）。改为断言"结构性质"：
            1) core 组必须完整存在（下游策略直接依赖，缺一不可）
            2) 展开结果里每个成员都能取到属性定义
        """
        from config import DAILY_UPDATE_GROUPS
        from fetch.daily_update import expand_groups, get_target_conf

        names = expand_groups(["all"])
        core = list(DAILY_UPDATE_GROUPS.get("core", []))
        assert core, "core 组为空"
        miss_core = [n for n in core if get_target_conf(n) is None]
        assert not miss_core, f"core 组配置缺失: {miss_core}"
        miss = [n for n in names if get_target_conf(n) is None]
        assert not miss, f"配置缺失: {miss}"
        return (
            f"(core={len(core)} + extend={len(names) - len(core)} = {len(names)} 个接口, 配置齐全)"
        )

    def r2b():
        from fetch.daily_update import resolve_gaps

        conf = {"mode": "by_date", "date_col": "trade_date", "start": "19901219"}
        _dates, info = resolve_gaps("daily", conf, "20260917", lookback=3)
        assert info["latest"] is not None, "未能取到库内最新日期"
        assert len(info["refresh"]) == 3, f"复核窗口应为3, 实为{len(info['refresh'])}"
        return f"(库内最新={info['latest']} 缺口={len(info['gap'])} 复核={info['refresh']})"

    def r2c():
        """布局无关性：reader.detect_layout 必须识别出按年分区"""
        from common import reader

        reader.clear_cache()
        lay = reader.detect_layout("daily")
        assert lay == "by_year", f"daily 布局探测为 {lay}"
        n = len(reader.list_codes("daily"))
        assert n > 5000, f"daily 代码数异常: {n}"
        return f"(daily 布局=by_year, 代码数={n})"

    check("接口组展开与配置齐全", r2a)
    check("resolve_gaps() 缺口与复核窗口", r2b)
    check("reader 布局探测", r2c)

    # ------------------------------------------------------------
    # R3 限频器
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R3 限频器按接口生效\n{SEP}")

    def r3():
        from fetch.base import RateLimiter

        limiter = RateLimiter()
        r1v = limiter._rate_for("daily")
        r2v = limiter._rate_for("daily_basic")
        limiter.wait("daily")
        assert r1v == 250, f"daily 限频应为250, 实为{r1v}"
        return f"(构造OK | daily={r1v}/min, daily_basic={r2v}/min)"

    check("RateLimiter 构造 + wait(api)", r3)

    # ------------------------------------------------------------
    # R4 fund_nav / redtide 模块
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R4 fund-nav / redtide-supply 模块\n{SEP}")

    def r4a():
        import fetch.fund_nav_update as m

        assert hasattr(m, "run_fund_nav_update"), "run_fund_nav_update 丢失"
        assert hasattr(m, "repair_incomplete"), "repair_incomplete 丢失"
        return "(导入OK, 入口齐全)"

    def r4b():
        import fetch.redtide_supply as m

        assert hasattr(m, "run_market_state"), "run_market_state 丢失"
        assert hasattr(m, "run_adj_factor") and hasattr(m, "run_stk_limit")
        return "(导入OK, market_state + 两个改道入口齐全)"

    check("fund_nav_update", r4a)
    check("redtide_supply", r4b)

    # ------------------------------------------------------------
    # R5 关键模块入口（盘后三步已归档；2026-09-30 P1-1 随删死命令入口）
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R5 关键模块导入\n{SEP}")

    def r5a():
        import main as m

        # 2026-09-30 P1-1: cmd_fetch/cmd_report/cmd_all 死命令函数已随归档删除；
        # 改验收收编后的新入口（leverage/etf-flow）与增量入口在册。
        for f in ("cmd_leverage", "cmd_etf_flow", "cmd_gap_update"):
            assert hasattr(m, f), f"{f} 丢失"
        return "(main.py leverage/etf-flow/gap-update 入口齐全)"

    def r5b():
        # 2026-09-25 D2: fix_and_resonance 已拆分为 leverage_monitor + etf_flow，原文件归档
        import tools.research.etf_flow as ef
        import tools.research.leverage_monitor as lm

        assert hasattr(lm, "get_leverage_state") and hasattr(lm, "build_dual_warning")
        assert hasattr(ef, "fetch_etf_shares") and hasattr(ef, "build_shares_output")
        assert hasattr(ef, "compute_fund_flows") and hasattr(ef, "derive_fund_flow")
        return "(leverage_monitor + etf_flow 拆分产物OK)"

    def r5c():
        # 日报链路已于 2026-09-24 停用并归档，改检查归档件是否存在
        import os

        p = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "_archive",
            "日报链路-20260924",
            "gen_split_v3_reports.py",
        )
        assert os.path.isfile(p), "归档件缺失: " + p
        return "(日报链路已归档, 归档件在位)"

    def r5d():
        # [ARCHIVED 2026-09-25 F4] 旧宽基ETF轮动采集链（market_beta/leverage采集版/wide_etf）
        # 已整体归档 → 改验归档件在位（原 import 验证随之作废）
        p = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "_archive",
            "legacy链-20260925",
            "fetch",
            "market_beta.py",
        )
        assert os.path.isfile(p), "归档件缺失: " + p
        return "(旧采集链已归档, 归档件在位 _archive/legacy链-20260925/)"

    check("main.py 三步入口", r5a)
    check("fix_and_resonance", r5b)
    check("gen_split_v3_reports", r5c)
    check("fetch 采集三模块", r5d)

    # ------------------------------------------------------------
    # R6 限频行为
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R6 限频行为核对\n{SEP}")

    def r6():
        from config import API_RATE_LIMIT, API_RATE_LIMIT_DEFAULT

        assert API_RATE_LIMIT.get("daily") == 250, "daily 限频被改动"
        assert API_RATE_LIMIT_DEFAULT == 170, "默认限频被改动"
        return "(daily=250, 其余默认=170)"

    check("限频配置核对", r6)

    # ------------------------------------------------------------
    # R7 废弃引擎守卫
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R7 废弃引擎守卫（必须硬拦）\n{SEP}")

    def r7a():
        from fetch._legacy.gap_update import DeprecatedEngineError, run_gap_update

        try:
            run_gap_update(target_date="20260917", dry_run=True)
        except DeprecatedEngineError:
            return "(gap_update 正确抛错, 未静默执行)"
        raise AssertionError("gap_update 未拦截, 会误判缺口并白拉全量!")

    def r7b():
        from fetch._legacy.intraday_update import DeprecatedEngineError, run_update

        try:
            run_update(trade_date="20260917", dry_run=True)
        except DeprecatedEngineError:
            return "(intraday_update 正确抛错)"
        raise AssertionError("intraday_update 未拦截!")

    check("gap_update 废弃守卫", r7a)
    check("intraday_update 废弃守卫", r7b)

    # ------------------------------------------------------------
    # R8 全库布局一致性
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R8 全库布局一致性\n{SEP}")

    def r8():
        """布局一致性：不应再有 by_code 布局（除刻意的 stock_company），也不应存在混合布局。

        三类合法布局:
          by_year —— 绝大多数表（已迁移）
          single  —— 一次性全量的表（cn_cpi / broker_recommend / index_weight 等），合法
          by_code —— 仅 stock_company（静态元数据, 无日期列），刻意保留

        ⚠ 混合布局（年度文件 + 非年度文件并存）必须硬拦:
          detect_layout 会因“文件既有年度名又有非年度名”两条判定都不满足而落到
          single 分支，reader 只读 {table}.parquet，年度文件里的新数据成为
          **静默数据黑洞**（实证: margin 曾漏读 0916/0917）。
        """
        from common import reader
        from config import MARKET_DATA_DIR

        root = MARKET_DATA_DIR
        counts = {"by_year": [], "single": [], "by_code": []}
        mixed = []
        for name in sorted(os.listdir(root)):
            d = os.path.join(root, name)
            if not os.path.isdir(d):
                continue
            files = [f for f in os.listdir(d) if f.endswith(".parquet")]
            if not files:
                continue
            # 混合布局检测（早于 detect_layout，后者会给出误导性的 single）
            year_like = [f for f in files if len(f) == 12 and f[:4].isdigit()]
            if year_like and len(year_like) != len(files):
                mixed.append(f"{name}(年度{len(year_like)}+其他{len(files) - len(year_like)})")
            reader.clear_cache(name)
            lay = reader.detect_layout(name)
            counts.setdefault(lay, []).append(name)

        assert not mixed, f"存在混合布局 {mixed} —— reader 会误判为 single 而漏读年度文件里的新数据"
        bad = [n for n in counts.get("by_code", []) if n != "stock_company"]
        assert not bad, f"仍存在未迁移的 by_code 表: {bad}"
        return (
            f"(by_year={len(counts['by_year'])} single={len(counts['single'])} "
            f"by_code={counts.get('by_code')} ← 仅静态表, 刻意保留)"
        )

    check("全库布局统一", r8)

    # ------------------------------------------------------------
    # R9 存储布局期望 vs 写入器守卫
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R9 存储布局期望 与 写入器守卫\n{SEP}")

    def r9():
        """两件事：

        ① 期望布局 == 磁盘实际布局。
           「取数方式(mode)」与「存储布局(layout)」是两件事，历史上被混为一谈：
           mode="by_code" 既决定逐个标的调接口，也直接决定写 {code}.parquet。
           按年分区迁移只改了磁盘数据、没同步这个隐含假定，于是 17 个表出现
           「配置说 by_code、磁盘是 by_year」。一旦有新标的入库（如新上市股进
           stock_all）跑 backfill，就会往年度目录写 {code}.parquet → 布局探测
           翻转 → read_code 恒空、list_codes 返回 ["2026", ...]。
           现由 fetch.backfill_io.table_storage_layout 作为**单一真源**，
           本断言确保它与磁盘不分歧。

        ② upsert_grouped 必须硬拦按年分区目录。
           它写 {code}.parquet，对 by_year 表使用会造成混合布局。
           仅文档警告拦不住（实测: backfill 的 by_code 写路径就是漏网者），
           必须运行时抛 LayoutGuardError。
        """
        import shutil
        import tempfile

        import pandas as pd

        from common import reader
        from common.parquet_store import (
            LayoutGuardError,
            upsert_by_year,
            upsert_grouped,
        )
        from config import BACKFILL_TARGETS, DAILY_UPDATE_EXTRA
        from fetch.backfill_io import table_storage_layout

        # ① 期望 vs 磁盘
        bad = []
        checked = 0
        for name in sorted(set(BACKFILL_TARGETS) | set(DAILY_UPDATE_EXTRA)):
            reader.clear_cache(name)
            disk = reader.detect_layout(name)
            if disk == "none":
                continue
            expect = table_storage_layout(name)
            checked += 1
            if expect != disk:
                bad.append(f"{name}(期望{expect}/磁盘{disk})")
        assert not bad, f"布局期望与磁盘不一致 {bad} —— 写入器会按错误布局落盘，造成混合布局"

        # ② 写入器守卫
        tmp = tempfile.mkdtemp(prefix="regress_r9_")
        try:
            d = os.path.join(tmp, "guardtbl")
            os.makedirs(d, exist_ok=True)
            upsert_by_year(
                pd.DataFrame({"ts_code": ["600519.SH"], "end_date": ["20260101"], "v": [1]}),
                d,
                date_col="end_date",
                subset="*",
                sort_by="end_date",
            )
            try:
                upsert_grouped(
                    pd.DataFrame({"ts_code": ["000001.SZ"], "trade_date": ["20260102"], "v": [2]}),
                    d,
                    subset="*",
                    sort_by="trade_date",
                )
                raise AssertionError("upsert_grouped 未拦截按年分区目录 —— 会静默破坏布局")
            except LayoutGuardError:
                pass  # 正确拦截

            # 合法 by_code 目录（无年度文件）必须放行
            d2 = os.path.join(tmp, "stock_company")
            upsert_grouped(
                pd.DataFrame({"ts_code": ["000001.SZ"], "trade_date": ["20260102"], "v": [2]}),
                d2,
                subset="*",
                sort_by="trade_date",
            )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        return f"(核对{checked}表布局一致 | upsert_grouped 守卫已生效)"

    check("布局期望与守卫", r9)

    # ------------------------------------------------------------
    # R10 每日更新清单完整性
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R10 每日更新清单完整性\n{SEP}")

    def r10():
        """每张「按日/按区间/按代码」表必须明确"跑或不跑"，不允许悬空。

        背景（2026-09-19 实证）:
          "属性定义"（BACKFILL_TARGETS / DAILY_UPDATE_EXTRA）与"执行白名单"
          （DAILY_UPDATE_GROUPS）是**两个独立手工维护的结构**：
            get_target_conf(name) 从前者取属性（怎么拉）
            expand_groups(groups) 从后者取名单（每天跑不跑）
          新加接口时极易只写前者、漏登后者 —— fut_mapping / fut_settle 即如此，
          后果是数据**静默停在补数那天、逐日变旧**（gap-update 一切正常、无告警）。

        ⚠ 2026-09-21 扩展：扫描范围纳入 by_range
          原实现只扫 `mode == "by_date"`，于是 **by_range 全族（13 张）完全在
          断言视野之外** —— 实证 shibor 库内最新仅 2026-09-16（当日已 09-21）
          却无人告警。现把 by_range 一并纳入，判据同构。
          （这属"第六种静默失效（每日清单漏登）"在 by_range 上的延伸：
            两个本该联动的结构各管一摊，且**断言本身也漏了半边**。）

        ⚠ 新增「假纳入」判据（⑤，比漏登更危险）:
          `daily_update` 原对 `mode != "by_date"` 一律 `continue`
          → 把 by_range 写进 DAILY_UPDATE_GROUPS **也不会真的跑、且不报错**。
          故断言必须校验"纳入组的表，其 mode 是引擎真正支持的"，
          否则会造出「看着已登记、实际永不执行」的假象。
          （与 fund_company 判重键"键存在但列不存在"同源的断言盲区：
            只验"存在"，不验"真有效"。）

        ⚠ 2026-10-11 扩展（三轮审查 E-01）：新增第三态「周期更新通道」
          `config.PERIODIC_UPDATE_TARGETS`（dividend / namechange —— by_code 事件面表，
          日更代价不可接受但必须有人管）纳入本断言：须写理由 / 须有 interval_days 与
          recency_col / **不得与日更组重叠**（双通道即"两个结构各管一摊"）。

        判据（缺一即报错）:
          ① 在 DAILY_UPDATE_GROUPS 的某个组里          → 每天跑，OK
          ② 在 DAILY_UPDATE_EXEMPT 里（须写明原因）    → 刻意不跑，OK
          ③ freq != "day"（周线/月线）                  → 机制豁免，OK
             （周线/月线本是"周末/月末跑一次"，不属日更范畴）
          ④ tier="X" 或 enabled=False（死结接口）        → 机制豁免，OK
             （tier X 本身已是"明确不拉"的标记，如停更/限频 1次/小时）

          区分 ③④ 与 ②：前者是"机制上不该跑"，后者是"能跑但选择不跑"。
          能跑而未登记者一律报错，逼出"要么纳入、要么写理由"的决定。

        ⚠ 2026-11-28 T7 扩面：候选纳入 **by_code** 表，归宿扩为五态：
          日更组 / PERIODIC_UPDATE_TARGETS / DAILY_UPDATE_EXEMPT / SCHEDULE / EXCLUDED。
          旧实现只扫 by_date/by_range ⇒ by_code 且不在组的表（fund_share）完全在
          断言视野之外，是本次“77.5% 标的停更无人发现”的制度盲区。

        ⚠ T8 承载方实证：EXCLUDED 中“由 X 通道承载”的条目，X 的代码文件必须
          真实引用该表（`EXCLUDED_CARRIER_CHECKS`）；否则红。fund_share 曾以
          “由 fund-nav 承载”为由停调，实际 `fund_nav_update.py` 从不写它。

        另附反向检查: 组里的表必须都有属性定义，否则跑到它时会拿不到配置。
        """
        from config import (
            BACKFILL_TARGETS,
            DAILY_UPDATE_EXEMPT,
            DAILY_UPDATE_EXTRA,
            DAILY_UPDATE_GROUPS,
            PERIODIC_UPDATE_TARGETS,
        )
        from config.schedule import EXCLUDED, SCHEDULE

        # 引擎真正支持"日更"的判据 —— **从 daily_update 导入，单一真源**
        # （2026-09-22 改造）:
        #   原实现此处**又写了一份** DAILY_MODES = ("by_date","by_range")，
        #   与 daily_update 的跳过逻辑是"两个结构各管一摊"——
        #   一旦 daily_update 放开新模式（本次就有：by_code + daily_full_refresh），
        #   本断言会把"合法纳入"误判为「假纳入」。
        #   现直接引用 daily_update.engine_supports_daily，从结构上消除漂移。
        #   （故障注入验证：该断言仍能识别真·假纳入）
        from fetch.daily_update import engine_supports_daily

        in_group = {}
        for g, members in DAILY_UPDATE_GROUPS.items():
            for m in members:
                in_group[m] = g

        # ① 前向：每张表都有归宿（**T7 扩面：by_code 也纳入候选**）
        #   旧实现只扫 by_date/by_range ⇒ by_code 且不在组的表完全在断言视野外，
        #   2026-11-28 fund_share 事故即此制度盲区。现归宿五选一：
        #   日更组 / 周期更新通道 / 日更豁免 / 周期排班 / EXCLUDED（附理由）。
        cand, leaked = r10_dispositions(
            BACKFILL_TARGETS,
            DAILY_UPDATE_EXTRA,
            DAILY_UPDATE_GROUPS,
            DAILY_UPDATE_EXEMPT,
            PERIODIC_UPDATE_TARGETS,
            SCHEDULE,
            EXCLUDED,
        )

        assert not leaked, (
            f"以下「按日/按区间/按代码」表既未纳入任何更新通道、也未登记归宿: {leaked}\n"
            f"    → 五选一：DAILY_UPDATE_GROUPS / PERIODIC_UPDATE_TARGETS / "
            f"DAILY_UPDATE_EXEMPT / SCHEDULE / EXCLUDED（附理由）\n"
            f"    （这类漏登不报错，只会让数据静默逐日变旧。\n"
            f"      by_range 族在 2026-09-21 前、by_code 族在 2026-11-28 前一直漏在断言视野外）"
        )

        # ①a R5：EXCLUDED 的每条理由必须非空（空串 = 静默垃圾桶）
        ex_empty = [k for k, v in EXCLUDED.items() if v is None or not str(v).strip()]
        assert not ex_empty, (
            f"EXCLUDED 以下条目理由为空（等于未定性）: {ex_empty}\n"
            f"    → 写不出理由的表说明它该进日更组/周期通道；空串不算归宿"
        )

        # ①b T8 承载方实证：EXCLUDED 里“由 X 通道承载”必须真的引用该表
        carrier_bad = check_excluded_carriers(EXCLUDED, CODE_DIR)
        assert not carrier_bad, (
            f"EXCLUDED 的“承载方”声明未经实证: {carrier_bad}\n"
            f"    → 必须在 EXCLUDED_CARRIER_CHECKS 登记承载方文件，且文件中真实引用该表。\n"
            f"    （fund_share 曾以“由 fund-nav 承载”为由停调 2 个月，实际该通道从不写它）"
        )

        # ② 反向：组里的表必须有属性定义
        orphan = [m for m in in_group if m not in BACKFILL_TARGETS and m not in DAILY_UPDATE_EXTRA]
        assert not orphan, f"每日更新组里有表缺少属性定义: {orphan}"

        # ③ 豁免清单本身要写原因（空值说明是"随手加的"）
        no_reason = [k for k, v in DAILY_UPDATE_EXEMPT.items() if not str(v).strip()]
        assert not no_reason, f"豁免清单缺少原因说明: {no_reason}"

        # ④ 假纳入检查 —— 在组里，但 mode 不被 daily_update 支持
        fake = []
        for name in in_group:
            conf = DAILY_UPDATE_EXTRA.get(name) or BACKFILL_TARGETS.get(name)
            if conf is None:
                continue  # 由 ② 负责报
            if not engine_supports_daily(conf):
                fake.append(f"{name}(mode={conf.get('mode')})")
        assert not fake, (
            f"以下表被列入 DAILY_UPDATE_GROUPS，但其 mode 不被 daily_update 支持: {fake}\n"
            f"    → 引擎会**跳过它们且不报错**，形成「看着已登记、实际永不执行」的假象\n"
            f"    → 二选一：扩 daily_update 支持该 mode（并同步 engine_supports_daily），"
            f"或移出组并登记 DAILY_UPDATE_EXEMPT"
        )

        # ⑤ 周期更新通道（2026-10-11 新增；三轮审查 E-01）
        #   为什么由本断言管: dividend / namechange 是 by_code 事件面表 —— 既不在
        #   DAILY_UPDATE_GROUPS、也不在 DAILY_UPDATE_EXEMPT（后者的判据只覆盖
        #   by_date / freq=day），此前**无归宿、无陈旧监控**（实证停更 4 周无人发现）。
        #   本判据把"第三态"（周期通道）也纳入"要么纳入、要么写理由"的同一条纪律。
        from config import MARKET_DATA_DIR as _MDD

        # 列名校验复用 config_check 的"只读 parquet 元数据"助手（同一份实现，
        # 避免第三处各写一份 schema 读取）——故 import 私有名。
        from tools.config_check import _pk_column_names

        p_bad, p_dual, p_nocol = [], [], []
        for name, spec in PERIODIC_UPDATE_TARGETS.items():
            if not str(spec.get("reason", "")).strip():
                p_bad.append(f"{name}(缺 reason)")
            if not spec.get("interval_days") or not spec.get("recency_col"):
                p_bad.append(f"{name}(缺 interval_days/recency_col)")
            if name in in_group:
                p_dual.append(name)
            cols, _err = _pk_column_names(name, _MDD)
            if cols is not None and spec.get("recency_col") not in cols:
                p_nocol.append(f"{name}.{spec.get('recency_col')}")
        assert not p_bad, (
            f"PERIODIC_UPDATE_TARGETS 登记不完整: {p_bad}\n"
            f"    → 每项必须写明 reason 与 interval_days / recency_col"
            f"（写不出理由的说明它该进日更组）"
        )
        assert not p_dual, (
            f"以下表同时出现在 DAILY_UPDATE_GROUPS 与 PERIODIC_UPDATE_TARGETS: {p_dual}\n"
            f"    → 双通道 = 「两个结构各管一摊」的复发形态，只能二选一"
        )
        assert not p_nocol, (
            f"周期通道的 recency_col 在磁盘上不存在: {p_nocol}\n"
            f"    → 陈旧监控会读到 None 并永久误报，须改用真实列"
        )

        # ── 汇总 ──
        n_cand = len(cand)
        n_daily = sum(1 for i in cand.values() if i["freq"] == "day")
        n_grp = sum(1 for n in in_group if n in cand)  # 只统计本断言范围内的
        n_ex = len(DAILY_UPDATE_EXEMPT)
        n_dead = sum(
            1
            for i in cand.values()
            if i["freq"] == "day" and (i["tier"] == "X" or i["enabled"] is False)
        )
        n_week = n_cand - n_daily
        n_by_range = sum(1 for i in cand.values() if i["mode"] == "by_range")
        n_by_code = sum(1 for i in cand.values() if i["mode"] == "by_code")
        n_by_date = n_cand - n_by_range - n_by_code
        return (
            f"({n_cand}表[by_date {n_by_date} + by_range {n_by_range} + by_code {n_by_code}]: "
            f"日更候选{n_daily} = 纳入{n_grp} + 豁免{n_ex} + 死结{n_dead} | "
            f"周/月线{n_week} | 反向无孤儿 | 假纳入无 | 豁免均含原因 | "
            f"周期通道{len(PERIODIC_UPDATE_TARGETS)}表(理由/列名/无重叠) | "
            f"承载方实证{len(EXCLUDED_CARRIER_CHECKS)}条)"
        )

    check("每日更新清单完整性", r10)

    # ------------------------------------------------------------
    # R11 配置完整性（防"编辑共享配置时误删条目"）
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R11 配置完整性\n{SEP}")

    def r11():
        """配置结构自检 —— 防止编辑 config.py 时误删条目。

        背景（真实教训）:
          R9/R10/R11 已三次抓到人工编辑 config.py 时的误删：
            ① _SINGLE_MODES 常量未随 docstring 同步
            ② TABLE_DATE_COL 被误删 7 个条目
               (cb_issue/cb_rating/cb_share/weekly/monthly/index_weekly/index_monthly)
            ③ 本文件的 CLI 白名单未随新增的 freshness/peek/doctor/ckpt/
               daily-report 更新（2026-09-19 审查发现，已改为动态取全集）
          三次都不是"写错"，而是"改一处时顺手删掉了别的"。

        ⚠ 为什么用"条目数下限"而不是精确匹配:
          精确匹配是脆弱断言（每次新增接口都要改），会被绕过或忽略；
          下限检查只在**异常缩小**时报警 —— 这正是误删的特征。

        ⚠ 判据单一真源（2026-09-19）:
          校验逻辑已抽到 tools/config_check.py，doctor 与本处**共用同一份**
          FLOORS 与判据。若两处各维护一份下限表，就是 R10 揭示的
          "两个本该联动的结构各管一摊" 的复发形态。

        ⚠ 关于 config.py 是否该拆分的结论（2026-09-19 审查）:
          不拆。虽然 1407 行单文件是误删诱因，但拆分会让**关联条目分散**
          （BACKFILL_TARGETS / TABLE_DATE_COL / DB_AUDIT_PKEYS 三处必须同步），
          反而增加漏改风险。更有效的防护是本题断言 + doctor 常驻自检。
        """
        from tools.config_check import check_config

        res = check_config()
        assert res.ok, "配置完整性检查未通过:\n" + res.render()
        return res.summary

    check("配置完整性", r11)

    # ------------------------------------------------------------
    # R12 缺口分析口径一致性（防 freq 漏读造成大规模误报）
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R12 缺口分析口径一致性\n{SEP}")

    def r12():
        """缺口分析的"应有任务"必须与 backfill 的任务计算同源。

        背景（2026-09-19 实证，本会话发现）:
          `db_audit.audit_gaps` 曾**自行重写** by_date 的任务计算，
          漏掉了 `freq` 参数 → weekly 误报缺口 2,057、monthly 误报 2,475，
          合计 4,532 条，占当时"待补 4,551"的 **99.6%**；真缺口
          （margin/margin_detail/hk_hold 各落后的 1 天）被完全淹没。
          另有两类滚动端点漂移误报：by_range 当年区间端点随"今天"变化、
          by_month 月末日随"今天"变化（断点存 20260916、今天算 20260918）。

          这与 R10 揭示的"两个本该联动的结构各管一摊"同源 —— 第 4 次复发
          （① mode↔layout ② BACKFILL_TARGETS↔DAILY_UPDATE_GROUPS
            ③ CLI 注册表↔回归白名单 ④ backfill_spec↔db_audit 任务计算）。

        断言:
          ① `_period_key` 对四种滚动端点的规范化正确（含跨年 ISO 周）
          ② freq≠day 的表，应有任务数必须按**周期**折算而非按交易日枚举
          ③ 有缺口时，db_audit 的 expect 必须等于 build_tasks（单一真源）
        """
        import datetime as _dt

        from common.calendar import open_dates
        from config import BACKFILL_TARGETS
        from fetch.backfill_spec import build_tasks, expected_task_count
        from tools.db.audit import _period_key, audit_gaps

        # ① 周期键规范化
        assert _period_key("20160101|20161231", "by_range", "day") == "20160101"
        assert _period_key("000001.SH|20260918", "by_month", "day") == "000001.SH|202609"
        assert _period_key("20260918", "by_date", "month") == "202609"
        k1 = _period_key("20251231", "by_date", "week")
        k2 = _period_key("20260102", "by_date", "week")
        assert k1 == k2, f"ISO 跨年周规范化错误: {k1} vs {k2}"
        assert _period_key("20260918", "by_date", "day") == "20260918", "按日任务不应被改写"

        # ② freq 表必须按周期折算
        today = _dt.datetime.now().strftime("%Y%m%d")
        n_days = len([d for d in open_dates(start_date="20160101") if d <= today])
        rows = {r["name"]: r for r in audit_gaps(verbose=False)}
        checked = []
        for name, conf in BACKFILL_TARGETS.items():
            freq = conf.get("freq", "day")
            if conf.get("mode") != "by_date" or freq == "day":
                continue
            tasks, kind = build_tasks(name, conf, dry_run=True)
            assert kind == "date" and tasks, f"{name} 任务构建异常"
            assert len(tasks) < n_days * 0.5, (
                f"{name} 应有任务数({len(tasks)})接近交易日数({n_days}) —— "
                f"freq='{freq}' 疑似未被应用（这正是 4,532 条误报的成因）"
            )
            row = rows.get(name)
            if row is not None:
                assert row["expect"] == len(tasks), (
                    f"{name} 口径不一致: db_audit={row['expect']} vs build_tasks={len(tasks)}"
                )
            checked.append(f"{name}(freq={freq},{len(tasks)})")

        # ③ 汇总层：真缺口应远小于误报时代（防再次被淹没）
        #    ⚠ 排除"已声明的历史扩展"（config.HISTORY_BACKFILL_PENDING）:
        #      把 start 往前改是**刻意为之**的真实大缺口，不是口径漂移。
        #      若不排除，断言会持续红灯 → "狼来了" → 真漂移反而被忽视。
        #      未声明的表仍按原阈值严查。
        from config import HISTORY_BACKFILL_PENDING
        from tools.db.audit import GAP_CAT_EXEMPT

        pend = set(HISTORY_BACKFILL_PENDING)
        tot_declared = sum(r["missing"] for r in rows.values() if r["name"] in pend)
        unexplained = {
            r["name"]: r["missing"] for r in rows.values() if r["missing"] and r["name"] not in pend
        }
        tot = sum(unexplained.values())
        # 其中「日更表」的真缺口 —— 这个才是需要关注的（豁免表差额恒定存在）
        daily_tot = sum(
            r["missing"] for r in rows.values() if r["missing"] and r.get("category") == "日更"
        )
        # ⚠ 2026-09-30 修复（R12 长期贴死 500 线；被 fund_basic 截断事故放大到 28,080）:
        #   豁免表（freq=day 但刻意不日更）的差额是**设计性**的 —— db_audit 已按
        #   类别分开呈现、doctor 也只把「日更」计入待关注。把设计性差额塞进同一个
        #   500 预算，会把预算占满（实测正好 500）→ 之后任何真漂移都与之混在一起
        #   （同 HISTORY_BACKFILL_PENDING 的排除理由: 持续红灯 = 狼来了）。
        #   现拆两段断言，设计性底线**单独设上界**，两边都不许静默漂移:
        #     ① 漂移面（日更/周期/其他未声明）: < 500
        #     ② 豁免表设计面: < EXEMPT_GAP_LIMIT
        exempt_gaps = {
            r["name"]: r["missing"]
            for r in rows.values()
            if r["missing"] and r["name"] not in pend and r.get("category") == GAP_CAT_EXEMPT
        }
        exempt_tot = sum(exempt_gaps.values())
        tot_core = tot - exempt_tot
        assert tot_core < 500, (
            f"非豁免缺口总数 {tot_core} 异常偏大 —— 疑似出现新的口径漂移"
            f"（误报时代曾达 4,551）。明细: "
            f"{list(unexplained.items())[:8]}"
            + (
                f" | 另有已声明的历史扩展待补 {tot_declared} 条"
                f"（{sorted(pend)}，见 HISTORY_BACKFILL_PENDING）"
                if tot_declared
                else ""
            )
        )
        # 豁免表设计性底线上界（实测 424 = 15 个 by_code 表 × 28 个源端无数据标的）:
        #   该上界的存在意义 —— 豁免表**也会漂移**，且漂移量级极大:
        #   2026-09-29 fund_basic.parquet 被截到 15,000 行且丢了 market 列时，
        #   本项达 28,004（fund_adj/fund_share 各虚增 13,790）。
        #   只设上界（而非并入 500 预算），既保留"狼来了"防护，又不掩盖事故。
        exempt_gap_limit = 2000
        assert exempt_tot < exempt_gap_limit, (
            f"豁免表差额 {exempt_tot} ≥ {exempt_gap_limit} —— 豁免表也在漂移"
            f"（设计性底线实测 424）。"
            f"2026-09-29 fund_basic 截断事故即此类（曾达 28,004）。明细: "
            f"{list(exempt_gaps.items())[:8]}"
        )
        # ④ single_range 必须只产生 1 个任务（防 db_audit 自行按年切分）
        #    —— 2026-09-20 新增（第 7 次复发的精准断言）:
        #    shibor_lpr 改 single_range 后，db_audit 仍按其**自写的**按年枚举
        #    算成 14 个任务 → 误报"还差 13"（实际只差 1 个请求）。
        #    只看缺口总数抓不到（13 远小于 500 阈值），必须专项断言。
        sr = []
        for name, conf in BACKFILL_TARGETS.items():
            if conf.get("mode") != "by_range" or not conf.get("single_range"):
                continue
            if conf.get("tier") == "X" or conf.get("enabled") is False:
                continue
            tasks, kind = expected_task_count(name, conf)
            assert tasks is not None and len(tasks) == 1, (
                f"{name} 配了 single_range 却算出 {None if tasks is None else len(tasks)} 个任务"
            )
            sr.append(name)

        # ⑤ 逐表比对：db_audit 的"应有"必须等于 expected_task_count（单一真源）
        #    —— 这是"两个结构各管一摊"的**通杀**断言: 任何一处自行重写
        #    都会在此暴露（本次即有缺口的 shibor_lpr 被抓出 14 vs 1）。
        mismatched = []
        et_err = []
        for name, conf in BACKFILL_TARGETS.items():
            if conf.get("tier") == "X" or conf.get("enabled") is False:
                continue
            if conf.get("mode") not in (
                "by_date",
                "by_range",
                "by_period",
                "by_code",
                "by_month",
                "once",
            ):
                continue
            row = rows.get(name)
            if row is None:  # 无缺口的表不进 rows，无从比对
                continue
            try:
                exp, _k = expected_task_count(name, conf)
            except Exception as exc:
                # K 档（§451）：静默 continue ⇒ 该表口径比对被跳过（漏检）。
                et_err.append(name)
                print(
                    f"[regress] expected_task_count 失败 {name}: {type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )
                continue
            if exp is None:
                continue
            if row["expect"] != len(exp):
                mismatched.append(f"{name}: db_audit={row['expect']} vs 真源={len(exp)}")
        assert not mismatched, (
            "db_audit 与 expected_task_count 口径不一致"
            "（'两个结构各管一摊'复发）: " + "; ".join(mismatched)
        )

        return (
            f"(周期键规范化OK | 按周期折算: {'; '.join(checked)} | "
            f"single_range={sr or '无'} | 逐表比对OK | "
            # ⚠ 措辞用「未声明差额」而非「真缺口」（2026-09-22）:
            #   tot 含**豁免表的设计性差额**（那些表刻意不日更，差额恒定存在），
            #   并非"真缺口"。db_audit 现已按类别分开，此处同步用词以免混淆。
            f"当前未声明差额 {tot}"
            f"（漂移面 {tot_core} | 豁免表设计面 {exempt_tot} | "
            f"日更表真缺口 {daily_tot}）"
            + (f" + 已声明历史扩展待补 {tot_declared}" if tot_declared else "")
            + (f" | ⚠ {len(et_err)} 表口径计算失败" if et_err else "")
            + ")"
        )

    check("缺口分析口径一致性", r12)

    # ------------------------------------------------------------
    # R13 by_code 截断防护（防"默认窗口"静默漏数据）
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R13 by_code 截断防护\n{SEP}")

    def r13():
        """两道防线，防"by_code 默认窗口静默截断"复发。

        背景（2026-09-19 实证的真实缺陷）:
          by_code 模式只传 ts_code、不传日期参数。对有**默认行数上限**的接口，
          服务端只返最近 N 行 → 早期数据被静默丢弃。
          而原截断检测写的是 `len(df) == max_rows`：
            服务端上限 3000  ≠  config 配的 5000  →  判据不成立 → 检测**失效**
          → index_dailybasic 库内只有 2014-05 起，而源端实有 2004-01 起
            （**漏 10 年**）。同批真截断还有 fund_share / fx_daily / index_weekly。

        ① 引擎判据：不能退回"只认 max_rows"
        ② 数据基线：库内起点不得晚于实测的源端起点（否则=又漏了）
        """
        from config import (
            MARKET_DATA_DIR,
            SOURCE_START_BASELINE,
            SOURCE_START_BASELINE_COL,
            TABLE_DATE_COL,
        )
        from fetch.base import SUSPECT_CAPS, TRUNC_MAX_ROUNDS, _is_possibly_truncated

        # ① 引擎判据（关键：3000 < 5000 也必须识别）
        assert _is_possibly_truncated(3000, 5000), (
            "判据失效：3000 行（服务端上限 < 配置 5000）未被识别为可能截断 —— "
            "这正是 index_dailybasic 漏 10 年的成因"
        )
        assert _is_possibly_truncated(5000, 5000), "命中配置上限未被识别"
        assert not _is_possibly_truncated(89, 5000), "正常小结果被误判为截断"
        assert not _is_possibly_truncated(0, 5000), "空结果被误判为截断"
        assert 3000 in SUSPECT_CAPS, "SUSPECT_CAPS 缺少 3000（服务端常见上限）"
        assert TRUNC_MAX_ROUNDS > 0, "缺续拉轮数上限（接口忽略 end_date 时会死循环）"

        # ② 数据基线（库内最早不得晚于源端已知起点）
        import os

        import pandas as pd

        bad, checked = [], 0
        unread13: list[str] = []
        for name, floor in SOURCE_START_BASELINE.items():
            d = os.path.join(MARKET_DATA_DIR, name)
            if not os.path.isdir(d):
                continue  # 未建库 → 跳过（不误报）
            files = sorted(f for f in os.listdir(d) if f.endswith(".parquet"))
            if not files:
                continue
            # T1b（§283）：基线值可能是在**另一列**上测的 → 取列优先绑基线测量列，
            # 否则退回 partition 列（TABLE_DATE_COL）。否则换列会假红（forecast 实证）。
            dc = SOURCE_START_BASELINE_COL.get(name) or TABLE_DATE_COL.get(name)
            if not dc:
                continue
            # ⚠ 遍历全部文件取"日期列的最小非空值"，不能只读 files[0]：
            #   ① 某些表的 partition 列存在空值（实证 cb_issue 有 1 行 ann_date 为空，
            #      落成了非年份文件 0000.parquet），直接 min() 会得到 nan；
            #   ② 文件名排序在有非年份文件时不可靠。
            mn = None
            try:
                for f in files:
                    s = pd.read_parquet(os.path.join(d, f), columns=[dc])[dc].dropna()
                    if len(s):
                        v = str(s.min())
                        mn = v if mn is None else min(mn, v)
            except Exception as exc:
                # K 档（§451）：静默 continue 让该表整表跳过 ⇒ 截断漏检。
                unread13.append(os.path.join(d, f))
                print(
                    f"[regress] 分片读取失败 {os.path.join(d, f)}: {type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )
                continue
            if mn is None:
                continue
            checked += 1
            # 自证（§283）：逐表打印 表名/取列/基线/库内最小值 —— 防"取错列"再静默
            _say(f"    [R13] {name}: dc={dc} floor={floor} db_min={mn}")
            if mn > floor:
                bad.append(f"{name}(库内{mn} > 基线{floor})")

        assert not bad, (
            f"以下 by_code 表的库内起点晚于源端已知起点 → 疑似又被截断: {bad}\n"
            f"    → 修复: python main.py backfill --only <表名> --force"
        )
        return (
            f"(引擎判据OK | 数据基线 {checked} 张全部不晚于源端 | "
            f"续拉轮数上限={TRUNC_MAX_ROUNDS}"
            + (f" | ⚠ {len(unread13)} 分片读取失败" if unread13 else "")
            + ")"
        )

    check("by_code 截断防护", r13)

    # ------------------------------------------------------------
    # R14 联查层契约（alt 库 ↔ 主库）
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R14 联查层契约（alt <-> 主库）\n{SEP}")

    def r14():
        """联查层的四处静默失效必须不再复发。

        背景（2026-09-20 首次真实验证发现，全部属"不报错但结果不是你要的"）:
          ① 精确匹配默认 how='left' → 匹配率仅 3.3%，却有输出、不报错，
             极易被当成"联查成功"（实证 5,209 行里只有 174 行真匹配）
          ② 容差匹配的语义方向取决于**传参顺序** → 反了不报错，但结果
             完全不同（实证 876 行 vs 174 行）
          ③ value_on 列名写错 → 静默返回 None，与"该日无数据"无法区分
          ④ value_on 取 `df.columns[0]` 当日期列 → 日期列不在首位时
             全量 NaT → "向前回退"分支**恒失效**、恒返回 None
        """
        import warnings as _w

        import pandas as pd

        from alt.reader import _date_col_of, join_main, read_alt, value_on

        # ---------- ① 低匹配率必须告警（内存构造，不依赖磁盘） ----------
        left = pd.DataFrame({"date": [f"2026010{i}" for i in range(1, 9)], "v": list(range(8))})
        right = pd.DataFrame({"trade_date": ["20260101", "20260102"], "w": [1, 2]})
        with _w.catch_warnings(record=True) as rec:
            _w.simplefilter("always")
            out = join_main(left, right, left_date="date", right_date="trade_date")
            assert len(out) == 8, "left join 应保留左侧全部行"
            assert any("匹配率偏低" in str(x.message) for x in rec), (
                "匹配率 2/8=25% 应触发告警 —— 原缺陷会静默产生 6 行全 NaN"
            )
        # 高匹配率不得误报
        with _w.catch_warnings(record=True) as rec_hi:
            _w.simplefilter("always")
            join_main(left, left.rename(columns={"v": "w"}), left_date="date", right_date="date")
            assert not any("匹配率偏低" in str(x.message) for x in rec_hi), (
                "完全匹配不应触发告警（防误报）"
            )

        # ---------- ② 容差方向必须自动识别（两种顺序结果一致） ----------
        mon = pd.DataFrame(
            {
                "date": ["20260131", "20260228", "20260331", "20260430", "20260531"],
                "pe": [10.0, 11.0, 12.0, 13.0, 14.0],
            }
        )
        day = pd.DataFrame(
            {
                "trade_date": [f"2026{m:02d}{d:02d}" for m in range(1, 7) for d in (1, 15)],
                "px": list(range(12)),
            }
        )
        with _w.catch_warnings(record=True) as rec2:
            _w.simplefilter("always")
            a = join_main(mon, day, left_date="date", right_date="trade_date", tolerance_days=60)
            assert any("方向已自动校正" in str(x.message) for x in rec2), (
                "低频在前时应触发方向校正告警（原缺陷：静默按错方向算）"
            )
        b = join_main(day, mon, left_date="trade_date", right_date="date", tolerance_days=60)
        assert len(a) == len(b) == len(day), (
            f"两种传参顺序结果应一致且等于高频侧行数: {len(a)} vs {len(b)} vs {len(day)}"
        )

        # ---------- ③④ value_on（依赖真实 alt 数据，缺则跳过） ----------
        detail = ""
        try:
            ebs = read_alt("ebs_lg")
        except Exception as exc:
            print(
                f"[regress] read_alt(ebs_lg) 失败（跳过 ③④）: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            ebs = None
        if ebs is not None and len(ebs):
            # ③ 列名写错必须抛 KeyError（不得与"无数据"同样返回 None）
            try:
                value_on("ebs_lg", "20260918", "__不存在的列__")
                raise AssertionError(
                    "列名写错时应抛 KeyError —— 原缺陷静默返回 None，调用方会误判成'那天没数据'"
                )
            except KeyError:
                pass
            # ④ 日期列必须来自 spec，且该表日期列**恰不在首位**（原 bug 触发条件）
            assert _date_col_of("ebs_lg") == "date", "日期列应由 spec 决定"
            assert next(iter(ebs.columns)) != "date", (
                "该表日期列不在首位 —— 正是 columns[0] 取错的触发条件，本断言保证测试有效"
            )
            d_last = str(ebs["date"].max())
            r_exact = value_on("ebs_lg", d_last, "股债利差")
            assert r_exact is not None, "精确命中应返回值"
            # 向前回退：取一个非交易日，应回退到最近一次取值
            d_next = (pd.to_datetime(d_last, format="%Y%m%d") + pd.Timedelta(days=2)).strftime(
                "%Y%m%d"
            )
            r_fb = value_on("ebs_lg", d_next, "股债利差")
            assert r_fb is not None, (
                f"非交易日 {d_next} 应向前回退 —— 原缺陷恒返回 None"
                f"（日期列取成 columns[0] 后全量 NaT）"
            )
            assert r_fb == r_exact, "回退值应等于最近一次取值"
            detail = f" | 真实表回退OK(最新{d_last})"
        else:
            detail = " | alt 库无数据，③④跳过"

        return f"(低匹配率告警OK | 容差方向自动识别OK({len(day)}行) | 列名错抛KeyError{detail})"

    check("联查层契约（alt <-> 主库）", r14)

    # ------------------------------------------------------------
    # R15 权限漏网监控
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R15 权限漏网监控\n{SEP}")

    def r15():
        """「权限漏网」必须被识别、不得重试、且清单可交叉验证。

        背景（2026-09-20 实测发现的缺口）:
          账号有 7 项权限漏网（官方门槛高于本档、实测可调）。一旦平台收紧，
          这些表会**静默断裂**——但原实现里"无权限"与"网络故障/接口改名/
          参数写错"走**同一条路径**：
            · 返回值都是 None（调用方无法区分）
            · 都在"其他错误"分支重试（实测 5 次请求 / 18.5 秒，纯浪费）
            · 体检只报"数据落后 N 天"，不报原因
          → 结果：分辨不出"漏网被修复"还是"拉取问题"。
        """
        from config import BACKFILL_TARGETS, DAILY_UPDATE_EXTRA, LEAKY_PERMISSIONS
        from fetch.base import (
            _is_permission_error,
            _is_rate_limit_error,
            clear_permission_denied,
            permission_denied_count,
            ts_call_with_retry,
        )

        # ---------- ① 判据：只认无权限，不误伤限频/其他 ----------
        perm = [
            "抱歉，您没有接口(daily)访问权限，请参考 https://...",
            "抱歉，您没有接口(fund_portfolio)访问权限，权限的具体详情访问：...",
        ]
        not_perm = [
            "抱歉，您访问接口(daily)频率超限(200次/分钟)，具体频次详情：...",
            "抱歉，您访问接口(shibor_lpr)频率超限(1次/小时)",
            "抱歉，请指定正确的接口名",
            "HTTPConnectionPool(host='api.tushare.pro'): Read timed out",
            "Expecting value: line 1 column 1 (char 0)",
        ]
        for m in perm:
            assert _is_permission_error(m), f"未识别为无权限: {m[:40]}"
            assert not _is_rate_limit_error(m), f"无权限被误判为限频: {m[:40]}"
        for m in not_perm:
            assert not _is_permission_error(m), f"误判为无权限: {m[:40]}"

        # ---------- ② 引擎行为：无权限**不重试**（对照实验） ----------
        class _Pro:
            def __init__(self, err):
                self.err, self.calls = err, 0

            def __getattr__(self, _name):
                def _f(**_kw):
                    self.calls += 1
                    raise Exception(self.err)

                return _f

        class _Lim:
            def wait(self, *_a, **_k):
                pass

            def record(self, *_a, **_k):
                pass

            def check_daily(self, *_a, **_k):
                return True

        clear_permission_denied()

        # 组 A：权限错误 —— 期望"只调 1 次"（不重试）
        pa = _Pro("抱歉，您没有接口(daily)访问权限")
        ra = ts_call_with_retry(pa, "daily", _Lim(), {}, verbose=False)
        assert ra is None, "权限错误应返回 None"
        assert pa.calls == 1, (
            f"★ 权限错误被重试了 {pa.calls} 次 —— 应只调 1 次"
            f"（权限是永久性错误，实测重试 5 次白等 18.5 秒）"
        )

        # 组 B：普通错误 —— 期望"重试多次"（反向对照，防过度修复）
        pb = _Pro("HTTPConnectionPool: Read timed out")
        rb = ts_call_with_retry(pb, "daily", _Lim(), {}, verbose=False, max_retries=3)
        assert rb is None, "普通错误最终也应返回 None"
        assert pb.calls > 1, (
            f"★ 普通错误只调了 {pb.calls} 次 —— 网络故障是**临时性**的，"
            f"应当重试；一刀切不重试会丢失自愈能力"
        )

        # ---------- ③ 记录器可用 ----------
        assert permission_denied_count() == 1, (
            f"权限拒绝应被记录 1 次，实得 {permission_denied_count()}"
        )
        clear_permission_denied()
        assert permission_denied_count() == 0, "clear 后应归零"

        # ---------- ④ 清单与表定义交叉验证 ----------
        known = set(BACKFILL_TARGETS) | set(DAILY_UPDATE_EXTRA)
        assert LEAKY_PERMISSIONS, "漏网清单不应为空"
        bad_name = [k for k in LEAKY_PERMISSIONS if k not in known]
        assert not bad_name, (
            f"漏网清单含未定义的接口名 {bad_name} —— 监控会空转（与判重键'键名必须真实存在'同源）"
        )
        need = {"claimed", "kind", "use", "alt", "monitor"}
        bad_fld = [k for k, v in LEAKY_PERMISSIONS.items() if not need <= set(v.keys())]
        assert not bad_fld, f"漏网清单缺字段 {bad_fld}（需要 {need}）"

        n_mon = sum(1 for v in LEAKY_PERMISSIONS.values() if v["monitor"])
        return (
            f"(判据OK: 无权限{len(perm)}例识别/限频与网络{len(not_perm)}例不误伤 | "
            f"★权限错误不重试(1次调用) vs 普通错误重试({pb.calls}次) | "
            f"记录器OK | 清单{len(LEAKY_PERMISSIONS)}项 "
            f"表名全合法/字段齐全/其中{n_mon}项纳入告警)"
        )

    check("权限漏网监控", r15)

    # ------------------------------------------------------------
    # R16 dry-run 零副作用（2026-09-30 T6 事故防再犯）
    # 注: 派单文里写作「R13」，但 R13 已被 by_code 截断防护占用（见上），
    #     故按现有编号顺延为 R16。
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R16 dry-run 零副作用\n{SEP}")

    def _meta_fingerprint(meta_dir):
        """metadata/ 目录指纹: 相对路径 + 大小 + mtime_ns（逐文件）。

        2026-09-29 事故的直接观测面就是「这个目录被动过」——
        指纹比对是最短判据（不依赖任何模块自述"我没写"）。
        """
        out = []
        for root, _dirs, files in os.walk(meta_dir):
            for fn in files:
                p = os.path.join(root, fn)
                st = os.stat(p)
                out.append((os.path.relpath(p, meta_dir), st.st_size, st.st_mtime_ns))
        return sorted(out)

    def r16():
        """dry-run 必须零请求、零写入（元数据段）。

        背景（2026-09-29 22:35 真实事故）:
          用 `python -m fetch.full_download --dry-run` 做重建估算 —— 行情段被
          download_one_api 的 dry_run 拦住，但元数据段 fetch_metadata()
          无 dry_run 参数、无条件真请求 + 真写 → 覆盖写坏 fund_basic.parquet
          （15,000 行残缺表: 无 market 列、场内基金缺约 1,700 只）→
          连锁把 R12 的缺口虚增 13,790（fund_adj/fund_share 各一份）。
        本检查把「dry-run 零副作用」焊进回归: 任何命令漏保护 → 直接红。
        """
        import contextlib
        import inspect
        import tempfile

        import fetch.full_download as fd
        from config import META_DIR
        from fetch.base import RateLimiter as RealLimiter

        # ---------- ① 保护必须在位: fetch_metadata 有 dry_run 参数 ----------
        params = inspect.signature(fd.fetch_metadata).parameters
        assert "dry_run" in params, "fetch_metadata 丢了 dry_run 参数（保护被移除）"
        assert params["dry_run"].default is False, (
            "dry_run 默认值必须为 False（非干跑行为不得改变）"
        )

        # ---------- ② spy: 真请求会被记下（计数后抛错, 不触网） ----------
        calls = []

        class _SpyPro:
            def __getattr__(self, name):
                def _f(*_a, **_k):
                    calls.append(name)
                    raise AssertionError(f"dry-run 触发了真实请求: pro.{name}")

                return _f

        spy_limiters = []

        class _SpyLimiter(RealLimiter):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                spy_limiters.append(self)

        def _probe(phase, dry_run=True):
            """跑一次 run_download（注入 spy），返回观测四元组"""
            before = _meta_fingerprint(META_DIR)
            buf = io.StringIO()
            del calls[:]
            del spy_limiters[:]
            _orig_pro, _orig_lim = fd.get_pro, fd.RateLimiter
            fd.get_pro, fd.RateLimiter = (lambda: _SpyPro()), _SpyLimiter
            try:
                with contextlib.redirect_stdout(buf):
                    fd.run_download(phase=phase, dry_run=dry_run)
            finally:
                fd.get_pro, fd.RateLimiter = _orig_pro, _orig_lim
            return (
                buf.getvalue(),
                before,
                _meta_fingerprint(META_DIR),
                [lim.total_requests for lim in spy_limiters],
            )

        # ---------- ③ 主判据: dry-run(phase=all) 零请求零写入 ----------
        out, before, after, reqs = _probe("all")
        assert "[DRY-RUN]" in out, "dry-run 未打印 [DRY-RUN] 计划"
        assert not calls, f"★ dry-run 期间发生真实 API 调用: {calls[:3]}（保护失效）"
        assert reqs and all(n == 0 for n in reqs), (
            f"★ dry-run 期间限频器记录到请求: {reqs}（保护失效）"
        )
        assert before == after, (
            f"★ dry-run 改动了 metadata/ —— 变化={[x for x in after if x not in before][:3]}"
        )

        # ---------- ④ 判据自证: 指纹能识别新增/改写（临时目录上验, 不碰真数据）----------
        with tempfile.TemporaryDirectory() as td:
            f0 = _meta_fingerprint(td)
            with open(os.path.join(td, "x.parquet"), "wb") as f:
                f.write(b"1")
            f1 = _meta_fingerprint(td)
            with open(os.path.join(td, "x.parquet"), "wb") as f:
                f.write(b"2222")
            f2 = _meta_fingerprint(td)
        assert f0 != f1, "指纹判据失效: 新增文件未被识别"
        assert f1 != f2, "指纹判据失效: 文件被改写（大小变化）未被识别"

        # ---------- ⑤ 反向对照: 同一 spy 在非 dry-run 下**必须**发出请求 ----------
        #   证明"零请求"是 dry_run 的功劳，而不是 spy 失灵 / 阶段为空导致的假绿。
        _out2, _b2, _a2, _ = _probe("meta", dry_run=False)
        assert calls, "非 dry-run 下 spy 一次都没被调用 —— 对照实验无效（判据存疑）"
        assert _b2 == _a2, "非 dry-run 的反向对照不应改动 metadata/（spy 会抛错）"
        n_non_dry = len(calls)

        return (
            f"(metadata 指纹 {len(after)} 文件不变 | dry-run 零 API 调用/零请求 | "
            f"[DRY-RUN] 计划已打印 | 反向对照: 非 dry-run 真调 {n_non_dry} 次 | "
            f"指纹判据自证OK)"
        )

    check("dry-run 零副作用", r16)

    # ------------------------------------------------------------
    # R17 基金历史起点对账（EE-FUND-1 B1）
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R17 基金历史起点对账（check_fund_history）\n{SEP}")

    def r17():
        """check_fund_history 必须正确跑 fund_daily × 场内基金，并与 known_gaps 完全对账。

        基线外置：tools/db/data/known_gaps.json。
        一次调用覆盖 strict 与 detail，避免四表扫描两次（O-6）。
        scope=fund_daily：只对账 fund_daily 一表，避免 fund_nav/adj/share 存量缺口干扰。

        §25 纪律（禁止「基线归零=放行」逃生口）:
          ① detail 返回且含 fund_daily 键（A/B/S）
          ② fund_daily 未登记缺口 A/B 必须**精确等于** known_gaps.A/B
          ③ 注册表 source_empty 必须与实测逐码一致：
             - 注册码当前必须仍为 0 行（库内补到数据而注册表未清 → 红）
             - 当前每个 0 行码要么在 A（计入基线）要么在 S（注册），不得有第三态
          ④ strict rc 与当前 A/B 一致（有未登记缺口→1，否则→0；S 不触发）
          ⑤ 场内基金基数 ≥ known_gaps.market_e_count（只对下降告警；新增只 info）
        """
        import json as _json
        import os as _os

        from tools.check_coverage import check_fund_history

        # 读 known_gaps.json 基线
        _kg_path = _os.path.join(_os.path.dirname(__file__), "db", "data", "known_gaps.json")
        with open(_kg_path, encoding="utf-8") as _f:
            _kg = _json.load(_f)
        fd_expected = _kg["fund_daily"]["A"]
        fd_expected_b = _kg["fund_daily"]["B"]
        registered = set(_kg["fund_daily"].get("source_empty", []))
        registered_late = set(_kg["fund_daily"].get("source_late_start", []))
        _baseline_count = _kg.get("market_e_count", 0)

        # ⑤ 基数 ≥ 基线（只对下降告警；新增基金只 info 不红）
        import pandas as _pd

        from common.paths import META_DIR as _MD

        _basic = _pd.read_parquet(
            _os.path.join(_MD, "fund_basic.parquet"), columns=["market", "ts_code"]
        )
        _markete_count = (_basic["market"] == "E").sum()
        if _markete_count > _baseline_count:
            print(
                f"  [info] 场内基金新增 {_markete_count - _baseline_count} 只，"
                f"请更新 known_gaps.market_e_count={_markete_count}"
            )
        else:
            assert _markete_count >= _baseline_count, (
                f"场内基数漂移: market=E 现有 {_markete_count} 只 < 基线 {_baseline_count}"
            )

        # ① detail 返回 + ②③④ 一次调用覆盖（scope=fund_daily）
        rc, detail = check_fund_history(strict=True, return_detail=True, scope="fund_daily")
        assert isinstance(detail, dict), f"return_detail 应返回 dict, 实际 {type(detail)}"
        assert "fund_daily" in detail, f"detail 应含 fund_daily, 实际键={set(detail.keys())}"

        fd = detail["fund_daily"]
        a_fd = {tc for tc, _ in fd["A"]}
        b_fd = {tc for tc, _, _ in fd["B"]}
        s_fd = {tc for tc, _ in fd["S"]}
        sb_fd = {tc for tc, _, _ in fd["SB"]}

        # ② 未登记可执行缺口精确命中基线
        assert len(a_fd) == fd_expected, (
            f"fund_daily A 漂移: 实测 {len(a_fd)} ≠ known_gaps {fd_expected}；"
            f"未登记缺口不得用归零基线绕过（§25）"
        )
        assert len(b_fd) == fd_expected_b, (
            f"fund_daily B 漂移: 实测 {len(b_fd)} ≠ known_gaps {fd_expected_b}"
        )

        # ③ 注册表逐码一致性：注册码必须仍为 0 行（stale_registered 为空）
        stale = set(fd.get("stale_registered", []))
        assert not stale, (
            f"source_empty 注册表失真：{len(stale)} 只库内已有数据仍登记为源端空: "
            f"{sorted(stale)[:5]}"
        )
        # S 桶实测集合必须等于注册表
        assert s_fd == registered, (
            f"S 桶与注册表不一致: S-S_reg={sorted(s_fd - registered)[:5]} "
            f"reg-S={sorted(registered - s_fd)[:5]}"
        )

        # ③b 晚起点注册表逐码一致性 + 无 stale
        stale_l = set(fd.get("stale_late", []))
        assert not stale_l, (
            f"source_late_start 注册表失真：{len(stale_l)} 只 gap 已消失仍登记: "
            f"{sorted(stale_l)[:5]}"
        )
        assert sb_fd == registered_late, (
            f"SB 桶与注册表不一致: SB-reg={sorted(sb_fd - registered_late)[:5]} "
            f"reg-SB={sorted(registered_late - sb_fd)[:5]}"
        )

        # ④ strict rc 与未登记缺口一致
        has_gap = len(a_fd) > 0 or len(b_fd) > 0
        assert rc == (1 if has_gap else 0), f"strict rc 断言失败: rc={rc} has_gap={has_gap}"

        return (
            f"fund_daily | A={len(a_fd)} B={len(b_fd)} "
            f"S={len(s_fd)}(源端空) SB={len(sb_fd)}(晚起点)"
            f"| strict rc={rc} | 基数 {_markete_count} ≥ 基线 {_baseline_count}"
        )

    check("基金历史起点对账", r17)

    # ------------------------------------------------------------
    # R18 backfill --codes-file / --force-listed 语义（EE-FUND-2 A1，dry-run 级）
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R18 backfill codes-file 语义（dry-run 级，零网络）\n{SEP}")

    def r18():
        """backfill --codes-file + --force-listed 语义验证（dry-run，零网络零写盘）。

        判据:
          C1: codes-file 非法行 → 非零退出
          C3: --force-listed → pending=len(清单)；不加 → pending<len(清单)
          C5: --codes-file 与 by_date 目标（fund_adj）同用 → 非零退出
          C4: 主 checkpoint 无新增键（hash 不变）
        """
        import hashlib as _hl
        import os as _os
        import subprocess as _sp
        import tempfile as _tf

        from config import MARKET_DATA_DIR

        _main = _os.path.join(_os.path.dirname(__file__), "..", "main.py")
        _main = _os.path.abspath(_main)
        _py = sys.executable

        # 主 checkpoint 基线 hash（C4）
        _cp = _os.path.join(MARKET_DATA_DIR, ".backfill_checkpoint.json")
        _cp_hash_before = None
        if _os.path.exists(_cp):
            with open(_cp, "rb") as _f:
                _cp_hash_before = _hl.sha256(_f.read()).hexdigest()

        def _run_backfill(args_list, check=False):
            _r = _sp.run(
                [_py, _main, "backfill", *args_list],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            return _r.returncode, _r.stdout, _r.stderr

        # 合法清单（3 只：A 类 / B 类 / 7 位码）
        _codes = "508000.SH\n161010.SZ\n1610221.SZ\n"
        with _tf.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as _f:
            _f.write(_codes)
            _legal = _f.name
        try:
            # C3: 加 --force-listed → pending == 3
            _rc, _out, _ = _run_backfill(
                ["--only", "fund_daily", "--codes-file", _legal, "--force-listed", "--dry-run"]
            )
            assert _rc == 0, f"force-listed dry-run 应成功, rc={_rc}"
            _pending_force = None
            for _line in _out.splitlines():
                if "fund_daily" in _line and "待跑=" in _line:
                    import re as _re

                    _m = _re.search(r"待跑=\s*(\d+)", _line)
                    if _m:
                        _pending_force = int(_m.group(1))
            assert _pending_force == 3, f"force-listed 应 pending=3, 实际 {_pending_force}"

            # C3: 不加 --force-listed → pending < 3（库内已有被跳过）
            _rc, _out, _ = _run_backfill(
                ["--only", "fund_daily", "--codes-file", _legal, "--dry-run"]
            )
            assert _rc == 0, f"non-force dry-run 应成功, rc={_rc}"
            _pending_plain = None
            for _line in _out.splitlines():
                if "fund_daily" in _line and "待跑=" in _line:
                    _m = _re.search(r"待跑=\s*(\d+)", _line)
                    if _m:
                        _pending_plain = int(_m.group(1))
            assert _pending_plain is not None, "未找到 pending 行"
            assert _pending_plain < 3, f"不加 force-listed 应 pending<3, 实际 {_pending_plain}"

            # C5: by_date 目标（非 allow_codes_file 特例）+ codes-file → 非零退出
            _rc, _out, _ = _run_backfill(
                ["--only", "fund_div", "--codes-file", _legal, "--dry-run"]
            )
            assert _rc != 0, f"fund_div + codes-file 应 fail-closed, rc={_rc}"
        finally:
            _os.unlink(_legal)

        # C1: 非法行 → 非零退出
        _bad = "508000.SH\nBADCODE.SH\n161010.SZ\n"
        with _tf.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as _f:
            _f.write(_bad)
            _bad_path = _f.name
        try:
            _rc, _out, _ = _run_backfill(
                ["--only", "fund_daily", "--codes-file", _bad_path, "--dry-run"]
            )
            assert _rc != 0, f"非法行应 fail-closed, rc={_rc}"
        finally:
            _os.unlink(_bad_path)

        # C4: 主 checkpoint hash 不变
        if _cp_hash_before is not None:
            with open(_cp, "rb") as _f:
                _cp_hash_after = _hl.sha256(_f.read()).hexdigest()
            assert _cp_hash_after == _cp_hash_before, "主 checkpoint 被 codes-file dry-run 污染"

        return (
            f"C1非法行fail-closed | C3 force={_pending_force}/plain={_pending_plain} "
            f"| C5 fund_div阻断 | C4 checkpoint 无污染"
        )

    check("backfill codes-file 语义", r18)

    # ------------------------------------------------------------
    # R19 fund_nav / fund_adj / fund_share 注册表强一致（EE-FUND-4 G2 + EE-FUND-6 扩展，禁归零绕过）
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R19 nav/adj/share 注册表强一致（EE-FUND-4 + EE-FUND-6）\n{SEP}")

    def r19():
        """fund_nav / fund_adj / fund_share 的未登记缺口与注册表逐码强一致。

        与 R17 同纪律（§25 双向校验），scope 逐表对账：
          ① A/B 实测精确等于 known_gaps.<table>.A/B（回填完成后应 0/0）
          ② S 桶 == source_empty 注册表；stale_registered 为空
          ③ SB 桶 == source_late_start 注册表；stale_late 为空
          ④ strict rc 与未登记 A/B 一致

        扩展（§35 EE-FUND-6）：fund_share 首次建立注册表后纳入同等断言，
        确保 universe 完整性（A=0），堵住"新表漏硬化"回归风险。
        """
        import json as _json
        import os as _os

        from tools.check_coverage import check_fund_history

        _kg_path = _os.path.join(_os.path.dirname(__file__), "db", "data", "known_gaps.json")
        with open(_kg_path, encoding="utf-8") as _f:
            _kg = _json.load(_f)

        parts = []
        for _t in ("fund_nav", "fund_adj", "fund_share"):
            _exp_a = _kg[_t]["A"]
            _exp_b = _kg[_t]["B"]
            _reg = set(_kg[_t].get("source_empty", []))
            _reg_late = set(_kg[_t].get("source_late_start", []))

            _rc, _det = check_fund_history(strict=True, return_detail=True, scope=_t)
            _d = _det[_t]
            _a = {tc for tc, _ in _d["A"]}
            _b = {tc for tc, _, _ in _d["B"]}
            _s = {tc for tc, _ in _d["S"]}
            _sb = {tc for tc, _, _ in _d["SB"]}

            assert len(_a) == _exp_a, f"{_t} A 漂移: 实测 {len(_a)} ≠ 基线 {_exp_a}（禁归零绕过）"
            assert len(_b) == _exp_b, f"{_t} B 漂移: 实测 {len(_b)} ≠ 基线 {_exp_b}"
            assert not _d.get("stale_registered"), (
                f"{_t} source_empty 注册表失真: {_d['stale_registered'][:5]}"
            )
            assert not _d.get("stale_late"), (
                f"{_t} source_late_start 注册表失真: {_d['stale_late'][:5]}"
            )
            assert _s == _reg, f"{_t} S 桶≠注册表: {sorted(_s ^ _reg)[:5]}"
            assert _sb == _reg_late, f"{_t} SB 桶≠注册表: {sorted(_sb ^ _reg_late)[:5]}"
            _has_gap = len(_a) > 0 or len(_b) > 0
            assert _rc == (1 if _has_gap else 0), f"{_t} strict rc={_rc} 与缺口态 {_has_gap} 不一致"
            parts.append(f"{_t} A={len(_a)}/B={len(_b)}/S={len(_s)}/SB={len(_sb)}")

        return " | ".join(parts)

    check("nav/adj 注册表强一致", r19)

    # ------------------------------------------------------------
    # R20 7 位幽灵码护栏 + 注册表声明一致性（EE-FUND-5）
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R20 幽灵码护栏 + 声明一致性（EE-FUND-5）\n{SEP}")

    def r20():
        """7 位 .SZ/.SH 畸形码必须在 fund_basic / 四表 parquet / 注册表中 0 残留；
        source_empty_count 声明必须与数组等长；market_e_count 与 fund_basic 实测一致；
        （§37 G-B3）若某表有 source_empty_evidence，则逐码配对 + probe_rows==0 +
        status 与 fund_basic 一致。

        背景：tushare fund_basic market=E 返回 18 个分级子份额 7 位码
        （150001.SZ→1500011.SZ），本体系场内 universe 只认 6 位；
        full_download.py 白名单护栏防日更复活，本断言防任何路径回潮。
        evidence 断言（§37）：逐码探针注册表（EE-FUND-6 起），防 evidence 静默破坏。
        """
        import glob as _glob
        import json as _json
        import os as _os
        import re as _re

        import pandas as _pd

        from common.paths import MARKET_DATA_DIR as _ROOT
        from common.paths import META_DIR as _MD

        # [A4] 本正则只管**场内** 7 位畸形码。fund_basic 另有 240 个 7 位 `.OF`
        #  （market='O'，全 status='D'），其中 74,883 行已在 fund_nav，
        #  属真实历史基金、**设计内保留**，不在本护栏范围。
        _ghost = _re.compile(r"^\d{7}\.(SZ|SH)$")

        # ① fund_basic 0 残留 + market=E 复算 + status 索引（evidence 断言用）
        _basic = _pd.read_parquet(
            _os.path.join(_MD, "fund_basic.parquet"), columns=["ts_code", "market", "status"]
        )
        _basic_ghost = _basic.loc[_basic["ts_code"].astype(str).str.match(_ghost)]
        assert len(_basic_ghost) == 0, (
            f"fund_basic 残留 {len(_basic_ghost)} 个 7 位码: "
            f"{sorted(_basic_ghost['ts_code'].astype(str))[:5]}"
        )
        _e_actual = int((_basic["market"] == "E").sum())

        # ② 四表 parquet 0 残留
        for _t in ("fund_daily", "fund_nav", "fund_adj", "fund_share"):
            _n = 0
            for _fp in _glob.glob(_os.path.join(_ROOT, _t, "*.parquet")):
                _d = _pd.read_parquet(_fp, columns=["ts_code"])
                _n += int(_d["ts_code"].astype(str).str.match(_ghost).sum())
            assert _n == 0, f"{_t} parquet 残留 {_n} 行 7 位码"

        # ③ 注册表 0 残留 + ④ count 声明一致 + ⑤ evidence 校验（§37 G-B3）+ ⑥ market_e_count 一致
        _kg_path = _os.path.join(_os.path.dirname(__file__), "db", "data", "known_gaps.json")
        with open(_kg_path, encoding="utf-8") as _f:
            _kg = _json.load(_f)
        # fund_basic status 字典（evidence 断言用；统一 nan/"<NA>"→"nan"）
        _basic_stat = {}
        for _, _r in _basic.iterrows():
            _sc = str(_r["status"]) if _r["status"] is not None else "nan"
            if _sc in ("<NA>", "None", "nan", ""):
                _sc = "nan"
            _basic_stat[str(_r["ts_code"])] = _sc
        for _t in ("fund_daily", "fund_nav", "fund_adj", "fund_share"):
            _entry = _kg.get(_t, {})
            for _k in ("source_empty", "source_late_start"):
                _arr = _entry.get(_k, [])
                _bad = [c for c in _arr if _ghost.match(str(c))]
                assert not _bad, f"{_t}.{_k} 残留幽灵码: {_bad[:5]}"
            if "source_empty_count" in _entry:
                assert _entry["source_empty_count"] == len(_entry.get("source_empty", [])), (
                    f"{_t}.source_empty_count={_entry['source_empty_count']} "
                    f"≠ 数组 {len(_entry.get('source_empty', []))}"
                )
            # §37 G-B3：evidence 校验（兼容两种格式：dict 老格式 + list 新格式）
            # ① 码集配对（无条件）；② probe_rows==0 / ③ status 一致（字段存在时才断言）
            _ev = _entry.get("source_empty_evidence")
            if _ev is not None:
                if isinstance(_ev, dict):
                    _ev_items = [(str(k), v) for k, v in _ev.items()]
                else:  # list
                    _ev_items = [(str(e.get("ts_code", "")), e) for e in _ev if e.get("ts_code")]
                _ev_codes = {tc for tc, _ in _ev_items if tc}
                _se_codes = {str(c) for c in _entry.get("source_empty", [])}
                assert _ev_codes == _se_codes, (
                    f"{_t}.evidence 码集≠source_empty: 差集={sorted(_ev_codes ^ _se_codes)[:5]}"
                )
                for _tc, _v in _ev_items:
                    if "probe_rows" in _v:
                        assert int(_v["probe_rows"]) == 0, (
                            f"{_t}.evidence[{_tc}].probe_rows={_v['probe_rows']} ≠ 0"
                        )
                    if "status" in _v:
                        _st = str(_v.get("status", "")).strip()
                        if _st in ("<NA>", "None", ""):
                            _st = "nan"
                        _fb_st = _basic_stat.get(_tc, "nan")
                        assert _st == _fb_st, (
                            f"{_t}.evidence[{_tc}].status={_st} ≠ fund_basic={_fb_st}"
                        )
        assert _kg.get("market_e_count") == _e_actual, (
            f"market_e_count={_kg.get('market_e_count')} ≠ fund_basic 实测 {_e_actual}"
        )

        # ⑦ C-3（§421）：source_empty / source_empty_dates 双向断言
        #   遍历注册表全部条目（当前 10 表 9,144 码 + 12 表 707 天），不硬编码表名。
        from config import BACKFILL_TARGETS as _BT
        from config import DAILY_UPDATE_EXTRA as _DUE

        _cp_path = _os.path.join(_ROOT, ".backfill_checkpoint.json")
        _cp = {}
        if _os.path.exists(_cp_path):
            with open(_cp_path, encoding="utf-8") as _f:
                _cp = _json.load(_f)
        _c3 = registry_vs_disk_assert(_kg, _ROOT, lambda t: _BT.get(t) or _DUE.get(t), _cp)

        return (
            f"fund_basic E={_e_actual} 无幽灵码；四表 parquet/注册表 0 残留；"
            f"count 声明全一致；evidence 全表配对；{_c3}"
        )

    check("幽灵码护栏+声明一致", r20)

    # R21 fund_daily 码集 ⊆ fund_basic market=E（EE-FUND-9A）
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R21 fund_daily 场内码纯度（EE-FUND-9A）\n{SEP}")

    def r21():
        """fund_daily parquet 所有 ts_code 必须是 fund_basic market='E' 场内码。

        背景：158008.OF 场外基金混入场内 fund_daily（与 158008.SZ 100% 重复）。
        根因：DAILY_UPDATE_EXTRA.fund_daily by_date 路径取全市场，不走 resolve_codes
        的 market=E 过滤。护栏已在 fetch/backfill.py by_date on_result 里，
        本断言是第二道防线——任何路径写入后必须校验。

        ⚠ 仅限 fund_daily。fund_nav / fund_adj / fund_share 含 .OF 合法
        （场外基金有净值/分红/份额，但无日线行情）。
        """
        import glob as _glob
        import os as _os

        import pandas as _pd

        from common.paths import MARKET_DATA_DIR as _ROOT
        from common.paths import META_DIR as _MD

        # fund_basic market=E 集
        _basic = _pd.read_parquet(
            _os.path.join(_MD, "fund_basic.parquet"), columns=["ts_code", "market"]
        )
        _e_set = set(_basic[_basic["market"] == "E"]["ts_code"])

        # fund_daily 全码
        _daily_codes = set()
        for _fp in _glob.glob(_os.path.join(_ROOT, "fund_daily", "*.parquet")):
            _d = _pd.read_parquet(_fp, columns=["ts_code"])
            _daily_codes.update(_d["ts_code"].unique())

        # 违规码：在 fund_daily 但不在 market=E
        _bad = sorted(_daily_codes - _e_set)
        assert not _bad, f"fund_daily 有 {len(_bad)} 个非 market=E 码: {_bad[:10]}"

        # 且违规码还应在 fund_basic 的 market=O 里（理论上），
        # 如果不在 fund_basic 里就是更严重的幽灵码
        _all_basic = set(_basic["ts_code"])
        _ghost_like = [c for c in _bad if c not in _all_basic]
        assert not _ghost_like, (
            f"fund_daily 有 {len(_ghost_like)} 个不在 fund_basic 的幽灵码: {_ghost_like[:5]}"
        )

        return f"fund_daily distinct={len(_daily_codes)} ⊆ market=E={len(_e_set)}；零场外/幽灵码"

    check("fund_daily 场内码纯度", r21)

    # R22 派生补表一致性（EE-FUND-9B）
    # ------------------------------------------------------------
    _say(f"\n{SEP}\n  R22 派生补表一致性（EE-FUND-9B）\n{SEP}")

    def r22():
        """derived/fund_basic_patch.parquet ↔ fund_basic market=E 强一致：
        行数=E 行数、early 计数=92 稳定、status NaN **集合**=登记表逐码相等。

        背景：§30 构建补表时未过滤 7 位幽灵码，派单声称 2963 行实为 2945+18。
        执行方清 18 幽灵码修正后，补表应与 fund_basic market=E 严格对齐。
        status NaN 的语义（2026-11-03 §291 F3-b 升级）：不是"计数 ≤28"，
        而是与 `known_gaps.fund_basic_status_nan` **集合相等** —— 多一个/少一个都红。
        该登记表 = 源端实证为空者（旧 24 ＋ 新 32；其中 3 个源端有值的已回填为 L）。
        """
        import json as _json
        import os as _os

        import pandas as _pd

        from common.paths import META_DIR as _MD

        _patch_path = os.path.join(config.MARKET_DATA_DIR, "derived", "fund_basic_patch.parquet")
        assert _os.path.exists(_patch_path), f"派生补表缺失: {_patch_path}"
        _patch = _pd.read_parquet(_patch_path)

        # ① 行数 = fund_basic market=E
        _basic = _pd.read_parquet(
            _os.path.join(_MD, "fund_basic.parquet"), columns=["ts_code", "market"]
        )
        _e_set = set(_basic[_basic["market"] == "E"]["ts_code"])
        assert len(_patch) == len(_e_set), (
            f"补表行数 {len(_patch)} ≠ fund_basic market=E {len(_e_set)}"
        )

        # ② 补表码集 = market=E
        _patch_set = set(_patch["ts_code"])
        assert _patch_set == _e_set, f"补表码集≠market=E: 差集={sorted(_patch_set ^ _e_set)[:5]}"

        # ③ early 计数稳定=92（封转开首笔行情早于 list_date）
        _early_ct = int((_patch["early_days"] > 0).sum())
        assert _early_ct == 92, f"early_days>0 = {_early_ct} ≠ 92（可能封转开样本变了）"

        # ④ status NaN：**集合**必须等于 known_gaps.fund_basic_status_nan（逐码对账）
        #    原判据"计数 ≤ 28"会被任一新增/漏登记糊弄；集合相等多一个少一个都红。
        if "status" in _patch.columns:
            _na_mask = _patch["status"].isna() | (
                _patch["status"].astype(str).isin(["", "nan", "<NA>", "None"])
            )
            _na_set = {str(c) for c in _patch.loc[_na_mask, "ts_code"]}
            _kg_path = _os.path.join(_os.path.dirname(__file__), "db", "data", "known_gaps.json")
            with open(_kg_path, encoding="utf-8") as _f:
                _kg = _json.load(_f)
            _exp = {str(c) for c in _kg.get("fund_basic_status_nan", [])}
            assert _na_set == _exp, (
                f"补表 status NaN 集合 ≠ known_gaps.fund_basic_status_nan: "
                f"多={sorted(_na_set - _exp)[:5]} 少={sorted(_exp - _na_set)[:5]}"
            )

        return (
            f"补表 {len(_patch)} 行↔E universe 对齐；early=92 稳定；"
            f"status NaN 集合={len(_na_set)} 与登记表逐码相等"
        )

    check("派生补表一致性", r22)


# ------------------------------------------------------------
# 入口
# ------------------------------------------------------------
if __name__ == "__main__":
    # 保证中文输出不因控制台编码报错
    try:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    except Exception:
        pass
    n_ok, n_fail = run()
    sys.exit(0 if n_fail == 0 else 1)
