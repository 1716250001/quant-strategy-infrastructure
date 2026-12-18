# -*- coding: utf-8 -*-
"""REQ-20261217-03 D1：自建微盘指数完整性闸门 / 日更 Step 3b / CLI 透传（M1–M12）。

fixture 全部写 tmp_path + monkeypatch；M12 为真实只读 slow（只读生产库、写 tmp_path），
不写 D:\\全量数据。
"""

import os
from types import SimpleNamespace

import pandas as pd
import pytest

import cli.fetch_cmds as fetch_cmds
import cli.research_cmds as research_cmds
import fetch.daily_update as du
from common import reader
from tools.research import build_micro_index as bmi

# ============================================================
# 夹具：7 个交易日（含 20261201 月首），每日 520 只
# ============================================================
BASE_DAYS = ["20261124", "20261125", "20261126", "20261127", "20261130", "20261201", "20261202"]
N_STOCKS = 520
EXPECT_LATEST = "20261202"


def _panel(days=None, last_n=None):
    """合成 daily_basic / daily 面板（市值升序固定，pct_chg 小幅波动）。"""
    days = list(days or BASE_DAYS)
    b_rows, p_rows = [], []
    for i, dt in enumerate(days):
        n = last_n if (last_n is not None and i == len(days) - 1) else N_STOCKS
        for j in range(n):
            code = f"{j + 1:06d}.SZ"
            b_rows.append({"ts_code": code, "trade_date": dt, "total_mv": float(10_000 + j)})
            p_rows.append(
                {
                    "ts_code": code,
                    "trade_date": dt,
                    "pct_chg": ((j % 7) - 3) * 0.5 + (i % 3) * 0.1,
                }
            )
    b = pd.DataFrame(b_rows, columns=["ts_code", "trade_date", "total_mv"])
    p = pd.DataFrame(p_rows, columns=["ts_code", "trade_date", "pct_chg"])
    return b, p


def _patch_reader(monkeypatch, b, p):
    def _fake_read_range(
        table, columns=None, start_date=None, end_date=None, date_col="trade_date", root=None
    ):
        if table == "daily_basic":
            return b.copy()
        if table == "daily":
            return p.copy()
        raise AssertionError(f"unexpected table: {table}")

    monkeypatch.setattr(reader, "read_range", _fake_read_range)


def _patch_daily_update(monkeypatch, run_target_fn=None):
    """按 test_daily_update_partial_fail._patch_run 同型替换日更外部依赖。"""
    monkeypatch.setattr(du, "get_latest_trade_date", lambda x=None: "20261127")
    monkeypatch.setattr(du, "check_coverage", lambda *a, **k: None)
    monkeypatch.setattr(
        du,
        "resolve_gaps",
        lambda name, conf, td, lb: (
            ["20261127"],
            {"latest": "20261126", "gap": ["20261127"], "refresh": []},
        ),
    )
    monkeypatch.setattr(du, "get_pro", lambda: object())

    class _CP:
        path = "fake-checkpoint.json"

        def save(self):
            pass

    monkeypatch.setattr(du, "Checkpoint", lambda *a, **k: _CP())
    if run_target_fn is None:

        def _default_run_target(*a, **k):
            return {"done": 1, "fail": 0}

        run_target_fn = _default_run_target

    monkeypatch.setattr(du, "run_target", run_target_fn)
    monkeypatch.setattr(du, "_report_permission_denied", lambda **k: None)

    events = []
    import common.db_version as dbv
    import common.logging_setup as ls

    monkeypatch.setattr(ls, "log_event", lambda msg: events.append(msg))
    monkeypatch.setattr(dbv, "record", lambda *a, **k: None)
    return events


# ============================================================
# M1–M5：build() 闸门 / 输出校验 / main() rc
# ============================================================
def test_m1_empty_source_raises_and_no_file(tmp_path, monkeypatch):
    empty_b = pd.DataFrame(columns=["ts_code", "trade_date", "total_mv"])
    empty_p = pd.DataFrame(columns=["ts_code", "trade_date", "pct_chg"])
    out_dir = tmp_path / "out"

    # 双表皆空
    _patch_reader(monkeypatch, empty_b, empty_p)
    with pytest.raises(RuntimeError, match="读取为空"):
        bmi.build(data_dir=str(tmp_path), out_dir=str(out_dir))
    assert out_dir.is_dir() and not any(out_dir.iterdir())

    # daily_basic 有数据、daily 为空
    b, _ = _panel()
    _patch_reader(monkeypatch, b, empty_p)
    with pytest.raises(RuntimeError, match="读取为空"):
        bmi.build(data_dir=str(tmp_path), out_dir=str(out_dir))
    assert not any(out_dir.iterdir())


def test_m2_gate_target_rows_below_threshold_no_write(tmp_path, monkeypatch):
    b, p = _panel(last_n=400)  # 最新日仅 400 行（前 5 日中位 520 → 阈值 500）
    _patch_reader(monkeypatch, b, p)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    old_daily = pd.DataFrame({"trade_date": ["20200102"], "ret": [0.0], "n": [100], "nav": [1.0]})
    old_daily.to_parquet(out_dir / "micro_daily.parquet", index=False)
    old_bytes = (out_dir / "micro_daily.parquet").read_bytes()

    with pytest.raises(RuntimeError) as ei:
        bmi.build(data_dir=str(tmp_path), out_dir=str(out_dir))
    msg = str(ei.value)
    assert "daily_basic" in msg
    assert "实际行数 400" in msg and "阈值 500" in msg and "中位数 520" in msg
    # 不落盘：已存在的旧文件内容不被覆盖，monthly 未生成
    assert (out_dir / "micro_daily.parquet").read_bytes() == old_bytes
    assert not (out_dir / "micro_monthly.parquet").exists()


def test_m3_gate_expect_latest_mismatch(tmp_path, monkeypatch):
    b, p = _panel()
    _patch_reader(monkeypatch, b, p)
    out_dir = tmp_path / "out"
    with pytest.raises(RuntimeError, match="期望目标日 20261218"):
        bmi.build(data_dir=str(tmp_path), out_dir=str(out_dir), expect_latest="20261218")
    assert out_dir.is_dir() and not any(out_dir.iterdir())


def test_m4_full_fixture_passes_and_monthly_skips_month_start(tmp_path, monkeypatch):
    b, p = _panel()
    _patch_reader(monkeypatch, b, p)
    out_dir = tmp_path / "out"
    out = bmi.build(data_dir=str(tmp_path), out_dir=str(out_dir), expect_latest=EXPECT_LATEST)

    days = BASE_DAYS
    # daily：首日仅定成分无收益 → 6 行；monthly：20261201 月首无行 → 5 行
    assert list(out["daily"]["trade_date"]) == days[1:]
    assert list(out["monthly"]["trade_date"]) == [
        "20261125",
        "20261126",
        "20261127",
        "20261130",
        "20261202",
    ]
    month_starts = [d for i, d in enumerate(days[1:], 1) if d[:6] != days[i - 1][:6]]
    assert month_starts == ["20261201"]
    assert len(out["monthly"]) == len(out["daily"]) - len(month_starts)
    assert str(out["daily"]["trade_date"].iloc[-1]) == EXPECT_LATEST

    for mode in ("daily", "monthly"):
        f = pd.read_parquet(out_dir / f"micro_{mode}.parquet")
        assert list(f.columns) == ["trade_date", "ret", "n", "nav"]
        assert str(f["trade_date"].dtype) == "str"
        assert str(f["ret"].dtype) == "float64"
        assert str(f["n"].dtype) == "int64"
        assert str(f["nav"].dtype) == "float64"
        assert f["trade_date"].is_monotonic_increasing
        assert not f["trade_date"].duplicated().any()
        assert bool(f["ret"].between(-0.2, 0.2).all())
        assert bool(f["n"].between(100, 400).all())
        assert abs(f["nav"].iloc[0] - (1 + f["ret"].iloc[0])) <= 1e-12
        for i in range(1, len(f)):
            expect = f["nav"].iloc[i - 1] * (1 + f["ret"].iloc[i])
            assert abs(f["nav"].iloc[i] - expect) <= 1e-12


def test_m5_main_return_codes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        bmi, "build", lambda *a, **k: {"daily": pd.DataFrame(), "monthly": pd.DataFrame()}
    )
    rc = bmi.main(["--data-dir", str(tmp_path), "--out-dir", str(tmp_path / "out")])
    capsys.readouterr()
    assert rc == 0

    def _boom(*a, **k):
        raise RuntimeError("gate")

    monkeypatch.setattr(bmi, "build", _boom)
    rc = bmi.main(["--data-dir", str(tmp_path), "--out-dir", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert rc == 1
    assert "[ERROR] micro-index 失败" in out

    with pytest.raises(SystemExit) as ei:
        bmi.main(["--no-such-flag"])
    assert ei.value.code == 2


# ============================================================
# M6：cmd_micro_index 透传 rc
# ============================================================
def test_m6_cmd_micro_index_passthrough(monkeypatch, capsys):
    rc_values = iter([1, 0])
    monkeypatch.setattr(bmi, "main", lambda argv: next(rc_values))
    args = SimpleNamespace(start=None, out_dir=None, exclude_st=False)
    assert research_cmds.cmd_micro_index(args) == 1
    assert research_cmds.cmd_micro_index(args) == 0
    capsys.readouterr()


# ============================================================
# M7–M9：日更 Step 3b
# ============================================================
def test_m7_step3b_success(monkeypatch, capsys):
    _patch_daily_update(monkeypatch)
    calls = []

    def _fake_build(*a, **k):
        calls.append(k)
        return {"daily": pd.DataFrame({"x": range(3)}), "monthly": pd.DataFrame({"x": range(2)})}

    monkeypatch.setattr(bmi, "build", _fake_build)
    res = du.run_daily_update(groups=("core",), with_market_state=False, with_periodic=False)
    out = capsys.readouterr().out
    assert res["fail"] == 0
    assert calls and calls[0].get("expect_latest") == "20261127"
    assert "[Step 3b]" in out
    assert "[OK] micro_index" in out


def test_m8_step3b_failure_makes_fail_rc1(monkeypatch, capsys):
    events = _patch_daily_update(monkeypatch)

    def _boom(*a, **k):
        raise RuntimeError("gate")

    monkeypatch.setattr(bmi, "build", _boom)
    res = du.run_daily_update(groups=("core",), with_market_state=False, with_periodic=False)
    out = capsys.readouterr().out
    assert res["fail"] == 1
    assert "[ERROR] micro_index" in out
    assert "[✗] micro_index" in out
    assert events and "micro_index" in events[0]

    # 经 cmd_gap_update 透传为 rc=1
    monkeypatch.setattr(du, "run_daily_update", lambda **k: res)
    args = SimpleNamespace(date=None, group="core", dry_run=False, lookback=None, only=None)
    assert fetch_cmds.cmd_gap_update(args) == 1
    capsys.readouterr()


@pytest.mark.parametrize(
    "mode", ["with_flag_false", "dry_run", "only_daily", "daily_basic_missing"]
)
def test_m9_step3b_skip_conditions(monkeypatch, capsys, mode):
    calls = []

    def _fake_build(*a, **k):
        calls.append(k)
        return {"daily": pd.DataFrame(), "monthly": pd.DataFrame()}

    monkeypatch.setattr(bmi, "build", _fake_build)

    if mode == "with_flag_false":
        _patch_daily_update(monkeypatch)
        res = du.run_daily_update(
            groups=("core",), with_market_state=False, with_periodic=False, with_micro_index=False
        )
    elif mode == "dry_run":
        _patch_daily_update(monkeypatch)
        res = du.run_daily_update(
            groups=("core",), dry_run=True, with_market_state=False, with_periodic=False
        )
    elif mode == "only_daily":
        _patch_daily_update(monkeypatch)
        res = du.run_daily_update(
            groups=("core",), only="daily", with_market_state=False, with_periodic=False
        )
    else:
        # daily_basic 缺失（Step 1 resolve_gaps 异常 → 不进 plan），其余 core 表成功
        _patch_daily_update(monkeypatch)

        def _resolve(name, conf, td, lb):
            if name == "daily_basic":
                raise RuntimeError("missing")
            return ["20261127"], {"latest": "20261126", "gap": ["20261127"], "refresh": []}

        monkeypatch.setattr(du, "resolve_gaps", _resolve)
        res = du.run_daily_update(groups=("core",), with_market_state=False, with_periodic=False)

    out = capsys.readouterr().out
    assert calls == [], "跳过条件下不得调用 build"
    assert res["fail"] == 0
    if mode == "daily_basic_missing":
        assert "[Step 3b] 跳过 micro_index" in out
    else:
        assert "[Step 3b]" not in out


def test_m9_step3b_skipped_when_daily_basic_failed(monkeypatch, capsys):
    """前提表失败：不调用 build；fail=1 来自 daily_basic 自身 core 失败（不重复计数）。"""
    calls = []

    def _fake_build(*a, **k):
        calls.append(k)
        return {"daily": pd.DataFrame(), "monthly": pd.DataFrame()}

    monkeypatch.setattr(bmi, "build", _fake_build)
    _patch_daily_update(
        monkeypatch,
        run_target_fn=lambda *a, **k: (
            {"done": 0, "fail": 1} if a[1] == "daily_basic" else {"done": 1, "fail": 0}
        ),
    )
    res = du.run_daily_update(groups=("core",), with_market_state=False, with_periodic=False)
    out = capsys.readouterr().out
    assert calls == []
    assert res["fail"] == 1
    assert "[Step 3b] 跳过 micro_index" in out


# ============================================================
# M10：intraday-update 显式关闭 / gap-update 默认开启
# ============================================================
def test_m10_intraday_disabled_gap_update_default_on(monkeypatch, capsys):
    captured = []

    def _fake_run(**kw):
        captured.append(kw)
        return {"ok": 1, "fail": 0, "rows": 0}

    monkeypatch.setattr(du, "run_daily_update", _fake_run)
    fetch_cmds.cmd_intraday_update(SimpleNamespace(date="20261217", dry_run=False))
    fetch_cmds.cmd_gap_update(
        SimpleNamespace(date="20261217", group="all", dry_run=False, lookback=None, only=None)
    )
    capsys.readouterr()
    assert captured[0].get("with_micro_index") is False
    assert "with_micro_index" not in captured[1]


# ============================================================
# M11：端到端幂等（同夹具两次重建逐值一致）
# ============================================================
def test_m11_idempotent_rebuild(tmp_path, monkeypatch):
    b, p = _panel()
    _patch_reader(monkeypatch, b, p)
    out1, out2 = tmp_path / "out1", tmp_path / "out2"
    bmi.build(data_dir=str(tmp_path), out_dir=str(out1), expect_latest=EXPECT_LATEST)
    bmi.build(data_dir=str(tmp_path), out_dir=str(out2), expect_latest=EXPECT_LATEST)
    for mode in ("daily", "monthly"):
        f1 = pd.read_parquet(out1 / f"micro_{mode}.parquet")
        f2 = pd.read_parquet(out2 / f"micro_{mode}.parquet")
        pd.testing.assert_frame_equal(f1, f2, check_exact=True)


# ============================================================
# M12：真实只读 slow（不写 D:\\全量数据）
# ============================================================
@pytest.mark.slow
def test_m12_real_readonly_build(tmp_path):
    from common.calendar import open_dates_by_market

    data_dir = bmi.DEFAULT_DATA
    daily_path = os.path.join(data_dir, "custom_index", "micro_daily.parquet")
    monthly_path = os.path.join(data_dir, "custom_index", "micro_monthly.parquet")
    if not (os.path.exists(daily_path) and os.path.exists(monthly_path)):
        pytest.skip("生产微盘文件不存在")
    old_daily = pd.read_parquet(daily_path)
    old_monthly = pd.read_parquet(monthly_path)

    out = bmi.build(data_dir=data_dir, start="20160101", out_dir=str(tmp_path))
    daily, monthly = out["daily"], out["monthly"]

    latest = str(reader.latest_date("daily_basic", "trade_date"))
    cal = [str(d) for d in open_dates_by_market("SSE", start_date="20160101", end_date=latest)]
    month_starts = [d for i, d in enumerate(cal) if i > 0 and d[:6] != cal[i - 1][:6]]
    assert len(daily) == len(cal) - 1
    assert str(daily["trade_date"].iloc[-1]) == latest
    assert len(monthly) == len(cal) - 1 - len(month_starts)
    non_ms = [d for d in (str(x) for x in daily["trade_date"]) if d not in set(month_starts)]
    assert str(monthly["trade_date"].iloc[-1]) == non_ms[-1]

    # 历史切片（≤20260922）键数与现库一致
    cut = "20260922"
    assert set(daily.loc[daily["trade_date"] <= cut, "trade_date"]) == set(
        old_daily.loc[old_daily["trade_date"] <= cut, "trade_date"]
    )
    assert set(monthly.loc[monthly["trade_date"] <= cut, "trade_date"]) == set(
        old_monthly.loc[old_monthly["trade_date"] <= cut, "trade_date"]
    )
