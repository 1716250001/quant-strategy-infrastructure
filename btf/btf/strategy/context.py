# -*- coding: utf-8 -*-
"""StrategyContext：策略与引擎的唯一接口（04 §8.3.2；06 §8.1）。

分层纪律（03 §7.3）：strategy 层不 import engine/portfolio（外层）——
依赖面以 Protocol/Callable 声明，engine 组装时注入实现。

前视封堵（PoC-2 任务 2.5 验收）：history() 的 end 参数超过当前交易日
（now()）立即触发运行时断言——策略无法以任何形式访问未来 bar。
数据访问收敛：bar/history/state 只读视图；组合视图为当日已重估状态
（on_close 时点 = T 收盘后，非盘中前视）。

history 缓存：per-symbol 全区间一次装载（engine 生命周期），后续
history() 调用纯内存切片——B2 月调仓 10 年 50 标的 ≈ 50 次单标的读。

估值访问器（REQ-20261211-01）：`valuation_history()` 读指数 EOD 估值
（`index_dailybasic`；字段白名单 pb/pe_ttm/pe，白名单真源在
`btf/data/valuation.py`，本层不 import data 层）。与 `history` 共用
`_guard_end` 单点守卫；**下界跨 `run.period.start`**（loader 一次性装载
全表历史，本层只按 `end` 截断——回溯窗口属研究口径，不得靠提前
`run.start` 实现）。

指数价格访问器（REQ-20261212-02）：`index_history()` 读指数日线
（`index_daily`；装载器 `btf/data/index_prices.py`）。**下界不对称**：
`history` 下界＝`run.period.start`（engine 的 loader 按区间装配），而
`valuation_history` / `index_history` 下界**跨 `run.start`**（loader 装载
全表历史，本层只按 `end` 截断）；三者共用 `_guard_end`（PIT）与
`_guard_run_end`（R1-1 区间上界）。

基本面 / 估值 / 行业访问器（REQ-20261216-01）：`fundamental_history()`
（`income` / `fina_indicator`；装载器 `btf/data/fundamentals_pit.py`）、
`daily_basic_history()`（`daily_basic`；装载器 `btf/data/daily_basic.py`）、
`industry()`（`index_member_hist` + `index_classify`；装载器
`btf/data/industry.py`）。三者守卫顺序与 `valuation_history` / `index_history`
同构（未注入 loader → `RuntimeError` → `_guard_end` → `_guard_run_end`），
白名单真源在各 loader（strategy 层不 import data 层）。

资金流访问器（REQ-20261217-02）：`moneyflow_history()`（`moneyflow`；装载器
`btf/data/moneyflow.py`），守卫顺序同 `daily_basic_history`；`available_at =
trade_date`（T 日 EOD）。

龙虎榜 / 股东增减持访问器（REQ-20261222-01）：`top_list_history()`（`top_list`；
装载器 `btf/data/top_list.py`；`available_at = trade_date` EOD，按日求和聚合）与
`holder_trade_events()`（`stk_holdertrade`；装载器 `btf/data/stk_holdertrade.py`；
事件多行 + `holder_type`/`in_de` 过滤；PIT `available_at = ann_date + 1 SSE 交易日`），
守卫顺序同 `daily_basic_history`。

两融 / 解禁访问器（REQ-20261223-05 U3）：`margin_history()`（`margin_detail`；
装载器 `btf/data/margin.py`；`available_at = trade_date` EOD，原值无换算，
含 ETF/LOF 原样保留，守卫顺序同 `moneyflow_history`）；`unlock_schedule()`
（外部解禁缓存；装载器 `btf/data/unlock.py`；仅日程 5 字段，**不调用**
`_guard_end`/`_guard_run_end`——全系统唯一显式未来窗口例外：解禁日历按静态
排期提前可知，PIT 披露见模块 docstring / README）。
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

from btf.domain.cache import BoundedDict
from btf.domain.market import Bar, TradingState
from btf.domain.orders import Order
from btf.domain.types import Instrument, TradingDate
from btf.strategy.rebalance import TargetPortfolio


class PortfolioProbe(Protocol):
    """策略可见的组合视图（结构化类型；engine 注入 Portfolio 实例）。"""

    @property
    def cash(self) -> float: ...
    @property
    def positions(self) -> Mapping[str, Any]: ...
    def total_value(self) -> float: ...
    def position(self, symbol: str) -> Any | None: ...


class LazyStates(Mapping[str, TradingState]):
    """延迟物化的当日状态面板（B2 优化，任务 2.8 第二刀）。

    engine 每日构造 ctx 时只捕获 loader（date/标的集合已在构造时点
    固化），首次 state()/迭代访问才调用 feed.trading_states——月调仓
    策略不查状态时，逐日 (ST 区间线性扫描 + TradingState 合成) 全部
    豁免（2430 日量级）。语义等价：物化只依赖固化参数，不依赖访问
    时点的组合状态（on_open 构造后至 on_close 结束持仓不变）。
    """

    __slots__ = ("_built", "_loader")

    def __init__(self, loader: Callable[[], Mapping[str, TradingState]]):
        self._loader = loader
        self._built: Mapping[str, TradingState] | None = None

    def _resolve(self) -> Mapping[str, TradingState]:
        if self._built is None:
            self._built = self._loader()
        return self._built

    def __getitem__(self, key: str) -> TradingState:
        return self._resolve()[key]

    def get(self, key: str, default: TradingState | None = None):
        return self._resolve().get(key, default)

    def __iter__(self):
        return iter(self._resolve())

    def __len__(self) -> int:
        return len(self._resolve())

    def __contains__(self, key: object) -> bool:
        return key in self._resolve()


class StrategyContext:
    """引擎每日重建（data/states/当日日期），history 缓存跨日共享。"""

    def __init__(
        self,
        *,
        now: Callable[[], TradingDate | None],
        portfolio: PortfolioProbe,
        data: Mapping[str, Bar],
        states: Mapping[str, TradingState],
        history_loader: Callable[[str], Sequence[Bar]],
        on_submit_target: Callable[[TargetPortfolio], None],
        on_submit_order: Callable[[Order], None],
        start: TradingDate,
        end: TradingDate,
        universe_loader: Callable[[TradingDate], Sequence[Instrument]] | None = None,
        history_cache: BoundedDict[str, Any] | None = None,
        valuation_loader: Callable[[str, str], tuple[Sequence[TradingDate], Sequence[float | None]]]
        | None = None,
        index_loader: Callable[[str], tuple[Sequence[TradingDate], Sequence[Bar]]] | None = None,
        fundamental_loader: Callable[[str, Sequence[str], str], Sequence[Any]] | None = None,
        daily_basic_loader: Callable[
            [str, str], tuple[Sequence[TradingDate], Sequence[float | None]]
        ]
        | None = None,
        moneyflow_loader: Callable[[str, str], tuple[Sequence[TradingDate], Sequence[float | None]]]
        | None = None,
        industry_loader: Callable[[str, TradingDate], str | None] | None = None,
        top_list_loader: Callable[[str, str], tuple[Sequence[TradingDate], Sequence[float | None]]]
        | None = None,
        holder_trade_loader: Callable[..., Sequence[Any]] | None = None,
        margin_loader: Callable[[str, str], tuple[Sequence[TradingDate], Sequence[float | None]]]
        | None = None,
        unlock_loader: Callable[..., Any] | None = None,
    ):
        """`history_cache`（**19 号 §194 Z 转正**）：引擎注入的**跨 bar 共享**
        LRU（生命周期归引擎，`Engine.run()` 开头重建）；缺省 None ⇒ 本 ctx 自建
        （直接构造 ctx 的测试/第三方调用方语义不变）。

        `valuation_loader`（**REQ-20261211-01**）：`(symbol, field) → (dates,
        values)` 的 run 级只读装载器（`btf/data/valuation.py`）；缺省 None ⇒
        `valuation_history()` **fail-loud**（`RuntimeError`），不静默返回空。

        `index_loader`（**REQ-20261212-02**）：`symbol → (dates, bars)` 的 run 级
        只读装载器（`btf/data/index_prices.py`）；缺省 None ⇒ `index_history()`
        **fail-loud**（`RuntimeError`，文案含 `index_loader`）。

        `fundamental_loader` / `daily_basic_loader` / `industry_loader`
        （**REQ-20261216-01**）：run 级只读装载器（`btf/data/fundamentals_pit.py`
        / `btf/data/daily_basic.py` / `btf/data/industry.py`）；缺省 None ⇒
        对应访问器 **fail-loud**（`RuntimeError`，文案含各 loader 名）。
        `moneyflow_loader`（**REQ-20261217-02**）：run 级只读装载器
        （`btf/data/moneyflow.py`）；缺省 None ⇒ `moneyflow_history()`
        **fail-loud**（`RuntimeError`，文案含 `moneyflow_loader`）。
        `top_list_loader` / `holder_trade_loader`（**REQ-20261222-01**）：run 级只读
        装载器（`btf/data/top_list.py` / `btf/data/stk_holdertrade.py`）；缺省 None ⇒
        对应访问器 **fail-loud**（`RuntimeError`，文案含各 loader 名）。
        `margin_loader` / `unlock_loader`（**REQ-20261223-05 U3**）：run 级只读
        装载器（`btf/data/margin.py` / `btf/data/unlock.py`）；缺省 None ⇒
        `margin_history()` / `unlock_schedule()` **fail-loud**（`RuntimeError`，
        文案含各 loader 名）。`unlock_schedule()` 为显式未来窗口例外（不调
        `_guard_end`/`_guard_run_end`）。"""
        self._now = now
        self._portfolio = portfolio
        self._data = data
        self._states = states
        self._loader = history_loader
        #: 阶段（RC-10）："close"（缺省；当日 bar 已收盘）/ "open"（on_open；
        #: 当日 bar 未完成——`bar()` 拒访、`history(end >= 当日)` 拒）。
        #: 引擎经 `_set_phase()` 在 on_open / on_close 前切换（引擎内部状态，
        #: 不进策略公共 API——白名单守守卫见 `TestCtxApiBoundary`）。
        self._phase: str = "close"
        # PF-9/P2-5：原无界 dict → LRU 有界（策略可见标的上限远小于 8k）
        # **19 号 §194（Z 转正）**：`history_cache` 由引擎注入共享实例 ⇒ 缓存
        # **跨 bar 生效**（原每 bar 重建 ctx，缓存从未命中，39,083 次全穿透）；
        # 条目存 `(bars, dates)`，`history` 用 `bisect_right` 定位（O(log n)）。
        #     生命周期归引擎（`Engine.run()` 开头重建），策略侧不得假设其存活期。
        self._cache: BoundedDict[str, Any] = (
            history_cache
            if history_cache is not None
            else BoundedDict(maxsize=8_000, name="ctx.history")
        )
        self._submit_target = on_submit_target
        self._submit_order = on_submit_order
        self.start = start
        self.end = end
        self._universe_loader = universe_loader
        self._valuation_loader = valuation_loader
        self._index_loader = index_loader
        self._fundamental_loader = fundamental_loader
        self._daily_basic_loader = daily_basic_loader
        self._moneyflow_loader = moneyflow_loader
        self._industry_loader = industry_loader
        self._top_list_loader = top_list_loader
        self._holder_trade_loader = holder_trade_loader
        self._margin_loader = margin_loader
        self._unlock_loader = unlock_loader

    # ── 数据访问（只读，前视封堵）──
    def universe(self) -> Sequence[Instrument]:
        """当日可交易宇宙（静态身份，04 §8.3.2；ST/停牌标记走 state()）。"""
        if self._universe_loader is None:
            raise RuntimeError("本引擎装配未注入 universe_loader（DataFeed.universe 不可用）")
        current = self._now()
        if current is None:
            raise RuntimeError("宇宙查询早于首个交易日（now=None）")
        return self._universe_loader(current)

    def bar(self, symbol: str) -> Bar | None:
        """当日 bar（停牌缺席 → None）。

        **RC-10（2026-10-05）**：`on_open` 阶段**拒访**——T 日 bar 尚未收盘
        （close/high/low 未产生，步骤⑤才重估），而 `data` 是**整日**截面，
        直接暴露等于给"盘中前视"留通道。合规替代：状态面板 `ctx.state()`
        （停牌/涨跌停/ST 已知）、`ctx.portfolio`（持仓/现金）；读价请在
        `on_close`（默认决策点）或 `history(end < 当日)`。
        """
        if self._phase == "open":
            raise RuntimeError(
                f"前视封堵（on_open 阶段）：不得读当日 bar（symbol={symbol}）"
                f"——close/high/low 在收盘重估（步骤⑤）后才产生；"
                f"读状态请用 ctx.state()，读史请用 history(end < 当日)（RC-10）"
            )
        return self._data.get(symbol)

    def _guard_end(self, end: TradingDate, *, api: str = "history") -> None:
        """PIT 单点守卫（`history` / `valuation_history` **共用**；RC-10 口径）。

        - `end > current`：任何阶段拒（未来数据）；
        - `end == current` ∧ **on_open 阶段**：拒（当日 bar/估值尚未收盘）；
          `on_close` 阶段 `end == current` **合法**（收盘价/EOD 估值已产生）；
        - `current is None`（init 期空数据 ctx）：不拦。

        文案保持既有 `history` 口径**逐字不变**（`api` 只替换方法名）；
        估值同为 EOD 数据（与收盘同源），故沿用「当日 bar 未收盘」的表述。
        """
        current = self._now()
        if current is None:
            return
        if end > current:
            raise RuntimeError(f"前视封堵：{api} end={end} 超过当前交易日 {current}")
        if end == current and self._phase == "open":
            raise RuntimeError(
                f"前视封堵（on_open 阶段）：{api} end={end} 命中当日——"
                f"当日 bar 未收盘（close 在其后产生）；"
                f"请改用 end < {current}（RC-10）"
            )

    def _guard_run_end(self, end: TradingDate, *, api: str) -> None:
        """R1-1 区间上界守卫（`valuation_history` / `index_history` **共用**）。

        `init(ctx)` 阶段 `now=None`（`_guard_end` 放行），而两个 loader 均装载
        **全部**年份（无 `run.end` 物理上界），若不拦，策略可在 init 读到回测
        终点之后的真实未来数据。故上界独立于相位：`end > run.end` 一律拒
        （`end == run.end` 合法——区间内预计算）。

        文案模板保留子串「超过回测区间终点」，`api` 只替换方法名
        （`valuation_history` 文案逐字不变，抽取零回归）。
        """
        if end > self.end:
            raise RuntimeError(f"前视封堵：{api} end={end} 超过回测区间终点 {self.end}")

    def history(
        self, symbol: str, end: TradingDate, fields: Sequence[str] | None = None, n_bars: int = 1
    ) -> list[Bar]:
        """截至 end（含）的最近 n_bars 个 bar（升序）。

        前视封堵（**RC-10，2026-10-05**——原实现只拦 `end > current`）：
          - `end > current`：任何阶段拒（未来数据）；
          - `end == current` ∧ **on_open 阶段**：拒——当日 bar 未收盘
            （close 属未来信息）；`on_close` 阶段 `end == current` **合法**
            （收盘价已产生；既有契约与用例 `test_history_within_current_ok`）。
        fields 预留（列裁剪优化，PoC 全字段返回）。
        守卫与 `valuation_history` 共用 `_guard_end`（单点，防两处漂移）。
        """
        self._guard_end(end)
        bars = self._cache.get(symbol)
        if bars is None:
            bars = self._loader(symbol)
            # 缓存 (bars, dates)（19 号 §194：bisect 恒开）
            bars = (bars, [b.date for b in bars])
            self._cache[symbol] = bars
        bars, dates = bars
        if n_bars <= 0:
            return []
        hi = bisect_right(dates, end)  # 首个 > end 的位置 = 满足数量
        return list(bars[max(0, hi - n_bars) : hi])

    def valuation_history(
        self, symbol: str, end: TradingDate, n_bars: int, field: str = "pb"
    ) -> list[tuple[TradingDate, float | None]]:
        """截至 end（含）的最近 n_bars 个指数估值点（升序 `list[(date, value)]`）。

        数据源 `index_dailybasic`（REQ-20261211-01；装载器 `btf/data/valuation.py`）：

        - **PIT**：`end > now` 任何阶段拒；`on_open` 且 `end == now` 拒；
          `on_close` 且 `end == now` **允许**（EOD 数据，与 `history` 同规则，
          共用 `_guard_end`）；**不建模发布时滞**（OBS-20261212-17）。
        - **区间上界（R1-1）**：`end > run.end` 一律拒（**含 `init(ctx)` 期
          `now=None`**——loader 装载全部年份，无 `run.end` 物理上界，守卫留
          ctx 单点）；`end == run.end` 合法（区间内预计算）。
        - **下界跨 `run.period.start`**：装载器一次读全表可用年份（表覆盖起点
          20040102），本方法只按 `end` 截断——回溯窗口（W=2500 / lookback 2500）
          属研究口径，**不得**靠提前 `run.start` 实现。
        - **缺失**：该 symbol 无行 → `[]`；某行值缺失 → 该点值为 `None`
          （**保留行位**，不填 0/前值、不剔除 0/负值——有效样本规则由策略按
          预注册口径处理）。
        - `n_bars <= 0` → `[]`；`field` 白名单（`pb / pe_ttm / pe`）由装载器
          校验（strategy 层不 import data 层，白名单只此一处真源），非白名单
          ⇒ `ValueError`；未注入 `valuation_loader` ⇒ `RuntimeError`（不返回
          `[]` 冒充「无数据」）。
        """
        if self._valuation_loader is None:
            raise RuntimeError("本引擎装配未注入 valuation_loader（index_dailybasic 估值不可用）")
        self._guard_end(end, api="valuation_history")
        self._guard_run_end(end, api="valuation_history")
        if n_bars <= 0:
            return []
        dates, values = self._valuation_loader(symbol, field)
        hi = bisect_right(dates, end)  # 首个 > end 的位置
        lo = max(0, hi - n_bars)
        return list(zip(dates[lo:hi], values[lo:hi], strict=True))

    def index_history(self, symbol: str, end: TradingDate, n_bars: int) -> list[Bar]:
        """截至 end（含）的最近 n_bars 个指数日线（升序）；与 `history` 的差异＝**下界跨
        `run.period.start`**（装载器装载全表历史，本方法只按 `end` 截断；`history`
        的下界锁 `run.start`）。数据源 `index_daily`（REQ-20261212-02；装载器
        `btf/data/index_prices.py`）：

        - **守卫顺序**：未注入 loader ⇒ `RuntimeError`（文案含 `index_loader`，
          不返回 `[]`）→ `_guard_end`（`end > now` 任何阶段拒；`on_open` 且
          `end == now` 拒；`on_close` 且 `end == now` 可读）→ `_guard_run_end`
          （R1-1：`end > run.end` 一律拒，含 `init(ctx)` 期 `now=None`；
          `end == run.end` 合法）→ `n_bars <= 0` ⇒ `[]`（**不触 loader**）。
        - **价格视图**：**名义价**，不参与 `price_view`（指数无复权语义）；
          `volume` 单位**股**、`amount` 单位**元**（经 `tables_meta` 换算）。
        - **缺失**：该 symbol 无行 → `[]`；坏行（OHLC/pre_close 空值）由装载器
          剔除，**不填 0、不前向填充、不保留行位**。
        - **非指数代码** ⇒ `ValueError`（由装载器经 `daily_table_of` 判定，
          strategy 层不 import data 层）。
        """
        if self._index_loader is None:
            raise RuntimeError("本引擎装配未注入 index_loader（index_daily 指数日线不可用）")
        self._guard_end(end, api="index_history")
        self._guard_run_end(end, api="index_history")
        if n_bars <= 0:
            return []
        dates, bars = self._index_loader(symbol)
        hi = bisect_right(dates, end)  # 首个 > end 的位置
        lo = max(0, hi - n_bars)
        return list(bars[lo:hi])

    def fundamental_history(
        self, symbol: str, end: TradingDate, n_bars: int, fields: Sequence[str]
    ) -> list[tuple[TradingDate, dict[str, float | None]]]:
        """截至 end 可见（available_at <= end）的最近 n_bars 个财务报告期（升序）。

        返回 `[(end_date, {field: value|None}), ...]`；缺失值 `None` 保留行位。
        守卫顺序：未注入 loader → `RuntimeError`（文案含 `fundamental_loader`）→
        `_guard_end`（end > now 拒；on_open 且 end==now 拒；on_close 且 end==now 可）
        → `_guard_run_end`（end > run.end 一律拒，含 init 期 now=None；end==run.end
        可）→ n_bars<=0 → `[]`（不触 loader）→ `loader(symbol, fields,
        end.to_ymd())`（字段白名单/非法值 `ValueError` 在 loader 校验）。
        fields 必填非空（白名单真源 `btf/data/fundamentals_pit.py::FUNDAMENTAL_FIELDS`）。
        """
        if self._fundamental_loader is None:
            raise RuntimeError("本引擎装配未注入 fundamental_loader（财务 PIT 历史不可用）")
        self._guard_end(end, api="fundamental_history")
        self._guard_run_end(end, api="fundamental_history")
        if n_bars <= 0:
            return []
        points = self._fundamental_loader(symbol, fields, end.to_ymd())
        recent = list(points)[-n_bars:]
        return [(p.end_date, dict(p.values)) for p in recent]

    def daily_basic_history(
        self, symbol: str, end: TradingDate, n_bars: int, field: str = "pe_ttm"
    ) -> list[tuple[TradingDate, float | None]]:
        """截至 end 的最近 n_bars 个交易日 daily_basic 点（升序）。

        `available_at = trade_date`（T 日 EOD，on_close 可读 / on_open 当日拒）。
        守卫顺序同 `valuation_history`（未注入 loader → `RuntimeError` 文案含
        `daily_basic_loader` → `_guard_end` → `_guard_run_end` → n_bars<=0 → `[]`
        → `loader(symbol, field)` → `bisect_right(dates, end)` 取末 n_bars）。
        无该 symbol 行 → `[]`；行内缺值 → `(date, None)` 保留行位；0/负值不剔除；
        field 白名单 `DAILY_BASIC_FIELDS`（pe_ttm/pb/total_mv/turnover_rate/turnover_rate_f/dv_ttm），
        非白名单 `ValueError`。
        """
        if self._daily_basic_loader is None:
            raise RuntimeError("本引擎装配未注入 daily_basic_loader（daily_basic 估值不可用）")
        self._guard_end(end, api="daily_basic_history")
        self._guard_run_end(end, api="daily_basic_history")
        if n_bars <= 0:
            return []
        dates, values = self._daily_basic_loader(symbol, field)
        hi = bisect_right(dates, end)
        lo = max(0, hi - n_bars)
        return list(zip(dates[lo:hi], values[lo:hi], strict=True))

    def moneyflow_history(
        self, symbol: str, end: TradingDate, n_bars: int, field: str = "net_mf_amount"
    ) -> list[tuple[TradingDate, float | None]]:
        """截至 end 的最近 n_bars 个交易日 moneyflow 点（升序）。

        `available_at = trade_date`（T 日 EOD，on_close 可读 / on_open 当日拒）。
        守卫顺序同 `daily_basic_history`（未注入 loader → `RuntimeError` 文案含
        `moneyflow_loader` → `_guard_end` → `_guard_run_end` → n_bars<=0 → `[]`
        → `loader(symbol, field)` → `bisect_right(dates, end)` 取末 n_bars）。
        无该 symbol 行 → `[]`；行内缺值 → `(date, None)` 保留行位；0/负值不剔除；
        field 白名单 `MONEYFLOW_FIELDS`（18 数值列），非白名单 `ValueError`；
        单位由 loader 按 `tables_meta.MONEYFLOW.conversions` 换算（vol→股、
        amount→元）。
        """
        if self._moneyflow_loader is None:
            raise RuntimeError("本引擎装配未注入 moneyflow_loader（moneyflow 资金流不可用）")
        self._guard_end(end, api="moneyflow_history")
        self._guard_run_end(end, api="moneyflow_history")
        if n_bars <= 0:
            return []
        dates, values = self._moneyflow_loader(symbol, field)
        hi = bisect_right(dates, end)
        lo = max(0, hi - n_bars)
        return list(zip(dates[lo:hi], values[lo:hi], strict=True))

    def margin_history(
        self, symbol: str, end: TradingDate, n_bars: int, field: str = "rqye"
    ) -> list[tuple[TradingDate, float | None]]:
        """截至 end 的最近 n_bars 个交易日两融明细点（升序）。

        数据源 `margin_detail`（REQ-20261223-05 U3-E；装载器 `btf/data/margin.py`）。
        `available_at = trade_date`（T 日 EOD，on_close 可读 / on_open 当日拒）。
        守卫顺序同 `moneyflow_history`（未注入 loader → `RuntimeError` 文案含
        `margin_loader` → `_guard_end` → `_guard_run_end` → n_bars<=0 → `[]`
        → `loader(symbol, field)` → `bisect_right(dates, end)` 取末 n_bars）。
        无该 symbol 行 → `[]`；行内缺值 → `(date, None)` 保留行位；0/负值不剔除；
        field 白名单 `MARGIN_FIELDS`（8 数值列：rzye/rqye/rzmre/rqyl/rzche/
        rqchl/rqmcl/rzrqye），非白名单 `ValueError`；**原值无换算**（元/股），
        含 ETF/LOF 原样保留。
        """
        if self._margin_loader is None:
            raise RuntimeError("本引擎装配未注入 margin_loader（margin_detail 两融明细不可用）")
        self._guard_end(end, api="margin_history")
        self._guard_run_end(end, api="margin_history")
        if n_bars <= 0:
            return []
        dates, values = self._margin_loader(symbol, field)
        hi = bisect_right(dates, end)
        lo = max(0, hi - n_bars)
        return list(zip(dates[lo:hi], values[lo:hi], strict=True))

    def unlock_schedule(
        self, symbol: str, end: TradingDate, horizon_trading_days: int = 60
    ) -> list[tuple[TradingDate, dict[str, Any]]]:
        """未来窗口解禁日程：`(end, 第 horizon 个 SSE 开市日]` 内事件（升序）。

        数据源：外部解禁缓存（REQ-20261223-05 U3-C；装载器 `btf/data/unlock.py`）。
        返回 `[(unlock_date, {"release_shares", "actual_unlock_shares",
        "release_ratio_float_mv", "limit_share_type"}), ...]`（仅日程 5 字段；
        事后 4 字段永不输出；缺值 `None` 保留事件）。

        **显式未来窗口例外（PIT 披露）**：无公告日；解禁日历按静态排期提前
        可知，**本方法不调用 `_guard_end` / `_guard_run_end`**——`on_open` /
        `on_close` 两阶段均可见未来日程，`end > run.end` 亦不拒；是唯一
        「未来窗口可见」例外，**不是 as-of 历史序列**。缓存右删失截至
        2025-12-31。守卫顺序：未注入 loader → `RuntimeError`（文案含
        `unlock_loader`）→ 参数校验（symbol 非空、horizon 为 int 非 bool 且
        1..120）→ `end.to_ymd()` → `loader.window(...)`。
        """
        if self._unlock_loader is None:
            raise RuntimeError("本引擎装配未注入 unlock_loader（unlock_schedule 解禁日程不可用）")
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("unlock_schedule: symbol 必须是非空字符串（如 '000001.SZ'）")
        if (
            isinstance(horizon_trading_days, bool)
            or not isinstance(horizon_trading_days, int)
            or not 1 <= horizon_trading_days <= 120
        ):
            raise ValueError(
                f"unlock_schedule: horizon_trading_days 须为 1..120 的整数，"
                f"得 {horizon_trading_days!r}"
            )
        events = self._unlock_loader.window(symbol.strip(), end.to_ymd(), horizon_trading_days)
        return [
            (
                ev.unlock_date,
                {
                    "release_shares": ev.release_shares,
                    "actual_unlock_shares": ev.actual_unlock_shares,
                    "release_ratio_float_mv": ev.release_ratio_float_mv,
                    "limit_share_type": ev.limit_share_type,
                },
            )
            for ev in events
        ]

    def industry(self, symbol: str, end: TradingDate) -> str | None:
        """截至 end 的申万 L1 行业名（None=无分类/未覆盖/退市）。

        数据源 `index_member_hist(L1)` + `index_classify`。守卫顺序：未注入
        loader → `RuntimeError`（文案含 `industry_loader`）→ `_guard_end` →
        `_guard_run_end` → `loader(symbol, end)`。区间
        `in_date <= end < out_date`（end==out_date 已退出）；重叠消歧规则见
        `btf/data/industry.py`（日期版本 + 确定性；非静默）。
        """
        if self._industry_loader is None:
            raise RuntimeError("本引擎装配未注入 industry_loader（申万行业不可用）")
        self._guard_end(end, api="industry")
        self._guard_run_end(end, api="industry")
        return self._industry_loader(symbol, end)

    def top_list_history(
        self, symbol: str, end: TradingDate, n_bars: int, field: str = "net_amount"
    ) -> list[tuple[TradingDate, float | None]]:
        """截至 end（含）的最近 n_bars 条龙虎榜**上榜日聚合记录**（升序）。

        数据源 `top_list`（REQ-20261222-01 W2；装载器 `btf/data/top_list.py`）。
        `available_at = trade_date`（T 日 EOD，on_close 可读 / on_open 当日拒）。
        守卫顺序同 `daily_basic_history`（未注入 loader → `RuntimeError` 文案含
        `top_list_loader` → `_guard_end` → `_guard_run_end` → n_bars<=0 → `[]`
        → `loader(symbol, field)` → `bisect_right(dates, end)` 取末 n_bars）。
        返回上榜日聚合记录（非连续交易日；同 `(ts_code, trade_date)` 多 `reason`
        多行按可加量求和聚合，全 null 组 → `(date, None)` 保留行位）；无上榜
        `[]`；field 白名单 `TOP_LIST_FIELDS`（net_amount/l_buy/l_sell/l_amount/
        amount），非白名单 `ValueError`。
        """
        if self._top_list_loader is None:
            raise RuntimeError("本引擎装配未注入 top_list_loader（top_list 龙虎榜不可用）")
        self._guard_end(end, api="top_list_history")
        self._guard_run_end(end, api="top_list_history")
        if n_bars <= 0:
            return []
        dates, values = self._top_list_loader(symbol, field)
        hi = bisect_right(dates, end)
        lo = max(0, hi - n_bars)
        return list(zip(dates[lo:hi], values[lo:hi], strict=True))

    def holder_trade_events(
        self,
        symbol: str,
        end: TradingDate,
        n_bars: int,
        *,
        holder_type: str | None = None,
        in_de: str | None = None,
    ) -> list[tuple[TradingDate, dict[str, Any]]]:
        """截至 end 可见（`available_at <= end`）的最近 n_bars 条股东增减持事件（升序）。

        数据源 `stk_holdertrade`（REQ-20261222-01 W3；装载器
        `btf/data/stk_holdertrade.py`）。事件多行（同 `(ts_code, ann_date)` 可多行，
        不聚合不去重）；`holder_type` ∈ {C,G,P} / `in_de` ∈ {IN,DE} 可选过滤
        （None=不过滤）。**PIT `available_at = ann_date + 1 SSE 交易日`**（公告日
        当日不可见、下一 SSE 开市日可见；与研究口径 `ann_date <= T` 差 1 交易日）。
        守卫顺序同 `daily_basic_history`（未注入 loader → `RuntimeError` 文案含
        `holder_trade_loader` → `_guard_end` → `_guard_run_end` → n_bars<=0 → `[]`
        → `loader(symbol, holder_type=..., in_de=...)` → 过滤 `available_at <= end`
        → 取末 n_bars 条）。返回 `[(ann_date, {field: value|None}), ...]`；n_bars
        = 事件条数（非交易日数）；无可见事件 `[]`；原始值不内置 fallback，缺值
        `None` 保留行位。
        """
        if self._holder_trade_loader is None:
            raise RuntimeError(
                "本引擎装配未注入 holder_trade_loader（stk_holdertrade 股东增减持不可用）"
            )
        self._guard_end(end, api="holder_trade_events")
        self._guard_run_end(end, api="holder_trade_events")
        if n_bars <= 0:
            return []
        events = self._holder_trade_loader(symbol, holder_type=holder_type, in_de=in_de)
        end_ymd = end.to_ymd()
        visible = [e for e in events if e.available_at <= end_ymd]
        recent = visible[-n_bars:]
        return [
            (
                e.ann_date,
                {
                    "available_at": e.available_at,
                    "holder_name": e.holder_name,
                    "holder_type": e.holder_type,
                    "in_de": e.in_de,
                    "change_vol": e.change_vol,
                    "change_ratio": e.change_ratio,
                    "after_share": e.after_share,
                    "after_ratio": e.after_ratio,
                    "avg_price": e.avg_price,
                    "total_share": e.total_share,
                },
            )
            for e in recent
        ]

    def state(self, symbol: str) -> TradingState | None:
        """当日状态面板行（停牌/涨跌停/ST）。"""
        return self._states.get(symbol)

    # ── 组合视图（当日重估后状态）──
    @property
    def portfolio(self) -> PortfolioProbe:
        return self._portfolio

    @property
    def current_date(self) -> TradingDate | None:
        return self._now()

    # ── 阶段（RC-10：前视封堵的相位开关；引擎内部——**不进策略公共 API**）──
    def _set_phase(self, phase: str) -> None:
        """引擎专用（`engine/loop.py` 在 on_open/on_close 前调用）。

        **刻意私有**：`StrategyContext` 公共成员受白名单守卫
        （`tests/integration/test_rebalance_g7.py::TestCtxApiBoundary`）——
        策略不需要感知相位（`bar()`/`history()` 的拒访即信号），
        公开它属无必要的 API 扩面。
        """
        if phase not in ("open", "close"):
            raise ValueError(f"phase 须为 open|close，得 {phase!r}")
        self._phase = phase

    # ── 决策提交 ──
    def submit_target(self, target: TargetPortfolio) -> None:
        """提交目标组合（⑦ Rebalancer 转订单；每 on_close 至多一次生效）。"""
        self._submit_target(target)

    def submit_order(self, order: Order) -> None:
        """显式订单（order_id 由引擎赋号；细粒度路径）。"""
        self._submit_order(order)


__all__ = ["LazyStates", "PortfolioProbe", "StrategyContext"]
