# -*- coding: utf-8 -*-
"""表级逻辑 manifest 构建 / 校验（REQ-20261218-01 批 3 / D1a-G5；独立只读工具，零写库）。

**定位**：扩展既有 `_backup`（daily 7 / weekly 4 / monthly 12）+ `db_fingerprint` + `db_version`，
补「表级逻辑 manifest」（行数 / 日期 min-max / schema digest / 逐文件 sha256），并提供校验 /
最小重建校验命令；**不修改 `bt` 命令族/`COMMANDS` 15**，不写主库/快照/数据行。

**CLI**
    python tools/db/manifest.py build --out <json> [--market-dir <dir>]
        [--tables a,b,...] [--as-of YYYYMMDD] [--snapshot-id <str>] [--json] [--deep]
    python tools/db/manifest.py verify --manifest <json> [--market-dir <dir>] [--json]

- `--market-dir`：主库目录（market_data）；缺省环境变量优先（`BTF_DATA_DIR` /
  `CHICHAO_MARKET_DATA_DIR` / `CHICHAO_DATA_ROOT`），否则 `<盘符>:/全量数据/market_data`；
  传上级目录（含 `market_data/` 子目录，如 `全量数据` 或 `_backup/daily/YYYYMMDD`）自动落入
  `market_data`。可指向 `_backup` 快照副本做交叉校验（只读）。
- 默认表白名单 16：`daily, daily_basic, adj_factor, stk_limit, suspend_d, namechange,
  moneyflow, income, balancesheet, cashflow, fina_indicator, forecast, express,
  disclosure_date, index_weight, stock_basic`（`stock_basic` 路径 `metadata/stock_basic.parquet`）。
- `--tables`：逗号分隔子集（未知表名 → rc=2）；缺 parquet 的表**跳过并在
  `missing_tables` 列出并告警**（不崩溃）。
- `--as-of`：可选 YYYYMMDD（缺省 `as_of: null`）；`--snapshot-id`：可选，显式才写入；
  `--deep`：可选，默认关（对非空 `pk` 表计算 `pk_dup` = 重复键多余行数；18M 行大表开销大）。
- **schema（`db_manifest.v1`）**：顶层 `schema_version` / `as_of` / `db_version`
  （`metadata/db_version.json` 的 `version/generated_at/checkpoint_rev` 原值；缺文件→null）/
  `missing_tables` / `tables` /（可选）`snapshot_id`；逐表
  `rows, date_col, date_min, date_max, pk, files[{path,size,mtime_ns,sha256}], schema_sha256, pk_dup`。
  - `files[].path` 相对 market_data（posix），按 path 排序；`rows` 取 parquet metadata 累加；
  - `schema_sha256` = 该表首个文件 schema 的规范串 `f"{name}:{type}"` 以 `\\n` 连接的 sha256
    （与 D2 `tools/db/index_weight_manifest.py` 同公式）；
  - `date_col` 取 `config.TABLE_DATE_COL`（无登记 → null，`date_min/date_max` 为 null）；
    `date_min/date_max` 优先读 parquet row-group 统计（不全量读入内存），统计缺失时仅回退
    读该日期列取 min/max；
  - `pk` 取 `config.DB_AUDIT_PKEYS`（可空）；`pk_dup` 仅 `--deep` 时计算，否则 null。
- **verify**：按 manifest 中出现的表重算比对（rows / date_col / date_min / date_max / pk /
  schema_sha256 / files 的 path·size·sha256；**不比 mtime_ns / db_version**——快照副本 mtime
  可变、其他表变更致 db_version 漂移不应误报）；兼容 D2 `index_weight_manifest.py` 旧条目
  （仅含 `n_dates`/`n_codes` 时按当前数据重算 distinct 数比对）。
  退出码：**0 一致 / 1 差异（逐字段打印）/ 2 用法、IO 或解析错**。
- 确定性：无墙钟；`sort_keys=True`；同输入同参数 `build` 逐字节一致；依赖仅 stdlib+pyarrow。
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

_CODE_ROOT = Path(__file__).resolve().parents[2]
if str(_CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(_CODE_ROOT))
import config  # noqa: E402

_SCHEMA_VERSION = "db_manifest.v1"
DEFAULT_TABLES = (
    "daily",
    "daily_basic",
    "adj_factor",
    "stk_limit",
    "suspend_d",
    "namechange",
    "moneyflow",
    "income",
    "balancesheet",
    "cashflow",
    "fina_indicator",
    "forecast",
    "express",
    "disclosure_date",
    "index_weight",
    "stock_basic",
)
_DATE_COLS = dict(getattr(config, "TABLE_DATE_COL", {}) or {})
_AUDIT_PKEYS = dict(getattr(config, "DB_AUDIT_PKEYS", {}) or {})
_CTX_META_COLS = {"stock_basic"}  # 仅 metadata/ 布局的表


class ManifestError(ValueError):
    """用法/配置/解析错（CLI 映射 rc=2）。"""


def _default_market_dir() -> Path:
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
    if (base / "market_data").is_dir() and not (base / "daily").is_dir():
        return base / "market_data"
    return base


def _table_files(market_dir: Path, table: str) -> list[Path]:
    if table in _CTX_META_COLS:
        p = market_dir / "metadata" / f"{table}.parquet"
        return [p] if p.is_file() else []
    tdir = market_dir / table
    return sorted(tdir.glob("*.parquet")) if tdir.is_dir() else []


def _schema_sha256(schema: pa.Schema) -> str:
    parts = [f"{field.name}:{field.type}" for field in schema]
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_db_version(market_dir: Path) -> dict | None:
    path = market_dir / "metadata" / "db_version.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    return {
        "version": data.get("version"),
        "generated_at": data.get("generated_at"),
        "checkpoint_rev": data.get("checkpoint_rev"),
    }


def _leaf_col_index(pf: pq.ParquetFile, name: str) -> int | None:
    """parquet 顶层叶子列下标（列均为扁平结构；用 name 匹配，跨 pyarrow 版本稳定）。"""
    meta = pf.metadata
    for i in range(meta.num_columns):
        col = meta.schema.column(i)
        paths = [getattr(col, "path", None), getattr(col, "name", None)]
        if name in paths:
            return i
    return None


def _date_minmax_file(
    pf: pq.ParquetFile, path: Path, date_col: str
) -> tuple[str | None, str | None]:
    names = pf.schema_arrow.names
    if date_col not in names:
        return None, None
    meta = pf.metadata
    ci = _leaf_col_index(pf, date_col)
    mn: str | None = None
    mx: str | None = None
    ok = ci is not None and meta.num_row_groups > 0
    if ok:
        for rg in range(meta.num_row_groups):
            st = meta.row_group(rg).column(ci).statistics
            if st is None or not st.has_min_max:
                ok = False
                break
            lo_raw, hi_raw = st.min, st.max
            lo = lo_raw.decode("utf-8", "replace") if isinstance(lo_raw, bytes) else str(lo_raw)
            hi = hi_raw.decode("utf-8", "replace") if isinstance(hi_raw, bytes) else str(hi_raw)
            if mn is None or lo < mn:
                mn = lo
            if mx is None or hi > mx:
                mx = hi
    if ok:
        return mn, mx
    # 回退：仅读该日期列（不全表读入）
    col = pq.read_table(path, columns=[date_col]).column(0).combine_chunks()
    if len(col) == 0:
        return None, None
    lo_py = pc.min(col).as_py()
    hi_py = pc.max(col).as_py()
    return (None if lo_py is None else str(lo_py)), (None if hi_py is None else str(hi_py))


def _pk_dup_count(pk_tables: list[pa.Table], pk: list[str]) -> int:
    if not pk_tables:
        return 0
    combined = pa.concat_tables(pk_tables) if len(pk_tables) > 1 else pk_tables[0]
    if combined.num_rows == 0:
        return 0
    agg = combined.group_by(pk).aggregate([([], "count_all")])
    cnt = agg.column("count_all")
    if len(cnt) == 0:
        return 0
    extra = pc.sum(pc.subtract(cnt, pa.scalar(1, type=cnt.type))).as_py()
    return int(extra or 0)


def build_table_entry(market_dir: Path, table: str, *, deep: bool = False) -> dict | None:
    """构建单表条目；缺失（无 parquet 文件）返回 None。"""
    files = _table_files(market_dir, table)
    if not files:
        return None
    file_entries: list[dict] = []
    rows = 0
    schema_hash: str | None = None
    date_col = _DATE_COLS.get(table)
    date_min: str | None = None
    date_max: str | None = None
    pk_raw = _AUDIT_PKEYS.get(table)
    pk = list(pk_raw) if isinstance(pk_raw, (list, tuple)) and pk_raw else None
    pk_tables: list[pa.Table] = []
    for path in files:
        pf = pq.ParquetFile(path)
        rows += int(pf.metadata.num_rows)
        if schema_hash is None:
            schema_hash = _schema_sha256(pf.schema_arrow)
        st = path.stat()
        file_entries.append(
            {
                "path": path.relative_to(market_dir).as_posix(),
                "size": int(st.st_size),
                "mtime_ns": int(st.st_mtime_ns),
                "sha256": _sha256_file(path),
            }
        )
        if date_col:
            lo, hi = _date_minmax_file(pf, path, date_col)
            if lo is not None and (date_min is None or lo < date_min):
                date_min = lo
            if hi is not None and (date_max is None or hi > date_max):
                date_max = hi
        if deep and pk:
            t = pq.read_table(path, columns=pk)
            if t.num_rows:
                pk_tables.append(t)
    file_entries.sort(key=lambda e: e["path"])
    entry: dict = {
        "rows": rows,
        "date_col": date_col,
        "date_min": date_min,
        "date_max": date_max,
        "pk": pk,
        "files": file_entries,
        "schema_sha256": schema_hash,
        "pk_dup": _pk_dup_count(pk_tables, pk) if deep and pk else None,
    }
    return entry


def build_manifest(
    market_dir: Path,
    tables: list[str] | tuple[str, ...] | None = None,
    *,
    as_of: str | None = None,
    snapshot_id: str | None = None,
    deep: bool = False,
) -> dict:
    wanted = sorted(dict.fromkeys(tables if tables else DEFAULT_TABLES))
    unknown = [t for t in wanted if t not in DEFAULT_TABLES]
    if unknown:
        raise ManifestError(f"--tables 含未知表：{unknown}（默认白名单 16 表见 docstring）")
    missing: list[str] = []
    out_tables: dict[str, dict] = {}
    for t in wanted:
        entry = build_table_entry(market_dir, t, deep=deep)
        if entry is None:
            missing.append(t)
            continue
        out_tables[t] = entry
    payload: dict = {
        "schema_version": _SCHEMA_VERSION,
        "as_of": as_of,
        "db_version": _read_db_version(market_dir),
        "missing_tables": sorted(missing),
        "tables": out_tables,
    }
    if snapshot_id is not None:
        payload["snapshot_id"] = snapshot_id
    return payload


def _distinct_count(market_dir: Path, table: str, column: str) -> int | None:
    files = _table_files(market_dir, table)
    if not files:
        return None
    vals: set = set()
    for path in files:
        names = pq.ParquetFile(path).schema_arrow.names
        if column not in names:
            return None
        col = pq.read_table(path, columns=[column]).column(0)
        vals.update(pc.unique(col).to_pylist())
    return len(vals)


def _pick_code_col(market_dir: Path, table: str, pk: list[str] | None) -> str | None:
    files = _table_files(market_dir, table)
    if not files:
        return None
    names = pq.ParquetFile(files[0]).schema_arrow.names
    for cand in ("index_code", "ts_code"):
        if cand in names:
            return cand
    if pk:
        return pk[0]
    return None


def verify_manifest(manifest: dict, market_dir: Path) -> list[str]:
    """按 manifest 重算逐表逐字段比对，返回差异描述列表（空=一致）。"""
    if not isinstance(manifest, dict) or manifest.get("schema_version") != _SCHEMA_VERSION:
        raise ManifestError(f"manifest 须为 {_SCHEMA_VERSION!r} 的 JSON 对象")
    exp_tables = manifest.get("tables")
    if not isinstance(exp_tables, dict) or not exp_tables:
        raise ManifestError("manifest.tables 须为非空对象")
    unknown = sorted(t for t in exp_tables if t not in DEFAULT_TABLES)
    if unknown:
        raise ManifestError(f"manifest 含不支持的表：{unknown}")
    diffs: list[str] = []
    for t in sorted(exp_tables):
        exp = exp_tables[t]
        if not isinstance(exp, dict):
            raise ManifestError(f"manifest.tables.{t} 须为对象")
        act = build_table_entry(market_dir, t, deep=False)
        if act is None:
            diffs.append(f"tables.{t}: 当前数据缺失（无 parquet 文件；manifest 有）")
            continue
        for field in ("rows", "date_col", "date_min", "date_max", "pk", "schema_sha256"):
            if field in exp and exp[field] != act[field]:
                diffs.append(f"tables.{t}.{field}: manifest={exp[field]!r} 当前={act[field]!r}")
        efiles = {
            f.get("path"): f
            for f in (exp.get("files") or [])
            if isinstance(f, dict) and f.get("path")
        }
        afiles = {f["path"]: f for f in act["files"]}
        for p in sorted(set(efiles) | set(afiles)):
            if p not in efiles:
                diffs.append(f"tables.{t}.files[{p}]: 仅当前数据存在（manifest 缺失）")
                continue
            if p not in afiles:
                diffs.append(f"tables.{t}.files[{p}]: 当前数据缺失（manifest 有）")
                continue
            for key in ("size", "sha256"):
                if efiles[p].get(key) != afiles[p].get(key):
                    diffs.append(
                        f"tables.{t}.files[{p}].{key}: "
                        f"manifest={efiles[p].get(key)!r} 当前={afiles[p].get(key)!r}"
                    )
        # 兼容 D2 index_weight_manifest.py 旧条目：n_dates / n_codes（按当前数据重算 distinct）
        if "n_dates" in exp:
            dc = act["date_col"]
            got = _distinct_count(market_dir, t, dc) if dc else None
            if exp["n_dates"] != got:
                diffs.append(f"tables.{t}.n_dates: manifest={exp['n_dates']!r} 当前={got!r}")
        if "n_codes" in exp:
            col = _pick_code_col(market_dir, t, act["pk"])
            got = _distinct_count(market_dir, t, col) if col else None
            if exp["n_codes"] != got:
                diffs.append(f"tables.{t}.n_codes: manifest={exp['n_codes']!r} 当前={got!r}")
    return diffs


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="表级逻辑 manifest 构建/校验（db_manifest.v1；只读，rc 0/1/2）"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="构建表级 manifest（只读，确定性）")
    b.add_argument("--out", required=True, help="输出 manifest JSON 路径")
    b.add_argument("--market-dir", default=None, help="主库目录（缺省 全量数据/market_data）")
    b.add_argument("--tables", default=None, help="逗号分隔表子集（缺省默认 16 表白名单）")
    b.add_argument("--as-of", default=None, help="YYYYMMDD（可选，写入顶层 as_of）")
    b.add_argument("--snapshot-id", default=None, help="快照标识（可选，显式才写入）")
    b.add_argument("--json", action="store_true", help="stdout 输出同构 JSON")
    b.add_argument("--deep", action="store_true", help="计算 pk_dup（大表开销大，默认关）")
    v = sub.add_parser("verify", help="按 manifest 重算比对（rc 0/1/2）")
    v.add_argument("--manifest", required=True, help="manifest JSON 路径")
    v.add_argument("--market-dir", default=None, help="主库目录（可为 _backup 快照副本）")
    v.add_argument("--json", action="store_true", help="stdout 输出比对结果 JSON")
    return parser


def _dump(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2)


def _validate_as_of(raw: str | None) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if len(text) != 8 or not text.isdigit():
        raise ManifestError(f"--as-of 须为 YYYYMMDD，得 {raw!r}")
    return text


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else 2
    market_dir = _resolve_market_dir(args.market_dir)
    if not market_dir.is_dir():
        print(f"[error] 主库目录不存在：{market_dir}", file=sys.stderr)
        return 2
    if args.command == "build":
        try:
            as_of = _validate_as_of(args.as_of)
            tables = (
                [t.strip() for t in args.tables.split(",") if t.strip()]
                if args.tables
                else list(DEFAULT_TABLES)
            )
            if not tables:
                raise ManifestError("--tables 不能为空")
            manifest = build_manifest(
                market_dir,
                tables,
                as_of=as_of,
                snapshot_id=args.snapshot_id,
                deep=bool(args.deep),
            )
            out_path = Path(args.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(_dump(manifest) + "\n", encoding="utf-8", newline="\n")
        except (ManifestError, OSError, ValueError, pa.ArrowException) as exc:
            print(f"[error] build 失败：{exc}", file=sys.stderr)
            return 2
        if manifest["missing_tables"]:
            print(
                f"[warn] 缺失表已跳过（无 parquet）：{', '.join(manifest['missing_tables'])}",
                file=sys.stderr,
            )
        if args.json:
            print(_dump(manifest))
        else:
            print(
                f"[ok] manifest 已写出：{out_path}"
                f"（tables={len(manifest['tables'])} missing={len(manifest['missing_tables'])}）"
            )
        return 0
    # verify
    try:
        manifest_path = Path(args.manifest)
        expected = json.loads(manifest_path.read_text(encoding="utf-8"))
        diffs = verify_manifest(expected, market_dir)
    except (
        ManifestError,
        OSError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        pa.ArrowException,
    ) as exc:
        print(f"[error] verify 失败：{exc}", file=sys.stderr)
        return 2
    payload = {
        "ok": not diffs,
        "manifest": str(manifest_path),
        "market_dir": str(market_dir),
        "n_tables": len(expected.get("tables") or {}),
        "n_diffs": len(diffs),
        "diffs": diffs,
    }
    if args.json:
        print(_dump(payload))
    elif diffs:
        print(f"[diff] manifest 与当前数据不一致（{len(diffs)} 处）：")
        for d in diffs:
            print(f"  - {d}")
    else:
        print(f"[ok] manifest 校验一致（tables={payload['n_tables']}）")
    return 0 if not diffs else 1


if __name__ == "__main__":
    raise SystemExit(main())
