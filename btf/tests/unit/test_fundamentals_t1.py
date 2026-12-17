# -*- coding: utf-8 -*-
"""L1：`roe_pit_of` T+1 口径对齐（REQ-20261217-02；OBS 遗留项）单元测试。

全离线：`tmp_path` 写 `fina_indicator/2025.parquet` + `metadata/trade_cal.parquet`。
断言：available_at = ann_date 的**下一 SSE 交易日** ≤ date 才可见（旧版 T+0
`ann_date ≤ date` 在同一公告日即可见）。
"""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from btf.data.fundamentals import roe_pit_of

pytestmark = [pytest.mark.l1]


def _write_fixture(root: Path) -> None:
    meta = root / "metadata"
    meta.mkdir(parents=True, exist_ok=True)
    # 2026-03-20 周五开盘；03-21/22 周末休市；03-23 周一开盘；03-24 周二开盘
    cal = pa.table(
        {
            "exchange": ["SSE"] * 5 + ["SZSE"] * 2,
            "cal_date": [
                "20260320",
                "20260321",
                "20260322",
                "20260323",
                "20260324",
                "20260320",
                "20260323",
            ],
            "is_open": [1, 0, 0, 1, 1, 1, 1],
        }
    )
    pq.write_table(cal, meta / "trade_cal.parquet")

    fina_dir = root / "fina_indicator"
    fina_dir.mkdir(parents=True, exist_ok=True)
    # A：03-20（周五开盘日）公告 → 下一 SSE 交易日 03-23
    # B：03-21（周六）公告 → 下一 SSE 交易日 03-23
    # C：03-23（周一）公告 → 下一 SSE 交易日 03-24
    # D：非年报（end 0930）→ 永远不进 roe_pit_of
    fina = pa.table(
        {
            "ts_code": ["000001.SZ", "000002.SZ", "000003.SZ", "000004.SZ"],
            "ann_date": ["20260320", "20260321", "20260323", "20251101"],
            "end_date": ["20251231", "20251231", "20251231", "20250930"],
            "roe_waa": [10.0, 20.0, 30.0, 40.0],
        }
    )
    pq.write_table(fina, fina_dir / "2025.parquet")


def test_t_plus_one_visibility_boundary(tmp_path):
    _write_fixture(tmp_path)
    # 公告当日（T+0 旧口径可见）：T+1 新版一律不可见
    assert roe_pit_of("20260320", tmp_path) == {}
    # 周末：03-20 公告的 A、03-21 公告的 B 均尚未到下一交易日
    assert roe_pit_of("20260322", tmp_path) == {}
    # 周一 03-23：A（周五公告）与 B（周六公告）可见；C 当日公告不可见
    out_23 = roe_pit_of("20260323", tmp_path)
    assert out_23 == {
        "000001.SZ": (10.0, "20251231"),
        "000002.SZ": (20.0, "20251231"),
    }
    # 周二 03-24：C（周一公告）可见；非年报 D 始终不出现
    out_24 = roe_pit_of("20260324", tmp_path)
    assert out_24 == {
        "000001.SZ": (10.0, "20251231"),
        "000002.SZ": (20.0, "20251231"),
        "000003.SZ": (30.0, "20251231"),
    }
    assert "000004.SZ" not in out_24


def test_trade_cal_missing_fail_loud(tmp_path):
    fina_dir = tmp_path / "fina_indicator"
    fina_dir.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.table(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": ["20260320"],
                "end_date": ["20251231"],
                "roe_waa": [10.0],
            }
        ),
        fina_dir / "2025.parquet",
    )
    # 缺 trade_cal：read_file 返回 None → RuntimeError（不静默按周末/自然日推）
    with pytest.raises(RuntimeError, match="trade_cal"):
        roe_pit_of("20260323", tmp_path)
