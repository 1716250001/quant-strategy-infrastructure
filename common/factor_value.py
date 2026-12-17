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


def _non_empty_str(x):
    return isinstance(x, str) and bool(x.strip())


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
    """财务源表签名（重建 / stale 共用；只读文件元数据 + ann_date 列最大值）。

    返回 {table: {"rows": int, "max_ann_date": str|None, "digest": str}}；
    digest 为文件元数据摘要（year/rows/size/mtime_ns），非逐字节内容哈希（控制读放大）；
    不读取、不包含 db_version.json（非财务表 bump 不影响签名）。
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
            if "ann_date" in pf.schema_arrow.names:
                s = pd.read_parquet(p, columns=["ann_date"])["ann_date"]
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
    df, *, factor_name, factor_version, db_version, source_tables, root=None
) -> dict:
    """校验并按 year=<value_dt[:4]> 全量原子写入 factor_value，返回 manifest dict。"""
    if not isinstance(df, pd.DataFrame):
        raise ValueError("write_factor_value: df 必须为 DataFrame")
    if len(df.columns) != len(FACTOR_VALUE_COLUMNS) or set(df.columns) != set(FACTOR_VALUE_COLUMNS):
        raise ValueError(
            f"write_factor_value: df 列集合必须恰为 8 列 {list(FACTOR_VALUE_COLUMNS)}，"
            f"实际 {list(df.columns)}"
        )
    for name, value in (
        ("factor_name", factor_name),
        ("factor_version", factor_version),
        ("db_version", db_version),
    ):
        if not _non_empty_str(value):
            raise ValueError(f"write_factor_value: {name} 必须为非空字符串，收到 {value!r}")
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
            "available_at_rule": config.AVAILABLE_AT_RULE,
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
    if not _non_empty_str(factor_name) or not _non_empty_str(factor_version):
        raise ValueError("load_factor_value: factor_name/factor_version 必须为非空字符串")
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
    if not _non_empty_str(factor_name) or not _non_empty_str(factor_version):
        raise ValueError("needs_rebuild: factor_name/factor_version 必须为非空字符串")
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
