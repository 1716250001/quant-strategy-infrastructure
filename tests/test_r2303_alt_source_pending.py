# -*- coding: utf-8 -*-
"""R2303-B：alt 源端未发布分流 + 写入 schema 可诊断（REQ-20261123-03 批次 B）

覆盖 03-路线图 §4.2：
  ① `is_source_schema_error` 分类器正/负例；
  ② `run_spec` 当日 → `pending_dates`（不记断点）；非当日 → `SCHEMA_DRIFT`；
  ③ `update_by_year` 对 pending 不计 done/refreshed、`ok=True`；
  ④ `merge_append` 既有分区缺去重键 → 可读 `SCHEMA_DRIFT`，原文件零改动。
"""

import hashlib
from datetime import datetime

import akshare as ak
import pandas as pd
import pytest

import alt.update as au
from alt.backfill import AltCheckpoint, is_source_schema_error, run_spec
from alt.spec import get as get_spec
from common.parquet_store import merge_append

# 实测形态（pandas 3.0.3 / akshare option_daily_stats_sse）
SCHEMA_ERR = (
    "KeyError: \"None of [Index(['合约标的代码', '合约标的名称'], "
    "dtype='object')] are in the [columns]\""
)


# ============================================================
# ① 分类器
# ============================================================
@pytest.mark.parametrize(
    "err,expected",
    [
        (SCHEMA_ERR, True),
        ("KeyError: \"None of ['a'] are in the columns\"", False),  # set_index 形态
        ("ConnectionError: Max retries exceeded", False),
        ("ValueError: 只能获取最近 30 个交易日的数据", False),
        ("", False),
    ],
)
def test_is_source_schema_error(err, expected):
    assert is_source_schema_error(err) is expected


# ============================================================
# ② run_spec 分流
# ============================================================
class _FakeLimiter:
    """只返回固定失败串的假限流器（不发请求）。"""

    def __init__(self, err):
        self.err = err
        self.calls = 0

    def call(self, fn, url, *args, **kwargs):
        self.calls += 1
        return None, False, self.err


def _patch_ak(monkeypatch, sp):
    monkeypatch.setattr(ak, sp.func, lambda **kw: pd.DataFrame())


def test_run_spec_schema_error_today_is_pending(monkeypatch, tmp_path):
    sp = get_spec("option_sse_stats")
    _patch_ak(monkeypatch, sp)
    limiter = _FakeLimiter(SCHEMA_ERR)
    ckpt = AltCheckpoint(path=str(tmp_path / ".alt_checkpoint.json"))
    today = datetime.now().strftime("%Y%m%d")

    res = run_spec(sp, limiter, ckpt, dry_run=False, force=False, target_date=today)

    assert res["ok"] is True
    assert res["pending_dates"] == [today]
    assert res["errors"] == []
    assert any("[PENDING]" in w for w in res["warnings"])
    assert not ckpt.is_done(sp.name, f"date:{today}"), "pending 不得记断点（下次自动重试）"


def test_run_spec_schema_error_non_today_is_schema_drift(monkeypatch, tmp_path):
    sp = get_spec("option_sse_stats")
    _patch_ak(monkeypatch, sp)
    limiter = _FakeLimiter(SCHEMA_ERR)
    ckpt = AltCheckpoint(path=str(tmp_path / ".alt_checkpoint.json"))

    res = run_spec(sp, limiter, ckpt, dry_run=False, force=False, target_date="19900101")

    assert res["ok"] is False
    assert res["pending_dates"] == []
    assert any("[SCHEMA_DRIFT]" in e for e in res["errors"])
    assert not ckpt.is_done(sp.name, "date:19900101")


# ============================================================
# ③ update_by_year 的 pending 汇总
# ============================================================
def test_update_by_year_pending_not_counted(monkeypatch, tmp_path):
    sp = get_spec("option_sse_stats")
    monkeypatch.setattr(
        au,
        "run_spec",
        lambda *a, **k: {
            "table": sp.name,
            "tier": sp.tier,
            "mode": sp.mode,
            "requests": 1,
            "rows": 0,
            "added": 0,
            "ok": True,
            "skipped": False,
            "errors": [],
            "warnings": ["[PENDING] 源端当日未发布"],
            "pending_dates": ["20261123"],
        },
    )
    ckpt = AltCheckpoint(path=str(tmp_path / ".alt_checkpoint.json"))

    agg = au.update_by_year(sp, object(), ckpt, ["20261123"], ["20261123"], dry_run=True)

    assert agg["ok"] is True
    assert agg["pending_dates"] == ["20261123"]
    assert agg["done_dates"] == []
    assert agg["refreshed_dates"] == []
    assert agg["errors"] == []


# ============================================================
# ④ merge_append 缺去重键 → SCHEMA_DRIFT 且原文件零改动
# ============================================================
def test_merge_append_missing_key_raises_schema_drift(tmp_path):
    path = tmp_path / "2026.parquet"
    pd.DataFrame({"trade_date": ["20261120"], "合约标的名称": ["上证50ETF"]}).to_parquet(
        path, index=False
    )
    before_bytes = path.read_bytes()
    before_mtime = path.stat().st_mtime_ns
    before_hash = hashlib.sha256(before_bytes).hexdigest()

    new_df = pd.DataFrame({"trade_date": ["20261123"], "合约标的代码": ["510050"]})
    with pytest.raises(KeyError) as excinfo:
        merge_append(
            str(path),
            new_df,
            subset=["trade_date", "合约标的代码"],
            sort_by="trade_date",
        )

    msg = str(excinfo.value)
    assert "SCHEMA_DRIFT" in msg
    assert "合约标的代码" in msg
    assert "既有列" in msg and "传入列" in msg
    assert path.read_bytes() == before_bytes
    assert path.stat().st_mtime_ns == before_mtime
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before_hash
