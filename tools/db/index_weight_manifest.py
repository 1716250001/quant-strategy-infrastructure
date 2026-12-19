# -*- coding: utf-8 -*-
"""index_weight 覆盖前版本快照 / manifest（REQ-20261218-01 D2-NF6；独立只读工具）。

**背景**：`index_weight` 为单文件 `by_month + subset="*"` 全列判重增量合并——
同月重拉按 `keep="last"` 原地改值不可审计（「无版本」= 无覆盖前快照/版本清单）。
本工具只做**版本快照/manifest**，不修任何数据行（畸形日期行归 REQ-20261215-04；
若该单后续修正数据行，重跑 build 留新基线并把旧 manifest 归档至 `备份\\回执\\`）。

**CLI**
    python tools/db/index_weight_manifest.py build --out <json>
        [--data-root <dir>] [--generated-at <iso>] [--json]
    python tools/db/index_weight_manifest.py verify --manifest <json>
        [--data-root <dir>] [--json]

- `--data-root`：数据根（缺省 `<工作区>/全量数据/market_data`）；传入 `<工作区>/全量数据`
  这类上级目录时自动落到 `<dir>/market_data`。
- `--generated-at`：仅显式注入时写入顶层 `generated_at`；**缺省不写**（无墙钟、保确定性）。
- 退出码：**0 成功/一致 / 1 差异（逐字段打印）/ 2 用法、IO 或解析错**。
- 确定性：`sort_keys=True`、无墙钟；同输入同参数 `build` 逐字节一致。

**schema（`db_manifest.v1`，与 D1a `tools/db/manifest.py` 同源）**
    顶层：`schema_version` / `data_version`（`metadata/db_version.json` 的 `version`）/
          `tables` /（可选）`generated_at`
    `tables.index_weight`：`rows` / `n_dates` / `date_min` / `date_max` /
          `n_codes`（distinct `index_code`）/ `files[{path,size,mtime_ns,sha256}]`
          （`path` 相对数据根 = market_data，按 path 排序）/ `schema_sha256`
          （列名+dtype 规范串 `f"{name}:{type}"` 以 `\\n` 连接的 sha256）
- `verify` 比对字段：`rows/n_dates/date_min/date_max/n_codes/schema_sha256` 与
  `files` 的 `path/size/sha256`；**不比** `mtime_ns`/`data_version`/`generated_at`
  （快照副本 mtime 必变、其他表变更致 db_version 漂移不应误报 index_weight 漂移）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

_SCHEMA_VERSION = "db_manifest.v1"
_TABLE = "index_weight"
_DATE_COLUMN = "trade_date"
_CODE_COLUMN = "index_code"

_CODE_ROOT = Path(__file__).resolve().parents[2]

_COMPARE_FIELDS = ("rows", "n_dates", "date_min", "date_max", "n_codes", "schema_sha256")
_FILE_COMPARE_FIELDS = ("size", "sha256")


def _default_market_dir() -> Path:
    """默认主库目录：环境变量优先（BTF_DATA_DIR / CHICHAO_MARKET_DATA_DIR /
    CHICHAO_DATA_ROOT），否则按 btf 同款盘符约定 `<盘符>:/全量数据/market_data`。"""
    for key in ("BTF_DATA_DIR", "CHICHAO_MARKET_DATA_DIR"):
        value = os.environ.get(key)
        if value:
            return Path(value)
    data_root = os.environ.get("CHICHAO_DATA_ROOT")
    if data_root:
        return Path(data_root) / "market_data"
    return Path(_CODE_ROOT.anchor) / "全量数据" / "market_data"


def _resolve_market_dir(raw: str | None) -> Path:
    base = Path(raw) if raw else _default_market_dir()
    if (base / "market_data").is_dir() and not (base / _TABLE).is_dir():
        return base / "market_data"
    return base


def _schema_sha256(schema: pa.Schema) -> str:
    parts = [f"{field.name}:{field.type}" for field in schema]
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_data_version(market_dir: Path) -> str | None:
    path = market_dir / "metadata" / "db_version.json"
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if isinstance(payload, dict) and payload.get("version") is not None:
        return str(payload["version"])
    return None


def _n_unique(parts: list[pa.Array | pa.ChunkedArray]) -> int:
    if not parts:
        return 0
    if len(parts) == 1:
        return int(len(parts[0]))
    merged = pc.unique(pa.chunked_array(parts))
    return int(len(merged))


def build_manifest(market_dir: Path) -> dict:
    """只读构建 index_weight manifest payload（确定性，无墙钟）。"""
    tdir = market_dir / _TABLE
    files = sorted(tdir.glob("*.parquet")) if tdir.is_dir() else []
    if not files:
        raise FileNotFoundError(f"缺 index_weight parquet：{tdir}")
    rows = 0
    date_min: str | None = None
    date_max: str | None = None
    unique_dates: list[pa.Array | pa.ChunkedArray] = []
    unique_codes: list[pa.Array | pa.ChunkedArray] = []
    file_entries: list[dict] = []
    schema_hash: str | None = None
    for path in files:
        pf = pq.ParquetFile(path)
        rows += int(pf.metadata.num_rows)
        if schema_hash is None:
            schema_hash = _schema_sha256(pf.schema_arrow)
        stat = path.stat()
        file_entries.append(
            {
                "path": path.relative_to(market_dir).as_posix(),
                "size": int(stat.st_size),
                "mtime_ns": int(stat.st_mtime_ns),
                "sha256": _sha256_file(path),
            }
        )
        dcol = (
            pq.read_table(path, columns=[_DATE_COLUMN])
            .column(_DATE_COLUMN)
            .combine_chunks()
        )
        if len(dcol):
            lo = pc.min(dcol).as_py()
            hi = pc.max(dcol).as_py()
            if lo is not None and (date_min is None or str(lo) < date_min):
                date_min = str(lo)
            if hi is not None and (date_max is None or str(hi) > date_max):
                date_max = str(hi)
            unique_dates.append(pc.unique(dcol))
        ccol = (
            pq.read_table(path, columns=[_CODE_COLUMN])
            .column(_CODE_COLUMN)
            .combine_chunks()
        )
        if len(ccol):
            unique_codes.append(pc.unique(ccol))
    table_entry = {
        "rows": rows,
        "n_dates": _n_unique(unique_dates),
        "date_min": date_min,
        "date_max": date_max,
        "n_codes": _n_unique(unique_codes),
        "files": sorted(file_entries, key=lambda e: e["path"]),
        "schema_sha256": schema_hash,
    }
    return {
        "schema_version": _SCHEMA_VERSION,
        "data_version": _read_data_version(market_dir),
        "tables": {_TABLE: table_entry},
    }


def compare_manifests(expected: dict, actual: dict) -> list[str]:
    """逐表逐字段比对（返回差异描述列表；空 = 一致）。"""
    diffs: list[str] = []
    exp_tables = expected.get("tables") if isinstance(expected.get("tables"), dict) else {}
    act_tables = actual.get("tables") if isinstance(actual.get("tables"), dict) else {}
    for tname in sorted(set(exp_tables) | set(act_tables)):
        if tname not in exp_tables:
            diffs.append(f"tables.{tname}: 仅当前数据存在（manifest 缺失）")
            continue
        if tname not in act_tables:
            diffs.append(f"tables.{tname}: 当前数据缺失（manifest 有）")
            continue
        e, a = exp_tables[tname], act_tables[tname]
        if not isinstance(e, dict) or not isinstance(a, dict):
            diffs.append(f"tables.{tname}: 条目非对象")
            continue
        for field in _COMPARE_FIELDS:
            if e.get(field) != a.get(field):
                diffs.append(
                    f"tables.{tname}.{field}: manifest={e.get(field)!r} 当前={a.get(field)!r}"
                )
        efiles = {
            f.get("path"): f for f in (e.get("files") or []) if isinstance(f, dict) and f.get("path")
        }
        afiles = {
            f.get("path"): f for f in (a.get("files") or []) if isinstance(f, dict) and f.get("path")
        }
        for p in sorted(set(efiles) | set(afiles)):
            if p not in efiles:
                diffs.append(f"tables.{tname}.files[{p}]: 仅当前数据存在（manifest 缺失）")
                continue
            if p not in afiles:
                diffs.append(f"tables.{tname}.files[{p}]: 当前数据缺失（manifest 有）")
                continue
            for key in _FILE_COMPARE_FIELDS:
                if efiles[p].get(key) != afiles[p].get(key):
                    diffs.append(
                        f"tables.{tname}.files[{p}].{key}: "
                        f"manifest={efiles[p].get(key)!r} 当前={afiles[p].get(key)!r}"
                    )
    return diffs


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="index_weight 覆盖前版本快照/manifest（db_manifest.v1；只读）"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="生成 index_weight manifest（只读，确定性）")
    b.add_argument("--out", required=True, help="输出 manifest JSON 路径")
    b.add_argument("--data-root", default=None, help="数据根（缺省 全量数据/market_data）")
    b.add_argument("--generated-at", default=None, help="显式注入 generated_at（缺省不写）")
    b.add_argument("--json", action="store_true", help="stdout 输出同构 JSON")
    v = sub.add_parser("verify", help="按 manifest 重算比对（rc 0/1/2）")
    v.add_argument("--manifest", required=True, help="manifest JSON 路径")
    v.add_argument("--data-root", default=None, help="数据根（缺省 全量数据/market_data）")
    v.add_argument("--json", action="store_true", help="stdout 输出比对结果 JSON")
    return parser


def _dump(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2)


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:  # argparse 用法错 → 2（--help 为 0）
        code = exc.code
        return int(code) if isinstance(code, int) else 2
    market_dir = _resolve_market_dir(args.data_root)
    if args.command == "build":
        try:
            manifest = build_manifest(market_dir)
            if args.generated_at is not None:
                manifest["generated_at"] = args.generated_at
            out_path = Path(args.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(_dump(manifest) + "\n", encoding="utf-8", newline="\n")
        except (OSError, ValueError, pa.ArrowException) as exc:
            print(f"[error] build 失败：{exc}", file=sys.stderr)
            return 2
        if args.json:
            print(_dump(manifest))
        else:
            rows = manifest["tables"][_TABLE]["rows"]
            print(f"[ok] manifest 已写出：{out_path}（rows={rows}）")
        return 0
    # verify
    try:
        manifest_path = Path(args.manifest)
        expected = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(f"[error] manifest 不可读：{exc}", file=sys.stderr)
        return 2
    if (
        not isinstance(expected, dict)
        or expected.get("schema_version") != _SCHEMA_VERSION
        or not isinstance(expected.get("tables"), dict)
        or _TABLE not in expected["tables"]
    ):
        print(
            f"[error] manifest 结构非法（须 schema_version={_SCHEMA_VERSION!r} 且含 tables.{_TABLE}）",
            file=sys.stderr,
        )
        return 2
    try:
        actual = build_manifest(market_dir)
    except (OSError, ValueError, pa.ArrowException) as exc:
        print(f"[error] 读取当前数据失败：{exc}", file=sys.stderr)
        return 2
    diffs = compare_manifests(expected, actual)
    payload = {
        "ok": not diffs,
        "table": _TABLE,
        "data_root": str(market_dir),
        "n_diffs": len(diffs),
        "diffs": diffs,
    }
    if args.json:
        print(_dump(payload))
    elif diffs:
        print(f"[diff] index_weight manifest 不一致（{len(diffs)} 处）：")
        for d in diffs:
            print(f"  - {d}")
    else:
        rows = actual["tables"][_TABLE]["rows"]
        print(f"[ok] index_weight manifest 校验一致（rows={rows}）")
    return 0 if not diffs else 1


if __name__ == "__main__":
    raise SystemExit(main())
