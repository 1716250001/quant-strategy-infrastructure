# -*- coding: utf-8 -*-
"""回测口径默认值单源（REQ-20261218-02 D1 / B1-1）。

为什么独立成模块：`analytics.metrics`（指标计算）与 `experiment.manifest`
（manifest 生效字段回填）**同层互禁**（import-linter：analytics | experiment
同层），默认值若各写一份字面量即形成漂移风险；`btf.config` 与 `btf.domain`
同归最内层，是两者唯一允许共享的下层。数值与既有实现逐位一致（零回归）。
"""

from __future__ import annotations

#: 年化交易日数（A 股；`analysis.annualization_factor` 缺省值）
DEFAULT_ANNUALIZATION = 252
#: 无风险利率（年化；`analysis.risk_free_rate` 缺省值，Sharpe 几何日化）
DEFAULT_RISK_FREE_RATE = 0.0
#: 退市持仓残值口径（`run.delisted_settlement` 缺省值；carry=末次收盘价携带）
DEFAULT_DELISTED_SETTLEMENT = "carry"

__all__ = [
    "DEFAULT_ANNUALIZATION",
    "DEFAULT_DELISTED_SETTLEMENT",
    "DEFAULT_RISK_FREE_RATE",
]
