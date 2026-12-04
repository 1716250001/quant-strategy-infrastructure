# -*- coding: utf-8 -*-
"""tests/test_alt_source_overrides.py — REQ-20261204-01 取数覆盖层（全离线）

覆盖（对应 03-路线图 §5 R1–R4）：
  · 分派边界（R3）：仅登记两张表；未登记函数返回 None（回落 akshare）
  · ebs_lg（R1）：peSpreadAverage 存在 / 删除（NaN + 告警一次）/ 近似改名 /
    必需键缺失（可读 ValueError，不得裸 KeyError）；normalize 后行数 > 0
  · qvix_100etf_min（R2）：冻结 → SOURCE_FROZEN；缺 Last-Modified → SOURCE_INCOMPLETE；
    更新分支 → 239 行、9:30–15:00；末行未达 15:00 → SOURCE_INCOMPLETE；
    `#NUM!`/空值清洗不得抛 TypeError
  · 限流包装（R3）：SOURCE_FROZEN 经 AltRateLimiter.call 后错误文案以 SOURCE_FROZEN 开头

全程离线：不触网、不写库、不读真实 parquet。
"""

from datetime import UTC, datetime
from email.utils import format_datetime

import pandas as pd
import pytest

import alt.sources as sources
from alt.io import normalize
from alt.rate import AltRateLimiter
from alt.spec import get as get_spec


@pytest.fixture(autouse=True)
def _reset_warn_once():
    """一次性告警是模块级状态，逐用例复位，避免跨用例污染。"""
    sources._pending_warnings.clear()
    sources._seen_warnings.clear()
    yield
    sources._pending_warnings.clear()
    sources._seen_warnings.clear()


# ============================================================
# R3：分派边界
# ============================================================
def test_dispatch_only_registered_tables():
    assert set(sources._OVERRIDES) == {
        "stock_ebs_lg",
        "index_option_100etf_min_qvix",
    }
    assert sources.get_fetcher("stock_ebs_lg") is sources.fetch_stock_ebs_lg
    assert (
        sources.get_fetcher("index_option_100etf_min_qvix")
        is sources.fetch_index_option_100etf_min_qvix
    )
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
    # 历史日期回填既有值（防 subset="*" 全列判重把历史行当新行重复插入）
    assert df["股债利差均线"].iloc[0] == 0.0615
    assert pd.isna(df["股债利差均线"].iloc[1])

    warns = sources.drain_warnings()
    assert len(warns) == 1 and "peSpreadAverage" in warns[0]
    # 单次运行内只告警一次：再次命中不重复
    sources.parse_legulegu_ebs(_ebs_payload(), history_avg={"20261203": 0.0615})
    assert sources.drain_warnings() == []


def test_ebs_lg_renamed_average_column_mapped():
    """近似改名 → 兼容映射到 股债利差均线，并留一次告警（不得按位置回退）。"""
    df = sources.parse_legulegu_ebs(
        _ebs_payload({"peSpreadAvg": [0.062, 0.063]}), history_avg={}
    )
    assert df["股债利差均线"].tolist() == [0.062, 0.063]
    warns = sources.drain_warnings()
    assert len(warns) == 1 and "peSpreadAvg" in warns[0]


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

