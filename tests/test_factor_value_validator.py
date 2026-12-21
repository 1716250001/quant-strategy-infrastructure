# -*- coding: utf-8 -*-
"""REQ-20261221-01 U1-U14 + V1：factor_value 校验器 / 统一读取 API / 通用写入闭环测试。

夹具全部写 tmp_path；真实产物只读用例标 @pytest.mark.slow；
不写 D:\\全量数据、不写真实 数据\\factor_value。
"""

import hashlib
import json
import shutil
from pathlib import Path

import pandas as pd
import pytest

import config
from common import factor_value as fv
from tools.research import validate_factor_value as vcli

DB_VERSION = "MD-20261221.1"


# ============================================================
# fixture 辅助
# ============================================================
def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _open_days(start="2024-01-01", end="2026-12-31"):
    return [d.strftime("%Y%m%d") for d in pd.bdate_range(start, end)]


def _make_market(
    tmp_path,
    *,
    name="mkt",
    open_days=None,
    daily_basic_rows=None,
    db_version=DB_VERSION,
):
    """构造 fixture 主库根：trade_cal（SSE 开市日）+ db_version.json（+ 可选 daily_basic 年分区）。"""
    root = tmp_path / name
    meta = root / "metadata"
    meta.mkdir(parents=True, exist_ok=True)
    days = open_days if open_days is not None else _open_days()
    pd.DataFrame(
        {
            "exchange": "SSE",
            "cal_date": days,
            "is_open": 1,
            "pretrade_date": "",
        }
    ).to_parquet(meta / "trade_cal.parquet", index=False)
    (meta / "db_version.json").write_text(json.dumps({"version": db_version}), encoding="utf-8")
    if daily_basic_rows is not None:
        tdir = root / "daily_basic"
        tdir.mkdir(parents=True, exist_ok=True)
        by_year = {}
        for r in daily_basic_rows:
            by_year.setdefault(str(r["trade_date"])[:4], []).append(r)
        for year, rows in by_year.items():
            pd.DataFrame(rows).to_parquet(tdir / f"{year}.parquet", index=False)
    return root


def _rows(
    factor_name="probe_factor",
    version="probe_factor.v1",
    *,
    db_version=DB_VERSION,
    source_table="fina_indicator",
    dates=None,
    syms=("000001.SZ", "000002.SZ"),
):
    dates = dates or [("20241231", "20250102"), ("20250630", "20250701")]
    out = []
    for i, sym in enumerate(syms):
        for j, (value_dt, available_at) in enumerate(dates):
            out.append(
                {
                    "factor_name": factor_name,
                    "factor_version": version,
                    "sym": sym,
                    "value_dt": value_dt,
                    "available_at": available_at,
                    "value": 1.0 + i + j * 10,
                    "source_table": source_table,
                    "db_version": db_version,
                }
            )
    return out


def _source_tables(table="fina_indicator", rows=4, max_ann_date="20250630", digest=None):
    return {
        table: {
            "rows": rows,
            "max_ann_date": max_ann_date,
            "digest": digest or ("a" * 64),
        }
    }


def _write(
    df,
    root,
    *,
    factor_name="probe_factor",
    factor_version="probe_factor.v1",
    db_version=DB_VERSION,
    source_tables=None,
    rule=None,
):
    kwargs = {}
    if rule is not None:
        kwargs["available_at_rule"] = rule
    return fv.write_factor_value(
        pd.DataFrame(df),
        factor_name=factor_name,
        factor_version=factor_version,
        db_version=db_version,
        source_tables=source_tables if source_tables is not None else _source_tables(),
        root=str(root),
        **kwargs,
    )


def _write_raw(
    root,
    df,
    *,
    factor_name="probe_factor",
    factor_version="probe_factor.v1",
    db_version=DB_VERSION,
    source_tables=None,
    rule="ann_date+1_trading_day",
    as_of_semantics="decision_time",
    revision_policy=None,
    cast=True,
    manifest_overrides=None,
):
    """绕过 write_factor_value 校验直接落盘（负向夹具用；manifest 结构同契约）。"""
    vdir = Path(root) / f"factor_name={factor_name}" / f"factor_version={factor_version}"
    vdir.mkdir(parents=True, exist_ok=True)
    work = df.copy()
    if cast:
        for c in fv._STRING_COLUMNS:
            work[c] = work[c].astype("string")
        work["value"] = pd.to_numeric(work["value"], errors="coerce").astype("float64")
    parts = {}
    years = sorted(set(work["value_dt"].astype(str).str[:4]))
    for year in years:
        part = work[work["value_dt"].astype(str).str[:4] == year]
        fname = f"year={year}.parquet"
        part.to_parquet(vdir / fname, index=False)
        parts[fname] = _sha(vdir / fname)
    src_tables = source_tables if source_tables is not None else _source_tables()
    if revision_policy is None:
        revision_policy = {
            t: config.REVISION_POLICY[t] for t in src_tables if t in config.REVISION_POLICY
        }
    manifest = {
        "factor_name": factor_name,
        "factor_version": factor_version,
        "db_version": db_version,
        "built_at": "2026-12-21T08:00:00+08:00",
        "builder_version": fv.FACTOR_BUILDER_VERSION,
        "rows": len(work),
        "value_dt_range": [
            str(work["value_dt"].min()),
            str(work["value_dt"].max()),
        ],
        "available_at_range": [
            str(work["available_at"].min()),
            str(work["available_at"].max()),
        ],
        "source_tables": src_tables,
        "policy": {
            "as_of_semantics": as_of_semantics,
            "available_at_rule": rule,
            "default_lookback_months": config.DEFAULT_LOOKBACK_MONTHS,
            "revision_policy": revision_policy,
            "revision_history_note": "历史修订不可回放，旧快照不保留；源数据修订须同版本全量重建",
        },
        "partitions": parts,
    }
    if manifest_overrides:
        manifest.update(manifest_overrides)
    (vdir / "_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return vdir, manifest


def _failed_ids(result):
    return {c["id"] for c in result["checks"] if not c["ok"]}


def _snapshot(root):
    root = Path(root)
    return {
        p.relative_to(root).as_posix(): _sha(p) for p in sorted(root.rglob("*")) if p.is_file()
    }


# ============================================================
# U1：validator 正向——真实 2 因子产物（slow，只读）
# ============================================================
@pytest.mark.slow
def test_u1_validate_real_two_factors(capsys):
    cases = [
        ("roe_yearly", "roe_yearly.v1", 266696, 35),
        ("revenue_yoy", "revenue_yoy.v1", 326505, 36),
    ]
    for name, ver, rows, parts in cases:
        res = fv.validate_factor_value(name, ver)
        assert res["ok"] is True, res["errors"]
        assert res["rows"] == rows
        assert res["partitions"] == parts
        assert res["sha_ok"] is True
        assert res["available_at_rule"] == "ann_date+1_trading_day"
        assert res["available_at_rule"] == config.FACTOR_REGISTRY[name]["available_at_rule"]
        assert [c["id"] for c in res["checks"]] == list(fv.VALIDATOR_CHECK_IDS)
        assert len(res["checks"]) == 15
        assert all(c["ok"] for c in res["checks"])
        assert res["errors"] == []

    rc = vcli.main(["--factor", "roe_yearly", "--json"])
    captured = capsys.readouterr()
    assert rc == 0
    payload = json.loads(captured.out)
    assert payload["ok"] is True
    assert payload["rows"] == 266696
    assert payload["partitions"] == 35
    assert payload["sha_ok"] is True
    assert payload["available_at_rule"] == "ann_date+1_trading_day"
    assert captured.err == ""


# ============================================================
# U2：validator 正向——tmp_path 合成 8 列产物 + manifest
# ============================================================
def test_u2_validate_positive_synthetic(tmp_path):
    market = _make_market(tmp_path)
    out = tmp_path / "fv"
    _write(_rows(), out)
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out, market_root=market
    )
    assert res["ok"] is True, res["errors"]
    assert len(res["checks"]) == 15
    assert all(c["ok"] for c in res["checks"])
    assert res["rows"] == 4
    assert res["partitions"] == 2
    assert res["sha_ok"] is True
    assert res["available_at_rule"] == "ann_date+1_trading_day"
    assert res["root"] == str(out)
    assert res["market_root"] == str(market)
    assert res["errors"] == []


# ============================================================
# U3：负向——分区篡改 / 缺分区 / 多分区 / 临时残留
# ============================================================
def test_u3_partition_tampering_detected(tmp_path):
    market = _make_market(tmp_path)

    # ① 改分区内容（保持可读同结构）→ partition_sha256 失败
    out1 = tmp_path / "fv_tamper"
    vdir1, _ = _write_raw(out1, pd.DataFrame(_rows()))
    part_path = vdir1 / "year=2025.parquet"
    part = pd.read_parquet(part_path)
    part.loc[0, "value"] = float(part.loc[0, "value"]) + 1.0
    part.to_parquet(part_path, index=False)
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out1, market_root=market
    )
    assert res["ok"] is False
    assert res["sha_ok"] is False
    assert _failed_ids(res) == {"partition_sha256"}
    assert any(
        e.startswith("partition_sha256:") and "year=2025.parquet" in e for e in res["errors"]
    )

    # ② 删 1 分区 → partitions_match_disk
    out2 = tmp_path / "fv_missing"
    vdir2, _ = _write_raw(out2, pd.DataFrame(_rows()))
    (vdir2 / "year=2024.parquet").unlink()
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out2, market_root=market
    )
    assert res["ok"] is False
    assert "partitions_match_disk" in _failed_ids(res)
    assert any("缺分区" in e and "year=2024.parquet" in e for e in res["errors"])

    # ③ 多 1 分区 → partitions_match_disk
    out3 = tmp_path / "fv_extra"
    vdir3, _ = _write_raw(out3, pd.DataFrame(_rows()))
    shutil.copy(vdir3 / "year=2025.parquet", vdir3 / "year=2026.parquet")
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out3, market_root=market
    )
    assert res["ok"] is False
    assert "partitions_match_disk" in _failed_ids(res)
    assert any("多余分区" in e and "year=2026.parquet" in e for e in res["errors"])

    # ④ 临时残留 *.tmp-* → partitions_match_disk
    out4 = tmp_path / "fv_tmp"
    vdir4, _ = _write_raw(out4, pd.DataFrame(_rows()))
    (vdir4 / ".year=2025.parquet.tmp-deadbeef").write_bytes(b"x")
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out4, market_root=market
    )
    assert res["ok"] is False
    assert "partitions_match_disk" in _failed_ids(res)
    assert any("临时残留" in e for e in res["errors"])


# ============================================================
# U4：负向——manifest rows / 主键重复 / NaN / 列多一列 / dtype / 范围
# ============================================================
def test_u4_manifest_and_data_contract_violations(tmp_path):
    market = _make_market(tmp_path)
    base = _rows()

    # ① manifest rows 改值
    out = tmp_path / "fv_rows"
    vdir, manifest = _write_raw(out, pd.DataFrame(base))
    manifest["rows"] = manifest["rows"] + 1
    (vdir / "_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out, market_root=market
    )
    assert res["ok"] is False
    assert "rows_and_range" in _failed_ids(res)
    assert any(e.startswith("rows_and_range:") and "rows" in e for e in res["errors"])

    # ② 主键重复
    out = tmp_path / "fv_dup"
    _write_raw(out, pd.DataFrame([*base, dict(base[0])]))
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out, market_root=market
    )
    assert res["ok"] is False
    assert _failed_ids(res) == {"pk_unique"}

    # ③ value 含 NaN
    out = tmp_path / "fv_nan"
    nan_rows = [dict(r) for r in base]
    nan_rows[0]["value"] = float("nan")
    _write_raw(out, pd.DataFrame(nan_rows))
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out, market_root=market
    )
    assert res["ok"] is False
    assert _failed_ids(res) == {"value_finite"}

    # ④ 列多一列
    out = tmp_path / "fv_extra_col"
    extra_rows = [dict(r, extra_col=1.0) for r in base]
    _write_raw(out, pd.DataFrame(extra_rows))
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out, market_root=market
    )
    assert res["ok"] is False
    assert "schema_columns_dtypes" in _failed_ids(res)
    assert any("列集" in e for e in res["errors"])

    # ⑤ dtype 不符（value 落成字符串）
    out = tmp_path / "fv_dtype"
    dtype_rows = [dict(r, value=str(r["value"])) for r in base]
    _write_raw(out, pd.DataFrame(dtype_rows), cast=False)
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out, market_root=market
    )
    assert res["ok"] is False
    assert "schema_columns_dtypes" in _failed_ids(res)
    assert any("value dtype" in e for e in res["errors"])

    # ⑥ 范围不符（manifest available_at_range 改值）
    out = tmp_path / "fv_range"
    vdir, manifest = _write_raw(out, pd.DataFrame(base))
    manifest["available_at_range"] = ["20250102", "20991231"]
    (vdir / "_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out, market_root=market
    )
    assert res["ok"] is False
    assert _failed_ids(res) == {"rows_and_range"}
    assert any("available_at_range" in e for e in res["errors"])


# ============================================================
# U5：负向——非法日期 / available_at 次序 / eod 等式 / 非开市日
# ============================================================
def test_u5_date_calendar_and_order_violations(tmp_path):
    market = _make_market(tmp_path)

    # ① value_dt 非法日历日 20261332
    out = tmp_path / "fv_bad_vdt"
    _write_raw(out, pd.DataFrame(_rows(dates=[("20261332", "20260105")])))
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out, market_root=market
    )
    assert res["ok"] is False
    assert "date_calendar_valid" in _failed_ids(res)
    assert any("20261332" in e for e in res["errors"])

    # ② available_at 非法日历日 20261332
    out = tmp_path / "fv_bad_avail"
    _write_raw(out, pd.DataFrame(_rows(dates=[("20241231", "20261332")])))
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out, market_root=market
    )
    assert res["ok"] is False
    assert "date_calendar_valid" in _failed_ids(res)
    assert any(e.startswith("date_calendar_valid:") for e in res["errors"])

    # ③ available_at < value_dt（20250627 周五开市日 < 20250630）
    out = tmp_path / "fv_order"
    _write_raw(out, pd.DataFrame(_rows(dates=[("20250630", "20250627")])))
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out, market_root=market
    )
    assert res["ok"] is False
    assert _failed_ids(res) == {"available_at_order"}
    assert any("available_at < value_dt" in e for e in res["errors"])

    # ④ trade_date_eod 时 available_at != value_dt
    out = tmp_path / "fv_eod"
    _write_raw(out, pd.DataFrame(_rows(dates=[("20250630", "20250701")])), rule="trade_date_eod")
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out, market_root=market
    )
    assert res["ok"] is False
    assert _failed_ids(res) == {"available_at_order"}
    assert any("trade_date_eod" in e for e in res["errors"])

    # ⑤ 非 SSE 开市日（20250104 周六，合法日历日但不在 trade_cal）
    out = tmp_path / "fv_closed"
    _write_raw(out, pd.DataFrame(_rows(dates=[("20241231", "20250104")])))
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out, market_root=market
    )
    assert res["ok"] is False
    assert _failed_ids(res) == {"available_at_open_day"}
    assert any("20250104" in e for e in res["errors"])


# ============================================================
# U6：负向——manifest 缺失/损坏/缺字段 / 源表 / db_version / 规则 / revision_policy
# ============================================================
def test_u6_manifest_and_policy_violations(tmp_path):
    market = _make_market(tmp_path)
    base = _rows()

    # ① manifest 缺失
    out = tmp_path / "fv_nomani"
    vdir, _ = _write_raw(out, pd.DataFrame(base))
    (vdir / "_manifest.json").unlink()
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out, market_root=market
    )
    assert res["ok"] is False
    assert "manifest_exists" in _failed_ids(res)

    # ② JSON 损坏
    out = tmp_path / "fv_badjson"
    vdir, _ = _write_raw(out, pd.DataFrame(base))
    (vdir / "_manifest.json").write_text("{not json", encoding="utf-8")
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out, market_root=market
    )
    assert res["ok"] is False
    assert "manifest_exists" in _failed_ids(res)
    assert any(e.startswith("manifest_exists:") and "_manifest.json" in e for e in res["errors"])

    # ③ 必填字段缺失（built_at）
    out = tmp_path / "fv_missing_field"
    vdir, manifest = _write_raw(out, pd.DataFrame(base))
    manifest.pop("built_at")
    (vdir / "_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out, market_root=market
    )
    assert res["ok"] is False
    assert "manifest_fields" in _failed_ids(res)
    assert any("built_at" in e for e in res["errors"])

    # ④ source_table 不在 manifest.source_tables
    out = tmp_path / "fv_srctable"
    _write_raw(
        out, pd.DataFrame([dict(r, source_table="other_table") for r in base])
    )
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out, market_root=market
    )
    assert res["ok"] is False
    assert _failed_ids(res) == {"source_table_in_manifest"}
    assert any("other_table" in e for e in res["errors"])

    # ⑤ db_version 跨行不一致
    out = tmp_path / "fv_dbver"
    mixed = [dict(r) for r in base]
    mixed[0]["db_version"] = "MD-20261220.9"
    _write_raw(out, pd.DataFrame(mixed))
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out, market_root=market
    )
    assert res["ok"] is False
    assert _failed_ids(res) == {"db_version_consistent"}

    # ⑥ 规则不在枚举
    out = tmp_path / "fv_rule"
    _write_raw(out, pd.DataFrame(base), rule="ann_date_t0")
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out, market_root=market
    )
    assert res["ok"] is False
    assert _failed_ids(res) == {"available_at_rule_valid"}
    assert any("ann_date_t0" in e for e in res["errors"])

    # ⑦ revision_policy 与 REVISION_POLICY 不一致
    out = tmp_path / "fv_revpolicy"
    _write_raw(
        out, pd.DataFrame(base), revision_policy={"fina_indicator": "bogus_policy"}
    )
    res = fv.validate_factor_value(
        "probe_factor", "probe_factor.v1", root=out, market_root=market
    )
    assert res["ok"] is False
    assert _failed_ids(res) == {"available_at_rule_valid"}
    assert any("revision_policy" in e for e in res["errors"])


# ============================================================
# U7：名称/版本正则（write / load / needs_rebuild / list 统一拒绝）
# ============================================================
def test_u7_name_and_version_regex(tmp_path):
    out = tmp_path / "fv"
    df = pd.DataFrame(_rows())
    bad_cases = [
        ("../x", "../x.v1"),
        ("Roe", "Roe.v1"),
        ("roe_yearly", "roe_yearly"),
        ("roe_yearly", "roe_yearly.v1x"),
        ("roe_yearly", "other.v1"),
        ("roe_yearly", "roe_yearly.V1"),
        ("roe_yearly", "roe_yearly.v1.2"),
    ]
    for bad_name, bad_version in bad_cases:
        with pytest.raises(ValueError):
            fv.write_factor_value(
                df,
                factor_name=bad_name,
                factor_version=bad_version,
                db_version=DB_VERSION,
                source_tables=_source_tables(),
                root=str(out),
            )
        with pytest.raises(ValueError):
            fv.load_factor_value(bad_name, bad_version, "20251231", root=str(out))
        with pytest.raises(ValueError):
            fv.needs_rebuild(bad_name, bad_version, root=str(out))
    for bad_name in ("../x", "Roe", "roe yearly", "roe-yearly", ""):
        with pytest.raises(ValueError):
            fv.list_factor_versions(bad_name, root=str(out))
        with pytest.raises(ValueError):
            fv.resolve_factor_version(bad_name, None, root=str(out))
    # 非法名称未触发任何目录创建（堵目录逃逸）
    assert not out.exists()
    assert not (tmp_path / "x").exists()

    # 合法 roe_yearly.v2 通过（写 tmp_path）
    manifest = fv.write_factor_value(
        pd.DataFrame(_rows("roe_yearly", "roe_yearly.v2")),
        factor_name="roe_yearly",
        factor_version="roe_yearly.v2",
        db_version=DB_VERSION,
        source_tables=_source_tables(),
        root=str(out),
    )
    assert manifest["factor_version"] == "roe_yearly.v2"
    assert (
        out / "factor_name=roe_yearly" / "factor_version=roe_yearly.v2" / "_manifest.json"
    ).exists()


# ============================================================
# U8：list_factor_versions / resolve_factor_version / load_factor
# ============================================================
def test_u8_version_listing_resolution_and_load(tmp_path):
    market = _make_market(tmp_path)
    out = tmp_path / "fv"
    v1 = _rows("roe_yearly", "roe_yearly.v1")
    v2 = [dict(r, value=100.0 + i) for i, r in enumerate(
        _rows("roe_yearly", "roe_yearly.v2", dates=[("20241231", "20250102")])
    )]
    v10 = [dict(r, value=200.0 + i) for i, r in enumerate(
        _rows("roe_yearly", "roe_yearly.v10", dates=[("20241231", "20250102")])
    )]
    for ver, rows in (
        ("roe_yearly.v1", v1),
        ("roe_yearly.v2", v2),
        ("roe_yearly.v10", v10),
    ):
        fv.write_factor_value(
            pd.DataFrame(rows),
            factor_name="roe_yearly",
            factor_version=ver,
            db_version=DB_VERSION,
            source_tables=_source_tables(),
            root=str(out),
        )

    # 数值序（非字符串序）
    assert fv.list_factor_versions("roe_yearly", root=out) == [
        "roe_yearly.v1",
        "roe_yearly.v2",
        "roe_yearly.v10",
    ]
    assert fv.list_factor_versions("unknown_factor", root=out) == []

    # 默认版本取 registry（不自动 max）
    assert fv.resolve_factor_version("roe_yearly", None, root=out) == "roe_yearly.v1"
    assert (
        fv.resolve_factor_version("roe_yearly", None, root=out)
        == config.FACTOR_REGISTRY["roe_yearly"]["default_version"]
    )
    # latest 取数值最大合法版本
    assert fv.resolve_factor_version("roe_yearly", "latest", root=out) == "roe_yearly.v10"
    # 显式版本
    assert fv.resolve_factor_version("roe_yearly", "roe_yearly.v2", root=out) == "roe_yearly.v2"

    # 未知因子 fail-loud 并列出已注册因子
    with pytest.raises(ValueError) as exc_info:
        fv.resolve_factor_version("unknown_factor", None, root=out)
    assert "roe_yearly" in str(exc_info.value)

    # 未知版本 fail-loud 并列出可用版本
    with pytest.raises(ValueError) as exc_info:
        fv.resolve_factor_version("roe_yearly", "roe_yearly.v99", root=out)
    msg = str(exc_info.value)
    assert "roe_yearly.v99" in msg
    assert "roe_yearly.v10" in msg

    with pytest.raises(ValueError):
        fv.resolve_factor_version("roe_yearly", "roe_yearly", root=out)

    # latest 跳过损坏 manifest：v10 manifest 损坏 → 取 v2
    vdir10 = out / "factor_name=roe_yearly" / "factor_version=roe_yearly.v10"
    good10 = (vdir10 / "_manifest.json").read_text(encoding="utf-8")
    (vdir10 / "_manifest.json").write_text("{broken", encoding="utf-8")
    try:
        assert fv.resolve_factor_version("roe_yearly", "latest", root=out) == "roe_yearly.v2"
    finally:
        (vdir10 / "_manifest.json").write_text(good10, encoding="utf-8")

    # load_factor：默认版本 = v1，仅 v1 行（不跨版本合并）
    df_def = fv.load_factor(
        "roe_yearly", "20251231", root=out, market_root=market, latest_per_sym=False
    )
    assert (df_def["factor_version"] == "roe_yearly.v1").all()
    assert set(df_def["value"]) == {1.0, 2.0, 11.0, 12.0}

    # 显式版本只读该版本 + meta
    df_v2, meta_v2 = fv.load_factor(
        "roe_yearly",
        "20251231",
        version="roe_yearly.v2",
        root=out,
        market_root=market,
        latest_per_sym=False,
        with_meta=True,
    )
    assert (df_v2["factor_version"] == "roe_yearly.v2").all()
    assert len(df_v2) == 2
    assert set(df_v2["value"]) == {100.0, 101.0}
    assert meta_v2["resolved_by"] == "explicit"
    assert meta_v2["requested_version"] == "roe_yearly.v2"
    assert meta_v2["factor_version"] == "roe_yearly.v2"

    # latest：取 v10 且 meta 写明
    df_latest, meta_latest = fv.load_factor(
        "roe_yearly",
        "20251231",
        version="latest",
        root=out,
        market_root=market,
        latest_per_sym=False,
        with_meta=True,
    )
    assert (df_latest["factor_version"] == "roe_yearly.v10").all()
    assert set(df_latest["value"]) == {200.0, 201.0}
    assert meta_latest["resolved_by"] == "latest"
    assert meta_latest["requested_version"] == "latest"
    assert meta_latest["factor_name"] == "roe_yearly"
    assert meta_latest["factor_version"] == "roe_yearly.v10"
    assert meta_latest["as_of"] == "20251231"
    assert meta_latest["available_at_rule"] == "ann_date+1_trading_day"
    assert meta_latest["as_of_semantics"] == "decision_time"
    assert meta_latest["db_version"] == DB_VERSION
    assert meta_latest["available_at_range"] == ["20250102", "20250102"]
    assert meta_latest["value_dt_range"] == ["20241231", "20241231"]
    assert meta_latest["rows"] == 2
    assert meta_latest["partitions"] == 1
    assert set(meta_latest) == {
        "factor_name",
        "factor_version",
        "requested_version",
        "as_of",
        "available_at_rule",
        "as_of_semantics",
        "db_version",
        "available_at_range",
        "value_dt_range",
        "rows",
        "partitions",
        "resolved_by",
    }


# ============================================================
# U9：asof 边界 + latest_per_sym（不可见新期不参与 latest）
# ============================================================
def test_u9_asof_boundary_and_latest_per_sym(tmp_path):
    market = _make_market(tmp_path)
    out = tmp_path / "fv"
    fv.write_factor_value(
        pd.DataFrame(_rows("roe_yearly", "roe_yearly.v1")),
        factor_name="roe_yearly",
        factor_version="roe_yearly.v1",
        db_version=DB_VERSION,
        source_tables=_source_tables(),
        root=str(out),
    )
    # t = 20250701：as_of = t-1 不返回、as_of = t 返回
    before = fv.load_factor(
        "roe_yearly",
        "20250630",
        version="roe_yearly.v1",
        root=out,
        market_root=market,
        latest_per_sym=False,
    )
    assert set(before["available_at"].astype(str)) == {"20250102"}
    assert set(before["value_dt"].astype(str)) == {"20241231"}

    at = fv.load_factor(
        "roe_yearly",
        "20250701",
        version="roe_yearly.v1",
        root=out,
        market_root=market,
        latest_per_sym=False,
    )
    assert set(at["available_at"].astype(str)) == {"20250102", "20250701"}
    assert len(at) == 4

    # latest_per_sym：as_of=t-1 时不可见的新期不参与 latest
    latest_before = fv.load_factor(
        "roe_yearly", "20250630", version="roe_yearly.v1", root=out, market_root=market
    )
    assert len(latest_before) == 2
    assert set(latest_before["value_dt"].astype(str)) == {"20241231"}
    latest_at = fv.load_factor(
        "roe_yearly", "20250701", version="roe_yearly.v1", root=out, market_root=market
    )
    assert len(latest_at) == 2
    assert set(latest_at["value_dt"].astype(str)) == {"20250630"}

    # as_of 早于全部数据 → 空表合法（不抛错）
    early = fv.load_factor(
        "roe_yearly",
        "20240101",
        version="roe_yearly.v1",
        root=out,
        market_root=market,
        latest_per_sym=False,
    )
    assert early.empty
    assert list(early.columns) == list(fv.FACTOR_VALUE_COLUMNS)


# ============================================================
# U10：未来注入不变（load_factor）
# ============================================================
def test_u10_future_injection_invariant_load_factor(tmp_path):
    market = _make_market(tmp_path)
    out = tmp_path / "fv"
    rows = _rows("roe_yearly", "roe_yearly.v1", dates=[("20241231", "20250102"), ("20250630", "20250801")])
    fv.write_factor_value(
        pd.DataFrame(rows),
        factor_name="roe_yearly",
        factor_version="roe_yearly.v1",
        db_version=DB_VERSION,
        source_tables=_source_tables(),
        root=str(out),
    )
    t = "20250630"
    before = fv.load_factor(
        "roe_yearly", t, version="roe_yearly.v1", root=out, market_root=market
    )
    assert len(before) == 2
    assert set(before["value_dt"].astype(str)) == {"20241231"}

    vdir = out / "factor_name=roe_yearly" / "factor_version=roe_yearly.v1"
    manifest = json.loads((vdir / "_manifest.json").read_text(encoding="utf-8"))
    full = fv.load_factor_value(
        "roe_yearly",
        "roe_yearly.v1",
        "20251231",
        root=str(out),
        market_root=str(market),
        latest_per_sym=False,
    )
    injected = pd.DataFrame(
        [
            {
                "factor_name": "roe_yearly",
                "factor_version": "roe_yearly.v1",
                "sym": "000003.SZ",
                "value_dt": "20250630",
                "available_at": "20250701",
                "value": 99.0,
                "source_table": "fina_indicator",
                "db_version": DB_VERSION,
            }
        ]
    )
    new_df = pd.concat([full, injected], ignore_index=True)
    fv.write_factor_value(
        new_df,
        factor_name="roe_yearly",
        factor_version="roe_yearly.v1",
        db_version=DB_VERSION,
        source_tables=manifest["source_tables"],
        root=str(out),
    )

    # as_of=t：注入 available_at=t+1 行后逐位不变
    after_same = fv.load_factor(
        "roe_yearly", t, version="roe_yearly.v1", root=out, market_root=market
    )
    pd.testing.assert_frame_equal(before, after_same)

    # as_of=t+1：新增注入标的；既有标的不受影响
    after_next = fv.load_factor(
        "roe_yearly", "20250701", version="roe_yearly.v1", root=out, market_root=market
    )
    assert set(after_next["sym"].astype(str)) == {"000001.SZ", "000002.SZ", "000003.SZ"}
    added = after_next[after_next["sym"].astype(str) == "000003.SZ"]
    assert len(added) == 1
    assert str(added.iloc[0]["available_at"]) == "20250701"
    kept = after_next[after_next["sym"].astype(str) != "000003.SZ"].reset_index(drop=True)
    pd.testing.assert_frame_equal(before, kept)


# ============================================================
# U11：非财务表通用闭环（daily_basic + trade_date_eod）
# ============================================================
def test_u11_daily_basic_generic_write_closure(tmp_path):
    db_rows = [
        {"ts_code": "000001.SZ", "trade_date": "20250630", "pe_ttm": 10.5},
        {"ts_code": "000002.SZ", "trade_date": "20250630", "pe_ttm": 20.5},
        {"ts_code": "000001.SZ", "trade_date": "20250701", "pe_ttm": 11.5},
        {"ts_code": "000002.SZ", "trade_date": "20250701", "pe_ttm": 21.5},
    ]
    market = _make_market(tmp_path, daily_basic_rows=db_rows)
    sigs = fv.compute_source_signatures(["daily_basic"], market_root=market)
    # 源签名日期列泛化：无 ann_date 表取 trade_date 最大值（字段名保持 max_ann_date）
    assert sigs["daily_basic"]["rows"] == 4
    assert sigs["daily_basic"]["max_ann_date"] == "20250701"
    assert len(sigs["daily_basic"]["digest"]) == 64

    out = tmp_path / "fv"
    df = pd.DataFrame(
        [
            {
                "factor_name": "daily_basic_probe",
                "factor_version": "daily_basic_probe.v1",
                "sym": r["ts_code"],
                "value_dt": r["trade_date"],
                "available_at": r["trade_date"],
                "value": r["pe_ttm"],
                "source_table": "daily_basic",
                "db_version": DB_VERSION,
            }
            for r in db_rows
        ]
    )
    manifest = fv.write_factor_value(
        df,
        factor_name="daily_basic_probe",
        factor_version="daily_basic_probe.v1",
        db_version=DB_VERSION,
        source_tables=sigs,
        root=str(out),
        available_at_rule="trade_date_eod",
    )
    assert manifest["policy"]["available_at_rule"] == "trade_date_eod"
    assert manifest["policy"]["revision_policy"] == {
        "daily_basic": config.REVISION_POLICY["daily_basic"]
    }
    assert config.REVISION_POLICY["daily_basic"] == "single_snapshot_latest_only"

    res = fv.validate_factor_value(
        "daily_basic_probe", "daily_basic_probe.v1", root=out, market_root=market
    )
    assert res["ok"] is True, res["errors"]
    assert res["available_at_rule"] == "trade_date_eod"
    assert res["rows"] == 4
    assert res["partitions"] == 1
    assert res["sha_ok"] is True

    # as_of 边界：t=20250701
    before = fv.load_factor_value(
        "daily_basic_probe",
        "daily_basic_probe.v1",
        "20250630",
        root=str(out),
        market_root=str(market),
        latest_per_sym=False,
    )
    assert set(before["value_dt"].astype(str)) == {"20250630"}
    assert len(before) == 2
    at = fv.load_factor_value(
        "daily_basic_probe",
        "daily_basic_probe.v1",
        "20250701",
        root=str(out),
        market_root=str(market),
        latest_per_sym=False,
    )
    assert set(at["value_dt"].astype(str)) == {"20250630", "20250701"}
    assert len(at) == 4

    # 未来注入不变：注入 t+1（20250702，trade_date_eod：available_at == value_dt）
    # 行后 as_of=20250701 结果逐位不变
    injected = pd.DataFrame(
        [
            {
                "factor_name": "daily_basic_probe",
                "factor_version": "daily_basic_probe.v1",
                "sym": "000003.SZ",
                "value_dt": "20250702",
                "available_at": "20250702",
                "value": 30.0,
                "source_table": "daily_basic",
                "db_version": DB_VERSION,
            }
        ]
    )
    new_df = pd.concat([at, injected], ignore_index=True)
    fv.write_factor_value(
        new_df,
        factor_name="daily_basic_probe",
        factor_version="daily_basic_probe.v1",
        db_version=DB_VERSION,
        source_tables=sigs,
        root=str(out),
        available_at_rule="trade_date_eod",
    )
    after_same = fv.load_factor_value(
        "daily_basic_probe",
        "daily_basic_probe.v1",
        "20250701",
        root=str(out),
        market_root=str(market),
        latest_per_sym=False,
    )
    pd.testing.assert_frame_equal(at, after_same)

    # 注册因子走 load_factor 全链路（tmp 根下 roe_yearly.v2，源表 daily_basic / trade_date_eod）
    out_reg = tmp_path / "fv_reg"
    reg_df = df.copy()
    reg_df["factor_name"] = "roe_yearly"
    reg_df["factor_version"] = "roe_yearly.v2"
    fv.write_factor_value(
        reg_df,
        factor_name="roe_yearly",
        factor_version="roe_yearly.v2",
        db_version=DB_VERSION,
        source_tables=sigs,
        root=str(out_reg),
        available_at_rule="trade_date_eod",
    )
    r_before = fv.load_factor(
        "roe_yearly",
        "20250630",
        version="roe_yearly.v2",
        root=out_reg,
        market_root=market,
        latest_per_sym=False,
    )
    assert set(r_before["value_dt"].astype(str)) == {"20250630"}
    r_at, meta_at = fv.load_factor(
        "roe_yearly",
        "20250701",
        version="roe_yearly.v2",
        root=out_reg,
        market_root=market,
        latest_per_sym=False,
        with_meta=True,
    )
    assert set(r_at["value_dt"].astype(str)) == {"20250630", "20250701"}
    assert meta_at["available_at_rule"] == "trade_date_eod"
    assert meta_at["resolved_by"] == "explicit"
    assert meta_at["factor_version"] == "roe_yearly.v2"

    # 半写夹具（删一分区）→ validator rc=1；重跑 write（--rebuild 等价）恢复 rc=0
    vdir = out / "factor_name=daily_basic_probe" / "factor_version=daily_basic_probe.v1"
    (vdir / "year=2025.parquet").unlink()
    bad = fv.validate_factor_value(
        "daily_basic_probe", "daily_basic_probe.v1", root=out, market_root=market
    )
    assert bad["ok"] is False
    assert "partitions_match_disk" in _failed_ids(bad)
    rc_bad = vcli.main(
        [
            "--factor",
            "daily_basic_probe",
            "--version",
            "daily_basic_probe.v1",
            "--root",
            str(out),
            "--market-root",
            str(market),
            "--json",
        ]
    )
    assert rc_bad == 1

    fv.write_factor_value(
        new_df,
        factor_name="daily_basic_probe",
        factor_version="daily_basic_probe.v1",
        db_version=DB_VERSION,
        source_tables=sigs,
        root=str(out),
        available_at_rule="trade_date_eod",
    )
    good = fv.validate_factor_value(
        "daily_basic_probe", "daily_basic_probe.v1", root=out, market_root=market
    )
    assert good["ok"] is True, good["errors"]
    rc_good = vcli.main(
        [
            "--factor",
            "daily_basic_probe",
            "--version",
            "daily_basic_probe.v1",
            "--root",
            str(out),
            "--market-root",
            str(market),
        ]
    )
    assert rc_good == 0


# ============================================================
# U12：write_factor_value 既有行为零变更（available_at_rule 缺省）
# ============================================================
def test_u12_write_default_available_at_rule_unchanged(tmp_path):
    manifest = _write(_rows(), tmp_path / "fv")
    assert config.AVAILABLE_AT_RULE == "ann_date+1_trading_day"
    assert manifest["policy"]["available_at_rule"] == config.AVAILABLE_AT_RULE
    assert manifest["policy"]["as_of_semantics"] == config.AS_OF_SEMANTICS
    assert manifest["policy"]["revision_policy"] == {
        "fina_indicator": config.REVISION_POLICY["fina_indicator"]
    }
    # 显式传入同值等价
    manifest2 = _write(_rows(), tmp_path / "fv2", rule="ann_date+1_trading_day")
    assert manifest2["policy"]["available_at_rule"] == "ann_date+1_trading_day"
    # 非法规则被拒
    with pytest.raises(ValueError):
        _write(_rows(), tmp_path / "fv3", rule="ann_date_t0")


# ============================================================
# U14：真实 2 因子 parity + 数据零写入（slow，只读）
# ============================================================
@pytest.mark.slow
def test_u14_real_two_factors_parity_and_zero_write():
    root = Path(config.FACTOR_VALUE_DIR)
    if not (
        root / "factor_name=roe_yearly" / "factor_version=roe_yearly.v1" / "_manifest.json"
    ).exists():
        pytest.skip("真实 factor_value 产物缺失")
    before = _snapshot(root)

    cases = (
        ("roe_yearly", "roe_yearly.v1", 266696),
        ("revenue_yoy", "revenue_yoy.v1", 326505),
    )
    for name, ver, rows in cases:
        vdir = root / f"factor_name={name}" / f"factor_version={ver}"
        manifest = json.loads((vdir / "_manifest.json").read_text(encoding="utf-8"))
        # 独立从分区原始字节复算期望（不经 load_factor_value 路径）
        files = sorted(vdir.glob("year=*.parquet"))
        raw = pd.concat(
            [pd.read_parquet(p, columns=list(fv.FACTOR_VALUE_COLUMNS)) for p in files],
            ignore_index=True,
        )
        for c in fv._STRING_COLUMNS:
            raw[c] = raw[c].astype("string")
        raw["value"] = pd.to_numeric(raw["value"], errors="coerce").astype("float64")
        as_of = "20261231"
        expected = raw[raw["available_at"].notna() & (raw["available_at"] <= as_of)]
        expected = expected.sort_values(["sym", "value_dt"], kind="mergesort")
        expected = expected.drop_duplicates(subset=["sym"], keep="last")
        expected = expected.sort_values(["sym", "value_dt"], kind="mergesort")
        expected = expected.loc[:, list(fv.FACTOR_VALUE_COLUMNS)].reset_index(drop=True)

        actual = fv.load_factor_value(name, ver, as_of)
        pd.testing.assert_frame_equal(actual, expected)
        assert not actual.empty

        # 校验器全量只读验 rc=0 + manifest/registry 规则一致
        res = fv.validate_factor_value(name, ver)
        assert res["ok"] is True, res["errors"]
        assert res["rows"] == rows == manifest["rows"]
        assert res["sha_ok"] is True
        assert (
            res["available_at_rule"]
            == manifest["policy"]["available_at_rule"]
            == config.FACTOR_REGISTRY[name]["available_at_rule"]
        )

        # ETF 空表语义（NO_FINANCIAL_DATA）
        etf = fv.load_factor_value(name, ver, as_of, symbols=["510300.SH"])
        assert etf.empty
        assert list(etf.columns) == list(fv.FACTOR_VALUE_COLUMNS)
        assert etf.attrs.get("reason") == "NO_FINANCIAL_DATA"

    after = _snapshot(root)
    assert after == before
    assert len(after) == len(before)


# ============================================================
# V1：CLI 退出码（0 通过 / 1 校验失败 / 2 用法或环境错误）
# ============================================================
def test_v1_cli_exit_codes(tmp_path, capsys):
    market = _make_market(tmp_path)
    out = tmp_path / "fv"
    _write(_rows(), out)

    # 通过 rc=0；--json stdout 仅 JSON
    rc = vcli.main(
        [
            "--factor",
            "probe_factor",
            "--version",
            "probe_factor.v1",
            "--root",
            str(out),
            "--market-root",
            str(market),
            "--json",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 0
    payload = json.loads(captured.out)
    assert payload["ok"] is True
    assert payload["rows"] == 4
    assert captured.err == ""

    # 非 --json 人类可读摘要
    rc = vcli.main(
        [
            "--factor",
            "probe_factor",
            "--version",
            "probe_factor.v1",
            "--root",
            str(out),
            "--market-root",
            str(market),
        ]
    )
    captured = capsys.readouterr()
    assert rc == 0
    assert "[ok]" in captured.out

    # 校验失败 rc=1；--json stdout 仍为 JSON、错误进 stderr
    (out / "factor_name=probe_factor" / "factor_version=probe_factor.v1" / "year=2025.parquet").unlink()
    rc = vcli.main(
        [
            "--factor",
            "probe_factor",
            "--version",
            "probe_factor.v1",
            "--root",
            str(out),
            "--market-root",
            str(market),
            "--json",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 1
    payload = json.loads(captured.out)
    assert payload["ok"] is False
    assert payload["errors"]
    assert "partitions_match_disk" in captured.err

    # 非 --json 失败摘要含 [fail]
    rc = vcli.main(
        [
            "--factor",
            "probe_factor",
            "--version",
            "probe_factor.v1",
            "--root",
            str(out),
            "--market-root",
            str(market),
        ]
    )
    captured = capsys.readouterr()
    assert rc == 1
    assert "[fail]" in captured.out

    # 未知参数 rc=2
    assert vcli.main(["--bogus"]) == 2
    capsys.readouterr()

    # 非法 factor 格式 rc=2
    assert vcli.main(["--factor", "../x", "--version", "../x.v1"]) == 2
    capsys.readouterr()

    # 未知因子且未给 --version rc=2
    rc = vcli.main(["--factor", "probe_factor", "--root", str(out), "--market-root", str(market)])
    captured = capsys.readouterr()
    assert rc == 2
    assert "未知因子" in captured.err

    # 显式 version 非法（含 latest）rc=2
    rc = vcli.main(
        [
            "--factor",
            "probe_factor",
            "--version",
            "latest",
            "--root",
            str(out),
            "--market-root",
            str(market),
        ]
    )
    captured = capsys.readouterr()
    assert rc == 2
    assert "latest" in captured.err

    # trade_cal 缺失 rc=2
    market_no_cal = tmp_path / "mkt_no_cal"
    (market_no_cal / "metadata").mkdir(parents=True, exist_ok=True)
    rc = vcli.main(
        [
            "--factor",
            "probe_factor",
            "--version",
            "probe_factor.v1",
            "--root",
            str(out),
            "--market-root",
            str(market_no_cal),
        ]
    )
    captured = capsys.readouterr()
    assert rc == 2
    assert "trade_cal" in captured.err

    # 默认版本取 registry：已注册因子 roe_yearly（tmp 根无产物 → rc=1，version 为 registry 默认）
    rc = vcli.main(["--factor", "roe_yearly", "--root", str(out), "--market-root", str(market), "--json"])
    captured = capsys.readouterr()
    assert rc == 1
    payload = json.loads(captured.out)
    assert payload["factor_version"] == "roe_yearly.v1"
    assert "manifest_exists" in captured.err
