# -*- coding: utf-8 -*-
"""测试夹具：声明 `index_universe_weights` 的策略（REQ-20261212-01）。

用途：验证 runtime **构造注入**契约——`source=index` 且签名含该形参时注入
逐月 `{YYYYMM: {code: w/Σw}}`；其余来源不注入（收到默认 `None`）。
行为面最小化（空 `on_close`），只记录实际收到的对象供断言。
**不作为策略实现对外提供**（与 `monthly_equal.py` 同属测试域替身）。
"""

from __future__ import annotations

from btf.domain.contracts import CONTRACT_VERSION
from btf.domain.types import TradingDate
from btf.strategy.base import StrategyBase
from btf.strategy.context import StrategyContext


class MonthlyWeighted(StrategyBase):
    """声明并记录 `index_universe` / `index_universe_weights` 两参数。"""

    contract_version = CONTRACT_VERSION

    def __init__(
        self,
        index_universe: dict[str, list[str]] | None = None,
        index_universe_weights: dict[str, dict[str, float]] | None = None,
    ):
        #: 老参（月度成分映射）——用于断言注入面未变
        self._index_universe = index_universe
        #: 新参（逐月权重）——`None` 表示未注入（explicit/all 或签名不符）
        self._received = index_universe_weights

    def on_close(self, ctx: StrategyContext, date: TradingDate) -> None:
        """空实现：本夹具只验证注入，不交易。"""


__all__ = ["MonthlyWeighted"]
