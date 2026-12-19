# -*- coding: utf-8 -*-
"""ingest_registry 伴随元数据：写入事件追加 + 只读查询 CLI（REQ-20261218-01 D1b-G1）。

**定位**：在**不新增 parquet 列、不重写历史分区**的前提下，以伴随元数据
`market_data\\metadata\\ingest_registry.jsonl`（append-only，每行一 JSON）记录
每次写盘成功的 `(table,key)` 事件；历史（登记表建立前）一律 `unknown_history`
（`ingest_ts=null`，不伪造）。

**事件行 schema（`ingest_registry.v1`）**
    {"schema_version":"ingest_registry.v1","table":str,"grain":"date"|"snapshot",
     "key":"YYYYMMDD"|"snapshot","rows":int,"ingest_ts":"YYYY-MM-DDTHH:MM:SSZ",
     "source_ts":null|"ISO8601","batch_id":str,"command":str}

- grain 白名单（写死）：`date` 15 表（key=日期列值，日期列=`config.TABLE_DATE_COL[table]`）：
  `daily, daily_basic, adj_factor, stk_limit, suspend_d, moneyflow, namechange, income,
  balancesheet, cashflow, fina_indicator, forecast, express, disclosure_date, index_weight`；
  `snapshot`：`stock_basic`。
- 写侧：`record_ingest_event` / `record_ingest_df`（各写盘路径成功后调用；失败仅 WARN 不阻断
  主数据、不伪造事件）。`ingest_ts` = 写盘成功时刻 UTC 秒精度；`source_ts` 仅源端提供才写，
  否则 null（禁止用 file mtime 冒充）。
- 读 CLI（只读）：
      python tools/db/ingest_ts.py --table <t> [--date YYYYMMDD] [--json]
      python tools/db/ingest_ts.py --table stock_basic [--snapshot] [--json]
  输出 `{table,key,grain,status:"recorded"|"unknown_history",ingest_ts,first_ingest_ts,
  last_ingest_ts,source_ts,rows_total,history:[events]}`；
  无登记/文件不存在 → `unknown_history`（rc=0）；未知表/缺参/非法日期/IO 错 → rc=2。
- 依赖仅 stdlib（`tools/db` 不引入 pyarrow/pandas 以外的第三方；本文件只用 stdlib）。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from collections import Counter
from datetime import date as _date, datetime, timezone

DATE_TABLES = (
    "daily",
    "daily_basic",
    "adj_factor",
    "stk_limit",
    "suspend_d",
    "moneyflow",
    "namechange",
    "income",
    "balancesheet",
    "cashflow",
    "fina_indicator",
    "forecast",
    "express",
    "disclosure_date",
    "index_weight",
)
SNAPSHOT_TABLES = ("stock_basic",)
REGISTRY_TABLES = DATE_TABLES + SNAPSHOT_TABLES

SCHEMA_VERSION = "ingest_registry.v1"
_EVENT_KEYS = (
    "schema_version",
    "table",
    "grain",
    "key",
    "rows",
    "ingest_ts",
    "source_ts",
    "batch_id",
    "command",
)
_ISO_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_ISO_ANY = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")


class UsageError(ValueError):
    """用法/配置/日期非法（CLI 映射 rc=2）。"""


def _cfg_paths():
    from config import paths as cfg_paths

    return cfg_paths


def registry_path() -> str:
    paths = _cfg_paths()
    val = getattr(paths, "INGEST_REGISTRY_PATH", None)
    if val:
        return str(val)
    return os.path.join(str(paths.META_DIR), "ingest_registry.jsonl")


def _valid_ymd8(text: object) -> bool:
    if not isinstance(text, str) or len(text) != 8 or not text.isdigit():
        return False
    try:
        _date(int(text[:4]), int(text[4:6]), int(text[6:8]))
    except ValueError:
        return False
    return True


def _norm_ymd(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    if isinstance(value, (int,)):
        value = str(value)
    s = str(value).strip()
    if s.lower() in ("", "nan", "nat", "none", "null"):
        return None
    s10 = s[:10].replace("-", "").replace("/", "")
    if len(s10) >= 8 and s10[:8].isdigit():
        return s10[:8]
    return None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _to_iso_z(now: object | None) -> str:
    if now is None:
        dt = _utc_now()
    elif isinstance(now, str):
        txt = now.strip()
        if _ISO_Z.match(txt):
            return txt
        dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
    elif isinstance(now, datetime):
        dt = now
    else:
        raise UsageError(f"now 须为 datetime/ISO 字符串/None，得 {type(now).__name__}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_registry_table(table: str) -> bool:
    return table in REGISTRY_TABLES


def grain_of(table: str) -> str:
    if table in SNAPSHOT_TABLES:
        return "snapshot"
    if table in DATE_TABLES:
        return "date"
    raise UsageError(f"未知登记表：{table!r}（白名单 15 日期表 + stock_basic snapshot）")


def validate_event(ev: object) -> None:
    """严格校验事件行（schema/类型/日期/白名单）；不合法抛 ValueError。"""
    if not isinstance(ev, dict):
        raise ValueError("事件须为 JSON 对象")
    missing = [k for k in _EVENT_KEYS if k not in ev]
    extra = [k for k in ev if k not in _EVENT_KEYS]
    if missing or extra:
        raise ValueError(f"事件字段不符：缺 {missing} 多 {extra}")
    if ev["schema_version"] != SCHEMA_VERSION:
        raise ValueError(f"schema_version 须为 {SCHEMA_VERSION!r}，得 {ev['schema_version']!r}")
    table = ev["table"]
    if table not in REGISTRY_TABLES:
        raise ValueError(f"table 不在白名单：{table!r}")
    expected_grain = grain_of(table)
    if ev["grain"] != expected_grain:
        raise ValueError(f"grain 须为 {expected_grain!r}（table={table}），得 {ev['grain']!r}")
    key = ev["key"]
    if expected_grain == "snapshot":
        if key != "snapshot":
            raise ValueError(f"snapshot 表 key 须为 'snapshot'，得 {key!r}")
    elif not _valid_ymd8(key):
        raise ValueError(f"date 表 key 须为合法 YYYYMMDD，得 {key!r}")
    rows = ev["rows"]
    if isinstance(rows, bool) or not isinstance(rows, int) or rows < 0:
        raise ValueError(f"rows 须为非负整数，得 {rows!r}")
    if not isinstance(ev["ingest_ts"], str) or not _ISO_Z.match(ev["ingest_ts"]):
        raise ValueError(f"ingest_ts 须为 UTC 秒精度 ISO(Z)，得 {ev['ingest_ts']!r}")
    src = ev["source_ts"]
    if src is not None and (not isinstance(src, str) or not _ISO_ANY.match(src)):
        raise ValueError(f"source_ts 须为 null 或 ISO8601，得 {src!r}")
    for field in ("batch_id", "command"):
        if not isinstance(ev[field], str) or not ev[field].strip():
            raise ValueError(f"{field} 须为非空字符串，得 {ev[field]!r}")


def make_batch_id(command: str, table: str, key: str, rows: int) -> str:
    cmd = re.sub(r"[^A-Za-z0-9_.:-]+", "-", str(command or "cmd"))
    return f"{cmd}_{table}_{key}_{int(rows)}"


def _pytest_prod_guard(target_path: str) -> bool:
    """防单测污染生产：pytest 进程（PYTEST_CURRENT_TEST）且目标=默认生产 registry 时跳过自动追加。

    显式覆写路径（monkeypatch config.paths.INGEST_REGISTRY_PATH 或 env）不跳过；生产运行不在 pytest 环境。
    """
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    paths = _cfg_paths()
    default = os.path.join(str(paths.META_DIR), "ingest_registry.jsonl")
    return os.path.normcase(os.path.abspath(target_path)) == os.path.normcase(
        os.path.abspath(default)
    )


def append_event(ev: dict, *, path: str | None = None) -> None:
    """严格校验并追加一行（append-only）。IO 失败抛异常（调用方决定 WARN/不阻断）。"""
    validate_event(ev)
    target = path or registry_path()
    parent = os.path.dirname(os.path.abspath(target))
    os.makedirs(parent, exist_ok=True)
    line = json.dumps(ev, ensure_ascii=False, sort_keys=True) + "\n"
    with open(target, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(line)


def record_ingest_event(
    table: str,
    key: str,
    rows: int,
    command: str,
    *,
    grain: str | None = None,
    batch_id: str | None = None,
    source_ts: str | None = None,
    now: object | None = None,
    path: str | None = None,
) -> dict | None:
    """追加单事件（失败 WARN 不阻断、不伪造）；返回事件或 None。"""
    try:
        target_path = path or registry_path()
        if _pytest_prod_guard(target_path):
            return None  # pytest 内且目标=默认生产登记表：跳过自动写库（防污染）
        g = grain or grain_of(table)
        ev = {
            "schema_version": SCHEMA_VERSION,
            "table": table,
            "grain": g,
            "key": str(key),
            "rows": int(rows),
            "ingest_ts": _to_iso_z(now),
            "source_ts": source_ts,
            "batch_id": batch_id or make_batch_id(command, table, str(key), int(rows)),
            "command": str(command),
        }
        validate_event(ev)
        append_event(ev, path=target_path)
        return ev
    except Exception as exc:  # noqa: BLE001 —— 契约：registry 失败 WARN 不阻断主数据
        print(
            f"[WARN] ingest_registry 追加失败（不阻断主数据/不伪造事件）：{table} {key}: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return None


def _len_df(df: object) -> int:
    try:
        return int(len(df))  # type: ignore[arg-type]
    except Exception:
        return 0


def date_counts(table: str, df: object) -> dict[str, int]:
    """从批次 df 统计 `日期键 -> 行数`（日期列=`config.TABLE_DATE_COL[table]`）。"""
    if table not in DATE_TABLES or df is None:
        return {}
    from config import TABLE_DATE_COL

    date_col = TABLE_DATE_COL.get(table)
    if not date_col:
        return {}
    values: list = []
    if hasattr(df, "column_names") and hasattr(df, "column"):  # pyarrow.Table
        if date_col in df.column_names:  # type: ignore[attr-defined]
            values = df.column(date_col).to_pylist()  # type: ignore[attr-defined]
    elif hasattr(df, "columns") and hasattr(df, "__getitem__"):  # pandas.DataFrame
        if date_col in df.columns:  # type: ignore[attr-defined]
            values = df[date_col].tolist()  # type: ignore[index]
    elif isinstance(df, list):
        values = [r.get(date_col) if isinstance(r, dict) else None for r in df]
    counts: Counter[str] = Counter()
    for v in values:
        k = _norm_ymd(v)
        if k is not None and _valid_ymd8(k):
            counts[k] += 1
    return {k: int(counts[k]) for k in sorted(counts)}


def record_ingest_df(
    table: str,
    df: object,
    command: str,
    *,
    batch_id: str | None = None,
    source_ts: str | None = None,
    now: object | None = None,
    path: str | None = None,
    default_key: str | None = None,
) -> list[dict]:
    """按批次 df 追加事件（白名单外静默忽略；失败仅 WARN 不阻断）；返回已追加事件。"""
    if table not in REGISTRY_TABLES:
        return []
    events: list[dict] = []
    try:
        if table in SNAPSHOT_TABLES:
            ev = record_ingest_event(
                table,
                "snapshot",
                _len_df(df),
                command,
                batch_id=batch_id,
                source_ts=source_ts,
                now=now,
                path=path,
            )
            return [ev] if ev else []
        counts = date_counts(table, df)
        if not counts and default_key and _len_df(df) > 0 and _valid_ymd8(default_key):
            counts = {default_key: _len_df(df)}
        for k in sorted(counts):
            ev = record_ingest_event(
                table,
                k,
                counts[k],
                command,
                batch_id=batch_id,
                source_ts=source_ts,
                now=now,
                path=path,
            )
            if ev:
                events.append(ev)
    except Exception as exc:  # noqa: BLE001
        print(
            f"[WARN] ingest_registry 批次记录失败（不阻断主数据）：{table}: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
    return events


def maybe_record_stock_basic_write(
    path: str, rows: int, *, command: str = "full_download"
) -> dict | None:
    """`_atomic_write_parquet` 中央挂接：仅当路径=生产 stock_basic.parquet 时记 snapshot 事件。"""
    try:
        paths = _cfg_paths()
        mkt = getattr(paths, "MARKET_DATA_DIR", None)
        if not mkt:
            return None
        target = os.path.join(str(mkt), "metadata", "stock_basic.parquet")
        if os.path.normcase(os.path.abspath(path)) != os.path.normcase(os.path.abspath(target)):
            return None
        return record_ingest_event("stock_basic", "snapshot", int(rows), command)
    except Exception as exc:  # noqa: BLE001 —— 永不阻断写盘
        print(
            f"[WARN] ingest_registry stock_basic 记录失败（不阻断）：{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return None


def query_ingest(
    table: str, key: str | None = None, *, path: str | None = None
) -> dict:
    """只读查询（返回契约结构；无登记 → unknown_history）。用法错抛 UsageError。"""
    if table not in REGISTRY_TABLES:
        raise UsageError(f"未知 --table：{table!r}（白名单见 docstring）")
    grain = grain_of(table)
    if grain == "snapshot":
        query_key = "snapshot"
    else:
        if key is None:
            raise UsageError(f"--table {table} 需 --date YYYYMMDD")
        if not _valid_ymd8(str(key)):
            raise UsageError(f"--date 须为合法 YYYYMMDD，得 {key!r}")
        query_key = str(key)
    target = path or registry_path()
    events: list[dict] = []
    if os.path.isfile(target):
        try:
            with open(target, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(ev, dict):
                        continue
                    if ev.get("table") != table or ev.get("key") != query_key:
                        continue
                    if ev.get("schema_version") != SCHEMA_VERSION:
                        continue
                    events.append(ev)
        except OSError as exc:
            raise UsageError(f"读取登记表失败：{exc}") from None
    if not events:
        return {
            "table": table,
            "key": query_key,
            "grain": grain,
            "status": "unknown_history",
            "ingest_ts": None,
            "first_ingest_ts": None,
            "last_ingest_ts": None,
            "source_ts": None,
            "rows_total": 0,
            "history": [],
        }
    first_ts = events[0].get("ingest_ts")
    last_ev = events[-1]
    last_ts = last_ev.get("ingest_ts")
    return {
        "table": table,
        "key": query_key,
        "grain": grain,
        "status": "recorded",
        "ingest_ts": last_ts,
        "first_ingest_ts": first_ts,
        "last_ingest_ts": last_ts,
        "source_ts": last_ev.get("source_ts"),
        "rows_total": int(sum(int(e.get("rows") or 0) for e in events)),
        "history": events,
    }


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="ingest_registry 只读查询（rc 0/2）")
    p.add_argument("--table", required=True, help="表名（15 日期表 + stock_basic）")
    p.add_argument("--date", default=None, help="YYYYMMDD（date 表必填；stock_basic 可省）")
    p.add_argument("--snapshot", action="store_true", help="stock_basic snapshot（缺省即 snapshot）")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    return p


def main(argv: list[str] | None = None) -> int:
    try:
        args = _build_parser().parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else 2
    try:
        res = query_ingest(args.table, args.date)
    except UsageError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(res, ensure_ascii=False, sort_keys=True, indent=2))
    else:
        print(
            f"{res['table']} {res['key']} [{res['grain']}] → {res['status']}"
            f" | ingest_ts={res['ingest_ts']} rows_total={res['rows_total']}"
            f" | history_n={len(res['history'])}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
