# -*- coding: utf-8 -*-
"""tests/test_alt_source_overrides.py — 取数覆盖层（全离线）

覆盖：
  · REQ-20261204-01（R1–R4）：
    - 分派边界（R3）：未登记函数返回 None（回落 akshare）
    - ebs_lg（R1）：peSpreadAverage 存在 / 删除（NaN + 告警一次）/ 近似改名
      （REQ-20261210-04 起 fail-closed → SOURCE_INCOMPLETE）/
      必需键缺失（可读 ValueError，不得裸 KeyError）；normalize 后行数 > 0
    - qvix_100etf_min（R2）：冻结 → SOURCE_FROZEN；缺 Last-Modified →
      SOURCE_INCOMPLETE；更新分支 → 239 行、9:30–15:00；末行未达 15:00 →
      SOURCE_INCOMPLETE；`#NUM!`/空值清洗不得抛 TypeError
    - 限流包装（R3）：SOURCE_FROZEN 经 AltRateLimiter.call 后错误文案以
      SOURCE_FROZEN 开头
  · REQ-20261207-02（范围 A）：9 张 qvix 分时表统一时刻门槛
    - T1/T2/T5/T6 15:00 边界与真实盘前旧文件；T3 前一日日期分支；
      T7 日历不可用 fail-closed
    - 9/9 源文件映射与冻结分支
    - 链路级：时刻门槛拒绝后 run_spec 不写库、不记断点
  · REQ-20261208-02（9 张 qvix 日频表静默冻结）：
    - T1 冻结 → SOURCE_FROZEN 且不调 akshare；T2 新鲜 → 原样透传；
      T3a 缺头/坏头 → SOURCE_INCOMPLETE；T3b HEAD 失败 → fail-open 一次性提示；
      T4 HEAD 1 次/进程；T5 链路级不写库/不记断点；T6 分派集合；
      T7 known_stale 使新鲜度报「已登记停更」

全程离线：不触网、不写库、不读真实 parquet。
"""

import sys
import types
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from types import SimpleNamespace

import pandas as pd
import pytest
import requests

import alt.backfill as backfill_mod
import alt.sources as sources
import alt.update as up
from alt.backfill import run_spec
from alt.io import normalize
from alt.rate import AltRateLimiter
from alt.spec import get as get_spec


@pytest.fixture(autouse=True)
def _reset_warn_once():
    """一次性告警与 HEAD 预检缓存都是模块级状态，逐用例复位，避免跨用例污染。"""
    sources._pending_warnings.clear()
    sources._seen_warnings.clear()
    sources.reset_qvix_daily_head_cache()
    yield
    sources._pending_warnings.clear()
    sources._seen_warnings.clear()
    sources.reset_qvix_daily_head_cache()


# ============================================================
# R3：分派边界
# ============================================================
def test_dispatch_only_registered_tables():
    qvix_min_funcs = set(sources._QVIX_MIN_FILES)
    qvix_daily_funcs = set(sources._QVIX_DAILY_FUNCS)
    assert set(sources._OVERRIDES) == ({"stock_ebs_lg"} | qvix_min_funcs | qvix_daily_funcs)
    assert sources.get_fetcher("stock_ebs_lg") is sources.fetch_stock_ebs_lg
    assert (
        sources.get_fetcher("index_option_100etf_min_qvix")
        is sources.fetch_index_option_100etf_min_qvix
    )
    for func in qvix_min_funcs - {"index_option_100etf_min_qvix"}:
        assert callable(sources.get_fetcher(func))
    for func in qvix_daily_funcs:
        assert callable(sources.get_fetcher(func))
    # 未登记（其余表/未知函数）→ None，由 backfill 回落 akshare
    assert sources.get_fetcher("stock_buffett_index_lg") is None
    assert sources.get_fetcher("not_a_func") is None


# ============================================================
# R1：ebs_lg
# ============================================================
def _ebs_payload(extra=None):
    rows = [
        {"date": "2026-12-03", "close": 4000.1, "peSpread": 0.061, "code": "000300.SH"},
        {"date": "2026-12-04", "close": 4005.79, "peSpread": 0.063098, "code": "000300.SH"},
    ]
    if extra is not None:
        for i, r in enumerate(rows):
            r.update({k: (v[i] if isinstance(v, list) else v) for k, v in extra.items()})
    return {"data": rows}


def test_ebs_lg_with_average_column_unchanged():
    df = sources.parse_legulegu_ebs(
        _ebs_payload({"peSpreadAverage": [0.0615, 0.0616]}), history_avg={}
    )
    assert list(df.columns) == ["日期", "沪深300指数", "股债利差", "股债利差均线"]
    assert len(df) == 2
    assert df["股债利差均线"].tolist() == [0.0615, 0.0616]
    assert sources.drain_warnings() == []


def test_ebs_lg_missing_average_column_no_keyerror():
    """R1 删除分支：不得裸 KeyError；历史值回填不丢；新日期 NaN；告警一次。"""
    df = sources.parse_legulegu_ebs(_ebs_payload(), history_avg={"20261203": 0.0615})
    assert list(df.columns) == ["日期", "沪深300指数", "股债利差", "股债利差均线"]
    assert len(df) == 2
    assert df["沪深300指数"].notna().all() and df["股债利差"].notna().all()
    # 历史日期回填既有值（REQ-20261210-04 起：防 keep="last" 用 NaN 覆盖历史非空值）
    assert df["股债利差均线"].iloc[0] == 0.0615
    assert pd.isna(df["股债利差均线"].iloc[1])

    warns = sources.drain_warnings()
    assert len(warns) == 1 and "peSpreadAverage" in warns[0]
    # 单次运行内只告警一次：再次命中不重复
    sources.parse_legulegu_ebs(_ebs_payload(), history_avg={"20261203": 0.0615})
    assert sources.drain_warnings() == []


def test_ebs_lg_renamed_average_column_fail_closed():
    """近似改名 → SOURCE_INCOMPLETE 停写待裁（REQ-20261210-04 P0-3b，不再本地映射）。

    改判重键后同日覆盖为 keep="last"，一次语义不同的改名会静默改写全部历史
    均线；故必须 fail-closed：抛出含键名与处置指引的错误，且零写入。
    """
    with pytest.raises(sources.SOURCE_INCOMPLETE) as ei:
        sources.parse_legulegu_ebs(_ebs_payload({"peSpreadAvg": [0.062, 0.063]}), history_avg={})
    msg = str(ei.value)
    assert "peSpreadAvg" in msg and "待人工裁定" in msg
    assert sources.drain_warnings() == []  # 不再走告警分支


def test_ebs_lg_missing_required_key_readable_error():
    payload = {"data": [{"date": "2026-12-04", "close": 4005.79}]}  # 缺 peSpread
    with pytest.raises(ValueError) as ei:
        sources.parse_legulegu_ebs(payload, history_avg={})
    assert not isinstance(ei.value, KeyError)
    assert "缺少必需键" in str(ei.value) and "peSpread" in str(ei.value)


def test_ebs_lg_normalize_keeps_rows_and_date():
    """删除分支经既有 normalize 后仍可落盘（行数 > 0、date 为 YYYYMMDD）。"""
    df = sources.parse_legulegu_ebs(_ebs_payload(), history_avg={})
    norm, warns = normalize(df, get_spec("ebs_lg"))
    assert len(norm) == 2
    assert norm["date"].tolist() == ["20261203", "20261204"]
    assert norm["股债利差均线"].isna().all()
    assert not any("去重键列缺失" in w for w in warns)


# ============================================================
# R2：qvix_100etf_min
# ============================================================
_NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)  # 北京 2026-12-04 20:00


def _vix_csv(n_rows=239, last_time="15:00:00") -> bytes:
    """构造 vix100.csv 正文：首行 9:30:00、末行 last_time，时刻唯一，含 #NUM!/空值。"""
    def _hhmm(day_minutes):
        return f"{day_minutes // 60}:{day_minutes % 60:02d}:00"

    lines = ["Time,QVIX(100ETF),Pre,Max,Min", f"{_hhmm(9 * 60 + 30)},45.02,46.97,#NUM!,#NUM!"]
    for i in range(1, n_rows - 1):  # 9:31 起递增，保证 239 行时刻唯一
        lines.append(f"{_hhmm(9 * 60 + 30 + i)},24.69,,,")
    lines.append(f"{last_time},,,,")
    return "\r\n".join(lines).encode("utf-8-sig")


def _headers(lm_dt):
    return {"Last-Modified": format_datetime(lm_dt, usegmt=True)} if lm_dt else {}


def test_vix_frozen_raises_readable_no_typeerror():
    lm = datetime(2026, 11, 19, 7, 1, 16, tzinfo=UTC)  # 距 now 15.2 天
    with pytest.raises(sources.SOURCE_FROZEN) as ei:
        sources.evaluate_vix100(_headers(lm), _vix_csv(), now=_NOW, allowed_dates={"20261204"})
    msg = f"{type(ei.value).__name__}: {ei.value}"
    assert msg.startswith("SOURCE_FROZEN")
    assert not isinstance(ei.value, TypeError)


def test_vix_missing_last_modified_is_incomplete():
    with pytest.raises(sources.SOURCE_INCOMPLETE):
        sources.evaluate_vix100({}, _vix_csv(), now=_NOW, allowed_dates={"20261204"})


def test_vix_updated_branch_parses_239_rows():
    lm = datetime(2026, 12, 4, 7, 5, tzinfo=UTC)
    df = sources.evaluate_vix100(
        _headers(lm), _vix_csv(), now=_NOW, allowed_dates={"20261203", "20261204"}
    )
    assert list(df.columns) == ["time", "qvix"]
    assert len(df) == 239
    assert df["qvix"].iloc[0] == 45.02
    assert df["qvix"].isna().sum() > 0  # #NUM!/空值被清洗为 NaN，且未抛 TypeError
    assert str(df["time"].iloc[0]) == "9:30:00"
    assert str(df["time"].iloc[-1]) == "15:00:00"


def test_vix_incomplete_day_is_incomplete():
    lm = datetime(2026, 12, 4, 7, 5, tzinfo=UTC)
    with pytest.raises(sources.SOURCE_INCOMPLETE) as ei:
        sources.evaluate_vix100(
            _headers(lm), _vix_csv(last_time="14:00:00"), now=_NOW, allowed_dates={"20261204"}
        )
    assert "未达 15:00" in str(ei.value)


def test_vix_stale_two_days_is_ambiguous():
    """Last-Modified 在 3 天内、但不属当日/上一交易日 → 歧义，不写库。"""
    lm = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)  # 距今 2.0 天
    with pytest.raises(sources.SOURCE_INCOMPLETE):
        sources.evaluate_vix100(_headers(lm), _vix_csv(), now=_NOW, allowed_dates={"20261204"})


def test_vix_parse_does_not_raise_typeerror_on_str_dtype():
    """直接验证 02 §2.2 的复现路径：str dtype 列 + 非数值单元格不得 TypeError。"""
    df = sources.parse_vix100(_vix_csv().decode("utf-8-sig"))
    assert isinstance(df, pd.DataFrame)
    assert df["qvix"].dtype.kind == "f"


def test_vix_updated_branch_normalizes_for_save():
    """更新分支经既有 normalize 后：239 行、注入 trade_date、列集与库内一致。"""
    lm = datetime(2026, 12, 4, 7, 5, tzinfo=UTC)
    raw = sources.evaluate_vix100(
        _headers(lm), _vix_csv(), now=_NOW, allowed_dates={"20261204"}
    )
    norm, _ = normalize(raw, get_spec("qvix_100etf_min"), req_date="20261204")
    assert len(norm) == 239
    assert list(norm.columns) == ["time", "qvix", "trade_date"]
    assert (norm["trade_date"] == "20261204").all()
    # io.normalize 按 time 字符串升序排序（既有行为），末行不一定是 15:00；只断言覆盖
    assert "15:00:00" in set(norm["time"].astype(str))


# ============================================================
# R3：异常经 limiter 包装后的错误文案前缀
# ============================================================
def test_limiter_error_prefix_is_source_frozen(monkeypatch):
    lim = AltRateLimiter(verbose=False, watchdog_timeout=5)
    monkeypatch.setattr(lim, "wait", lambda url: 0.0)

    def _boom():
        raise sources.SOURCE_FROZEN("vix100.csv 源端冻结：探针测试")

    res, ok, err = lim.call(_boom, "")
    assert res is None and ok is False
    assert err.startswith("SOURCE_FROZEN")
    assert lim.stats["fail"] == 1 and lim.stats["retries"] == 0  # 非瞬态，不重试


# ============================================================
# REQ-20261207-02：时刻门槛 / 日历 fail-closed / 9 表接线 / T-0 停写
# ============================================================
def test_vix_pre_close_same_day_is_incomplete():
    """T1：同日 14:59:59（北京）+ 完整正文 → 时刻门槛拒绝。"""
    lm = datetime(2026, 12, 4, 6, 59, 59, tzinfo=UTC)  # 北京 14:59:59
    with pytest.raises(sources.SOURCE_INCOMPLETE) as ei:
        sources.evaluate_vix100(
            _headers(lm), _vix_csv(), now=_NOW, allowed_dates={"20261204"}
        )
    assert "早于 15:00" in str(ei.value)


def test_vix_close_boundary_accepts_1500():
    """T2：同日 15:00:00（北京）→ 通过。"""
    lm = datetime(2026, 12, 4, 7, 0, 0, tzinfo=UTC)  # 北京 15:00:00
    df = sources.evaluate_vix100(
        _headers(lm), _vix_csv(), now=_NOW, allowed_dates={"20261204"}
    )
    assert len(df) == 239


def test_vix_previous_day_1500_is_date_branch():
    """T3（05 P2-R2）：前一日 15:00（北京）→ 日期允许集分支拒绝。

    日期不匹配时必须优先返回日期歧义文案，不得落成时刻门槛文案。
    """
    lm = datetime(2026, 12, 3, 7, 0, 0, tzinfo=UTC)  # 北京 2026-12-03 15:00
    with pytest.raises(sources.SOURCE_INCOMPLETE) as ei:
        sources.evaluate_vix100(
            _headers(lm), _vix_csv(), now=_NOW, allowed_dates={"20261204"}
        )
    assert "不等于最近已收盘交易日" in str(ei.value)
    assert "早于 15:00" not in str(ei.value)


def test_vix_pre_open_real_gap_is_incomplete():
    """T5：同日 09:00（北京）+ 完整正文 → 时刻门槛拒绝（本单真实缺口）。"""
    lm = datetime(2026, 12, 4, 1, 0, 0, tzinfo=UTC)  # 北京 09:00
    with pytest.raises(sources.SOURCE_INCOMPLETE) as ei:
        sources.evaluate_vix100(
            _headers(lm), _vix_csv(), now=_NOW, allowed_dates={"20261204"}
        )
    assert "早于 15:00" in str(ei.value)


def test_vix_time_gate_precedes_structure_check():
    """T6：14:59 + 非法正文 → 时刻门槛错误，证明先于结构校验。"""
    lm = datetime(2026, 12, 4, 6, 59, 0, tzinfo=UTC)  # 北京 14:59
    with pytest.raises(sources.SOURCE_INCOMPLETE) as ei:
        sources.evaluate_vix100(
            _headers(lm), b"bad", now=_NOW, allowed_dates={"20261204"}
        )
    assert "早于 15:00" in str(ei.value)
    assert "行数异常" not in str(ei.value)


def test_vix_calendar_unavailable_fail_closed(monkeypatch):
    """T7：日历异常/空 → SOURCE_INCOMPLETE，不得退回 {today}。"""
    import common.calendar as cal

    lm = datetime(2026, 12, 4, 7, 5, tzinfo=UTC)

    def _boom(*args, **kwargs):
        raise RuntimeError("no cal")

    monkeypatch.setattr(cal, "recent_trade_dates", _boom)
    with pytest.raises(sources.SOURCE_INCOMPLETE) as ei:
        sources.evaluate_vix100(_headers(lm), _vix_csv(), now=_NOW)
    assert "交易日历" in str(ei.value)

    monkeypatch.setattr(cal, "recent_trade_dates", lambda *a, **k: [])
    with pytest.raises(sources.SOURCE_INCOMPLETE) as ei2:
        sources.evaluate_vix100(_headers(lm), _vix_csv(), now=_NOW)
    assert "交易日历" in str(ei2.value)


def test_qvix_min_dispatch_covers_nine_tables():
    assert len(sources._QVIX_MIN_FILES) == 9
    for func in sources._QVIX_MIN_FILES:
        assert callable(sources.get_fetcher(func))


class _FakeQvixResp:
    """假响应：只提供 fetch_qvix_min 需要的 headers/content/raise_for_status。"""

    def __init__(self):
        self.headers = {}
        self.content = b""

    def raise_for_status(self):
        pass


@pytest.mark.parametrize("func_name,fname", sorted(sources._QVIX_MIN_FILES.items()))
def test_qvix_min_fetches_exact_source_file(monkeypatch, func_name, fname):
    """9/9 映射：每个 akshare 函数只请求自己的 vix*.csv，且 label 透传正确。"""
    seen = {}

    def _fake_get(url, timeout=None):
        seen["url"] = url
        return _FakeQvixResp()

    def _fake_eval(headers, content, now=None, allowed_dates=None, label="vix100.csv"):
        seen["label"] = label
        return pd.DataFrame({"time": [], "qvix": []})

    monkeypatch.setattr(sources.requests, "get", _fake_get)
    monkeypatch.setattr(sources, "evaluate_vix100", _fake_eval)

    out = sources.fetch_qvix_min(func_name)
    assert isinstance(out, pd.DataFrame)
    assert seen["url"] == f"http://1.optbbs.com/d/csv/d/{fname}"
    assert seen["label"] == fname


@pytest.mark.parametrize("func_name,fname", sorted(sources._QVIX_MIN_FILES.items()))
def test_qvix_min_frozen_branch_per_table(func_name, fname):
    """9 张分时表共用冻结分支：源端 >3 天 → SOURCE_FROZEN，文案以文件名开头。"""
    lm = datetime(2026, 11, 19, 7, 1, 16, tzinfo=UTC)
    with pytest.raises(sources.SOURCE_FROZEN) as ei:
        sources.evaluate_vix100(
            _headers(lm), _vix_csv(), now=_NOW, allowed_dates={"20261204"}, label=fname
        )
    assert str(ei.value).startswith(fname)


def test_run_spec_time_gate_rejects_without_save_or_checkpoint(monkeypatch):
    """P1-R1（02 P0-3/05）：时刻门槛拒绝经 run_spec 链路后不写库、不记断点。

    取数函数走真实 `evaluate_vix100` 的 14:59:59 时刻门槛；
    `save` / `ckpt.mark_done` 用探针替换，命中即证明存在副作用。
    """
    sp = get_spec("qvix_100etf_min")

    def _fetch_at_time_gate():
        lm = datetime(2026, 12, 4, 6, 59, 59, tzinfo=UTC)  # 北京 14:59:59
        return sources.evaluate_vix100(
            _headers(lm), _vix_csv(), now=_NOW, allowed_dates={"20261204"}
        )

    # 只替换本表的覆盖入口；不触网
    monkeypatch.setitem(sources._OVERRIDES, sp.func, _fetch_at_time_gate)
    # 纯快照守卫与本用例无关：放行并固定「当日」
    monkeypatch.setattr(backfill_mod, "is_snapshot_safe_now", lambda *a, **k: (True, "", ""))
    monkeypatch.setattr(backfill_mod, "latest_trade_date", lambda *a, **k: "20261204")

    saved = []
    monkeypatch.setattr(backfill_mod, "save", lambda *a, **k: saved.append((a, k)) or {})

    class _SpyCkpt:
        def __init__(self):
            self.marked = []

        def is_done(self, table, key="__all__"):
            return False

        def mark_done(self, table, key="__all__"):
            self.marked.append((table, key))

    ckpt = _SpyCkpt()
    lim = AltRateLimiter(verbose=False, watchdog_timeout=5)
    monkeypatch.setattr(lim, "wait", lambda url: 0.0)

    res = run_spec(
        sp, lim, ckpt, dry_run=False, force=False, verbose=False, target_date="20261204"
    )

    assert res["ok"] is False
    assert res["errors"] and res["errors"][0].startswith("SOURCE_INCOMPLETE")
    assert res["pending_dates"] == []
    assert res["window_out"] is False
    assert saved == [], "拒绝路径不得调用 save"
    assert ckpt.marked == [], "拒绝路径不得记断点"


# ============================================================
# REQ-20261208-02：9 张 qvix 日频表 HEAD 冻结预检（全离线）
# ============================================================
_FROZEN_LM = datetime(2026, 11, 19, 0, 50, 18, tzinfo=UTC)  # 北京 2026-11-19 08:50


class _FakeHeadResp:
    """假 HEAD 响应：只提供 fetch_qvix_daily 需要的 raise_for_status/headers。"""

    def __init__(self, status_code=200, headers=None):
        self.status_code = status_code
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


def _stub_head(monkeypatch, lm_dt=None, headers=None, exc=None, calls=None):
    """替换 requests.head：记录调用，按参数返回假响应或抛异常。"""

    def _fake_head(url, timeout=None, allow_redirects=True):
        if calls is not None:
            calls.append(url)
        if exc is not None:
            raise exc
        h = headers if headers is not None else _headers(lm_dt)
        return _FakeHeadResp(headers=h)

    monkeypatch.setattr(sources.requests, "head", _fake_head)


@pytest.fixture
def fake_ak(monkeypatch):
    """假 akshare 模块：记录日频函数调用，返回固定 DataFrame（不触网）。"""
    calls = []
    mod = types.SimpleNamespace()

    def _make(name):
        def _fn():
            calls.append(name)
            return pd.DataFrame({"date": ["20261208"], "close": [15.0]})

        return _fn

    for func in sources._QVIX_DAILY_FUNCS:
        setattr(mod, func, _make(func))
    monkeypatch.setitem(sys.modules, "akshare", mod)
    return calls


@pytest.mark.parametrize("func_name", sources._QVIX_DAILY_FUNCS)
def test_qvix_daily_frozen_raises_and_skips_akshare(monkeypatch, fake_ak, func_name):
    """T1：k.csv Last-Modified 冻结（>3 天）→ 9/9 均 SOURCE_FROZEN，akshare 不被调用。"""
    _stub_head(monkeypatch, _FROZEN_LM)
    with pytest.raises(sources.SOURCE_FROZEN) as ei:
        sources.fetch_qvix_daily(func_name)
    msg = str(ei.value)
    assert "k.csv" in msg
    assert "Last-Modified=2026-11-19 08:50（北京时间" in msg
    assert "距今" in msg and "天 > 3 天" in msg
    assert "不写入日频刷新批次" in msg
    assert "见 alt/spec.py known_stale" in msg
    assert fake_ak == [], "冻结分支不得调用 akshare取数"


def test_qvix_daily_fresh_head_passes_akshare_through(monkeypatch, fake_ak):
    """T2：HEAD 新鲜（<3 天）→ 原样返回 akshare 结果，不提示、不改解析。"""
    _stub_head(monkeypatch, datetime.now(UTC) - timedelta(hours=6))
    out = sources.fetch_qvix_daily("index_option_50etf_qvix")
    assert list(out.columns) == ["date", "close"]
    assert fake_ak == ["index_option_50etf_qvix"]
    assert sources.drain_warnings() == []


def test_qvix_daily_missing_last_modified_is_incomplete(monkeypatch, fake_ak):
    """T3a：HEAD 200 但缺 Last-Modified → SOURCE_INCOMPLETE，保守不写库。"""
    _stub_head(monkeypatch, headers={})
    with pytest.raises(sources.SOURCE_INCOMPLETE) as ei:
        sources.fetch_qvix_daily("index_option_50etf_qvix")
    msg = str(ei.value)
    assert "k.csv" in msg and "缺少 Last-Modified" in msg and "保守不写库" in msg
    assert fake_ak == []


def test_qvix_daily_bad_last_modified_is_incomplete(monkeypatch, fake_ak):
    """T3a：HEAD 200 但 Last-Modified 坏头 → SOURCE_INCOMPLETE，保守不写库。"""
    _stub_head(monkeypatch, headers={"Last-Modified": "not-a-http-date"})
    with pytest.raises(sources.SOURCE_INCOMPLETE) as ei:
        sources.fetch_qvix_daily("index_option_50etf_qvix")
    assert "缺少 Last-Modified" in str(ei.value)
    assert fake_ak == []


def test_qvix_daily_head_failure_fail_open_warns_once(monkeypatch, fake_ak):
    """T3b：HEAD 请求异常 → fail-open 返回 akshare 结果；提示一次且不报冻结。"""
    _stub_head(monkeypatch, exc=requests.ConnectionError("boom"))
    out = sources.fetch_qvix_daily("index_option_50etf_qvix")
    assert isinstance(out, pd.DataFrame)
    warns = sources.drain_warnings()
    assert len(warns) == 1
    for token in ("[提示]", "k.csv", "预检不可用", "新鲜度自检"):
        assert token in warns[0]
    # 缓存复用：同进程再调一表，不重复提示
    sources.fetch_qvix_daily("index_option_300etf_qvix")
    assert sources.drain_warnings() == []
    assert len(fake_ak) == 2


def test_qvix_daily_head_called_once_per_process(monkeypatch, fake_ak):
    """T4：9 张依次调用 → HEAD 实际只发 1 次（缓存含成功结果）。"""
    calls = []
    _stub_head(monkeypatch, datetime.now(UTC) - timedelta(days=1), calls=calls)
    for func in sources._QVIX_DAILY_FUNCS:
        sources.fetch_qvix_daily(func)
    assert len(calls) == 1
    assert len(fake_ak) == 9


def test_qvix_daily_bad_status_fail_open(monkeypatch, fake_ak):
    """T3b：HEAD 非 2xx（5xx）→ 预检不可用 → fail-open，按请求失败处理。"""

    def _fake_head(url, timeout=None, allow_redirects=True):
        return _FakeHeadResp(status_code=503)

    monkeypatch.setattr(sources.requests, "head", _fake_head)
    out = sources.fetch_qvix_daily("index_option_50etf_qvix")
    assert isinstance(out, pd.DataFrame)
    assert len(sources.drain_warnings()) == 1
    assert fake_ak == ["index_option_50etf_qvix"]


def test_run_spec_frozen_rejects_without_save_or_checkpoint(monkeypatch, fake_ak):
    """T5：链路级——run_spec 遇 SOURCE_FROZEN 不写库、不记断点、ok=False。"""
    sp = get_spec("qvix_50etf")
    _stub_head(monkeypatch, _FROZEN_LM)

    saved = []
    monkeypatch.setattr(backfill_mod, "save", lambda *a, **k: saved.append((a, k)) or {})

    class _SpyCkpt:
        def __init__(self):
            self.marked = []

        def is_done(self, table, key="__all__"):
            return False

        def mark_done(self, table, key="__all__"):
            self.marked.append((table, key))

    ckpt = _SpyCkpt()
    lim = AltRateLimiter(verbose=False, watchdog_timeout=5)
    monkeypatch.setattr(lim, "wait", lambda url: 0.0)

    res = run_spec(sp, lim, ckpt, dry_run=False, force=False, verbose=False)

    assert res["ok"] is False
    assert res["errors"] and res["errors"][0].startswith("SOURCE_FROZEN")
    assert res["window_out"] is False
    assert saved == [], "冻结路径不得调用 save"
    assert ckpt.marked == [], "冻结路径不得记断点"


def test_qvix_daily_known_stale_freshness(monkeypatch):
    """T7：known_stale 生效 → 新鲜度报「已登记停更」，不再报「陈旧」。"""
    monkeypatch.setattr(up, "table_dir_exists", lambda name: True)
    monkeypatch.setattr(up, "AltCheckpoint", lambda *a, **k: SimpleNamespace(data={}))
    monkeypatch.setattr(up, "_read_all", lambda sp: pd.DataFrame({"date": ["20240101"]}))

    sp = get_spec("qvix_50etf")
    assert "k.csv" in sp.known_stale
    rows = up.freshness_report([sp], verbose=False)
    assert rows[0]["state"] == "已登记停更"
