# -*- coding: utf-8 -*-
"""common/factor_value.py — 最小 factor_value 存储 / 加载 / 构建（REQ-20261215-01）
================================================================================

契约（机读真源见 config/tables.py §7e / config/paths.py::FACTOR_VALUE_DIR）
---------------------------------------------------------------------------
- 8 列 schema：factor_name, factor_version, sym, value_dt, available_at, value,
  source_table, db_version；主键 (factor_name, factor_version, sym, value_dt)。
- 落点：{FACTOR_VALUE_DIR}/factor_name=<name>/factor_version=<ver>/year=<value_dt[:4]>.parquet
  + 每版本一份 `_manifest.json`；全量重建（不增量追加），旧快照不保留。
- 版本规则：`<name>.v<k>`；定义/口径/字段/过滤变化才升版本；源数据修订 →
  版本不变、全量重建、manifest 的 db_version 与源表签名变化。
- 重建触发：force / manifest 缺失或源表签名变化 / 升版本；**非财务表导致
  db_version.json bump 不触发重建、不报 stale**（签名只看财务源表文件元数据）。
- 口径 caveat：available_at = ann_date + 1 交易日为保守近似（**非严格 bitemporal**，
  全库无 ingest_ts）；fina_indicator 为单版本存量，**历史修订不可回放**。
- loader 只读、不自动重建；stale 默认 stderr 告警，strict=True 抛 FactorValueStaleError。
- ETF/无财务数据不造行；loader 显式传入 symbols 且结果为空时返回 8 列空 DataFrame
  并置 attrs["reason"] = "NO_FINANCIAL_DATA"（不抛错、不填 0/NaN 行）。
"""

import hashlib
import json
import math
import os
import re
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

import config
from common import reader

FACTOR_VALUE_COLUMNS = (
    "factor_name",
    "factor_version",
    "sym",
    "value_dt",
    "available_at",
    "value",
    "source_table",
    "db_version",
)
FACTOR_BUILDER_VERSION = "factor_value.builder.v1"
# REQ-20261221-01：通用契约常量单源 = config/tables.py §7h
AVAILABLE_AT_RULES = config.AVAILABLE_AT_RULES
FACTOR_NAME_PATTERN = config.FACTOR_NAME_PATTERN
FACTOR_VERSION_TEMPLATE = config.FACTOR_VERSION_TEMPLATE
FACTOR_REGISTRY = config.FACTOR_REGISTRY
_FACTOR_NAME_RE = re.compile(FACTOR_NAME_PATTERN)
VALIDATOR_CHECK_IDS = (
    "manifest_exists",
    "manifest_fields",
    "identity_matches_dir",
    "partitions_match_disk",
    "partition_sha256",
    "rows_and_range",
    "date_calendar_valid",
    "available_at_open_day",
    "available_at_order",
    "value_finite",
    "pk_unique",
    "schema_columns_dtypes",
    "source_table_in_manifest",
    "db_version_consistent",
    "available_at_rule_valid",
)
ROE_FACTOR_NAME = "roe_yearly"
ROE_FACTOR_VERSION_DEFAULT = "roe_yearly.v1"
ROE_FACTOR_VERSION_RE = re.compile(r"^roe_yearly\.v\d+$")
# OBS-20261217-03 / REQ-20261217-02：revenue_yoy 名称/默认版本/源字段单源
# = config/tables.py §7f（不再双处硬编码；CF2 断言两处一致）。
REVENUE_YOY_FACTOR_NAME = config.REVENUE_YOY_FACTOR_NAME
REVENUE_YOY_FACTOR_VERSION_DEFAULT = config.REVENUE_YOY_FACTOR_VERSION_DEFAULT
REVENUE_YOY_FACTOR_VERSION_RE = re.compile(rf"^{re.escape(REVENUE_YOY_FACTOR_NAME)}\.v\d+$")
REVENUE_YOY_SOURCE_FIELD = config.REVENUE_YOY_SOURCE_FIELD

_TZ8 = timezone(timedelta(hours=8))
_RE8 = re.compile(r"^\d{8}$")
_STRING_COLUMNS = (
    "factor_name",
    "factor_version",
    "sym",
    "value_dt",
    "available_at",
    "source_table",
    "db_version",
)


class FactorValueStaleError(RuntimeError):
    """manifest 源表签名与当前主库不一致且 strict=True。"""


class FactorValueValidationEnvError(RuntimeError):
    """validator 输入环境错误（trade_cal 缺失/不可读/缺列），CLI 映射 rc=2。"""


def _non_empty_str(x):
    return isinstance(x, str) and bool(x.strip())


def _validate_factor_name(factor_name):
    """名称正则校验（拒路径分隔符/`..`/大写等），非法抛 ValueError。"""
    if not isinstance(factor_name, str) or not _FACTOR_NAME_RE.fullmatch(factor_name):
        raise ValueError(
            f"factor_name 必须匹配 {FACTOR_NAME_PATTERN}，收到 {factor_name!r}"
        )


def _version_pattern(factor_name):
    return re.compile(FACTOR_VERSION_TEMPLATE.format(factor_name=re.escape(factor_name)))


def _validate_factor_version(factor_name, factor_version):
    """版本正则校验：必须为 `<factor_name>.v<k>`，非法抛 ValueError。"""
    _validate_factor_name(factor_name)
    if not isinstance(factor_version, str) or not _version_pattern(factor_name).fullmatch(
        factor_version
    ):
        raise ValueError(
            f"factor_version 必须匹配 ^{factor_name}\\.v\\d+$，收到 {factor_version!r}"
        )


def _finite_float(value):
    """标量 → 有限 float；None/NA/不可转/NaN/inf 一律返回 None。"""
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _empty_factor_frame():
    return pd.DataFrame(
        {
            "factor_name": pd.Series(dtype="string"),
            "factor_version": pd.Series(dtype="string"),
            "sym": pd.Series(dtype="string"),
            "value_dt": pd.Series(dtype="string"),
            "available_at": pd.Series(dtype="string"),
            "value": pd.Series(dtype="float64"),
            "source_table": pd.Series(dtype="string"),
            "db_version": pd.Series(dtype="string"),
        }
    )


def compute_source_signatures(tables, market_root=None) -> dict[str, dict]:
    """源表签名（重建 / stale 共用；只读文件元数据 + 主日期列最大值）。

    返回 {table: {"rows": int, "max_ann_date": str|None, "digest": str}}；
    digest 为文件元数据摘要（year/rows/size/mtime_ns），非逐字节内容哈希（控制读放大）；
    不读取、不包含 db_version.json（非财务表 bump 不影响签名）。
    REQ-20261221-01：主日期列泛化——逐文件优先 `ann_date`，否则 `trade_date`，否则跳过；
    `max_ann_date` 字段名保持不变（兼容旧 manifest），非财务源表承载其主日期列最大值。
    """
    root = Path(market_root or config.MARKET_DATA_DIR)
    out = {}
    for table in tables:
        tdir = root / table
        files = sorted(tdir.glob("*.parquet")) if tdir.is_dir() else []
        entries = []
        total_rows = 0
        max_ann_date = None
        for p in files:
            st = p.stat()
            pf = pq.ParquetFile(p)
            rows = int(pf.metadata.num_rows)
            entries.append(
                {
                    "year": p.stem,
                    "rows": rows,
                    "size": int(st.st_size),
                    "mtime_ns": int(st.st_mtime_ns),
                }
            )
            total_rows += rows
            names = pf.schema_arrow.names
            if "ann_date" in names:
                date_col = "ann_date"
            elif "trade_date" in names:
                date_col = "trade_date"
            else:
                date_col = None
            if date_col is not None:
                s = pd.read_parquet(p, columns=[date_col])[date_col]
                s = s.dropna().astype("string").str.strip()
                s = s[(s != "") & s.notna()]
                if len(s):
                    mx = str(s.max())
                    if max_ann_date is None or mx > max_ann_date:
                        max_ann_date = mx
        digest = hashlib.sha256(
            json.dumps(entries, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        out[table] = {
            "rows": total_rows,
            "max_ann_date": max_ann_date,
            "digest": digest,
        }
    return out


def write_factor_value(
    df,
    *,
    factor_name,
    factor_version,
    db_version,
    source_tables,
    root=None,
    available_at_rule=None,
) -> dict:
    """校验并按 year=<value_dt[:4]> 全量原子写入 factor_value，返回 manifest dict。

    `available_at_rule` 缺省取 `config.AVAILABLE_AT_RULE`（既有 2 因子行为零变更），
    须 ∈ `config.AVAILABLE_AT_RULES`；写入 `manifest.policy.available_at_rule`。
    """
    if not isinstance(df, pd.DataFrame):
        raise ValueError("write_factor_value: df 必须为 DataFrame")
    _validate_factor_name(factor_name)
    _validate_factor_version(factor_name, factor_version)
    if available_at_rule is None:
        available_at_rule = config.AVAILABLE_AT_RULE
    if available_at_rule not in config.AVAILABLE_AT_RULES:
        raise ValueError(
            "write_factor_value: available_at_rule 必须 ∈ "
            f"{list(config.AVAILABLE_AT_RULES)}，收到 {available_at_rule!r}"
        )
    if len(df.columns) != len(FACTOR_VALUE_COLUMNS) or set(df.columns) != set(FACTOR_VALUE_COLUMNS):
        raise ValueError(
            f"write_factor_value: df 列集合必须恰为 8 列 {list(FACTOR_VALUE_COLUMNS)}，"
            f"实际 {list(df.columns)}"
        )
    if not _non_empty_str(db_version):
        raise ValueError(f"write_factor_value: db_version 必须为非空字符串，收到 {db_version!r}")
    if not isinstance(source_tables, dict) or not source_tables:
        raise ValueError("write_factor_value: source_tables 必须为非空 dict")
    revision_policy = {}
    for table in source_tables:
        if table not in config.REVISION_POLICY:
            raise ValueError(
                f"write_factor_value: source_tables 含未知表 {table!r}（无 REVISION_POLICY）"
            )
        revision_policy[table] = config.REVISION_POLICY[table]
    if len(df) == 0:
        raise ValueError("write_factor_value: df 为空，拒绝写入空因子产物")

    for col in ("value_dt", "available_at"):
        ok = df[col].map(lambda x: isinstance(x, str) and bool(_RE8.fullmatch(x))).all()
        if not bool(ok):
            raise ValueError(f"write_factor_value: {col} 必须全为非空 YYYYMMDD 字符串")
    vals = pd.to_numeric(df["value"], errors="coerce")
    if bool(vals.isna().any()):
        raise ValueError("write_factor_value: value 必须全为非空数值")
    for col in ("sym", "source_table"):
        ok = df[col].map(lambda x: isinstance(x, str) and bool(x.strip())).all()
        if not bool(ok):
            raise ValueError(f"write_factor_value: {col} 必须全为非空字符串")
    pk = ["factor_name", "factor_version", "sym", "value_dt"]
    if bool(df.duplicated(subset=pk).any()):
        raise ValueError(f"write_factor_value: 主键 {pk} 存在重复，拒绝写入")

    work = df.loc[:, list(FACTOR_VALUE_COLUMNS)].copy()
    for c in _STRING_COLUMNS:
        work[c] = work[c].astype("string")
    work["value"] = pd.to_numeric(work["value"], errors="coerce").astype("float64")

    out_root = (
        Path(root or config.FACTOR_VALUE_DIR)
        / f"factor_name={factor_name}"
        / f"factor_version={factor_version}"
    )
    out_root.mkdir(parents=True, exist_ok=True)

    written = {}
    years = sorted(work["value_dt"].str[:4].unique().tolist())
    for year in years:
        part = work[work["value_dt"].str[:4] == year]
        fname = f"year={year}.parquet"
        target = out_root / fname
        tmp = out_root / f".{fname}.tmp-{uuid.uuid4().hex}"
        try:
            part.to_parquet(tmp, index=False)
            os.replace(tmp, target)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        written[fname] = _sha256_file(target)

    # 全量重建语义：删除不在本次年份集合内的旧分区（旧快照不保留）
    for old in sorted(out_root.glob("year=*.parquet")):
        if old.name not in written:
            old.unlink()

    manifest = {
        "factor_name": factor_name,
        "factor_version": factor_version,
        "db_version": db_version,
        "built_at": datetime.now(_TZ8).isoformat(timespec="seconds"),
        "builder_version": FACTOR_BUILDER_VERSION,
        "rows": len(work),
        "value_dt_range": [str(work["value_dt"].min()), str(work["value_dt"].max())],
        "available_at_range": [
            str(work["available_at"].min()),
            str(work["available_at"].max()),
        ],
        "source_tables": source_tables,
        "policy": {
            "as_of_semantics": config.AS_OF_SEMANTICS,
            "available_at_rule": available_at_rule,
            "default_lookback_months": config.DEFAULT_LOOKBACK_MONTHS,
            "revision_policy": revision_policy,
            "revision_history_note": "历史修订不可回放，旧快照不保留；源数据修订须同版本全量重建",
        },
        "partitions": written,
    }
    mpath = out_root / "_manifest.json"
    tmp_m = out_root / f"._manifest.json.tmp-{uuid.uuid4().hex}"
    try:
        tmp_m.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_m, mpath)
    finally:
        if tmp_m.exists():
            try:
                tmp_m.unlink()
            except OSError:
                pass
    return manifest


def _manifest_path(factor_name, factor_version, root=None):
    return (
        Path(root or config.FACTOR_VALUE_DIR)
        / f"factor_name={factor_name}"
        / f"factor_version={factor_version}"
        / "_manifest.json"
    )


def load_factor_value(
    factor_name,
    factor_version,
    as_of,
    symbols=None,
    *,
    root=None,
    latest_per_sym=True,
    strict=False,
    market_root=None,
) -> pd.DataFrame:
    """只读加载 factor_value：按 available_at <= as_of 过滤，可 latest_per_sym / symbols。"""
    _validate_factor_name(factor_name)
    _validate_factor_version(factor_name, factor_version)
    reader._validate_as_of(as_of)

    mpath = _manifest_path(factor_name, factor_version, root)
    if not mpath.exists():
        raise FileNotFoundError(f"factor_value 不存在或缺少 _manifest.json: {mpath}")
    try:
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"factor_value manifest 不可解析 {mpath}: {exc}") from exc

    # stale 检测：仅比较 manifest 记录的财务源表签名，不比较 db_version.json
    saved_src = manifest.get("source_tables") or {}
    if isinstance(saved_src, dict) and saved_src:
        current = compute_source_signatures(list(saved_src.keys()), market_root=market_root)
        diffs = []
        for table, saved in saved_src.items():
            cur = current.get(table, {})
            saved = saved or {}
            changed = [
                k for k in ("rows", "max_ann_date", "digest") if saved.get(k) != cur.get(k)
            ]
            if changed:
                diffs.append(f"{table}[{','.join(changed)}]")
        if diffs:
            msg = (
                f"[common.factor_value] stale: {factor_name}/{factor_version} "
                f"源表签名与当前主库不一致 {'; '.join(diffs)}（需全量重建 --rebuild）"
            )
            print(msg, file=sys.stderr)
            if strict:
                raise FactorValueStaleError(msg)

    fd = mpath.parent
    files = sorted(fd.glob("year=*.parquet"))
    if files:
        parts = [pd.read_parquet(p, columns=list(FACTOR_VALUE_COLUMNS)) for p in files]
        df = pd.concat(parts, ignore_index=True)
        for c in _STRING_COLUMNS:
            df[c] = df[c].astype("string")
        df["value"] = pd.to_numeric(df["value"], errors="coerce").astype("float64")
    else:
        df = _empty_factor_frame()

    df = df[df["available_at"].notna() & (df["available_at"] <= as_of)]
    if symbols:
        if isinstance(symbols, str):
            symbols = [symbols]
        sym_set = {str(s) for s in symbols}
        df = df[df["sym"].isin(sym_set)]

    df = df.sort_values(["sym", "value_dt"], kind="mergesort")
    if latest_per_sym:
        df = df.drop_duplicates(subset=["sym"], keep="last")
        df = df.sort_values(["sym", "value_dt"], kind="mergesort")
    out = df.loc[:, list(FACTOR_VALUE_COLUMNS)].reset_index(drop=True)
    if out.empty and symbols is not None:
        out.attrs["reason"] = "NO_FINANCIAL_DATA"
    return out


def needs_rebuild(factor_name, factor_version, *, root=None, market_root=None) -> tuple[bool, str]:
    """判定是否需要重建：返回 (bool, reason)，reason ∈ no_manifest/source_changed/up_to_date。"""
    _validate_factor_name(factor_name)
    _validate_factor_version(factor_name, factor_version)
    mpath = _manifest_path(factor_name, factor_version, root)
    if not mpath.exists():
        return True, "no_manifest"
    try:
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
    except Exception:
        return True, "no_manifest"
    if not isinstance(manifest, dict):
        return True, "no_manifest"
    if (
        manifest.get("factor_name") != factor_name
        or manifest.get("factor_version") != factor_version
    ):
        return True, "no_manifest"
    saved_src = manifest.get("source_tables")
    if not isinstance(saved_src, dict) or not saved_src:
        return True, "no_manifest"
    current = compute_source_signatures(list(saved_src.keys()), market_root=market_root)
    for table, saved in saved_src.items():
        cur = current.get(table, {})
        saved = saved or {}
        if any(saved.get(k) != cur.get(k) for k in ("rows", "max_ann_date", "digest")):
            return True, "source_changed"
    return False, "up_to_date"


def _read_db_version(market_root):
    p = Path(market_root or config.MARKET_DATA_DIR) / "metadata" / "db_version.json"
    if not p.exists():
        raise FileNotFoundError(f"缺少库版本文件 {p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"库版本文件不可解析 {p}: {exc}") from exc
    ver = data.get("version") if isinstance(data, dict) else None
    if not _non_empty_str(ver):
        raise ValueError(f"库版本文件缺少合法 version 字段 {p}")
    return ver


def build_roe_yearly(
    *, version=ROE_FACTOR_VERSION_DEFAULT, as_of=None, market_root=None, root=None, force=False
) -> dict:
    """构建首个试点因子 roe_yearly（value = roe_yearly.fillna(roe)，百分数原值）。"""
    if not isinstance(version, str) or not ROE_FACTOR_VERSION_RE.fullmatch(version):
        raise ValueError(f"factor_version 必须匹配 ^roe_yearly\\.v\\d+$，收到 {version!r}")
    if as_of is None:
        as_of = datetime.now(_TZ8).strftime("%Y%m%d")
    else:
        reader._validate_as_of(as_of)
    market_root = market_root or config.MARKET_DATA_DIR
    out_root = Path(root or config.FACTOR_VALUE_DIR)

    if force:
        trigger = "force"
    else:
        need, reason = needs_rebuild(
            ROE_FACTOR_NAME, version, root=out_root, market_root=market_root
        )
        if not need:
            saved_db_ver = None
            try:
                m = json.loads(
                    _manifest_path(ROE_FACTOR_NAME, version, out_root).read_text(encoding="utf-8")
                )
                saved_db_ver = m.get("db_version")
            except Exception:
                pass
            return {
                "built": False,
                "reason": "up_to_date",
                "factor_name": ROE_FACTOR_NAME,
                "factor_version": version,
                "db_version": saved_db_ver,
            }
        trigger = reason

    db_version = _read_db_version(market_root)
    signatures = compute_source_signatures(["fina_indicator"], market_root=market_root)

    start_year = config.FINANCIAL_PIT_PARTITION_START["fina_indicator"]
    lookback = (int(as_of[:4]) - start_year + 1) * 12
    pit = reader._financial_pit_frame(
        "fina_indicator",
        None,
        as_of,
        fields=["roe_yearly", "roe"],
        report_type="1",
        lookback_months=lookback,
        include_exceptions=False,
        root=market_root,
    ).reset_index(drop=True)

    val = pd.to_numeric(pit["roe_yearly"], errors="coerce")
    val = val.fillna(pd.to_numeric(pit["roe"], errors="coerce"))
    mask = val.notna().to_numpy()
    n = len(pit)
    out = pd.DataFrame(
        {
            "factor_name": pd.Series([ROE_FACTOR_NAME] * n, dtype="string"),
            "factor_version": pd.Series([version] * n, dtype="string"),
            "sym": pit["ts_code"].astype("string"),
            "value_dt": pit["end_date"].astype("string"),
            "available_at": pit["available_at"].astype("string"),
            "value": val.astype("float64"),
            "source_table": pd.Series(["fina_indicator"] * n, dtype="string"),
            "db_version": pd.Series([db_version] * n, dtype="string"),
        }
    )
    out = out.loc[mask].reset_index(drop=True)
    manifest = write_factor_value(
        out,
        factor_name=ROE_FACTOR_NAME,
        factor_version=version,
        db_version=db_version,
        source_tables=signatures,
        root=out_root,
    )
    return {
        "built": True,
        "reason": trigger,
        "factor_name": ROE_FACTOR_NAME,
        "factor_version": version,
        "rows": manifest["rows"],
        "db_version": db_version,
        "value_dt_range": manifest["value_dt_range"],
        "available_at_range": manifest["available_at_range"],
        "out_dir": str(out_root / f"factor_name={ROE_FACTOR_NAME}" / f"factor_version={version}"),
    }


def build_revenue_yoy(
    *,
    version=REVENUE_YOY_FACTOR_VERSION_DEFAULT,
    as_of=None,
    market_root=None,
    root=None,
    force=False,
) -> dict:
    """构建营收增速因子 revenue_yoy（REQ-20261216-01）。

    `value = (rev_t − rev_{t−1y}) / abs(rev_{t−1y}) × 100`（`income.revenue`
    计算式）；`value_dt = end_date`；`available_at = max(两期)`；分母 ≤0 或
    缺失、分子缺失不造行（负滞后例外经 `include_exceptions=False` 不入源集）。
    """
    if not isinstance(version, str) or not REVENUE_YOY_FACTOR_VERSION_RE.fullmatch(version):
        raise ValueError(f"factor_version 必须匹配 ^revenue_yoy\\.v\\d+$，收到 {version!r}")
    if as_of is None:
        as_of = datetime.now(_TZ8).strftime("%Y%m%d")
    else:
        reader._validate_as_of(as_of)
    market_root = market_root or config.MARKET_DATA_DIR
    out_root = Path(root or config.FACTOR_VALUE_DIR)

    if force:
        trigger = "force"
    else:
        need, reason = needs_rebuild(
            REVENUE_YOY_FACTOR_NAME, version, root=out_root, market_root=market_root
        )
        if not need:
            saved_db_ver = None
            try:
                m = json.loads(
                    _manifest_path(REVENUE_YOY_FACTOR_NAME, version, out_root).read_text(
                        encoding="utf-8"
                    )
                )
                saved_db_ver = m.get("db_version")
            except Exception:
                pass
            return {
                "built": False,
                "reason": "up_to_date",
                "factor_name": REVENUE_YOY_FACTOR_NAME,
                "factor_version": version,
                "db_version": saved_db_ver,
            }
        trigger = reason

    db_version = _read_db_version(market_root)
    signatures = compute_source_signatures(["income"], market_root=market_root)

    start_year = config.FINANCIAL_PIT_PARTITION_START["income"]
    lookback = (int(as_of[:4]) - start_year + 1) * 12
    pit = reader._financial_pit_frame(
        "income",
        None,
        as_of,
        fields=[REVENUE_YOY_SOURCE_FIELD],
        report_type="1",
        lookback_months=lookback,
        include_exceptions=False,
        root=market_root,
    ).reset_index(drop=True)

    lookup = {}
    for r in pit.itertuples(index=False):
        lookup[(str(r.ts_code), str(r.end_date))] = (r.revenue, str(r.available_at))

    skipped_no_prior = 0
    skipped_missing_value = 0
    skipped_prev_nonpositive = 0
    rows = []
    for r in pit.itertuples(index=False):
        ts_code = str(r.ts_code)
        end_date = str(r.end_date)
        curr = _finite_float(r.revenue)
        if curr is None:
            skipped_missing_value += 1
            continue
        if len(end_date) != 8 or not end_date[:4].isdigit():
            skipped_no_prior += 1
            continue
        prev_end = f"{int(end_date[:4]) - 1}{end_date[4:]}"
        prev_row = lookup.get((ts_code, prev_end))
        if prev_row is None:
            skipped_no_prior += 1
            continue
        prev_raw, prev_avail = prev_row
        prev = _finite_float(prev_raw)
        if prev is None:
            skipped_missing_value += 1
            continue
        if prev <= 0:
            skipped_prev_nonpositive += 1
            continue
        value = (curr - prev) / abs(prev) * 100.0
        if not math.isfinite(value):
            skipped_missing_value += 1
            continue
        available_at = max(str(r.available_at), prev_avail)
        rows.append((ts_code, end_date, available_at, value))

    n = len(rows)
    out = pd.DataFrame(
        {
            "factor_name": pd.Series([REVENUE_YOY_FACTOR_NAME] * n, dtype="string"),
            "factor_version": pd.Series([version] * n, dtype="string"),
            "sym": pd.Series([x[0] for x in rows], dtype="string"),
            "value_dt": pd.Series([x[1] for x in rows], dtype="string"),
            "available_at": pd.Series([x[2] for x in rows], dtype="string"),
            "value": pd.Series([x[3] for x in rows], dtype="float64"),
            "source_table": pd.Series(["income"] * n, dtype="string"),
            "db_version": pd.Series([db_version] * n, dtype="string"),
        }
    )
    manifest = write_factor_value(
        out,
        factor_name=REVENUE_YOY_FACTOR_NAME,
        factor_version=version,
        db_version=db_version,
        source_tables=signatures,
        root=out_root,
    )
    return {
        "built": True,
        "reason": trigger,
        "factor_name": REVENUE_YOY_FACTOR_NAME,
        "factor_version": version,
        "rows": manifest["rows"],
        "db_version": db_version,
        "value_dt_range": manifest["value_dt_range"],
        "available_at_range": manifest["available_at_range"],
        "out_dir": str(
            out_root / f"factor_name={REVENUE_YOY_FACTOR_NAME}" / f"factor_version={version}"
        ),
        "skipped_no_prior": skipped_no_prior,
        "skipped_missing_value": skipped_missing_value,
        "skipped_prev_nonpositive": skipped_prev_nonpositive,
    }


# ============================================================
# REQ-20261221-01：统一读取 API（版本清单 / 版本解析 / 元数据；绝不跨版本合并）
# ============================================================
def list_factor_versions(factor_name, *, root=None) -> list[str]:
    """列出因子已有版本目录（仅合法 `<name>.v<k>`），按版本号**数值**升序返回。

    因子目录不存在 → `[]`；存在不匹配版本正则的 `factor_version=*` 子目录 → `ValueError`。
    """
    _validate_factor_name(factor_name)
    fdir = Path(root or config.FACTOR_VALUE_DIR) / f"factor_name={factor_name}"
    if not fdir.is_dir():
        return []
    ver_re = re.compile(rf"^{re.escape(factor_name)}\.v(\d+)$")
    found = []
    for child in sorted(fdir.iterdir()):
        if not child.is_dir() or not child.name.startswith("factor_version="):
            continue
        ver = child.name[len("factor_version=") :]
        m = ver_re.fullmatch(ver)
        if m is None:
            raise ValueError(
                f"list_factor_versions: 因子 {factor_name!r} 存在非法版本目录 {child.name!r}"
            )
        found.append((int(m.group(1)), ver))
    found.sort(key=lambda item: item[0])
    return [ver for _, ver in found]


def resolve_factor_version(factor_name, version=None, *, root=None) -> str:
    """解析因子版本：None → registry `default_version`（不自动取 max）；
    "latest" → 按数值降序取第一个 manifest 存在、可解析且身份一致的版本；
    显式版本 → 匹配正则且 ∈ `list_factor_versions`（否则 ValueError 列出可用版本）。
    """
    _validate_factor_name(factor_name)
    if factor_name not in config.FACTOR_REGISTRY:
        registered = ", ".join(sorted(config.FACTOR_REGISTRY))
        raise ValueError(
            f"resolve_factor_version: 未注册因子 {factor_name!r}（已注册因子: {registered}）"
        )
    entry = config.FACTOR_REGISTRY[factor_name]
    if version is None:
        return entry["default_version"]
    if version == "latest":
        versions = list_factor_versions(factor_name, root=root)
        fdir = Path(root or config.FACTOR_VALUE_DIR) / f"factor_name={factor_name}"
        for ver in reversed(versions):
            mpath = fdir / f"factor_version={ver}" / "_manifest.json"
            if not mpath.is_file():
                continue
            try:
                manifest = json.loads(mpath.read_text(encoding="utf-8"))
            except Exception:
                continue
            if (
                isinstance(manifest, dict)
                and manifest.get("factor_name") == factor_name
                and manifest.get("factor_version") == ver
            ):
                return ver
        raise ValueError(
            f"resolve_factor_version: 因子 {factor_name!r} 无合法 latest 版本"
            f"（可用版本: {versions}）"
        )
    versions = list_factor_versions(factor_name, root=root)
    if not isinstance(version, str) or not _version_pattern(factor_name).fullmatch(version):
        raise ValueError(
            f"resolve_factor_version: 非法版本 {version!r}（可用版本: {versions}）"
        )
    if version not in versions:
        raise ValueError(
            f"resolve_factor_version: 未知版本 {version!r}（可用版本: {versions}）"
        )
    return version


def load_factor(
    factor_name,
    as_of,
    version=None,
    symbols=None,
    latest_per_sym=True,
    *,
    root=None,
    with_meta=False,
    strict=False,
    market_root=None,
):
    """统一读取入口：先 `resolve_factor_version`，再复用 `load_factor_value`。

    **绝不跨版本合并**（只读所选版本）；`with_meta=True` 返回 `(df, meta)`。
    """
    requested_version = version
    resolved = resolve_factor_version(factor_name, version, root=root)
    df = load_factor_value(
        factor_name,
        resolved,
        as_of,
        symbols=symbols,
        root=root,
        latest_per_sym=latest_per_sym,
        strict=strict,
        market_root=market_root,
    )
    if not with_meta:
        return df
    mpath = _manifest_path(factor_name, resolved, root)
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    policy = manifest.get("policy") if isinstance(manifest.get("policy"), dict) else {}
    if requested_version is None:
        resolved_by = "default"
    elif requested_version == "latest":
        resolved_by = "latest"
    else:
        resolved_by = "explicit"
    meta = {
        "factor_name": factor_name,
        "factor_version": resolved,
        "requested_version": requested_version,
        "as_of": as_of,
        "available_at_rule": policy.get("available_at_rule"),
        "as_of_semantics": policy.get("as_of_semantics"),
        "db_version": manifest.get("db_version"),
        "available_at_range": manifest.get("available_at_range"),
        "value_dt_range": manifest.get("value_dt_range"),
        "rows": manifest.get("rows"),
        "partitions": len(manifest.get("partitions") or {}),
        "resolved_by": resolved_by,
    }
    return df, meta


# ============================================================
# REQ-20261221-01：只读校验器（15 项 fail-loud；不写任何文件）
# ============================================================
def _load_sse_open_days(market_root):
    """只读 trade_cal（SSE 开市日集合）；缺失/不可读/缺列 → FactorValueValidationEnvError。"""
    path = Path(market_root) / "metadata" / "trade_cal.parquet"
    if not path.is_file():
        raise FactorValueValidationEnvError(f"trade_cal 缺失: {path}")
    try:
        cal = pd.read_parquet(path)
    except Exception as exc:
        raise FactorValueValidationEnvError(f"trade_cal 不可读 {path}: {exc}") from exc
    missing = [c for c in ("exchange", "cal_date", "is_open") if c not in cal.columns]
    if missing:
        raise FactorValueValidationEnvError(f"trade_cal 缺列 {missing}: {path}")
    exchange = cal["exchange"].astype("string").str.strip()
    is_open = pd.to_numeric(cal["is_open"], errors="coerce")
    dates = cal.loc[(exchange == "SSE") & (is_open == 1), "cal_date"]
    return {str(x).strip() for x in dates.dropna() if str(x).strip()}


def _invalid_calendar_dates(series):
    bad = []
    for raw in series.tolist():
        if not isinstance(raw, str) or not _RE8.fullmatch(raw):
            bad.append(raw)
            continue
        try:
            datetime.strptime(raw, "%Y%m%d")
        except ValueError:
            bad.append(raw)
    return bad


def validate_factor_value(factor_name, factor_version, *, root=None, market_root=None) -> dict:
    """只读校验 factor_value 版本产物（15 项 fail-loud；返回结果 dict，不写任何文件）。

    检查顺序与 id 见 `VALIDATOR_CHECK_IDS`；任一失败 → `ok=False`，
    `errors` 逐条 `"<check_id>: <文件/字段>: <原因>"`。
    输入环境错误（trade_cal 缺失/不可读/缺列）抛 `FactorValueValidationEnvError`。
    """
    _validate_factor_name(factor_name)
    _validate_factor_version(factor_name, factor_version)
    root_abs = os.path.abspath(str(root or config.FACTOR_VALUE_DIR))
    market_abs = os.path.abspath(str(market_root or config.MARKET_DATA_DIR))
    open_days = _load_sse_open_days(market_abs)

    vdir = Path(root_abs) / f"factor_name={factor_name}" / f"factor_version={factor_version}"
    mpath = vdir / "_manifest.json"

    checks = []
    errors = []

    def _record(cid, ok, detail):
        checks.append({"id": cid, "ok": bool(ok), "detail": detail})
        if not ok:
            errors.append(f"{cid}: {detail}")

    # 1. manifest_exists
    manifest = None
    if not mpath.is_file():
        _record("manifest_exists", False, f"_manifest.json: 文件不存在 ({mpath})")
    else:
        try:
            manifest = json.loads(mpath.read_text(encoding="utf-8"))
        except Exception as exc:
            _record("manifest_exists", False, f"_manifest.json: 非法 JSON: {exc}")
        else:
            if isinstance(manifest, dict):
                _record("manifest_exists", True, "_manifest.json: 存在且可解析为 JSON object")
            else:
                _record("manifest_exists", False, "_manifest.json: 顶层非 JSON object")
                manifest = None
    m_ok = isinstance(manifest, dict)

    # 2. manifest_fields
    field_problems = []
    if not m_ok:
        field_problems.append("manifest 不可用")
    else:
        for key in ("factor_name", "factor_version", "db_version", "built_at", "builder_version"):
            if not _non_empty_str(manifest.get(key)):
                field_problems.append(f"{key} 须为非空字符串")
        rows_val = manifest.get("rows")
        if not (isinstance(rows_val, int) and not isinstance(rows_val, bool) and rows_val >= 0):
            field_problems.append(f"rows 须为非负整数，收到 {rows_val!r}")
        for key in ("value_dt_range", "available_at_range"):
            val = manifest.get(key)
            if not (
                isinstance(val, list) and len(val) == 2 and all(isinstance(x, str) for x in val)
            ):
                field_problems.append(f"{key} 须为长度 2 字符串数组")
        for key in ("source_tables", "partitions"):
            if not isinstance(manifest.get(key), dict):
                field_problems.append(f"{key} 须为 dict")
        if isinstance(manifest.get("partitions"), dict):
            if not all(
                isinstance(k, str) and isinstance(v, str)
                for k, v in manifest["partitions"].items()
            ):
                field_problems.append("partitions 须为 {文件名: sha256} 字符串映射")
        policy_obj = manifest.get("policy")
        if not isinstance(policy_obj, dict):
            field_problems.append("policy 须为 dict")
        else:
            for key in (
                "as_of_semantics",
                "available_at_rule",
                "default_lookback_months",
                "revision_policy",
                "revision_history_note",
            ):
                if key not in policy_obj:
                    field_problems.append(f"policy 缺键 {key}")
    _record(
        "manifest_fields",
        not field_problems,
        "manifest 必填字段齐备"
        if not field_problems
        else "manifest: " + "; ".join(field_problems),
    )

    # 3. identity_matches_dir
    ident_problems = []
    if not m_ok:
        ident_problems.append("manifest 不可用")
    else:
        m_name = manifest.get("factor_name")
        m_ver = manifest.get("factor_version")
        if m_name != factor_name:
            ident_problems.append(f"manifest.factor_name={m_name!r} != 目录 {factor_name!r}")
        if m_ver != factor_version:
            ident_problems.append(
                f"manifest.factor_version={m_ver!r} != 目录 {factor_version!r}"
            )
        if not (isinstance(m_name, str) and _FACTOR_NAME_RE.fullmatch(m_name)):
            ident_problems.append(f"manifest.factor_name={m_name!r} 不匹配名称正则")
        if not (
            isinstance(m_ver, str)
            and isinstance(m_name, str)
            and _version_pattern(m_name).fullmatch(m_ver)
        ):
            ident_problems.append(f"manifest.factor_version={m_ver!r} 不匹配版本正则")
    _record(
        "identity_matches_dir",
        not ident_problems,
        "manifest 身份与目录名一致"
        if not ident_problems
        else "manifest.factor_name/factor_version: " + "; ".join(ident_problems),
    )

    # 4. partitions_match_disk
    disk_files = (
        sorted(p.name for p in vdir.glob("year=*.parquet")) if vdir.is_dir() else []
    )
    tmp_files = sorted(p.name for p in vdir.glob("*.tmp-*")) if vdir.is_dir() else []
    manifest_parts = (
        manifest.get("partitions")
        if m_ok and isinstance(manifest.get("partitions"), dict)
        else None
    )
    part_problems = []
    if manifest_parts is None:
        part_problems.append("manifest.partitions 不可用")
    else:
        missing = sorted(set(manifest_parts) - set(disk_files))
        extra = sorted(set(disk_files) - set(manifest_parts))
        if missing:
            part_problems.append(f"缺分区 {missing}")
        if extra:
            part_problems.append(f"多余分区 {extra}")
    if tmp_files:
        part_problems.append(f"临时残留 {tmp_files}")
    _record(
        "partitions_match_disk",
        not part_problems,
        f"manifest 分区键集合 == 磁盘 {len(disk_files)} 个 year=*.parquet，无临时残留"
        if not part_problems
        else "partitions: " + "; ".join(part_problems),
    )

    # 5. partition_sha256
    sha_problems = []
    if manifest_parts is None:
        sha_problems.append("manifest.partitions 不可用")
    else:
        for fname in sorted(manifest_parts):
            fp = vdir / fname
            if not fp.is_file():
                sha_problems.append(f"{fname}: 文件缺失")
                continue
            actual = _sha256_file(fp)
            expected = manifest_parts[fname]
            if actual != expected:
                sha_problems.append(
                    f"{fname}: sha256 不符（manifest={str(expected)[:12]}… "
                    f"actual={actual[:12]}…）"
                )
    sha_ok = not sha_problems
    _record(
        "partition_sha256",
        sha_ok,
        f"全部分区 sha256 匹配（{len(manifest_parts or {})} 个）"
        if sha_ok
        else "partitions: " + "; ".join(sha_problems),
    )

    # 读入磁盘分区（供 check 6-14 共用；失败不抛，转为检查失败）
    frames = {}
    read_errors = []
    for fname in disk_files:
        try:
            frames[fname] = pd.read_parquet(vdir / fname)
        except Exception as exc:
            read_errors.append(f"{fname}: {exc}")
    if frames and not read_errors:
        data = pd.concat([frames[name] for name in sorted(frames)], ignore_index=True)
    else:
        data = None
    unreadable_detail = "分区: 不可读或无分区"
    if read_errors:
        unreadable_detail += f"（{' ; '.join(read_errors)}）"

    # 6. rows_and_range
    if data is None:
        _record("rows_and_range", False, unreadable_detail)
    else:
        range_problems = []
        measured_rows = len(data)
        expected_rows = manifest.get("rows") if m_ok else None
        if expected_rows != measured_rows:
            range_problems.append(f"manifest.rows={expected_rows} != 实测 {measured_rows}")
        for fname in sorted(frames):
            part = frames[fname]
            year = fname[len("year=") : -len(".parquet")]
            if len(part) == 0:
                range_problems.append(f"{fname}: 空分区")
                continue
            if "value_dt" in part.columns:
                years = part["value_dt"].astype("string").str[:4]
                bad_count = int((years != year).fillna(True).sum())
                if bad_count:
                    range_problems.append(f"{fname}: {bad_count} 行 value_dt[:4] != {year}")
            else:
                range_problems.append(f"{fname}: 缺列 value_dt")
        if {"value_dt", "available_at"} <= set(data.columns):
            vdt_all = data["value_dt"].dropna().astype("string")
            av_all = data["available_at"].dropna().astype("string")
            if len(vdt_all) == 0 or len(av_all) == 0:
                range_problems.append("value_dt/available_at 存在空值")
            else:
                measured_vdt = [str(vdt_all.min()), str(vdt_all.max())]
                measured_av = [str(av_all.min()), str(av_all.max())]
                if m_ok and manifest.get("value_dt_range") != measured_vdt:
                    range_problems.append(
                        f"value_dt_range manifest={manifest.get('value_dt_range')} "
                        f"!= 实测 {measured_vdt}"
                    )
                if m_ok and manifest.get("available_at_range") != measured_av:
                    range_problems.append(
                        f"available_at_range manifest={manifest.get('available_at_range')} "
                        f"!= 实测 {measured_av}"
                    )
        else:
            range_problems.append("缺列 value_dt/available_at")
        _record(
            "rows_and_range",
            not range_problems,
            f"rows={measured_rows} 与分区年/范围一致"
            if not range_problems
            else "rows/value_dt_range/available_at_range: " + "; ".join(range_problems),
        )

    # 7. date_calendar_valid
    if data is None:
        _record("date_calendar_valid", False, unreadable_detail)
    else:
        date_problems = []
        for col in ("value_dt", "available_at"):
            if col not in data.columns:
                date_problems.append(f"缺列 {col}")
                continue
            bad = _invalid_calendar_dates(data[col])
            if bad:
                date_problems.append(f"{col}: {len(bad)} 个非法日期，样例 {bad[:3]!r}")
        _record(
            "date_calendar_valid",
            not date_problems,
            "value_dt/available_at 全为合法 YYYYMMDD 日历日"
            if not date_problems
            else "value_dt/available_at: " + "; ".join(date_problems),
        )

    # 8. available_at_open_day
    if data is None or "available_at" not in data.columns:
        _record("available_at_open_day", False, "available_at: 数据不可用")
    else:
        not_open = sorted({str(x) for x in data["available_at"].tolist() if str(x) not in open_days})
        _record(
            "available_at_open_day",
            not not_open,
            f"available_at 全为 SSE 开市日（{len(open_days)} 个开市日）"
            if not not_open
            else f"available_at: {len(not_open)} 个非 SSE 开市日，样例 {not_open[:5]!r}",
        )

    # 9. available_at_order
    rule_val = None
    if m_ok and isinstance(manifest.get("policy"), dict):
        rule_val = manifest["policy"].get("available_at_rule")
    if data is None or not {"value_dt", "available_at"} <= set(data.columns):
        _record("available_at_order", False, "value_dt/available_at: 数据不可用")
    else:
        order_problems = []
        vdt_col = data["value_dt"].astype("string")
        av_col = data["available_at"].astype("string")
        lt_mask = (av_col < vdt_col).fillna(False)
        if bool(lt_mask.any()):
            sample = data.loc[lt_mask, ["value_dt", "available_at"]].head(3).to_dict("records")
            order_problems.append(
                f"available_at < value_dt 共 {int(lt_mask.sum())} 行，样例 {sample!r}"
            )
        if rule_val == "trade_date_eod":
            ne_mask = (av_col != vdt_col).fillna(True)
            if bool(ne_mask.any()):
                order_problems.append(
                    f"trade_date_eod 要求 available_at == value_dt，违反 {int(ne_mask.sum())} 行"
                )
        _record(
            "available_at_order",
            not order_problems,
            "available_at >= value_dt（trade_date_eod 另验 ==）"
            if not order_problems
            else "value_dt/available_at: " + "; ".join(order_problems),
        )

    # 10. value_finite
    if data is None or "value" not in data.columns:
        _record("value_finite", False, "value: 数据不可用")
    else:
        numeric = pd.to_numeric(data["value"], errors="coerce")
        arr = numeric.to_numpy(dtype="float64", na_value=float("nan"))
        bad_mask = ~np.isfinite(arr)
        n_bad = int(bad_mask.sum())
        _record(
            "value_finite",
            n_bad == 0,
            "value 全为有限数值"
            if n_bad == 0
            else f"value: {n_bad} 行为 NaN/inf/不可转数值",
        )

    # 11. pk_unique
    pk_cols = ["factor_name", "factor_version", "sym", "value_dt"]
    if data is None or not set(pk_cols) <= set(data.columns):
        _record("pk_unique", False, "主键列: 数据不可用")
    else:
        dup_mask = data.duplicated(subset=pk_cols)
        if bool(dup_mask.any()):
            sample = data.loc[dup_mask, pk_cols].head(3).to_dict("records")
            _record(
                "pk_unique",
                False,
                f"主键 {pk_cols}: {int(dup_mask.sum())} 行重复，样例 {sample!r}",
            )
        else:
            _record("pk_unique", True, "主键唯一")

    # 12. schema_columns_dtypes
    if data is None:
        _record("schema_columns_dtypes", False, unreadable_detail)
    else:
        schema_problems = []
        cols = list(data.columns)
        if len(cols) != len(FACTOR_VALUE_COLUMNS) or set(cols) != set(FACTOR_VALUE_COLUMNS):
            schema_problems.append(
                f"列集 {cols} != 契约 8 列 {list(FACTOR_VALUE_COLUMNS)}"
            )
        else:
            if str(data["value"].dtype) != "float64":
                schema_problems.append(f"value dtype={data['value'].dtype} != float64")
            for c in _STRING_COLUMNS:
                if str(data[c].dtype) != "string":
                    schema_problems.append(f"{c} dtype={data[c].dtype} != string")
            for c in ("factor_name", "factor_version", "sym", "source_table", "db_version"):
                s = data[c].astype("string")
                empty = s.isna() | (s.str.strip() == "")
                if bool(empty.any()):
                    schema_problems.append(f"{c}: {int(empty.sum())} 个空值")
            if m_ok:
                for c in ("factor_name", "factor_version"):
                    bad_mask = (data[c].astype("string") != manifest.get(c)).fillna(True)
                    if bool(bad_mask.any()):
                        schema_problems.append(
                            f"{c}: {int(bad_mask.sum())} 行 != manifest.{c}"
                        )
        _record(
            "schema_columns_dtypes",
            not schema_problems,
            "列集 8 列 / dtype / 非空 / 身份列值 全部符合契约"
            if not schema_problems
            else "schema: " + "; ".join(schema_problems),
        )

    # 13. source_table_in_manifest
    src_problems = []
    src_tables = manifest.get("source_tables") if m_ok else None
    if not isinstance(src_tables, dict) or not src_tables:
        src_problems.append("manifest.source_tables 须为非空 dict")
    else:
        for tname, entry in src_tables.items():
            if not isinstance(entry, dict) or not {"rows", "max_ann_date", "digest"} <= set(entry):
                src_problems.append(f"source_tables[{tname!r}] 须含 rows/max_ann_date/digest")
    if data is None or "source_table" not in data.columns:
        src_problems.append("source_table 列数据不可用")
    elif isinstance(src_tables, dict):
        st = data["source_table"].astype("string")
        unknown = sorted(set(st.dropna().astype(str)) - set(src_tables))
        if unknown:
            src_problems.append(f"source_table 不在 manifest.source_tables: {unknown}")
        n_na = int(st.isna().sum())
        if n_na:
            src_problems.append(f"source_table 空值 {n_na} 行")
    _record(
        "source_table_in_manifest",
        not src_problems,
        "source_table ⊆ manifest.source_tables"
        if not src_problems
        else "source_tables: " + "; ".join(src_problems),
    )

    # 14. db_version_consistent
    db_problems = []
    if data is None or "db_version" not in data.columns:
        db_problems.append("db_version 列数据不可用")
    else:
        db_col = data["db_version"].astype("string")
        n_na = int(db_col.isna().sum()) + int((db_col.str.strip() == "").sum())
        if n_na:
            db_problems.append(f"db_version 空值 {n_na} 行")
        uniq = sorted(set(db_col.dropna().astype(str)))
        if len(uniq) != 1:
            db_problems.append(f"db_version 跨行不唯一: {uniq[:5]}")
        if m_ok and uniq != [str(manifest.get("db_version"))]:
            db_problems.append(
                f"db_version 列 {uniq} != manifest.db_version {manifest.get('db_version')!r}"
            )
    _record(
        "db_version_consistent",
        not db_problems,
        "db_version 全表唯一且 == manifest.db_version"
        if not db_problems
        else "db_version: " + "; ".join(db_problems),
    )

    # 15. available_at_rule_valid
    rule_problems = []
    policy_obj = manifest.get("policy") if m_ok else None
    if not isinstance(policy_obj, dict):
        rule_problems.append("manifest.policy 不可用")
    else:
        rule = policy_obj.get("available_at_rule")
        if rule not in config.AVAILABLE_AT_RULES:
            rule_problems.append(
                f"available_at_rule={rule!r} 不在枚举 {list(config.AVAILABLE_AT_RULES)}"
            )
        if policy_obj.get("as_of_semantics") != config.AS_OF_SEMANTICS:
            rule_problems.append(
                f"as_of_semantics={policy_obj.get('as_of_semantics')!r} "
                f"!= {config.AS_OF_SEMANTICS!r}"
            )
        rp = policy_obj.get("revision_policy")
        if not isinstance(rp, dict):
            rule_problems.append("revision_policy 须为 dict")
        else:
            for tname, val in rp.items():
                if tname not in config.REVISION_POLICY:
                    rule_problems.append(f"revision_policy 含未登记表 {tname!r}")
                elif val != config.REVISION_POLICY[tname]:
                    rule_problems.append(
                        f"revision_policy[{tname!r}]={val!r} != REVISION_POLICY[{tname!r}]"
                    )
    _record(
        "available_at_rule_valid",
        not rule_problems,
        "available_at_rule/as_of_semantics/revision_policy 合法且与真源一致"
        if not rule_problems
        else "policy: " + "; ".join(rule_problems),
    )

    ok = all(c["ok"] for c in checks)
    if data is not None:
        rows_out = len(data)
    elif m_ok and isinstance(manifest.get("rows"), int) and not isinstance(
        manifest.get("rows"), bool
    ):
        rows_out = manifest["rows"]
    else:
        rows_out = None
    parts_out = len(manifest_parts) if manifest_parts is not None else len(disk_files)
    rule_out = rule_val if isinstance(rule_val, str) else None
    return {
        "ok": ok,
        "factor_name": factor_name,
        "factor_version": factor_version,
        "root": root_abs,
        "market_root": market_abs,
        "rows": rows_out,
        "partitions": parts_out,
        "sha_ok": sha_ok,
        "available_at_rule": rule_out,
        "checks": checks,
        "errors": errors,
    }
