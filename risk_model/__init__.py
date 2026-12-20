# -*- coding: utf-8 -*-
"""risk_model — REQ-20261219-01 S3 风险模型独立子包（D1/B3-A + D2/B3-B）。

独立可导入子包（`代码/risk_model/`；`python -m risk_model` 入口）：
  - 只依赖根仓既有 stdlib + numpy/pandas/scipy/pyarrow；不 import btf/jsonschema/
    根仓其它包；不进 btf 核心（依赖预算 8/8 不变）。
  - import 无副作用：不读盘/不写盘/不读环境变量/不读墙钟。
  - D1 交付 B3-A：`risk_budget.v1` 配置/schema/加载器、逐因子方差惩罚迭代优化器、
    可行判定/确定性降级/放松阶梯/审计、固定参数 parity/degrade 套件。
  - D2 交付 B3-B：δ 额外对角收缩参数化、三套 C3 权重稳定性重算（official /
    single-month / cross-month）、确定性验收报告渲染。
"""

from __future__ import annotations

from .audit import build_alert, build_summary, check_feasible, sort_alerts
from .c3 import (
    ratio_stats,
    run_c3_cross_month,
    run_c3_official,
    run_c3_single_month,
    stable_pass_verdict,
)
from .config import (
    RelaxationConfig,
    RiskBudgetConfig,
    RiskBudgetConfigError,
    RiskBudgetDisabledError,
    RiskBudgetProfile,
    load_risk_budget,
)
from .data import (
    MarketData,
    build_market_data,
    load_gmv_con_weights,
    load_industry,
    load_market,
    load_mv,
    load_universe,
    month_ends,
    pool_symbols,
)
from .estimators import DeltaValueError, apply_delta_shrink
from .metrics import metrics_from_returns
from .report import ReportInputError, render_report
from .risk_budget import RiskBudgetSolverError, run_b3a_suite, run_variant

__version__ = "0.1.0"

__all__ = [
    "DeltaValueError",
    "MarketData",
    "RelaxationConfig",
    "ReportInputError",
    "RiskBudgetConfig",
    "RiskBudgetConfigError",
    "RiskBudgetDisabledError",
    "RiskBudgetProfile",
    "RiskBudgetSolverError",
    "__version__",
    "apply_delta_shrink",
    "build_alert",
    "build_market_data",
    "build_summary",
    "check_feasible",
    "load_gmv_con_weights",
    "load_industry",
    "load_market",
    "load_mv",
    "load_risk_budget",
    "load_universe",
    "metrics_from_returns",
    "month_ends",
    "pool_symbols",
    "ratio_stats",
    "render_report",
    "run_b3a_suite",
    "run_c3_cross_month",
    "run_c3_official",
    "run_c3_single_month",
    "run_variant",
    "sort_alerts",
    "stable_pass_verdict",
]
