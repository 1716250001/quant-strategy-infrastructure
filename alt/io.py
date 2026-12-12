# -*- coding: utf-8 -*-  # noqa: A005 —— alt.io 为包内模块（alt/io.py），包限定引用，不与标准库冲突
"""
alt/io.py — alt 库落盘层（日期归一化 + 复用主库存储设施）
==========================================================
职责：
  1. 把 akshare 返回的 DataFrame **归一化**成与主库同构的形态
     （日期列 → 'YYYYMMDD' 字符串；枚举列注入；按日型注入日期）
  2. 按 spec.layout 落盘（复用 common/parquet_store 的 merge_append /
     upsert_by_year，零改动）
  3. **路径硬保护**：任何写入前校验目标在 alt 授权区，绝不触碰主库

复用说明（不重复造轮子）：
  common.parquet_store.merge_append   —— 单文件"读→concat→去重→写回"
  common.parquet_store.upsert_by_year —— 按年分区批量落盘
"""

import os
from datetime import datetime

import pandas as pd

from alt.config import (
    ALT_DATA_DIR,
    alt_table_dir,
    assert_writable,
    normalize_date_series,
)
from alt.spec import TableSpec
from common.dtypes import coerce_float_cols  # DB-R1: 上移 common/，此处保留 re-export
from common.parquet_store import merge_append, upsert_by_year
from common.paths import ensure_dir
from common.reader import detect_layout


# ============================================================
# 一、归一化
# ============================================================
def resolve_subset(df: pd.DataFrame, spec: TableSpec):
    """校验去重键列是否存在；缺失则回退全列判重（并告警）。

    为什么必须校验：按年分区下一个文件含全市场，若主键列名写错（akshare
    列名可能随版本变化），会造成"同一天数据被整批删除"的静默故障。
    """
    if spec.subset in (None, "*"):
        return "*", None
    cols = spec.subset if isinstance(spec.subset, list) else [spec.subset]
    missing = [c for c in cols if c not in df.columns]
    if missing:
        return "*", (f"去重键列缺失 {missing} → 回退全列判重（实际列: {list(df.columns)[:12]}）")
    return list(cols), None


def _info_first_cols(df: pd.DataFrame, spec: TableSpec) -> list:
    """info_first 的「信息量」列：价格四列 → 回退 core_metric_cols → 空。

    D-1 细化（REQ-20261210-01 §3.2）：qvix 的 core_metric_cols 只有 close，
    无法区分「两行 close 都有值、但一行缺 H/L」的情况，故优先用价格四列。
    """
    cols = [c for c in ("open", "high", "low", "close") if c in df.columns]
    if cols:
        return cols
    return [c for c in (spec.core_metric_cols or []) if c in df.columns]


def _fmt_dup_row(row: pd.Series, spec: TableSpec) -> str:
    """被丢弃行的「日期 + O/H/L/C」文本（供 warnings 留痕）"""

    def _v(col):
        if col not in row.index:
            return "—"
        v = row[col]
        try:
            return "NaN" if pd.isna(v) else f"{float(v):g}"
        except (TypeError, ValueError):
            return str(v)

    d = row[spec.date_col] if spec.date_col in row.index else "?"
    return f"{d} O={_v('open')} H={_v('high')} L={_v('low')} C={_v('close')}"


def _dedupe_info_first(df: pd.DataFrame, sub, spec: TableSpec):
    """批内去重（spec.dup_keep="info_first"）：信息量多者优先，并列取首行。

    规则（REQ-20261210-01 §3.2 / D-1）：
      · 「信息量」= `open/high/low/close` 中**实际存在列**的非空个数；
        四列都不存在时回退 core_metric_cols，仍无则视为并列（取首行）；
      · 按信息量降序、**稳定**取首行（mergesort + 原行号次序，并列必然取首行）；
      · 去重后**恢复原行序**（落盘顺序与源端一致，不受排序影响）。

    返回: (去重后 DataFrame, 被丢弃行描述列表)
    """
    if not len(df):
        return df, []
    info_cols = _info_first_cols(df, spec)
    if sub == "*" or not isinstance(sub, list):
        keys = list(df.columns)  # 全列判重（与 resolve_subset 的 "*" 语义一致）
    else:
        keys = [c for c in sub if c in df.columns]
        if len(keys) != len(sub):
            keys = list(df.columns)  # 键列缺失 → 回退全列（同上）

    tmp = df.copy()
    tmp["__pos__"] = range(len(tmp))
    tmp["__info__"] = tmp[info_cols].notna().sum(axis=1) if info_cols else 0
    ordered = tmp.sort_values(["__info__", "__pos__"], ascending=[False, True], kind="mergesort")
    keep_pos = ordered.drop_duplicates(subset=keys, keep="first")["__pos__"]
    keep_set = set(keep_pos)
    dropped = tmp[~tmp["__pos__"].isin(keep_set)]
    out = tmp[tmp["__pos__"].isin(keep_set)].sort_values("__pos__")
    lines = [_fmt_dup_row(row, spec) for _, row in dropped.iterrows()]
    return out.drop(columns=["__pos__", "__info__"]).reset_index(drop=True), lines


def _drop_all_empty_rows(df: pd.DataFrame, spec: TableSpec) -> pd.DataFrame:
    """丢弃「判定列全部为空」的行（spec.drop_empty_rows=True 时用）。

    判定列：优先**实际存在**的 open/high/low/close；四列都不存在时回退
    spec.core_metric_cols（REQ-20261210-04：ebs_lg 无价格列，靠核心两列
    「沪深300指数」「股债利差」兜底，否则本函数对它是 no-op）。
    两处都没有可判定列时不丢任何行。
    """
    cols = [c for c in ("open", "high", "low", "close") if c in df.columns]
    if not cols:
        cols = [c for c in (spec.core_metric_cols or []) if c in df.columns]
    if not cols:
        return df.reset_index(drop=True)
    return df.dropna(subset=cols, how="all").reset_index(drop=True)


def normalize(
    df: pd.DataFrame, spec: TableSpec, req_date: str | None = None, enum_value: str | None = None
):
    """把原始返回归一化为落盘形态。

    返回: (df_normalized, warnings: list[str])
    """
    warns = []
    if df is None or len(df) == 0:
        return pd.DataFrame(), warns

    out = df.copy()

    # 1) 列重命名（spec.rename）
    if spec.rename:
        exist = {k: v for k, v in spec.rename.items() if k in out.columns}
        if exist:
            out = out.rename(columns=exist)

    # 2) 日期列处理
    if not spec.has_date:
        # 无日期表（如城市清单、监测点表）：不做日期处理
        pass
    elif spec.inject_date:
        # 按日型接口：源数据不含日期，用请求日期注入
        if not req_date:
            warns.append("该表需注入日期但未提供 req_date → 跳过日期列")
        else:
            out[spec.date_col] = str(req_date)
    else:
        src = spec.src_date_col or spec.date_col
        if src not in out.columns:
            warns.append(
                f"源日期列 '{src}' 不存在（实际列: {list(out.columns)[:12]}） → 跳过日期归一化"
            )
        else:
            norm = normalize_date_series(out[src])
            bad = norm.isna().sum()
            if bad:
                warns.append(f"日期列 '{src}' 有 {bad} 行无法解析，已置空")
            out[spec.date_col] = norm
            if src != spec.date_col:
                out = out.drop(columns=[src])

    # 2b) 常量列注入（EE-FUND-12 新增，2026-10-21）
    #     日期处理之后、枚举注入之前（§56.4 约束）。
    #     空 dict = 完全跳过（71 张现有表行为零变化）。
    #     特殊值 "__TODAY__" → 运行日 "YYYYMMDD"；其他值原样写入。
    if spec.inject_const:
        today = datetime.now().strftime("%Y%m%d")
        for col, val in spec.inject_const.items():
            actual_val = today if val == "__TODAY__" else val
            out[col] = actual_val

    # 3) 枚举列注入（enum 模式必须，否则不同枚举值的同日数据会互相判重）
    if spec.mode == "enum" and spec.enum_col:
        out[spec.enum_col] = enum_value if enum_value is not None else ""
    elif spec.mode == "enum" and not spec.enum_col:
        warns.append("enum 模式但未指定 enum_col → 多组数据可能互相判重")

    # 3b) 强制字符串列（处理语义混杂列，避免落盘时类型推断冲突）
    #     实测：market_activity 的 value 列含 3937.0 / '75.41%' / 时间戳，
    #     首次落盘定型为 double 后，再追加含 '%' 的行会转换失败 → 分区写入失败。
    for c in spec.force_str_cols or []:
        if c in out.columns:
            out[c] = out[c].astype(str)

    # 3c) **强制浮点列**（v1.2 外盘接入，2026-10-11；spec.coerce_float_cols）
    #     实测：hk_qfq_factor 的 qfq_factor 源 dtype=str（akshare 字符串形态）——
    #     不转则 ① 下游 `close × factor` 报错 ② 跨批 schema 冲突（分区写入失败）。
    if spec.coerce_float_cols:
        out = coerce_float_cols(out, spec.coerce_float_cols)

    # 4) 丢弃日期列为空的行（避免落盘后无法关联）
    if spec.date_col in out.columns:
        before = len(out)
        out = out[out[spec.date_col].notna()]
        if len(out) < before:
            warns.append(f"丢弃 {before - len(out)} 行日期为空的记录")

    # 5) **本批数据自身去重**（⚠ 高价值修复，实测踩坑）
    #    背景：源端会返回重复行（实测 stock_buffett_index_lg 5,212 行中自带
    #    13 行重复、stock_a_below_net_asset 自带 7 行），而复用的
    #    common.parquet_store.merge_append 有两条路径：
    #      · 新文件路径 → 直接 to_parquet，**不去重** → 源端重复直接入库
    #      · 已存在路径 → 去重后算 added，**added<=0 时直接 return 不写盘**
    #    两者叠加的后果：首次写入把重复带进去之后，后续每次更新算出的 added
    #    都是负值 → **该表此后永远不再写盘，静默冻结**（不报错、日志显示 ok）。
    #    故必须在**进入落盘前**就保证每批数据自身无重复，
    #    使 added 的计算不受源端重复干扰。
    #
    #    ⚠ 2026-10-11 联动评估（三轮审查 E-02）：merge_append 已补**值级变更
    #    检测** —— 同键值修正（行数不增）现在会落盘。但**本步骤仍然必需**：
    #    它管的是另一条路径（源端重复导致的 added<0 与首次写入自带重复）。
    #    merge_append 对"行数减少"仍保守不写盘（不做静默删行），
    #    故入库前自去重是本表唯一的防线，不得删除。
    #
    #    REQ-20261210-01（2026-12-11）：保留方向按 spec.dup_keep 分派——
    #      · "last"（默认，其余 93 张）＝ 现行为，零变化；
    #      · "info_first"（qvix 日频 9 张）＝ 价格四列非空数多者优先、并列取首行。
    #        **禁止**按"较新/mtime/行号靠后"判定：20261102 两行中行号靠后的
    #        那条实为 11-04 日线；本方向只作用于**批内**，跨批同日覆盖仍由
    #        merge_append 的 keep="last" 决定（新批修正值必须生效）。
    #    被丢弃行（日期 + O/H/L/C）写入 warnings，使 step4 日志可见。
    sub, _ = resolve_subset(out, spec)
    if len(out):
        before = len(out)
        if spec.dup_keep == "info_first":
            out, dropped = _dedupe_info_first(out, sub, spec)
            for line in dropped[:20]:
                warns.append(f"[批内去重] 丢弃 {line}")
            if len(dropped) > 20:
                warns.append(f"[批内去重] …其余 {len(dropped) - 20} 行同类丢弃（详见汇总计数）")
        elif sub == "*":
            out = out.drop_duplicates(keep="last")
        else:
            cols = [c for c in sub if c in out.columns]
            if len(cols) == len(sub):
                out = out.drop_duplicates(subset=cols, keep="last")
        if len(out) < before:
            if spec.dup_keep == "info_first":
                warns.append(
                    f"本批数据去重：{before} → {len(out)} 行"
                    f"（源端重复行，已按 {sub} 判重 + info_first 保留信息量大者）"
                )
            else:
                warns.append(
                    f"本批数据去重：{before} → {len(out)} 行（源端重复行，已按 {sub} 去重）"
                )

    # 6) 哨兵行剔除 + 升序归一化（spec 级开关，严禁按表名模糊匹配）
    #    源为日期降序 + 哨兵行（港股 1900-01-01 / 美股 1970-01-01）在尾。
    #    剔除与排序解耦：
    #      (a) 当且仅当 spec.strip_sentinel=True 时执行 date < "19900101" 剔除；
    #      (b) 排序一律执行（凡 date_col 存在），与 spec 开关无关。
    #
    #    ⚠ 三次设计教训：
    #    ① §88 P0 回归：原用 "表名含 qfq_factor" 匹配 → 破坏已上线的 hk_qfq_factor
    #      （2,785 只全部有 1900-01-01 哨兵行，expand_qfq_factor 的 asof backward 依赖）
    #    ② §98 E-R3：us_qfq_factor strip_sentinel=True 把 1 哨兵 + 12 条真实公司行动全删
    #      → 改 False（哨兵是"首个公司行动之前所有日期的基准因子"）
    #    ③ §102 E-R5：排序被耦合进 if strip_sentinel 块 → strip_sentinel=False 后排序一起失效
    #      → 两侧升序状态相反（us 降序 vs hk 升序）。修：排序解耦，凡 date_col 存在即升序
    #
    #    当前两侧 strip_sentinel 均为 False，哨兵行原样入库；排序一律执行，哨兵行自然排到最前。

    # (a) 哨兵剔除（仅 strip_sentinel=True 时）
    if spec.strip_sentinel and spec.date_col in out.columns:
        before_qfq = len(out)
        out = out[out[spec.date_col] >= "19900101"].copy()  # 剔除哨兵（str 比较）
        if len(out) < before_qfq:
            warns.append(
                f"[strip_sentinel] {spec.name} 哨兵行剔除：{before_qfq} → {len(out)} 行（⚠ 确认非真实公司行动）"
            )

    # (b) 升序排序（与 strip_sentinel 解耦，凡 date_col 存在即执行）
    #
    #    ⚠ §104 E-R5 P0 回归（2026-10-24）：上一版**硬编码** ["symbol", date_col] 排序键，
    #      而 alt 库 76 张表中 62 张的主键是 subset="*"（大盘指数/宏观单序列表），
    #      这些表**没有 symbol 列** → normalize 直接抛 KeyError: 'symbol'
    #      （其中 61 张走 17:30 日更 ⇒ 全库 82% 的表跑不动）。
    #      教训：改共享模块时，排序键必须**按列自适应**，不得假定 symbol 普遍存在。
    #
    #    排序键自适应（E-3-R4）：
    #      ① symbol 在列中 → 以 symbol 为分组键（多标的表：先标的、后日期）
    #      ② 否则若 spec.subset 为列表 → 取其中**非日期**主键列作分组键
    #         （如 enum 表的 indicator / period；均为小基数枚举，排序稳定）
    #      ③ 兜底 → 仅按 date_col 排序（大盘指数/宏观单序列，行为等价于"按日期升序"）
    #    三种情形最终都含 date_col，保证"日期升序"这一不变量恒成立。
    if spec.date_col in out.columns:
        keys = []
        if "symbol" in out.columns:
            keys.append("symbol")
        if isinstance(spec.subset, list):
            for c in spec.subset:
                if c != spec.date_col and c in out.columns and c not in keys:
                    keys.append(c)
        keys.append(spec.date_col)
        out = out.sort_values(keys).reset_index(drop=True)

    return out.reset_index(drop=True), warns


# ============================================================
# 二、落盘
# ============================================================
def table_path(
    spec: TableSpec,
    req_date: str | None = None,
    year: str | None = None,
    dest_dir: str | None = None,
):
    """目标文件路径（single → {table}/{table}.parquet；by_year → {table}/{YYYY}.parquet）。

    dest_dir（v1.2 新增）：目标根目录覆盖——供 list 引擎 `--rebuild`
    写**影子目录** `{table}__new/` 用（ADR-15；None = 表的常规目录）。
    """
    d = dest_dir or alt_table_dir(spec.name)
    if spec.layout == "by_year":
        y = year or (str(req_date)[:4] if req_date else None)
        if not y:
            raise ValueError(f"{spec.name}: by_year 布局需要 req_date 或 year")
        return os.path.join(d, f"{y}.parquet")
    return os.path.join(d, f"{spec.name}.parquet")


# ============================================================
# 落盘前 QC（§159 R10-D1/D2）：只告警、不阻断（老大 2026-10-27 批准）
# ------------------------------------------------------------
# D1：价格类列出现负值、或零值占比 >5% ⇒ 打 [QC] WARNING
#     （来源：外盘排查中"入库无任何价格合理性校验"）
# D2：added<=0 ⇒ 打 [QC] WARNING
#     （来源：added<=0 时 merge_append 直接 return，长期为 0 即"静默冻结"）
# ⚠ 两者都**不改变写入行为**——只为把静默问题变成日志里的可见行。
# ============================================================
QC_PRICE_COLS = ("open", "high", "low", "close", "price", "最新价")


def qc_price_warnings(df: pd.DataFrame, spec) -> list:
    """价格合理性检查（负值 / 零值占比），返回告警文本列表。"""
    warns = []
    for c in QC_PRICE_COLS:
        if c not in df.columns:
            continue
        s = pd.to_numeric(df[c], errors="coerce").dropna()
        if not len(s):
            continue
        n_neg = int((s < 0).sum())
        zero_ratio = float((s == 0).mean())
        if n_neg:
            warns.append(f"[QC] {spec.name}.{c} 负值 {n_neg} 行（价格不应为负）")
        if zero_ratio > 0.05:
            warns.append(
                f"[QC] {spec.name}.{c} 零值占比 {zero_ratio:.1%} > 5%（停牌占位或源端异常）"
            )
    return warns


def qc_added_warning(result: dict, spec) -> None:
    """D2：added<=0 留痕（不阻断）。

    REQ-20261210-01：区分「值修正已落盘（changed=True, added=0）」与「本批无变更」——
    改判重键后同日值修正不会再让行数增长，原文案会把修正误报成「冻结」。
    """
    if result.get("dry_run"):
        return
    if result.get("added", 0) <= 0:
        if result.get("changed"):
            msg = f"[QC] {spec.name} added=0 但值修正已落盘（行数未增，changed=True）"
        else:
            msg = (
                f"[QC] {spec.name} added={result.get('added', 0)} "
                f"（本批无新增/无变更；若持续为 0 该表可能已静默冻结）"
            )
        result.setdefault("warnings", []).append(msg)
        print(msg)


def _assert_unique_key(target: str, subset: list, result: dict) -> None:
    """写入后重读目标文件，断言 subset 唯一（REQ-20261210-01 §3.4 主闸门）。

    不唯一 → errors + ok=False（backfill 不 mark_done、step4 逐表 FAIL 可见）；
    唯一 → 静默（零输出）。
    """
    try:
        chk = pd.read_parquet(target)
    except Exception as exc:
        result["errors"].append(
            f"写入后复读失败（无法断言 {'/'.join(subset)} 唯一）：{type(exc).__name__}: {exc}"
        )
        result["ok"] = False
        return
    cols = [c for c in subset if c in chk.columns]
    if len(cols) != len(subset):
        result["errors"].append(
            f"写入后复读缺少判重键 {subset}（实际列: {list(chk.columns)[:12]}） → 无法断言唯一"
        )
        result["ok"] = False
        return
    dup = chk[chk.duplicated(subset=cols, keep=False)]
    if not len(dup):
        return
    counts = dup.groupby(cols, dropna=False).size().sort_values(ascending=False)
    parts = []
    for k, n in counts.head(5).items():
        key_vals = k if isinstance(k, tuple) else (k,)
        parts.append(f"{'/'.join(str(x) for x in key_vals)}（{int(n)} 行）")
    more = f" 等 {len(counts)} 个键" if len(counts) > 5 else ""
    result["errors"].append(
        f"同日重复 {len(dup)} 行：{'、'.join(parts)}{more}"
        f"（写入后按 {'/'.join(cols)} 断言唯一失败 → 请检查批内去重与源端重复）"
    )
    result["ok"] = False


def save(
    df: pd.DataFrame,
    spec: TableSpec,
    req_date: str | None = None,
    dry_run: bool = False,
    dest_dir: str | None = None,
):
    """按 spec 落盘。dry_run=True 时只做校验与预演，不写任何文件。

    返回: dict(ok, rows, added, path, errors, warnings, dry_run)

    dest_dir（v1.2 新增）：目标根目录覆盖（None = 表常规目录）；
      供 list 引擎 `--rebuild` 的影子目录（`{table}__new/`）使用。
      路径硬保护 `assert_writable` 对影子目录同样生效（同在 alt 授权区）。

    ⚠ 硬性前置条件：spec.date_col 必须在 df 中存在。
       若源日期列名与 spec.src_date_col 不符（akshare 改列名/猜错），
       日期列不会被归一化 → 落盘后无日期列 → 下游读取静默失败。
       因此这里必须**报错而非告警**（实测踩坑：曾出现"文件写成了但
       日期列名是『时间』不是『date』"的静默故障）。
    """
    result = {
        "table": spec.name,
        "ok": False,
        "rows": 0,
        "added": 0,
        "changed": False,
        "path": "",
        "errors": [],
        "warnings": [],
        "dry_run": dry_run,
    }

    if df is None or len(df) == 0:
        result["warnings"].append("空数据，跳过")
        return result

    result["rows"] = len(df)

    # ── D1：价格合理性（只告警，不阻断）────────────────────────
    for _w in qc_price_warnings(df, spec):
        result["warnings"].append(_w)
        print(_w)

    # ── 硬校验：日期列必须存在（否则数据不可用）─────────────────
    # 例外：spec.has_date=False 的表本就没有日期列（如城市清单），跳过校验
    if spec.has_date and spec.date_col not in df.columns:
        hint = f"（spec.src_date_col={spec.src_date_col!r}）"
        result["errors"].append(
            f"日期列 '{spec.date_col}' 在落盘数据中不存在{hint} "
            f"→ 拒绝写入。实际列: {list(df.columns)[:12]}"
            f"\n    修复：核对 akshare 返回的实际日期列名，更正 spec.src_date_col"
            f"；若该表本无日期列，应设 has_date=False"
        )
        return result

    subset, warn = resolve_subset(df, spec)
    if warn:
        result["warnings"].append(warn)

    # ── P0-5 空行治理（仅 spec.drop_empty_rows=True；REQ-20261210-01 §3.5）──
    #    判定列全为空的行在落盘前丢弃（有 OHLC 列时按价格四列，否则回退
    #    spec.core_metric_cols，见 _drop_all_empty_rows）：
    #    ① 阻断源端空桩（如 k.csv 2026/11/19 全空行）在恢复日被回写；
    #    ② 阻断空行覆盖本地有值行（改键后 merge_append 以新行覆盖同日旧行）。
    #    整批全空 → 不写盘、不进 QC 告警（是源端空批，不是冻结）。
    if spec.drop_empty_rows:
        _n_all = len(df)
        df = _drop_all_empty_rows(df, spec)
        _n_empty = _n_all - len(df)
        if _n_empty:
            result["warnings"].append(
                f"丢弃 {_n_empty} 行全空行（open/high/low/close 全为空，未落盘）"
            )
        if len(df) == 0:
            result.update(ok=True, rows=0, added=0, changed=False)
            result["warnings"].append("本批全部为空行，未写入")
            return result
        result["rows"] = len(df)

    # 无日期表：强制走 single 布局，直接合并写回
    if not spec.has_date:
        target = table_path(spec, dest_dir=dest_dir)
        result["path"] = target
        if dry_run:
            result["ok"] = True
            result["warnings"].append("[dry-run] 将写入单文件（无日期表）")
            return result
        assert_writable(target)
        ensure_dir(os.path.dirname(target))
        _changed, added = merge_append(target, df, subset=subset)
        result.update(ok=True, added=added, changed=_changed)
        qc_added_warning(result, spec)
        return result

    if spec.layout == "by_year":
        years = df[spec.date_col].astype(str).str[:4].unique()
        target_dir = dest_dir or alt_table_dir(spec.name)
        target = table_path(spec, req_date=req_date, year=years[0], dest_dir=dest_dir)
        result["path"] = target_dir + os.sep + "{YYYY}.parquet"
        if dry_run:
            result["ok"] = True
            result["warnings"].append(f"[dry-run] 将写入 {len(years)} 个年度分区: {sorted(years)}")
            return result
        # 路径硬保护
        assert_writable(target)
        ensure_dir(target_dir)
        sort_by = subset[0] if isinstance(subset, list) else spec.date_col
        st = upsert_by_year(df, target_dir, date_col=spec.date_col, subset=subset, sort_by=sort_by)
        # ⚠ 必须检查 fail：upsert_by_year 遇到分区写入异常会**捕获并计数**，
        #   若此处只看 added 就会"写入失败但报 OK"（实测：market_activity 的
        #   value 列混有 '75.41%' 字符串导致分区转换失败，却仍返回 OK）。
        n_fail = st.get("fail", 0)
        if n_fail:
            result["errors"].append(
                f"按年分区写入失败 {n_fail} 个（共 {st.get('partitions', 0)} 成功）"
                f" → 数据未完整落盘，请检查列类型是否一致"
            )
            return result
        result.update(ok=True, added=st.get("added", 0))
        qc_added_warning(result, spec)
        return result

    # single 布局
    target = table_path(spec, dest_dir=dest_dir)
    result["path"] = target
    if dry_run:
        if spec.date_col not in df.columns:
            result["errors"].append(f"[dry-run] 日期列 '{spec.date_col}' 不存在 → 实跑时会被拒绝")
            return result
        result["ok"] = True
        result["warnings"].append(f"[dry-run] 将写入单文件 {os.path.basename(target)}")
        return result
    assert_writable(target)
    ensure_dir(os.path.dirname(target))
    sort_by = spec.date_col if spec.date_col in df.columns else None
    _changed, added = merge_append(target, df, subset=subset, sort_by=sort_by)
    result.update(ok=True, added=added, changed=_changed)
    # ── 后置唯一性断言（主闸门；仅显式声明且 subset 为列表的表）──
    #    9 张 qvix 日频：写入后重读，同日重复 → ok=False（backfill 不 mark_done）。
    if spec.assert_unique_key and isinstance(subset, list):
        _assert_unique_key(target, subset, result)
    qc_added_warning(result, spec)
    return result


# ============================================================
# 三、读取（统一入口在 alt.reader，此处仅保留布局/清单工具）
# ============================================================
def read_alt(*args, **kwargs):
    """【已废弃 · 委托】读取统一走 alt.reader.read_alt。

    历史上 io 与 reader 各有一份同功能实现（前者直读、后者是主入口），
    易造成"改一处漏一处"。现收敛为单一实现：本函数仅做转发，
    保留它是为了不破坏可能存在的旧调用方。
    """
    from alt.reader import read_alt as _read

    return _read(*args, **kwargs)


def alt_layout(table: str) -> str:
    """alt 库某表的布局（none=尚未建）"""
    return detect_layout(table, root=ALT_DATA_DIR)


def alt_tables() -> list:
    """alt 库中已存在的表（目录名）"""
    if not os.path.isdir(ALT_DATA_DIR):
        return []
    out = []
    for n in sorted(os.listdir(ALT_DATA_DIR)):
        d = os.path.join(ALT_DATA_DIR, n)
        if os.path.isdir(d) and not n.startswith("_"):
            if any(f.endswith(".parquet") for f in os.listdir(d)):
                out.append(n)
    return out
