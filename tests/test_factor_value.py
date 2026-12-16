# -*- coding: utf-8 -*-
"""REQ-20261215-01 V1-V6：最小 factor_value（schema/write/load/signature/rebuild）测试。

fixture 全部写 tmp_path；V6（真实产物只读比对）标 @pytest.mark.slow，
M3 前产物缺失时 skip 并注明「待 M3」；不写 D:\\全量数据、不写真实 数据\\factor_value。
"""

import bisect
import json
from datetime import datetime
from pathlib import Path

import pandas as pd
import pytest

import config
from common import factor_value as fv

FINA_SCHEMA = {
    "ts_code": "string",
    "ann_date": "string",
    "end_date": "string",
    "roe_yearly": "float64",
    "roe": "float64",
}


# ============================================================
# fixture 辅助
# ============================================================
def _next_open(open_days, yyyymmdd):
    pos = bisect.bisect_right(open_days, yyyymmdd)
    return open_days[pos] if pos < len(open_days) else None


def _make_market_root(
    tmp_path,
    rows,
    *,
    year_from=1990,
    year_to=2025,
    db_version="MD-20261216.1",
):
    """构造 fixture 主库根：fina_indicator 年分区 + trade_cal + db_version.json。"""
    root = tmp_path / "mkt"
    meta = root / "metadata"
    meta.mkdir(parents=True, exist_ok=True)
    open_days = [d.strftime("%Y%m%d") for d in pd.bdate_range("2024-01-01", "2026-12-31")]
    pd.DataFrame(
        {
            "exchange": "SSE",
            "cal_date": open_days,
            "is_open": 1,
            "pretrade_date": "",
        }
    ).to_parquet(meta / "trade_cal.parquet", index=False)
    (meta / "db_version.json").write_text(
        json.dumps({"version": db_version}), encoding="utf-8"
    )

    by_year = {}
    for r in rows:
        by_year.setdefault(str(r["end_date"])[:4], []).append(r)

    tdir = root / "fina_indicator"
    tdir.mkdir(parents=True, exist_ok=True)
    for y in range(year_from, year_to + 1):
        rs = by_year.get(str(y), [])
        if rs:
            df = pd.DataFrame(rs)
            for c in FINA_SCHEMA:
                if c not in df.columns:
                    df[c] = pd.NA
            df = df[list(FINA_SCHEMA)]
            for c, dt in FINA_SCHEMA.items():
                df[c] = df[c].astype(dt)
        else:
            df = pd.DataFrame({c: pd.Series(dtype=dt) for c, dt in FINA_SCHEMA.items()})
        df.to_parquet(tdir / f"{y}.parquet", index=False)
    return root, open_days


def _v1_rows():
    return [
        {
            "ts_code": "000001.SZ",
            "ann_date": "20250320",
            "end_date": "20241231",
            "roe_yearly": 8.15,
            "roe": 8.0,
        },
        {
            "ts_code": "000001.SZ",
            "ann_date": "20250425",
            "end_date": "20250331",
            "roe_yearly": None,
            "roe": 2.5,
        },
        {
            "ts_code": "000001.SZ",
            "ann_date": "20250820",
            "end_date": "20250630",
            "roe_yearly": 5.0,
            "roe": 4.0,
        },
        {
            "ts_code": "000002.SZ",
            "ann_date": "20250325",
            "end_date": "20241231",
            "roe_yearly": 3.0,
            "roe": 2.0,
        },
        {
            "ts_code": "000002.SZ",
            "ann_date": "20250822",
            "end_date": "20250630",
            "roe_yearly": 1.5,
            "roe": None,
        },
        # 双空值行：不进入 factor（仅保留 value 非空行）
        {
            "ts_code": "000003.SZ",
            "ann_date": "20250320",
            "end_date": "20241231",
            "roe_yearly": None,
            "roe": None,
        },
    ]


# ============================================================
# V1：fixture 构建 + manifest + loader
# ============================================================
def test_v1_build_manifest_and_loader(tmp_path):
    market, open_days = _make_market_root(tmp_path, _v1_rows())
    out = tmp_path / "fv"
    res = fv.build_roe_yearly(as_of="20251231", market_root=str(market), root=str(out))
    assert res["built"] is True
    assert res["rows"] == 5

    vdir = out / "factor_name=roe_yearly" / "factor_version=roe_yearly.v1"
    assert (vdir / "year=2024.parquet").exists()
    assert (vdir / "year=2025.parquet").exists()
    assert list(vdir.glob("*.tmp-*")) == []

    manifest = json.loads((vdir / "_manifest.json").read_text(encoding="utf-8"))
    assert manifest["factor_name"] == "roe_yearly"
    assert manifest["factor_version"] == "roe_yearly.v1"
    assert manifest["db_version"] == "MD-20261216.1"
    assert manifest["builder_version"] == "factor_value.builder.v1"
    assert fv.FACTOR_BUILDER_VERSION == "factor_value.builder.v1"
    assert manifest["rows"] == 5
    assert manifest["value_dt_range"] == ["20241231", "20250630"]
    expected_avail = sorted(_next_open(open_days, r["ann_date"]) for r in _v1_rows())
    assert manifest["available_at_range"] == [expected_avail[0], expected_avail[-1]]
    datetime.fromisoformat(manifest["built_at"])

    src = manifest["source_tables"]["fina_indicator"]
    assert src["rows"] == 6
    assert src["max_ann_date"] == "20250822"
    assert len(src["digest"]) == 64

    part_files = sorted(vdir.glob("year=*.parquet"))
    assert set(manifest["partitions"].keys()) == {p.name for p in part_files}
    for p in part_files:
        assert manifest["partitions"][p.name] == fv._sha256_file(p)

    policy = manifest["policy"]
    assert policy["as_of_semantics"] == config.AS_OF_SEMANTICS
    assert policy["available_at_rule"] == config.AVAILABLE_AT_RULE
    assert policy["default_lookback_months"] == config.DEFAULT_LOOKBACK_MONTHS
    assert policy["revision_policy"] == {
        "fina_indicator": config.REVISION_POLICY["fina_indicator"]
    }
    assert "历史修订不可回放" in policy["revision_history_note"]

    # 全可见期（latest_per_sym=False）：行数 = 源可见非空行，主键唯一
    full = fv.load_factor_value(
        "roe_yearly",
        "roe_yearly.v1",
        "20251231",
        root=str(out),
        market_root=str(market),
        latest_per_sym=False,
    )
    assert list(full.columns) == list(fv.FACTOR_VALUE_COLUMNS)
    assert len(full) == 5
    assert not full["value"].isna().any()
    assert str(full["value"].dtype) == "float64"
    pk = ["factor_name", "factor_version", "sym", "value_dt"]
    assert not full.duplicated(subset=pk).any()
    assert (full["factor_name"] == "roe_yearly").all()
    assert (full["factor_version"] == "roe_yearly.v1").all()
    assert (full["source_table"] == "fina_indicator").all()
    assert (full["db_version"] == "MD-20261216.1").all()
    assert (full["available_at"].notna()).all()

    by_key = {
        (str(r.sym), str(r.value_dt)): float(r.value)
        for r in full.itertuples(index=False)
    }
    assert by_key[("000001.SZ", "20241231")] == pytest.approx(8.15)
    assert by_key[("000001.SZ", "20250331")] == pytest.approx(2.5)
    assert by_key[("000001.SZ", "20250630")] == pytest.approx(5.0)
    assert by_key[("000002.SZ", "20241231")] == pytest.approx(3.0)
    assert by_key[("000002.SZ", "20250630")] == pytest.approx(1.5)
    assert "000003.SZ" not in set(full["sym"])

    # 默认 latest_per_sym=True：每标的仅取 value_dt 最大一行
    latest = fv.load_factor_value(
        "roe_yearly", "roe_yearly.v1", "20251231", root=str(out), market_root=str(market)
    )
    assert len(latest) == 2
    latest_map = {str(r.sym): (str(r.value_dt), float(r.value)) for r in latest.itertuples(index=False)}
    assert latest_map["000001.SZ"][0] == "20250630"
    assert latest_map["000001.SZ"][1] == pytest.approx(5.0)
    assert latest_map["000002.SZ"][0] == "20250630"
    assert latest_map["000002.SZ"][1] == pytest.approx(1.5)


# ============================================================
# V2：未来视图注入不变（assert_frame_equal 逐位相等）
# ============================================================
def test_v2_future_view_injection_invariant(tmp_path):
    market, open_days = _make_market_root(tmp_path, _v1_rows())
    out = tmp_path / "fv"
    fv.build_roe_yearly(as_of="20251231", market_root=str(market), root=str(out))

    t = "20250630"
    t1 = _next_open(open_days, t)
    before = fv.load_factor_value(
        "roe_yearly", "roe_yearly.v1", t, root=str(out), market_root=str(market)
    )
    assert not before.empty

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
                "sym": "000004.SZ",
                "value_dt": "20250630",
                "available_at": t1,
                "value": 9.9,
                "source_table": "fina_indicator",
                "db_version": "MD-20261216.1",
            }
        ]
    )
    new_df = pd.concat([full, injected], ignore_index=True)
    fv.write_factor_value(
        new_df,
        factor_name="roe_yearly",
        factor_version="roe_yearly.v1",
        db_version="MD-20261216.1",
        source_tables=manifest["source_tables"],
        root=str(out),
    )

    # as_of=t：注入 available_at=t+1 行后，返回值与注入前逐位相等
    after_same = fv.load_factor_value(
        "roe_yearly", "roe_yearly.v1", t, root=str(out), market_root=str(market)
    )
    pd.testing.assert_frame_equal(before, after_same)

    # as_of=t+1：仅新增注入行/标的
    after_next = fv.load_factor_value(
        "roe_yearly", "roe_yearly.v1", t1, root=str(out), market_root=str(market)
    )
    assert set(after_next["sym"]) == set(before["sym"]) | {"000004.SZ"}
    added = after_next[after_next["sym"] == "000004.SZ"]
    assert len(added) == 1
    assert str(added.iloc[0]["available_at"]) == t1
    kept = after_next[after_next["sym"].isin(before["sym"])].reset_index(drop=True)
    pd.testing.assert_frame_equal(before, kept)


# ============================================================
# V3：PIT 子集（>=20 决策日；Key(t-1) ⊆ Key(t)；新增键 available_at == t）
# ============================================================
def test_v3_pit_subset_over_decision_days(tmp_path):
    syms = ["000001.SZ", "000002.SZ", "000003.SZ", "000004.SZ", "000005.SZ"]
    # 报告期须早于全部分布式公告日（避免测试数据自身成为负滞后）
    periods = ["20230331", "20230630", "20230930", "20231231", "20240331"]
    ann_dates = [
        d.strftime("%Y%m%d") for d in pd.bdate_range("2025-03-03", periods=75)[::3]
    ]
    rows = []
    for i, ann in enumerate(ann_dates):
        rows.append(
            {
                "ts_code": syms[i // 5],
                "ann_date": ann,
                "end_date": periods[i % 5],
                "roe_yearly": float(1 + i),
                "roe": 0.0,
            }
        )
    # 未登记负滞后行（pit_ok=False）与双空值行（无 value）都不应进入 factor
    rows.append(
        {
            "ts_code": "600000.SH",
            "ann_date": "20250401",
            "end_date": "20250630",
            "roe_yearly": 99.0,
            "roe": 0.0,
        }
    )
    rows.append(
        {
            "ts_code": "600001.SH",
            "ann_date": "20250401",
            "end_date": "20250331",
            "roe_yearly": None,
            "roe": None,
        }
    )
    market, _open_days = _make_market_root(tmp_path, rows)
    out = tmp_path / "fv"
    fv.build_roe_yearly(as_of="20251231", market_root=str(market), root=str(out))

    full = fv.load_factor_value(
        "roe_yearly",
        "roe_yearly.v1",
        "20251231",
        root=str(out),
        market_root=str(market),
        latest_per_sym=False,
    )
    assert len(full) == 25
    assert "600000.SH" not in set(full["sym"])
    assert "600001.SH" not in set(full["sym"])

    avail_vals = sorted(set(full["available_at"].astype(str)))
    assert len(avail_vals) >= 20
    prev_keys = set()
    total_new = 0
    for t in avail_vals:
        df = fv.load_factor_value(
            "roe_yearly",
            "roe_yearly.v1",
            t,
            root=str(out),
            market_root=str(market),
            latest_per_sym=False,
        )
        assert len(df) > 0
        assert df["available_at"].notna().all()
        assert bool((df["available_at"] <= t).all())
        keys = set(zip(df["sym"], df["value_dt"], strict=True))
        assert prev_keys <= keys
        new_keys = keys - prev_keys
        total_new += len(new_keys)
        rows_at_t = full[full["available_at"] == t]
        assert new_keys == set(zip(rows_at_t["sym"], rows_at_t["value_dt"], strict=True))
        prev_keys = keys
    assert total_new == len(full)


# ============================================================
# V4：ETF 无财务数据语义
# ============================================================
def test_v4_etf_no_financial_data(tmp_path):
    market, _open_days = _make_market_root(tmp_path, _v1_rows())
    out = tmp_path / "fv"
    fv.build_roe_yearly(as_of="20251231", market_root=str(market), root=str(out))

    df = fv.load_factor_value(
        "roe_yearly",
        "roe_yearly.v1",
        "20251231",
        symbols=["510300.SH"],
        root=str(out),
        market_root=str(market),
    )
    assert df.empty
    assert list(df.columns) == list(fv.FACTOR_VALUE_COLUMNS)
    assert df.attrs.get("reason") == "NO_FINANCIAL_DATA"

    mix = fv.load_factor_value(
        "roe_yearly",
        "roe_yearly.v1",
        "20251231",
        symbols=["510300.SH", "000001.SZ"],
        root=str(out),
        market_root=str(market),
    )
    assert "510300.SH" not in set(mix["sym"])
    assert not mix.empty


# ============================================================
# V5：重建触发与 stale 检测
# ============================================================
def test_v5_rebuild_triggers_and_stale(tmp_path, capsys):
    market, _open_days = _make_market_root(tmp_path, _v1_rows())
    out = tmp_path / "fv"
    res1 = fv.build_roe_yearly(as_of="20251231", market_root=str(market), root=str(out))
    assert res1["built"] is True
    assert fv.needs_rebuild(
        "roe_yearly", "roe_yearly.v1", root=str(out), market_root=str(market)
    ) == (False, "up_to_date")

    # ① 仅改 db_version.json（非财务表 bump）：不重建、不 stale
    dbp = market / "metadata" / "db_version.json"
    dbp.write_text(json.dumps({"version": "MD-20261217.1"}), encoding="utf-8")
    assert fv.needs_rebuild(
        "roe_yearly", "roe_yearly.v1", root=str(out), market_root=str(market)
    ) == (False, "up_to_date")
    df_ok = fv.load_factor_value(
        "roe_yearly",
        "roe_yearly.v1",
        "20251231",
        root=str(out),
        market_root=str(market),
        strict=True,
    )
    assert len(df_ok) == 2

    # ② 改写 fina_indicator 源文件（追加新行）→ source_changed / stale
    p2025 = market / "fina_indicator" / "2025.parquet"
    src = pd.read_parquet(p2025)
    extra = pd.DataFrame(
        [
            {
                "ts_code": "000001.SZ",
                "ann_date": "20251010",
                "end_date": "20250930",
                "roe_yearly": 6.6,
                "roe": 6.0,
            }
        ]
    )
    for c in src.columns:
        extra[c] = extra[c].astype(src[c].dtype)
    extra = extra[list(src.columns)]
    pd.concat([src, extra], ignore_index=True).to_parquet(p2025, index=False)

    assert fv.needs_rebuild(
        "roe_yearly", "roe_yearly.v1", root=str(out), market_root=str(market)
    ) == (True, "source_changed")
    with pytest.raises(fv.FactorValueStaleError):
        fv.load_factor_value(
            "roe_yearly",
            "roe_yearly.v1",
            "20251231",
            root=str(out),
            market_root=str(market),
            strict=True,
        )
    df_warn = fv.load_factor_value(
        "roe_yearly", "roe_yearly.v1", "20251231", root=str(out), market_root=str(market)
    )
    err = capsys.readouterr().err
    assert "stale" in err
    assert len(df_warn) == 2

    # --rebuild / force 后恢复
    res2 = fv.build_roe_yearly(
        as_of="20251231", market_root=str(market), root=str(out), force=True
    )
    assert res2["built"] is True
    assert res2["rows"] == 6
    assert fv.needs_rebuild(
        "roe_yearly", "roe_yearly.v1", root=str(out), market_root=str(market)
    ) == (False, "up_to_date")
    df_after = fv.load_factor_value(
        "roe_yearly",
        "roe_yearly.v1",
        "20251231",
        root=str(out),
        market_root=str(market),
        strict=True,
    )
    row001 = df_after[df_after["sym"] == "000001.SZ"].iloc[0]
    assert str(row001["value_dt"]) == "20250930"
    assert float(row001["value"]) == pytest.approx(6.6)

    # ③ 升版本 roe_yearly.v2：新版本目录缺失 → no_manifest 触发构建
    assert fv.needs_rebuild(
        "roe_yearly", "roe_yearly.v2", root=str(out), market_root=str(market)
    ) == (True, "no_manifest")
    res3 = fv.build_roe_yearly(
        version="roe_yearly.v2", as_of="20251231", market_root=str(market), root=str(out)
    )
    assert res3["built"] is True
    assert res3["reason"] == "no_manifest"
    assert (out / "factor_name=roe_yearly" / "factor_version=roe_yearly.v2" / "_manifest.json").exists()
    assert (out / "factor_name=roe_yearly" / "factor_version=roe_yearly.v1" / "_manifest.json").exists()


# ============================================================
# V6：真实产物只读比对（slow；M3 前缺失 skip）
# ============================================================
@pytest.mark.slow
def test_v6_real_factor_value_product():
    prod = (
        Path(config.FACTOR_VALUE_DIR)
        / "factor_name=roe_yearly"
        / "factor_version=roe_yearly.v1"
    )
    if not (prod / "_manifest.json").exists():
        pytest.skip("真实 factor_value 产物缺失（待 M3 总控落盘）")
    manifest = json.loads((prod / "_manifest.json").read_text(encoding="utf-8"))
    assert str(manifest["db_version"]).startswith("MD-")
    assert list(prod.glob("*.tmp-*")) == []

    as_of = datetime.now().strftime("%Y%m%d")
    df = fv.load_factor_value("roe_yearly", "roe_yearly.v1", as_of)
    assert not df.empty
    assert list(df.columns) == list(fv.FACTOR_VALUE_COLUMNS)
    for c in ("factor_version", "available_at", "source_table", "db_version"):
        assert df[c].notna().all()
    assert (df["factor_version"] == manifest["factor_version"]).all()
    assert (df["source_table"] == "fina_indicator").all()
    assert (df["db_version"] == manifest["db_version"]).all()
    assert (df["factor_name"] == "roe_yearly").all()
    # 无 ETF 行（51/56/58/15/16 开头为场内基金常见号段）
    assert not df["sym"].astype(str).str.match(r"^(51|56|58|15|16)").any()

    full = fv.load_factor_value(
        "roe_yearly", "roe_yearly.v1", as_of, latest_per_sym=False
    )
    assert len(full) == manifest["rows"]
    assert bool((full["available_at"] <= as_of).all())

    etf = fv.load_factor_value(
        "roe_yearly", "roe_yearly.v1", as_of, symbols=["510300.SH"]
    )
    assert etf.empty
    assert list(etf.columns) == list(fv.FACTOR_VALUE_COLUMNS)
    assert etf.attrs.get("reason") == "NO_FINANCIAL_DATA"


# ============================================================
# REQ-20261216-01 RV1-RV7：revenue_yoy 因子（income.revenue 计算式）
# ============================================================
INCOME_SCHEMA = {
    "ts_code": "string",
    "ann_date": "string",
    "end_date": "string",
    "report_type": "string",
    "update_flag": "string",
    "revenue": "float64",
}


def _inc(ts_code, ann_date, end_date, revenue, *, report_type="1", update_flag="0"):
    return {
        "ts_code": ts_code,
        "ann_date": ann_date,
        "end_date": end_date,
        "report_type": report_type,
        "update_flag": update_flag,
        "revenue": revenue,
    }


def _make_income_root(
    tmp_path,
    rows,
    *,
    year_from=1990,
    year_to=2026,
    db_version="MD-20261216.1",
):
    """构造 income fixture 主库根（年分区 + trade_cal + db_version.json）。"""
    root = tmp_path / "mkt_income"
    meta = root / "metadata"
    meta.mkdir(parents=True, exist_ok=True)
    open_days = [d.strftime("%Y%m%d") for d in pd.bdate_range("2009-01-01", "2026-12-31")]
    pd.DataFrame(
        {
            "exchange": "SSE",
            "cal_date": open_days,
            "is_open": 1,
            "pretrade_date": "",
        }
    ).to_parquet(meta / "trade_cal.parquet", index=False)
    (meta / "db_version.json").write_text(json.dumps({"version": db_version}), encoding="utf-8")

    by_year = {}
    for r in rows:
        by_year.setdefault(str(r["end_date"])[:4], []).append(r)
    tdir = root / "income"
    tdir.mkdir(parents=True, exist_ok=True)
    for y in range(year_from, year_to + 1):
        rs = by_year.get(str(y), [])
        if rs:
            df = pd.DataFrame(rs)
            for c in INCOME_SCHEMA:
                if c not in df.columns:
                    df[c] = pd.NA
            df = df[list(INCOME_SCHEMA)]
            for c, dt in INCOME_SCHEMA.items():
                df[c] = df[c].astype(dt)
        else:
            df = pd.DataFrame({c: pd.Series(dtype=dt) for c, dt in INCOME_SCHEMA.items()})
        df.to_parquet(tdir / f"{y}.parquet", index=False)
    return root, open_days


# ─────────────────────────────────────────────────────────────
# RV1：fixture 构建 + manifest + loader
# ─────────────────────────────────────────────────────────────
def test_rv1_build_manifest_and_loader(tmp_path):
    rows = [
        _inc("000001.SZ", "20250315", "20241231", 100.0),
        _inc("000001.SZ", "20260320", "20251231", 110.0),
        _inc("000002.SZ", "20250318", "20241231", 50.0),
        _inc("000002.SZ", "20260321", "20251231", 40.0),
    ]
    market, open_days = _make_income_root(tmp_path, rows)
    out = tmp_path / "fv"
    res = fv.build_revenue_yoy(as_of="20260430", market_root=str(market), root=str(out))
    assert res["built"] is True
    assert res["reason"] == "no_manifest"
    assert res["factor_name"] == "revenue_yoy"
    assert res["factor_version"] == "revenue_yoy.v1"
    assert res["rows"] == 2
    assert res["skipped_no_prior"] == 2
    assert res["skipped_missing_value"] == 0
    assert res["skipped_prev_nonpositive"] == 0

    vdir = out / "factor_name=revenue_yoy" / "factor_version=revenue_yoy.v1"
    assert (vdir / "year=2025.parquet").exists()
    assert list(vdir.glob("*.tmp-*")) == []
    manifest = json.loads((vdir / "_manifest.json").read_text(encoding="utf-8"))
    assert manifest["factor_name"] == "revenue_yoy"
    assert manifest["factor_version"] == "revenue_yoy.v1"
    assert manifest["db_version"] == "MD-20261216.1"
    assert manifest["builder_version"] == "factor_value.builder.v1"
    assert manifest["rows"] == 2
    assert manifest["value_dt_range"] == ["20251231", "20251231"]
    assert manifest["policy"]["revision_policy"] == {
        "income": config.REVISION_POLICY["income"]
    }
    assert manifest["policy"]["available_at_rule"] == config.AVAILABLE_AT_RULE
    assert "历史修订不可回放" in manifest["policy"]["revision_history_note"]
    src = manifest["source_tables"]["income"]
    assert src["rows"] == 4
    assert src["max_ann_date"] == "20260321"
    assert len(src["digest"]) == 64
    for p in sorted(vdir.glob("year=*.parquet")):
        assert manifest["partitions"][p.name] == fv._sha256_file(p)

    df = fv.load_factor_value(
        "revenue_yoy",
        "revenue_yoy.v1",
        "20260430",
        root=str(out),
        market_root=str(market),
        latest_per_sym=False,
    )
    assert list(df.columns) == list(fv.FACTOR_VALUE_COLUMNS)
    assert len(df) == 2
    by_key = {(str(r.sym), str(r.value_dt)): r for r in df.itertuples(index=False)}
    r1 = by_key[("000001.SZ", "20251231")]
    r2 = by_key[("000002.SZ", "20251231")]
    assert float(r1.value) == pytest.approx(10.0)
    assert str(r1.available_at) == "20260323"
    assert str(r1.source_table) == "income"
    assert float(r2.value) == pytest.approx(-20.0)
    assert str(r2.available_at) == "20260323"
    assert set(df["available_at"].astype(str)) <= set(open_days)


# ─────────────────────────────────────────────────────────────
# RV2：边界（上年缺失/0/负；本年空/负）
# ─────────────────────────────────────────────────────────────
def test_rv2_boundaries_and_skip_counts(tmp_path):
    rows = [
        _inc("000001.SZ", "20240115", "20231231", 100.0),
        _inc("000001.SZ", "20250315", "20241231", None),  # 本年空
        _inc("000002.SZ", "20250315", "20241231", 100.0),  # 上年缺行
        _inc("000003.SZ", "20240115", "20231231", 0.0),  # 上年 0
        _inc("000003.SZ", "20250315", "20241231", 100.0),
        _inc("000004.SZ", "20240115", "20231231", -5.0),  # 上年负
        _inc("000004.SZ", "20250315", "20241231", 100.0),
        _inc("000005.SZ", "20240115", "20231231", 50.0),
        _inc("000005.SZ", "20250315", "20241231", -50.0),  # 本年负、分母正
        _inc("000006.SZ", "20240115", "20231231", None),  # 上年空
        _inc("000006.SZ", "20250315", "20241231", 100.0),
    ]
    market, _open_days = _make_income_root(tmp_path, rows)
    out = tmp_path / "fv"
    res = fv.build_revenue_yoy(as_of="20251231", market_root=str(market), root=str(out))
    assert res["rows"] == 1
    assert res["skipped_no_prior"] == 5
    assert res["skipped_missing_value"] == 3
    assert res["skipped_prev_nonpositive"] == 2
    df = fv.load_factor_value(
        "revenue_yoy",
        "revenue_yoy.v1",
        "20251231",
        root=str(out),
        market_root=str(market),
        latest_per_sym=False,
    )
    assert len(df) == 1
    row = df.iloc[0]
    assert str(row["sym"]) == "000005.SZ"
    assert float(row["value"]) == pytest.approx(-200.0)
    for v in df["value"]:
        assert pd.notna(v) and abs(float(v)) < float("inf")
    assert not df.duplicated(subset=["factor_name", "factor_version", "sym", "value_dt"]).any()


# ─────────────────────────────────────────────────────────────
# RV3：report_type / update_flag / 版本 as-of 演化
# ─────────────────────────────────────────────────────────────
def test_rv3_report_type_and_version_as_of(tmp_path):
    rows = [
        _inc("000001.SZ", "20240315", "20231231", 100.0),
        _inc("000001.SZ", "20250315", "20241231", 110.0, update_flag="0"),
        _inc("000001.SZ", "20250315", "20241231", 120.0, update_flag="1"),
        _inc("000001.SZ", "20250501", "20241231", 130.0, update_flag="0"),
        _inc("000001.SZ", "20250315", "20241231", 999.0, report_type="2"),
    ]
    market, _open_days = _make_income_root(tmp_path, rows)
    out1 = tmp_path / "fv_old"
    fv.build_revenue_yoy(as_of="20250401", market_root=str(market), root=str(out1))
    df1 = fv.load_factor_value(
        "revenue_yoy",
        "revenue_yoy.v1",
        "20250401",
        root=str(out1),
        market_root=str(market),
        latest_per_sym=False,
    )
    assert len(df1) == 1
    r1 = df1.iloc[0]
    # 同公告日 update_flag=1 胜出（120）；report_type='2' 的 999 不参与
    assert float(r1["value"]) == pytest.approx(20.0)
    assert str(r1["available_at"]) == "20250317"

    out2 = tmp_path / "fv_new"
    fv.build_revenue_yoy(as_of="20250603", market_root=str(market), root=str(out2))
    df2 = fv.load_factor_value(
        "revenue_yoy",
        "revenue_yoy.v1",
        "20250603",
        root=str(out2),
        market_root=str(market),
        latest_per_sym=False,
    )
    assert len(df2) == 1
    r2 = df2.iloc[0]
    assert float(r2["value"]) == pytest.approx(30.0)  # v3 更晚 ann_date 可见后胜出
    assert str(r2["available_at"]) == "20250502"


# ─────────────────────────────────────────────────────────────
# RV4：负滞后例外
# ─────────────────────────────────────────────────────────────
def test_rv4_negative_lag_exception(tmp_path):
    rows = [
        _inc("920185.BJ", "20120119", "20120930", 558_529_700.0),  # 已登记负滞后行
        _inc("920185.BJ", "20140107", "20130930", 657_897_100.0),  # 2013 同期正常行
        _inc("000001.SZ", "20111025", "20110930", 100.0),
        _inc("000001.SZ", "20121025", "20120930", 120.0),  # 同报告期正常行（其他标的）
    ]
    market, _open_days = _make_income_root(tmp_path, rows)
    out = tmp_path / "fv"
    res = fv.build_revenue_yoy(as_of="20141231", market_root=str(market), root=str(out))
    assert res["rows"] == 1
    assert res["skipped_no_prior"] == 2
    df = fv.load_factor_value(
        "revenue_yoy",
        "revenue_yoy.v1",
        "20141231",
        root=str(out),
        market_root=str(market),
        latest_per_sym=False,
    )
    assert list(df["sym"].astype(str)) == ["000001.SZ"]
    assert str(df.iloc[0]["value_dt"]) == "20120930"
    assert float(df.iloc[0]["value"]) == pytest.approx(20.0)
    assert "920185.BJ" not in set(df["sym"].astype(str))


# ─────────────────────────────────────────────────────────────
# RV5：未来视图注入不变
# ─────────────────────────────────────────────────────────────
def test_rv5_future_injection_invariant(tmp_path):
    rows = [
        _inc("000001.SZ", "20240315", "20231231", 100.0),
        _inc("000001.SZ", "20250315", "20241231", 110.0),
    ]
    market, _open_days = _make_income_root(tmp_path, rows)
    out = tmp_path / "fv"
    fv.build_revenue_yoy(as_of="20251231", market_root=str(market), root=str(out))
    t = "20250317"
    before = fv.load_factor_value(
        "revenue_yoy",
        "revenue_yoy.v1",
        t,
        root=str(out),
        market_root=str(market),
        latest_per_sym=False,
    )
    assert len(before) == 1

    rows2 = [
        *rows,
        _inc("000002.SZ", "20240320", "20231231", 40.0),
        _inc("000002.SZ", "20250317", "20241231", 50.0),  # available_at 20250318
    ]
    _make_income_root(tmp_path, rows2)
    fv.build_revenue_yoy(
        as_of="20251231", market_root=str(market), root=str(out), force=True
    )
    after_same = fv.load_factor_value(
        "revenue_yoy",
        "revenue_yoy.v1",
        t,
        root=str(out),
        market_root=str(market),
        latest_per_sym=False,
    )
    pd.testing.assert_frame_equal(before, after_same)

    after_next = fv.load_factor_value(
        "revenue_yoy",
        "revenue_yoy.v1",
        "20250318",
        root=str(out),
        market_root=str(market),
        latest_per_sym=False,
    )
    assert set(after_next["sym"].astype(str)) == {"000001.SZ", "000002.SZ"}
    added = after_next[after_next["sym"].astype(str) == "000002.SZ"]
    assert len(added) == 1
    assert str(added.iloc[0]["available_at"]) == "20250318"
    assert float(added.iloc[0]["value"]) == pytest.approx(25.0)
    kept = after_next[after_next["sym"].astype(str) == "000001.SZ"].reset_index(drop=True)
    assert len(kept) == 1  # 既有行不受注入影响


# ─────────────────────────────────────────────────────────────
# RV6：PIT 子集（>=20 决策日）
# ─────────────────────────────────────────────────────────────
def test_rv6_pit_subset_over_decision_days(tmp_path):
    syms = ["000001.SZ", "000002.SZ", "000003.SZ", "000004.SZ", "000005.SZ"]
    rows = []
    for end_year in range(2009, 2020):
        ann_days = [
            d.strftime("%Y%m%d") for d in pd.bdate_range(f"{end_year + 1}-04-01", periods=10)
        ]
        for sym_idx, sym in enumerate(syms):
            rev = 100.0 + (end_year - 2009) * 10 + sym_idx
            rows.append(_inc(sym, ann_days[sym_idx], f"{end_year}1231", rev))
    market, _open_days = _make_income_root(tmp_path, rows)
    out = tmp_path / "fv"
    fv.build_revenue_yoy(as_of="20251231", market_root=str(market), root=str(out))

    full = fv.load_factor_value(
        "revenue_yoy",
        "revenue_yoy.v1",
        "20251231",
        root=str(out),
        market_root=str(market),
        latest_per_sym=False,
    )
    assert len(full) == 50
    assert bool((full["available_at"] > full["value_dt"]).all())  # 无负滞后
    decision_days = sorted(set(full["available_at"].astype(str)))
    assert len(decision_days) >= 20

    prev_keys = set()
    total_new = 0
    for t in decision_days:
        df = fv.load_factor_value(
            "revenue_yoy",
            "revenue_yoy.v1",
            t,
            root=str(out),
            market_root=str(market),
            latest_per_sym=False,
        )
        assert len(df) > 0
        assert bool((df["available_at"] <= t).all())
        keys = set(zip(df["sym"], df["value_dt"], strict=True))
        assert prev_keys <= keys
        new_keys = keys - prev_keys
        total_new += len(new_keys)
        rows_at_t = full[full["available_at"] == t]
        assert new_keys == set(zip(rows_at_t["sym"], rows_at_t["value_dt"], strict=True))
        prev_keys = keys
    assert total_new == len(full)


# ─────────────────────────────────────────────────────────────
# RV7：重建判定 + 真实只读产物（slow；缺失 skip 待 M3）
# ─────────────────────────────────────────────────────────────
@pytest.mark.slow
def test_rv7_rebuild_and_real_product(tmp_path):
    rows = [
        _inc("000001.SZ", "20240315", "20231231", 100.0),
        _inc("000001.SZ", "20250315", "20241231", 110.0),
    ]
    market, _open_days = _make_income_root(tmp_path, rows)
    out = tmp_path / "fv"
    res1 = fv.build_revenue_yoy(as_of="20251231", market_root=str(market), root=str(out))
    assert res1["built"] is True
    assert fv.needs_rebuild(
        "revenue_yoy", "revenue_yoy.v1", root=str(out), market_root=str(market)
    ) == (False, "up_to_date")

    # ① 仅改 db_version.json：不重建
    dbp = market / "metadata" / "db_version.json"
    dbp.write_text(json.dumps({"version": "MD-20261217.9"}), encoding="utf-8")
    assert fv.needs_rebuild(
        "revenue_yoy", "revenue_yoy.v1", root=str(out), market_root=str(market)
    ) == (False, "up_to_date")

    # ② 改 income 源文件 → source_changed / stale / force 重建
    _make_income_root(
        tmp_path,
        [
            *rows,
            _inc("000002.SZ", "20240320", "20231231", 40.0),
            _inc("000002.SZ", "20250320", "20241231", 50.0),
        ],
    )
    assert fv.needs_rebuild(
        "revenue_yoy", "revenue_yoy.v1", root=str(out), market_root=str(market)
    ) == (True, "source_changed")
    with pytest.raises(fv.FactorValueStaleError):
        fv.load_factor_value(
            "revenue_yoy",
            "revenue_yoy.v1",
            "20251231",
            root=str(out),
            market_root=str(market),
            strict=True,
        )
    res2 = fv.build_revenue_yoy(
        as_of="20251231", market_root=str(market), root=str(out), force=True
    )
    assert res2["built"] is True
    assert res2["rows"] == 2
    assert fv.needs_rebuild(
        "revenue_yoy", "revenue_yoy.v1", root=str(out), market_root=str(market)
    ) == (False, "up_to_date")

    # ③ 升版本 revenue_yoy.v2 → no_manifest
    assert fv.needs_rebuild(
        "revenue_yoy", "revenue_yoy.v2", root=str(out), market_root=str(market)
    ) == (True, "no_manifest")

    # ④ 真实只读产物（缺失 skip 待 M3）
    prod = (
        Path(config.FACTOR_VALUE_DIR)
        / "factor_name=revenue_yoy"
        / "factor_version=revenue_yoy.v1"
    )
    if not (prod / "_manifest.json").exists():
        pytest.skip("真实 revenue_yoy.v1 产物缺失（待 M3 总控落盘）")
    manifest = json.loads((prod / "_manifest.json").read_text(encoding="utf-8"))
    assert list(prod.glob("*.tmp-*")) == []
    part_files = sorted(prod.glob("year=*.parquet"))
    assert sum(len(pd.read_parquet(p, columns=["value"])) for p in part_files) == manifest["rows"]
    df_early = fv.load_factor_value(
        "revenue_yoy", "revenue_yoy.v1", "20251231", symbols=["000001.SZ"], latest_per_sym=False
    )
    assert "20251231" not in set(df_early["value_dt"].astype(str))
    df_avail = fv.load_factor_value(
        "revenue_yoy", "revenue_yoy.v1", "20260323", symbols=["000001.SZ"], latest_per_sym=False
    )
    rows25 = df_avail[df_avail["value_dt"].astype(str) == "20251231"]
    assert len(rows25) == 1
    assert str(rows25.iloc[0]["available_at"]) == "20260323"
    assert float(rows25.iloc[0]["value"]) == pytest.approx(-10.3977640683, abs=1e-9)


# ─────────────────────────────────────────────────────────────
# CLI 分派（D5）
# ─────────────────────────────────────────────────────────────
def test_cli_factor_dispatch(tmp_path, capsys):
    from tools.research import build_factor_value as cli

    rows = [
        _inc("000001.SZ", "20240315", "20231231", 100.0),
        _inc("000001.SZ", "20250315", "20241231", 110.0),
    ]
    market, _open_days = _make_income_root(tmp_path, rows)
    out = tmp_path / "fv"
    rc = cli.main(
        [
            "--factor",
            "revenue_yoy",
            "--as-of",
            "20251231",
            "--market-root",
            str(market),
            "--out-root",
            str(out),
        ]
    )
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["factor_name"] == "revenue_yoy"
    assert summary["factor_version"] == "revenue_yoy.v1"
    assert summary["rows"] == 1
    assert (out / "factor_name=revenue_yoy" / "factor_version=revenue_yoy.v1" / "_manifest.json").exists()

    rc_bad = cli.main(["--factor", "unknown_factor"])
    assert rc_bad == 2
    assert "不支持的因子" in capsys.readouterr().err
