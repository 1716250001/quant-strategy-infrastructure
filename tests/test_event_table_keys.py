# -*- coding: utf-8 -*-
"""REQ-20261218-01 D1a-G3：事件三表写入键 / 审计键对齐 + merge_append 行为固化。

覆盖：
  - config 对齐：forecast/express subset 含 update_flag 且 DB_AUDIT_PKEYS 同键；
    disclosure_date subset="*"（全列判重）↔ DB_AUDIT_PKEYS=None；
  - tmp-dir merge_append：forecast/express 同 (ts_code,ann_date,end_date) 不同 update_flag
    两行并存、同全行去重、同键同 flag 新值 keep=last；
  - disclosure_date 预约/实际两行（pre_date/actual_date 不同）并存、全列去重。
"""

from __future__ import annotations

import pandas as pd

from common.parquet_store import merge_append
from config import BACKFILL_TARGETS, DB_AUDIT_PKEYS

FORECAST_SUBSET = ["ts_code", "ann_date", "end_date", "update_flag"]
EXPRESS_SUBSET = ["ts_code", "ann_date", "end_date", "update_flag"]


def test_three_tables_write_subset_and_audit_key_aligned():
    assert BACKFILL_TARGETS["forecast"]["subset"] == FORECAST_SUBSET
    assert DB_AUDIT_PKEYS["forecast"] == FORECAST_SUBSET
    assert BACKFILL_TARGETS["express"]["subset"] == EXPRESS_SUBSET
    assert DB_AUDIT_PKEYS["express"] == EXPRESS_SUBSET
    assert BACKFILL_TARGETS["disclosure_date"]["subset"] == "*"
    assert DB_AUDIT_PKEYS["disclosure_date"] is None


def test_audit_key_matches_subset_rule():
    for table in ("forecast", "express", "disclosure_date"):
        subset = BACKFILL_TARGETS[table]["subset"]
        audit = DB_AUDIT_PKEYS[table]
        if subset == "*":
            assert audit is None
        else:
            assert audit == subset


def _forecast_df(flag: str, summary: str) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ts_code": "000001.SZ",
                "ann_date": "20260131",
                "end_date": "20251231",
                "type": "预增",
                "summary": summary,
                "update_flag": flag,
            }
        ]
    )


def test_forecast_merge_append_keeps_update_flag_revision_rows(tmp_path):
    p = tmp_path / "forecast.parquet"
    merge_append(p, _forecast_df("0", "首次预告"), subset=FORECAST_SUBSET, sort_by="ann_date")
    merge_append(p, _forecast_df("1", "修订预告"), subset=FORECAST_SUBSET, sort_by="ann_date")
    df = pd.read_parquet(p)
    assert len(df) == 2
    assert set(df["update_flag"]) == {"0", "1"}
    assert set(df["summary"]) == {"首次预告", "修订预告"}
    # 同全行重写 → 去重仍 2 行
    merge_append(p, _forecast_df("1", "修订预告"), subset=FORECAST_SUBSET, sort_by="ann_date")
    assert len(pd.read_parquet(p)) == 2
    # 同键同 update_flag 新值 → keep=last 覆盖该版本（不增行）
    merge_append(p, _forecast_df("1", "修订预告v2"), subset=FORECAST_SUBSET, sort_by="ann_date")
    df2 = pd.read_parquet(p)
    assert len(df2) == 2
    assert "修订预告v2" in set(df2["summary"])


def _express_df(flag: str, perf: str) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ts_code": "000001.SZ",
                "ann_date": "20260201",
                "end_date": "20251231",
                "revenue": 1.0,
                "perf_summary": perf,
                "update_flag": flag,
            }
        ]
    )


def test_express_merge_append_keeps_update_flag_revision_rows(tmp_path):
    p = tmp_path / "express.parquet"
    merge_append(p, _express_df("0", "首次快报"), subset=EXPRESS_SUBSET, sort_by="ann_date")
    merge_append(p, _express_df("1", "修订快报"), subset=EXPRESS_SUBSET, sort_by="ann_date")
    df = pd.read_parquet(p)
    assert len(df) == 2
    assert set(df["update_flag"]) == {"0", "1"}
    merge_append(p, _express_df("1", "修订快报"), subset=EXPRESS_SUBSET, sort_by="ann_date")
    assert len(pd.read_parquet(p)) == 2


def _disclosure_df(ann: str, pre: str, actual: str | None) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ts_code": "000002.SZ",
                "ann_date": ann,
                "end_date": "20251231",
                "pre_date": pre,
                "actual_date": actual,
            }
        ]
    )


def test_disclosure_date_full_column_keeps_reservation_and_actual_rows(tmp_path):
    p = tmp_path / "disclosure_date.parquet"
    # subset="*" 全列判重 → 同 (ts_code,end_date) 的预约行 + 实际行并存
    merge_append(p, _disclosure_df("20260110", "20260410", None), subset="*", sort_by="ann_date")
    merge_append(
        p, _disclosure_df("20260320", "20260410", "20260409"), subset="*", sort_by="ann_date"
    )
    df = pd.read_parquet(p)
    assert len(df) == 2
    assert set(df["ann_date"]) == {"20260110", "20260320"}
    assert df["actual_date"].isna().sum() == 1
    assert (df["actual_date"] == "20260409").sum() == 1
    # 完全相同的行重写 → 全列去重仍 2 行
    merge_append(
        p, _disclosure_df("20260320", "20260410", "20260409"), subset="*", sort_by="ann_date"
    )
    assert len(pd.read_parquet(p)) == 2
