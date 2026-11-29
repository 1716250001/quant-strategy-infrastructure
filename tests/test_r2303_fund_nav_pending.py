# -*- coding: utf-8 -*-
"""R2303-A：fund_nav 最新日 pending 语义（REQ-20261123-03 批次 A）

覆盖 03-路线图 §3.3 四例（固定 20261123 为"今天"，与窗口末位一致）：
  ① 17:30 + 最新日空 + first_ok=True → pending，fail=0，cmd rc=0；
  ② 20:31 + 最新日空 → failed，rc=1；
  ③ 17:30 + 最新日 first_ok=False → failed，rc=1；
  ④ 17:30 + 历史日空 → failed，rc=1。
"""

from datetime import datetime
from types import SimpleNamespace

import pandas as pd

import fetch.fund_nav_update as fnu
from cli import fetch_cmds

DATES = ["20261120", "20261123"]  # 历史日 + 最新日
OK_DF = pd.DataFrame(
    {
        "ts_code": ["000001.OF"],
        "nav_date": ["20261120"],
        "unit_nav": [1.0],
        "accum_nav": [1.0],
    }
)


def _stub_env(monkeypatch, tmp_path, by_date, now):
    """只替换外部源端/路径/时钟；`run_fund_nav_update` 本体保持真实。"""
    monkeypatch.setattr(fnu, "FUND_NAV_DIR", str(tmp_path / "fund_nav"))
    monkeypatch.setattr(fnu, "META_DIR", str(tmp_path / "meta"))
    monkeypatch.setattr(fnu, "get_recent_trade_dates", lambda n, end_date=None: list(DATES))
    monkeypatch.setattr(fnu, "get_pro", lambda: object())
    monkeypatch.setattr(fnu, "load_of_scope", lambda: None)
    monkeypatch.setattr(fnu, "fetch_nav_by_date", by_date)
    monkeypatch.setattr(fnu, "_now", lambda: now)


def _nav_args(days=2):
    return SimpleNamespace(
        repair=False, repair_threshold=5, dry_run=True, limit=None, date=None, days=days
    )


def test_latest_empty_before_cutoff_is_pending(monkeypatch, tmp_path):
    def by_date(pro, limiter, nav_date, max_pages=20):
        if nav_date == DATES[-1]:
            return pd.DataFrame(), 1, False, True  # 成功但空
        return OK_DF, 1, False, True

    _stub_env(monkeypatch, tmp_path, by_date, datetime(2026, 11, 23, 17, 30))
    result = fnu.run_fund_nav_update(dry_run=True, lookback_days=2)

    assert result["fail"] == 0
    assert result["pending_days"] == ["20261123"]
    assert result["failed_days"] == []
    assert result["day_status"]["20261123"] == "pending"
    assert result["day_status"]["20261120"] == "ok"
    assert result["ok"] == 1
    assert fetch_cmds.cmd_fund_nav(_nav_args()) == 0


def test_latest_empty_after_cutoff_is_failed(monkeypatch, tmp_path):
    def by_date(pro, limiter, nav_date, max_pages=20):
        if nav_date == DATES[-1]:
            return pd.DataFrame(), 1, False, True
        return OK_DF, 1, False, True

    _stub_env(monkeypatch, tmp_path, by_date, datetime(2026, 11, 23, 20, 31))
    result = fnu.run_fund_nav_update(dry_run=True, lookback_days=2)

    assert result["fail"] == 1
    assert result["pending_days"] == []
    assert result["failed_days"] == ["20261123"]
    assert result["day_status"]["20261123"] == "failed"
    assert fetch_cmds.cmd_fund_nav(_nav_args()) == 1


def test_latest_empty_with_source_error_is_failed(monkeypatch, tmp_path):
    def by_date(pro, limiter, nav_date, max_pages=20):
        if nav_date == DATES[-1]:
            return None, 1, False, False  # 首页调用失败
        return OK_DF, 1, False, True

    _stub_env(monkeypatch, tmp_path, by_date, datetime(2026, 11, 23, 17, 30))
    result = fnu.run_fund_nav_update(dry_run=True, lookback_days=2)

    assert result["fail"] == 1
    assert result["pending_days"] == []
    assert result["failed_days"] == ["20261123"]
    assert fetch_cmds.cmd_fund_nav(_nav_args()) == 1


def test_historical_empty_is_failed(monkeypatch, tmp_path):
    def by_date(pro, limiter, nav_date, max_pages=20):
        if nav_date == DATES[0]:
            return pd.DataFrame(), 1, False, True  # 历史日空返回
        return OK_DF, 1, False, True

    _stub_env(monkeypatch, tmp_path, by_date, datetime(2026, 11, 23, 17, 30))
    result = fnu.run_fund_nav_update(dry_run=True, lookback_days=2)

    assert result["fail"] == 1
    assert result["pending_days"] == []
    assert result["failed_days"] == ["20261120"]
    assert result["day_status"]["20261120"] == "failed"
    assert fetch_cmds.cmd_fund_nav(_nav_args()) == 1
