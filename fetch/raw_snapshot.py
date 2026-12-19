# -*- coding: utf-8 -*-
"""原始响应留档 raw_snapshots（REQ-20261218-01 D1b-G4；写失败 fail-closed）。

**目录/格式**
    <raw_snapshots>/YYYYMMDD/<table>/<batch_id>.jsonl.gz   —— 原始行 JSON lines gzip
    <raw_snapshots>/YYYYMMDD/manifest.jsonl                —— 每批/表追加一行
        {"file": 相对 raw_snapshots 的 gz 路径, "table", "rows", "sha256"(gz),
         "size"(gz 字节), "captured_at"(UTC ISO8601)}

- 白名单 8 表（写死）：`income, balancesheet, cashflow, fina_indicator, forecast, express,
  disclosure_date, index_weight`；**白名单外一律不采集**（返回 None）。
- 捕获时机：fetch 收到原始响应后、归一化/落盘前；字段/值原样（仅 NaN→null/时间转字符串），
  列顺序保持 DataFrame 原顺序；gzip 固定 `mtime=0`（同内容同字节，可复现）。
- `batch_id = f"{table}_{YYYYMMDD}_{sha256(raw_jsonl_bytes)[:12]}"`（确定性可追溯）。
- **fail-closed**：白名单表捕获/写 gz/manifest 任何失败 → 抛 `RawSnapshotError`（消息带
  `raw_snapshot:` 前缀）；调用方必须让该表该批 fail（不推进 checkpoint、不写归一化数据）。
- 依赖：stdlib + pandas（fetch 侧既有依赖）；`tools/db/raw_snapshots_rotate.py` 仅 stdlib。
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
from datetime import date as _date, datetime, timezone
from pathlib import Path

RAW_SNAPSHOT_TABLES = (
    "income",
    "balancesheet",
    "cashflow",
    "fina_indicator",
    "forecast",
    "express",
    "disclosure_date",
    "index_weight",
)
#: full_download 路径（income/balancesheet/cashflow/fina_indicator）走 parquet_store 中央挂接
FINANCIAL_RAW_TABLES = ("income", "balancesheet", "cashflow", "fina_indicator")


class RawSnapshotError(RuntimeError):
    """raw_snapshot fail-closed 错误（str 以 `raw_snapshot:` 开头）。"""

    def __init__(self, msg: str):
        text = str(msg)
        if not text.startswith("raw_snapshot:"):
            text = f"raw_snapshot: {text}"
        super().__init__(text)


def is_raw_table(table: str) -> bool:
    return table in RAW_SNAPSHOT_TABLES


def _cfg_paths():
    from config import paths as cfg_paths

    return cfg_paths


def raw_root(override: str | None = None) -> str:
    if override:
        return str(override)
    paths = _cfg_paths()
    val = getattr(paths, "RAW_SNAPSHOTS_ROOT", None)
    if val:
        return str(val)
    return os.path.join(str(paths.DATA_ROOT), "raw_snapshots")


def _clean_value(v):
    """把 DataFrame 单元格转成 JSON 友好值（原值尽量不动：字符串/整数/浮点原样）。"""
    try:
        import pandas as pd

        if v is None:
            return None
        try:
            if pd.isna(v) is True:
                return None
        except (TypeError, ValueError):
            pass
        if hasattr(v, "item"):
            try:
                v = v.item()
            except (TypeError, ValueError):
                pass
        if isinstance(v, (pd.Timestamp, datetime, _date)):
            return v.isoformat()
    except ImportError:  # 无 pandas 时退化
        if v is None:
            return None
        if isinstance(v, (datetime, _date)):
            return v.isoformat()
    return v


def df_to_records(df) -> list[dict]:
    """DataFrame（或 list[dict]）→ 保序 records（字段/值原样，仅 NaN→None）。"""
    if df is None:
        return []
    if isinstance(df, list):
        raw = df
    elif hasattr(df, "to_dict") and hasattr(df, "columns"):
        cols = [str(c) for c in list(df.columns)]
        raw = df.to_dict(orient="records")
        # to_dict 的键保持 columns 顺序；保险重建顺序
        records = []
        for row in raw:
            records.append({c: _clean_value(row.get(c)) for c in cols})
        return records
    else:
        return []
    return [{k: _clean_value(v) for k, v in row.items()} for row in raw]


def jsonl_bytes(records: list[dict]) -> bytes:
    lines = []
    for row in records:
        lines.append(json.dumps(row, ensure_ascii=False, allow_nan=False))
    text = "\n".join(lines)
    if lines:
        text += "\n"
    return text.encode("utf-8")


def gzip_bytes_deterministic(data: bytes) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=6, mtime=0) as gz:
        gz.write(data)
    return buf.getvalue()


def _capture_time(now: object | None) -> tuple[str, str]:
    """返回 `(本地捕获日 YYYYMMDD, UTC ISO8601 秒精度 Z)`；now 可注入（测试）。"""
    if now is None:
        local = datetime.now()
        utc = datetime.now(timezone.utc)
    elif isinstance(now, str):
        txt = now.strip()
        dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            local = dt
            utc = dt.replace(tzinfo=timezone.utc)
        else:
            local = dt
            utc = dt.astimezone(timezone.utc)
    elif isinstance(now, datetime):
        if now.tzinfo is None:
            local = now
            utc = now.replace(tzinfo=timezone.utc)
        else:
            local = now
            utc = now.astimezone(timezone.utc)
    else:
        raise RawSnapshotError(f"now 类型不支持：{type(now).__name__}")
    return local.strftime("%Y%m%d"), utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _pytest_prod_guard(root_path: str) -> bool:
    """防单测污染生产：pytest 进程（PYTEST_CURRENT_TEST）且目标=默认生产 raw 根时跳过自动捕获。

    显式覆写路径（monkeypatch config.paths.RAW_SNAPSHOTS_ROOT 或 env，如 tmp 测试）不跳过；
    生产计划任务/CLI 运行不在 pytest 环境 → 正常捕获。
    """
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    paths = _cfg_paths()
    # 生产默认根（用 DATA_ROOT 派生而非当前可能被 monkeypatch 的 RAW_SNAPSHOTS_ROOT）
    default = os.path.join(str(paths.DATA_ROOT), "raw_snapshots")
    return os.path.normcase(os.path.abspath(root_path)) == os.path.normcase(
        os.path.abspath(str(default))
    )


def capture_raw_df(
    table: str,
    df,
    *,
    now: object | None = None,
    root: str | None = None,
    command: str = "",
) -> dict | None:
    """捕获白名单表原始响应（写 gz + manifest）；非白名单/空数据 → None；失败抛 RawSnapshotError。"""
    if not is_raw_table(table):
        return None
    records = df_to_records(df)
    if not records:
        return None
    if _pytest_prod_guard(raw_root(root)):
        return None  # pytest 内且目标为默认生产根：跳过自动写库（防污染），显式 tmp/env 覆盖不受限
    date_stamp, captured_at = _capture_time(now)
    try:
        raw = jsonl_bytes(records)
        sha_raw = _sha256_bytes(raw)
        batch_id = f"{table}_{date_stamp}_{sha_raw[:12]}"
        gz_data = gzip_bytes_deterministic(raw)
        sha_gz = _sha256_bytes(gz_data)
        size = len(gz_data)
        rroot = Path(raw_root(root))
        rel_file = f"{date_stamp}/{table}/{batch_id}.jsonl.gz"
        out_path = rroot / rel_file
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_name(out_path.name + f".{os.getpid()}.tmp")
        with open(tmp, "wb") as fh:
            fh.write(gz_data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, out_path)
        manifest = {
            "file": rel_file,
            "table": table,
            "rows": len(records),
            "sha256": sha_gz,
            "size": size,
            "captured_at": captured_at,
        }
        manifest_path = rroot / date_stamp / "manifest.jsonl"
        try:
            with open(manifest_path, "a", encoding="utf-8", newline="\n") as mf:
                mf.write(json.dumps(manifest, ensure_ascii=False, sort_keys=True) + "\n")
        except Exception:
            try:
                os.remove(out_path)
            except OSError:
                pass
            raise
        return {
            "table": table,
            "rows": len(records),
            "batch_id": batch_id,
            "file": rel_file,
            "sha256": sha_gz,
            "size": size,
            "captured_at": captured_at,
            "date": date_stamp,
            "command": command,
        }
    except RawSnapshotError:
        raise
    except Exception as exc:  # noqa: BLE001 —— 统一包装为 fail-closed 错误
        raise RawSnapshotError(f"{table} 捕获失败：{type(exc).__name__}: {exc}") from exc


def _is_under(path: str, root: str) -> bool:
    try:
        p = os.path.normcase(os.path.abspath(path))
        r = os.path.normcase(os.path.abspath(root))
        return os.path.commonpath([p, r]) == r
    except (ValueError, OSError):
        return False


def financial_auto_capture(table: str, df, dir_path: str) -> dict | None:
    """`common.parquet_store.upsert_by_year` 中央挂接：仅 full_download 生产写入的
    financial4 表（目标目录 basename=表名且在 MARKET_DATA_DIR 下）捕获原始响应。

    失败抛 RawSnapshotError（此时尚未写盘，调用方按 fail-closed 计失败）；返回捕获信息或 None。
    """
    if table not in FINANCIAL_RAW_TABLES:
        return None
    paths = _cfg_paths()
    mkt = getattr(paths, "MARKET_DATA_DIR", None)
    if not mkt:
        return None
    if os.path.basename(os.path.normpath(dir_path)) != table:
        return None
    if not _is_under(dir_path, str(mkt)):
        return None
    return capture_raw_df(table, df, command="full_download")
