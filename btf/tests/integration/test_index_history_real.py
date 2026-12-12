# -*- coding: utf-8 -*-
"""L4：指数价格访问器真数据计数指纹（REQ-20261212-02；T22–T24）。

只读主库 `index_daily`（不写盘、不做任何数据修补）；缺年文件 ⇒ skip。
计数口径＝坏行剔除后的**有效 bar**（`open/high/low/close/pre_close` 五字段
全非空）：`000300.SH` 有效首日 **20050104**（2002–2004 共 721 行缺 OHLC/
pre_close 被剔除，属数据侧事实 OBS-20261212-24）。

T22/T23 是预注册 MOM 臂可表达性的**机器判据**：`window=2500 +
mom_lookback=250 + 1 = 2751` 根，首个满窗决策日＝**20160503**。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from btf.config.paths import MARKET_DATA_DIR
from btf.data.index_prices import IndexPriceLoader
from btf.domain.types import TradingDate
from btf.strategy.context import StrategyContext

pytestmark = [pytest.mark.l4]

ROOT = Path(MARKET_DATA_DIR)
INDEX_DAILY = ROOT / "index_daily"
#: 主库不可用（缺年文件）⇒ 该文件整体 skip（镜像既有 l4 skipif 范式）
requires_mainlib = pytest.mark.skipif(
    not all((INDEX_DAILY / f"{year}.parquet").is_file() for year in (2015, 2016)),
    reason=f"index_daily 年文件不可用：{INDEX_DAILY}",
)

SYMBOL = "000300.SH"
WINDOW = 2_500
MOM_LOOKBACK = 250
N_BARS = WINDOW + MOM_LOOKBACK + 1  # 2751（PbLadder._mom_pct 的取数口径）
RUN_START = "20150722"
RUN_END = "20251231"


def _ctx(now_ymd: str) -> StrategyContext:
    """决策日 now=now_ymd 的 on_close 相位 ctx（run 区间＝预注册原配置）。"""
    now = TradingDate.from_ymd(now_ymd)
    return StrategyContext(
        now=lambda: now,
        portfolio=None,
        data={},
        states={},
        history_loader=lambda s: [],
        on_submit_target=lambda t: None,
        on_submit_order=lambda o: None,
        start=TradingDate.from_ymd(RUN_START),
        end=TradingDate.from_ymd(RUN_END),
        index_loader=IndexPriceLoader(),
    )


@requires_mainlib
def test_t22_hs300_window_at_run_start():
    """T22：`000300.SH` @2015-07-22、`n_bars=2751` ⇒ 2,562 根，首 20050104 / 末 20150722。"""
    ctx = _ctx("20150722")
    out = ctx.index_history(SYMBOL, TradingDate.from_ymd("20150722"), N_BARS)
    assert len(out) == 2_562
    assert out[0].date.to_ymd() == "20050104"
    assert out[-1].date.to_ymd() == "20150722"


@requires_mainlib
def test_t23_first_full_window_20160503():
    """T23：@2016-04-29 ⇒ 2,750 根（不满窗）；@2016-05-03 ⇒ 2,751 根（首个满窗日）。"""
    ctx = _ctx("20160429")
    out = ctx.index_history(SYMBOL, TradingDate.from_ymd("20160429"), N_BARS)
    assert len(out) == 2_750

    ctx = _ctx("20160503")
    out = ctx.index_history(SYMBOL, TradingDate.from_ymd("20160503"), N_BARS)
    assert len(out) == 2_751
    assert out[0].date.to_ymd() == "20050104"


@requires_mainlib
def test_t24_mom_percentile_expressible():
    """T24：T23 窗口按 `PbLadder._mom_pct` 口径复算 past250 收益分位 ⇒ 非 None、∈[0,100]。"""
    ctx = _ctx("20160503")
    bars = ctx.index_history(SYMBOL, TradingDate.from_ymd("20160503"), N_BARS)
    close = [bar.close for bar in bars]
    assert len(close) == N_BARS
    rets: list[float | None] = []
    for i in range(MOM_LOOKBACK, len(close)):
        base = close[i - MOM_LOOKBACK]
        rets.append(close[i] / base - 1.0 if base > 0 else None)
    valid = [r for r in rets if r is not None]
    cur = rets[-1]
    assert cur is not None and len(valid) >= 0.9 * WINDOW
    pct = sum(1 for r in valid if r <= cur) / len(valid) * 100.0
    assert 0.0 <= pct <= 100.0
