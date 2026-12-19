# -*- coding: utf-8 -*-
"""ExecutionHandler：NextOpen 撮合 + 拒单规则（04 §8.3.3；18 号计划 2.4）。

NextOpen 语义：T-1 收盘决策订单 → T 开盘价撮合（默认撮合窗口）。
拒单 code 检查顺序（04 §8.3.3 + 计划 2.4 + v0.5 VPP + B1-4/B4，顺序即语义，不可重排）：
    ⓪ LIMIT_UNSUPPORTED   限价单未实现：`order_type is LIMIT` 或 `limit_price is not None`
                          → fail-closed 拒单（REQ-20261218-02 B1-4；不撮合、不按开盘价成交）
    ① SUSPENDED           停牌/退市/当日无行情（状态面板或截面缺席）
    ② LIMIT_UP            涨停买入拒：open ≥ limit_up×(1−tol)
    ③ LIMIT_DOWN          跌停卖出拒：open ≤ limit_down×(1+tol)
    ④ LOT_SIZE            买单非整手倍数（卖出允许零股一次性了结，A股规则）
    ⑤ VOLUME_CAP          VPP 撮合量上限 < 一手（v0.5；bar 成交量 × 参与率
                          不足一手 → 完全拒单；够一手 → **部分成交**，剩余
                          量当日取消——bar 级无盘中信息，不排队不追单）
    ⑥ T_PLUS_1            卖出可卖数量不足（available_qty，含 T+0 品种判定）
    ⑦ INSUFFICIENT_CASH   买入现金不足（含费用预估；逐单扣减，卖先买后
                          由 Rebalancer 排序保证——同日卖出回笼资金可供
                          后续买单，顺序处理天然实现）
                          **B4 执行时点缩量（`execution.cash_shrink`，runtime 缺省
                          True）**：现金检查处按**实际成交价（滑点后）+ 实际费用
                          模型**求最大整手可买量 q —— q ≥ lot ⇒ 缩量成交（不拒单，
                          审计 `requested_qty/shrink_applied/shrink_reason/cash_*`）；
                          q < lot ⇒ 拒 INSUFFICIENT_CASH（`reason=
                          "below_lot_after_cash_shrink"`）。`cash_shrink=False`
                          ⇒ 旧行为（现金不足整单拒）。
                          **构造缺省**：`NextOpenHandler(cash_shrink=False)`——不经
                          runtime 的直接构造（黄金集参考计算/确定性回归/单测夹具）
                          保持旧行为逐位零回归；`runtime` 按生效配置
                          `execution.cash_shrink`（缺省 True）显式传入。
涨跌停容差 1e-4（浮点边界；计划 2.4 验收）。

VPP（Volume Participation，v0.5 V5-6；14 号 §24「成交量 × 5% 参与率上限」）：
    volume_participation=None → v0.2 语义（全成或全拒）不变；
    设为 (0,1] → 成交量 = min(委托量, bar.volume × rate)；买入按整手向下
    取整（cap < lot → VOLUME_CAP 拒单），卖出按整数股（零股了结允许）。
    部分成交的「未成交余量」**当日取消**（TIF=day），不跨日排队——假设
    显式披露（报告假设章节消费 handler.vpp_stats）。

铁律 2（引擎四模块不互相 import）：本模块不 import portfolio——
依赖面以 PortfolioView 协议声明（结构化类型，engine 组装时注入）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Protocol

from btf.domain.contracts import CONTRACT_VERSION
from btf.domain.market import LIMIT_PRICE_TOL, Bar, TradingState, valid_limit_price
from btf.domain.orders import (
    Fill,
    Order,
    OrderSide,
    OrderType,
    RejectCode,
    Rejection,
)
from btf.domain.types import AssetClass, Instrument, TradingDate, rule_for
from btf.execution import algos
from btf.execution.cost import CostModel, NoSlippage, SlippageModel, ZeroCostModel

#: 涨跌停判定浮点容差：**单一定义在 `domain.market.LIMIT_PRICE_TOL`**（D11 去重；
#: 原此处同名常量与 domain 各一份，改一处不会同步另一处）。


class PortfolioView(Protocol):
    """撮合所需组合视图（engine 注入 Portfolio；铁律 2 解耦）。"""

    @property
    def cash(self) -> float: ...
    def available_qty(self, symbol: str) -> int: ...
    def apply_fill(self, fill: Fill, *, t_plus: int = 1) -> None: ...


def _default_instrument(symbol: str) -> Instrument:
    """缺省按沪深主板股票（lot 100 / T+1）；正式映射由 engine 注入。"""
    return Instrument(symbol=symbol, asset_class=AssetClass.STOCK, board="main")


class NextOpenHandler:
    """次日开盘价撮合 + 执行算法（bar 级；`execution.algo` 缺省 `next_open`）。

    顺序处理订单（不重排——排序语义归 Rebalancer「卖先买后」）；
    每笔成交即时入账（apply_fill），后续订单的现金/可卖检查因此反映
    同日先前的成交（INSUFFICIENT_CASH 逐单扣减语义）。

    执行算法（REQ-20261218-02 D4 / B5-1；`btf.execution.algos` 纯函数计划）：
      - `next_open`（缺省）：一订单一日至多一 fill，走既有 `_fill` 路径——逐位零回归；
      - `twap`：`_check` 通过后母单按片等时切分（默认 N=4，可配 1–8），每片一笔
        fill（`time_bucket=片标签`），日 bar 级近似价格（各片 `bar.open` 经滑点模型）；
      - `pov`：参与率上限 `rate`（缺省 0.10、硬上限 0.30；与 VPP 取更严 min），
        单日总量 cap = `floor_lot(bar.volume×effective_rate)`；cap 不足一手 →
        `VOLUME_CAP` 拒单（沿用 ⑤）；触发记录 `pov_stats["pov_cap_triggered"]`/
        `["pov_capped_qty"]`。
    切片前逐单 `_check`（涨跌停/停牌/整手/VPP/卖单/T+1/现金语义单一真源）。
    """

    contract_version = CONTRACT_VERSION

    def __init__(
        self,
        cost_model: CostModel | None = None,
        slippage_model: SlippageModel | None = None,
        instruments: Mapping[str, Instrument] | None = None,
        fill_seq_start: int = 0,
        volume_participation: float | None = None,
        cash_shrink: bool = False,
        algo: str = algos.DEFAULT_ALGO,
        algo_params: Mapping[str, object] | None = None,
    ):
        self._cost = cost_model or ZeroCostModel()
        self._slip = slippage_model or NoSlippage()
        self._instruments = dict(instruments or {})
        self._fill_seq = fill_seq_start
        if volume_participation is not None and not 0 < volume_participation <= 1:
            raise ValueError(f"volume_participation 须 ∈ (0,1]，得 {volume_participation!r}")
        self._vpp = volume_participation
        #: **B4-1（REQ-20261218-02）**：执行时点现金缩量开关。
        #: 缺省 False＝旧行为（直接构造的参考计算/确定性夹具零回归）；runtime 按
        #: 配置 `execution.cash_shrink`（缺省 True）显式传入生效值。
        self._cash_shrink = bool(cash_shrink)
        #: **B5-1（D4）**：执行算法（缺省 next_open → 既有路径逐位不变）；参数归一化校验
        #: 失败 → AlgoConfigError（fail-loud；runtime 装配期转 ConfigError）。
        self.algo = str(algo)
        self.algo_params: dict[str, object] = algos.validate_algo(algo, algo_params)
        #: 生效参与率（VPP 与/或 POV 取更严 min；None＝不约束）
        rate: float | None = None
        if self.algo == "pov":
            rate = float(self.algo_params["rate"])  # type: ignore[arg-type]
        if self._vpp is not None:
            rate = self._vpp if rate is None else min(rate, self._vpp)
        self.effective_rate: float | None = rate
        #: VPP 披露统计（报告假设章节消费）：部分成交笔数 / 未成交余量（股）
        self.vpp_stats = {"partial_fills": 0, "unfilled_qty": 0}
        #: POV 上限触发记录（B5-1 契约字段）：触发次数 / 被 cap 削去数量（股）
        self.pov_stats = {"pov_cap_triggered": 0, "pov_capped_qty": 0}
        #: TWAP 末片不足一手合并披露计数（B5-1）
        self.twap_stats = {"tail_merged": 0}

    # ── 协议实现（04 §8.3.3 execute 签名 + 计划 2.4 现金终检扩展）──
    def execute(
        self,
        orders: Sequence[Order],
        date: TradingDate,
        data: Mapping[str, Bar],
        states: Mapping[str, TradingState],
        portfolio: PortfolioView,
    ) -> tuple[list[Fill], list[tuple[Order, Rejection]]]:
        fills: list[Fill] = []
        rejections: list[tuple[Order, Rejection]] = []
        for order in orders:
            rejection = self._check(order, date, data, states, portfolio)
            if rejection is not None:
                rejections.append((order, rejection))
                continue
            for fill in self._order_fills(order, date, data, states, portfolio):
                cash_before = float(portfolio.cash)
                fill = replace(fill, cash_before=cash_before)
                portfolio.apply_fill(fill, t_plus=self._t_plus(order.symbol))
                # B4-3 审计：成交前后现金（apply_fill 前后读取 portfolio.cash）
                fill = replace(fill, cash_after=float(portfolio.cash))
                fills.append(fill)
        return fills, rejections

    # ── 订单 → 成交流（默认 next_open 单笔；twap/pov 多片）──
    def _order_fills(
        self,
        order: Order,
        date: TradingDate,
        data: Mapping[str, Bar],
        states: Mapping[str, TradingState],
        portfolio: PortfolioView,
    ) -> list[Fill]:
        if self.algo == "next_open":
            return [self._fill(order, date, data, states, portfolio)]
        return self._algo_fills(order, date, data, states, portfolio)

    def _algo_fills(
        self,
        order: Order,
        date: TradingDate,
        data: Mapping[str, Bar],
        states: Mapping[str, TradingState],
        portfolio: PortfolioView,
    ) -> list[Fill]:
        """TWAP/POV 切片成交（`_check` 已通过；日 bar 级近似：各片价=bar.open 经滑点）。"""
        bar = data[order.symbol]
        state = states[order.symbol]
        is_buy = order.side is OrderSide.BUY
        lot = self._lot_size(order.symbol)
        slice_lot = lot if is_buy else 1
        # 参与率上限（TWAP 可同时受 VPP 约束；POV 为 min(rate, vpp)）——与 _check 同源
        qty_eff = self._capped_qty(order, bar)
        if qty_eff < order.qty:  # 部分成交：余量当日取消（披露，沿用 vpp_stats）
            self.vpp_stats["partial_fills"] += 1
            self.vpp_stats["unfilled_qty"] += order.qty - qty_eff
        if self.algo == "pov":
            day_cap = algos.pov_day_cap(bar.volume, self.effective_rate or 0.0, lot, is_buy=is_buy)
            if order.qty > day_cap:
                self.pov_stats["pov_cap_triggered"] += 1
                self.pov_stats["pov_capped_qty"] += int(order.qty - qty_eff)
        price = self._slip.apply(order, bar.open, state, bar)
        qty_exec = qty_eff
        shrink_applied = False
        shrink_reason: str | None = None
        if is_buy and self._cash_shrink:
            fee_full = self._fees_for_qty(order.symbol, order.side, qty_eff, price, date)
            if price * qty_eff + fee_full > portfolio.cash + 1e-9:
                qty_exec = self._affordable_lot_qty(
                    order.symbol, date, price, qty_eff, lot, portfolio.cash
                )
                shrink_applied = True
                shrink_reason = "insufficient_cash"
        if self.algo == "twap":
            n_slices = int(self.algo_params["n_slices"])  # type: ignore[arg-type]
            plan, merged = algos.twap_plan(qty_exec, n_slices, slice_lot)
            if merged:
                self.twap_stats["tail_merged"] += 1
        else:  # pov
            pov = algos.pov_plan(
                qty_exec,
                bar.volume,
                self.effective_rate or 0.0,
                slice_lot,
                is_buy=is_buy,
                n_slices=algos.POV_SLICES,
            )
            plan = list(pov["slices"])
        # 缩量审计：requested_qty 取缩量前同切片计划（口径：片请求量）
        pre_plan = plan
        if shrink_applied:
            if self.algo == "twap":
                pre_plan, _ = algos.twap_plan(
                    qty_eff,
                    int(self.algo_params["n_slices"]),
                    slice_lot,  # type: ignore[arg-type]
                )
            else:
                pre_pov = algos.pov_plan(
                    qty_eff,
                    bar.volume,
                    self.effective_rate or 0.0,
                    slice_lot,
                    is_buy=is_buy,
                    n_slices=algos.POV_SLICES,
                )
                pre_plan = list(pre_pov["slices"])
        fills: list[Fill] = []
        for idx, (label, q) in enumerate(plan):
            if q <= 0:
                continue
            slice_order = replace(order, qty=q)
            px = self._slip.apply(slice_order, bar.open, state, bar)
            fee = self._cost.fees(order.symbol, order.side, q, px, date)
            if shrink_applied and len(pre_plan) == len(plan) and idx < len(pre_plan):
                req = int(pre_plan[idx][1])
            elif shrink_applied and len(plan) == 1:
                req = int(qty_eff)
            else:
                req = int(q)
            self._fill_seq += 1
            fills.append(
                Fill(
                    fill_id=f"F{self._fill_seq:08d}",
                    order_id=order.order_id,
                    symbol=order.symbol,
                    side=order.side,
                    qty=int(q),
                    price=px,
                    fee=fee,
                    fill_date=date,
                    fill_timing="open",
                    ref_price=float(bar.open),
                    requested_qty=int(req),
                    shrink_applied=shrink_applied,
                    shrink_reason=shrink_reason,
                    algo=self.algo,
                    venue="N/A",
                    time_bucket=label,
                    active_passive="N/A",
                )
            )
        return fills

    # ── 拒单链（顺序即语义：LIMIT_UNSUPPORTED→SUSPENDED→LIMIT→LOT→VPP→T+1→CASH）──
    def _check(
        self,
        order: Order,
        date: TradingDate,
        data: Mapping[str, Bar],
        states: Mapping[str, TradingState],
        portfolio: PortfolioView,
    ) -> Rejection | None:
        # ⓪ 限价单 fail-closed（B1-4，② 停牌之前；rebalancer 恒 MARKET 零变化）
        if order.order_type is OrderType.LIMIT or order.limit_price is not None:
            return Rejection(
                RejectCode.LIMIT_UNSUPPORTED,
                "限价单未实现：仅支持 MARKET（拒单而非按开盘价成交）",
            )

        bar = data.get(order.symbol)
        state = states.get(order.symbol)

        # ① 停牌/退市/无行情
        if bar is None or state is None or state.is_suspended or state.is_delisted:
            return Rejection(RejectCode.SUSPENDED, "停牌/退市或当日无行情")

        # ②③ 涨跌停（开盘价口径；状态面板缺失/限价非正无效时不误拒——数据缺失≠可成交）
        # D2-NF2：`valid_limit_price` 要求有限且 >0；0/负值不再触发 LIMIT_UP/LIMIT_DOWN 误拒。
        limit_up = state.limit_up_price
        if order.side is OrderSide.BUY and limit_up is not None and valid_limit_price(limit_up):
            if bar.open >= limit_up * (1 - LIMIT_PRICE_TOL):
                return Rejection(RejectCode.LIMIT_UP, "开盘涨停，买入拒单")
        limit_down = state.limit_down_price
        if (
            order.side is OrderSide.SELL
            and limit_down is not None
            and valid_limit_price(limit_down)
        ):
            if bar.open <= limit_down * (1 + LIMIT_PRICE_TOL):
                return Rejection(RejectCode.LIMIT_DOWN, "开盘跌停，卖出拒单")

        # ④ 整手（买入建仓强制；卖出允许零股一次性了结）
        if order.side is OrderSide.BUY:
            lot = self._lot_size(order.symbol)
            if order.qty % lot != 0:
                return Rejection(RejectCode.LOT_SIZE, f"非整手倍数（lot={lot}）")

        # ⑤ 参与率上限（VPP / POV）：cap < 一手（买）→ 完全拒单
        if self.effective_rate is not None:
            cap = self._capped_qty(order, bar)
            if cap <= 0:
                if self.algo == "pov":
                    msg = (
                        f"POV 上限不足一手：vol={bar.volume:.0f}×"
                        f"{self.effective_rate:g}={bar.volume * self.effective_rate:.0f} "
                        f"< lot={self._lot_size(order.symbol)}"
                    )
                else:
                    msg = (
                        f"VPP 上限不足一手：vol={bar.volume:.0f}×"
                        f"{self._vpp:g}={bar.volume * self._vpp:.0f} < lot="  # type: ignore[str-format]
                        f"{self._lot_size(order.symbol)}"
                    )
                return Rejection(RejectCode.VOLUME_CAP, msg)

        # ⑥ T+N 可卖数量
        if order.side is OrderSide.SELL:
            available = portfolio.available_qty(order.symbol)
            if order.qty > available:
                return Rejection(
                    RejectCode.T_PLUS_1,
                    f"可卖不足：需 {order.qty} > 可用 {available}",
                )

        # ⑦ 现金（含费用预估，逐单扣减口径；参与率受限后数量预估；切片算法按片费用求和）
        if order.side is OrderSide.BUY:
            qty = self._capped_qty(order, bar)
            price = self._slip.apply(order, bar.open, state, bar)
            fee_total = self._fees_for_qty(order.symbol, OrderSide.BUY, qty, price, date)
            need = price * qty + fee_total
            if need > portfolio.cash + 1e-9:
                lot = self._lot_size(order.symbol)
                affordable = self._affordable_lot_qty(
                    order.symbol, date, price, qty, lot, portfolio.cash
                )
                if not self._cash_shrink:
                    return Rejection(
                        RejectCode.INSUFFICIENT_CASH,
                        f"现金不足：需 {need:.2f} > 可用 {portfolio.cash:.2f}",
                        reason="cash_shrink_disabled",
                        requested_qty=qty,
                        affordable_qty=affordable,
                        cash_before=float(portfolio.cash),
                    )
                if affordable < lot:
                    one_lot_fee = self._cost.fees(
                        order.symbol, OrderSide.BUY, lot, price, date
                    ).total
                    return Rejection(
                        RejectCode.INSUFFICIENT_CASH,
                        (
                            f"现金不足：缩量后不足一手（可用 {portfolio.cash:.2f} < 1 手需 "
                            f"{price * lot + one_lot_fee:.2f}；原委托 {qty} 股）"
                        ),
                        reason="below_lot_after_cash_shrink",
                        requested_qty=qty,
                        affordable_qty=0,
                        cash_before=float(portfolio.cash),
                    )
        return None

    # ── 切片费用合计（现金检查/缩量用；next_open 即单笔费用逐位一致）──
    def _fees_for_qty(
        self,
        symbol: str,
        side: OrderSide,
        qty: int,
        price: float,
        date: TradingDate,
    ) -> float:
        """该数量在生效算法下的**全部成交费用合计**（元）。"""
        if qty <= 0:
            return 0.0
        if self.algo == "next_open":
            return self._cost.fees(symbol, side, qty, price, date).total
        lot = self._lot_size(symbol) if side is OrderSide.BUY else 1
        if self.algo == "twap":
            alloc, _ = algos.split_qty(qty, int(self.algo_params["n_slices"]), lot)  # type: ignore[arg-type]
        else:  # pov
            alloc, _ = algos.split_qty(qty, algos.POV_SLICES, lot)
        return sum(self._cost.fees(symbol, side, q, price, date).total for q in alloc if q > 0)

    # ── 执行时点缩量：费用后现金可买的最大整手（B4-2）──
    def _affordable_lot_qty(
        self,
        symbol: str,
        date: TradingDate,
        price: float,
        max_qty: int,
        lot: int,
        cash: float,
    ) -> int:
        """最大整手 q ∈ [0, max_qty//lot×lot]，使 `price×q + fees(BUY,q).total ≤ cash + 1e-9`。

        费用含最低佣金且分项四舍五入 → `fees(q)` 单调非降 ⇒ 可行性按手数单调；
        二分求最大可行手数（确定性，无浮点累积误差；现金含 1e-9 安全余量）。
        仅消费 `self._cost.fees` 与实际成交价（滑点后），不依赖随机/墙钟。
        """
        max_lots = int(max(0, max_qty)) // lot
        if max_lots <= 0:
            return 0

        def _ok(lots: int) -> bool:
            qty = lots * lot
            fee_total = self._fees_for_qty(symbol, OrderSide.BUY, qty, price, date)
            return price * qty + fee_total <= cash + 1e-9

        if _ok(max_lots):
            return max_lots * lot
        lo, hi = 0, max_lots
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if _ok(mid):
                lo = mid
            else:
                hi = mid - 1
        return lo * lot

    # ── 参与率受限数量（VPP/POV；None 语义=不约束，next_open 无 VPP 时原样返回）──
    def _capped_qty(self, order: Order, bar: Bar) -> int:
        """委托量 → 参与率受限成交量：min(qty, vol×effective_rate)；买按整手向下取整。"""
        if self.effective_rate is None:
            return order.qty
        cap = int(bar.volume * self.effective_rate)
        if order.side is OrderSide.BUY:
            lot = self._lot_size(order.symbol)
            cap = cap // lot * lot
        return min(order.qty, cap)

    # ── 成交构造 ──
    def _fill(
        self,
        order: Order,
        date: TradingDate,
        data: Mapping[str, Bar],
        states: Mapping[str, TradingState],
        portfolio: PortfolioView | None = None,
    ) -> Fill:
        bar = data[order.symbol]
        state = states[order.symbol]
        qty_eff = self._capped_qty(order, bar)
        if qty_eff < order.qty:  # VPP 部分成交：余量当日取消（披露）
            self.vpp_stats["partial_fills"] += 1
            self.vpp_stats["unfilled_qty"] += order.qty - qty_eff
        price = self._slip.apply(order, bar.open, state, bar)
        qty = qty_eff
        shrink_applied = False
        shrink_reason: str | None = None
        # B4-2：`_check` ⑦ 已判定现金足够缩量成交（≥1 手）或无需缩量；此处按同一
        # 确定性算法求缩量后数量（不重复依赖任何外部状态）。`portfolio is None`
        # ＝旧私有调用形制（历史单测直接构造成交）⇒ 不缩量（兼容）。
        if order.side is OrderSide.BUY and self._cash_shrink and portfolio is not None:
            fee_full = self._fees_for_qty(order.symbol, OrderSide.BUY, qty_eff, price, date)
            if price * qty_eff + fee_full > portfolio.cash + 1e-9:
                qty = self._affordable_lot_qty(
                    order.symbol, date, price, qty_eff, self._lot_size(order.symbol), portfolio.cash
                )
                shrink_applied = True
                shrink_reason = "insufficient_cash"
        fee = self._cost.fees(order.symbol, order.side, qty, price, date)
        self._fill_seq += 1
        return Fill(
            fill_id=f"F{self._fill_seq:08d}",
            order_id=order.order_id,
            symbol=order.symbol,
            side=order.side,
            qty=qty,
            price=price,
            fee=fee,
            fill_date=date,
            fill_timing="open",
            # F9（2026-10-06）：记录**滑点前**基准价（本处理器为 bar.open）——
            # 报告「假设与披露」由此可单列"价内滑点成本"（`Fill.impact_cost`）。
            ref_price=float(bar.open),
            # B4-3 审计字段：requested_qty = VPP 受限后口径（缩量前）
            requested_qty=qty_eff,
            shrink_applied=shrink_applied,
            shrink_reason=shrink_reason,
            # B5-2 TCA 成交维度（无 L2 → venue/active_passive 记 N/A）
            algo=self.algo,
            venue="N/A",
            time_bucket="open",
            active_passive="N/A",
        )

    # ── 品种规则 ──
    def _instrument(self, symbol: str) -> Instrument:
        inst = self._instruments.get(symbol)
        return inst if inst is not None else _default_instrument(symbol)

    def _lot_size(self, symbol: str) -> int:
        return self._instrument(symbol).lot_size

    def _t_plus(self, symbol: str) -> int:
        return rule_for(self._instrument(symbol)).t_plus


__all__ = ["LIMIT_PRICE_TOL", "NextOpenHandler", "PortfolioView"]
