# -*- coding: utf-8 -*-
"""risk_model 冻结常量（REQ-20261219-01 D1/B3-A；禁止散落魔数）。

原型来源映射（只读参考，位于 `数据\\研究缓存\\_build\\`）：
  - LOOKBACK/K_PCA/W_MAX/IND_DEV/STYLE_DEV/TURNOVER_MAX/LEVERAGE_MAX/WINSOR_P/END_DATE
    ← `s3_risk_wrapup.py` L45-L56；
  - TOL_SHARE/MAX_ITER/MU_FLOOR/MU_GROWTH ← `s3_opt_budget.py` L46-L49、L148-L174；
  - QP_MAX_ITER/QP_TOL/QP_RHO/QP_ALPHA/QP_REG ← `s3_qp.py` L17-L63、
    `s3_opt_budget.py` L130-L136/L158-L165；
  - 降级/放松阶梯参数 ← 03 路线图 §4.4（写死）。
"""

from __future__ import annotations

# ── 原型固定参数（不得改动） ─────────────────────────────
LOOKBACK = 252
K_PCA = 5
W_MAX = 0.05
IND_DEV = 0.01
STYLE_DEV = 0.10
TURNOVER_MAX = 0.20
LEVERAGE_MAX = 1.0
WINSOR_P = 0.01
END_DATE = "20261130"

# ── 风险预算可行判定与惩罚迭代（原型 s3_opt_budget.py） ─────
TOL_SHARE = 5e-4
MAX_ITER = 15
MU_FLOOR = 0.25
MU_GROWTH = 2.0
LEGACY_HAIRCUT = 0.8

# ── QP 默认参数（原型 s3_qp.py / 调用参数） ───────────────
QP_RHO = 1.0
QP_ALPHA = 1.6
QP_REG = 1e-10
QP_MAX_ITER = 2000
QP_TOL = 1e-5
QP_DEFAULT_MAX_ITER = 4000
QP_DEFAULT_TOL = 1e-7

# ── 首期因子域：仅 PC1-PC5 + residual ───────────────────
FACTOR_KEYS = ("PC1", "PC2", "PC3", "PC4", "PC5", "residual")

# ── 放松阶梯（默认关闭，固定顺序 R1→R2→R3） ───────────────
CAP_RELAX_STEP = 0.05
CAP_RELAX_MAX = 0.95
TURNOVER_RELAX_ABS = 0.30
W_MAX_RELAX_ABS = 0.06

# ── solver_status 枚举 ─────────────────────────────────
SOLVER_CONVERGED = "converged"
SOLVER_MAX_ITER = "max_iter"
SOLVER_QP_FAILED = "qp_failed"
SOLVER_STATUSES = (SOLVER_CONVERGED, SOLVER_MAX_ITER, SOLVER_QP_FAILED)

# ── weights_source 枚举 ────────────────────────────────
WEIGHTS_LEGACY_BASELINE = "legacy_baseline"
WEIGHTS_RISK_BUDGET = "risk_budget"
WEIGHTS_RISK_BUDGET_RELAXED = "risk_budget_relaxed"
WEIGHTS_LEGACY_HAIRCUT_FALLBACK = "legacy_haircut_fallback"
WEIGHTS_PROTOTYPE_LAST_ITERATE = "prototype_last_iterate"
WEIGHTS_SOURCES = (
    WEIGHTS_LEGACY_BASELINE,
    WEIGHTS_RISK_BUDGET,
    WEIGHTS_RISK_BUDGET_RELAXED,
    WEIGHTS_LEGACY_HAIRCUT_FALLBACK,
    WEIGHTS_PROTOTYPE_LAST_ITERATE,
)

# ── 不可行处理策略（prototype_keep 仅 parity 工程复算档） ────
FALLBACK_LEGACY_HAIRCUT = "legacy_haircut"
FALLBACK_PROTOTYPE_KEEP = "prototype_keep"
ALLOWED_FALLBACK_POLICIES = (FALLBACK_LEGACY_HAIRCUT, FALLBACK_PROTOTYPE_KEEP)

# ── 告警 ──────────────────────────────────────────────
ALERT_CODE_INFEASIBLE = "RISK_BUDGET_INFEASIBLE"
ALERT_SEVERITY_P0 = "P0"
ALERT_SEVERITY_P1 = "P1"

# ── 配置契约常量 ───────────────────────────────────────
RISK_BUDGET_SCHEMA_VERSION = "risk_budget.v1"
DEFAULT_CONFIG_FILENAME = "risk_budget.v1.json"
DEFAULT_SCHEMA_FILENAME = "risk_budget.v1.schema.json"
DEGRADATION_POLICY_LEGACY_HAIRCUT = "legacy_haircut"
DEGRADATION_HAIRCUT = 0.8
APPROVER_PENDING_MARK = "待确认"

# ── 默认路径（只读入口；CLI/库参数可覆盖） ─────────────────
DEFAULT_MARKET_ROOT = r"D:\全量数据\market_data"
DEFAULT_S3_DIR = r"D:\量化策略\数据\研究缓存\s3_risk_model"
DEFAULT_WEIGHTS_CSV = DEFAULT_S3_DIR + r"\s3_weights.csv"
DEFAULT_REFERENCE_JSON = DEFAULT_S3_DIR + r"\s3_opt_budget.json"
DEFAULT_OUT_DIR = DEFAULT_S3_DIR + r"\b3_v1"

# ── D2/B3-B：δ 参数化与 C3 预注册常量（§5.1/§5.2；只新增，不改 D1 常量） ──
ALLOWED_DELTAS = (0.0, 0.25, 0.5)
DEFAULT_DELTA = 0.0
C3_SEED = 20261217
C3_WINDOW = 252
C3_B_OFFICIAL = 100
C3_B_SINGLE_MONTH = 150
C3_B_CROSS_MONTH = 100
C3_OFFICIAL_BOOT_DATE = "20261130"
C3_SINGLE_MONTH_BOOT_DATE = "20261030"
C3_TARGET_OOS = (
    "2019-12-31",
    "2020-12-31",
    "2021-12-31",
    "2022-12-30",
    "2023-12-29",
    "2024-12-31",
    "2025-12-31",
)
C3_ANCHOR = "2026-10-30"
C3_FORWARD = "2026-11-30"
C3_PASS_RATE_THRESHOLD = 5
C3_OFFICIAL_MAX_VIOLATION = 1e-4
C3_METHODS = (("M0", 0.0), ("M3", 0.25), ("M4", 0.5))
C3_OFFICIAL_REFERENCE_FILE = "s3_wrapup_metrics.json"
C3_SINGLE_MONTH_REFERENCE_FILE = "s3_c3_stability.json"
C3_CROSS_MONTH_REFERENCE_FILE = "s3_c3_review.json"
C3_WRAPUP_METRICS_JSON = DEFAULT_S3_DIR + r"\s3_wrapup_metrics.json"
C3_WRAPUP_METRICS_SHA256 = "fbb0f2b7bcdecb9116bc2438b15f1c956df9da39e710539104e0169cadf536c5"
C3_SINGLE_MONTH_JSON = DEFAULT_S3_DIR + r"\s3_c3_stability.json"
C3_CROSS_MONTH_JSON = DEFAULT_S3_DIR + r"\s3_c3_review.json"
C3_SCHEMA_OFFICIAL = "b3b.c3.official.v1"
C3_SCHEMA_SINGLE_MONTH = "b3b.c3.single_month.v1"
C3_SCHEMA_CROSS_MONTH = "b3b.c3.cross_month.v1"
C3_DISCLOSURE = (
    "时间外推为未参与 δ 选择的历史月份，不是未来样本 OOS（2027+ 待未来数据）；"
    "仅评价权重稳定性，未评价收益/回撤/成本。",
    "M4（δ=0.50）仅通过预注册的跨月稳定判据（时间外推 7/7 PASS），"
    "不改官方 C3 判定、不替换 gmv_con、不作为上线依据。",
    "官方 C3 严格判据未改、官方判定仍 FAIL（1/99 资产 ratio≥1，max=1.063）；"
    "S3 五道上线检查仍 3/5、S3 整体未验收；s3_wrapup_metrics.json 只读未改。",
)

# ── D2/B3-B：报告 §5.6 固定披露句（逐字，缺一不可） ─────────
REPORT_FIXED_DISCLOSURES = (
    "官方 C3 严格判据未改、官方判定仍 FAIL（1/99 资产 ratio≥1，max=1.063）；"
    "S3 五道上线检查仍 3/5、S3 整体未验收；`s3_wrapup_metrics.json` 只读未改。",
    "M4（δ=0.50）仅通过预注册的跨月『稳定判据』（时间外推 7/7 PASS），"
    "不改官方 C3 判定、不替换 `gmv_con`、不作为上线依据。",
    "时间外推为未参与 δ 选择的历史月份，不是未来样本 OOS（2027+ 待未来数据）；"
    "仅评价权重稳定性，未评价收益/回撤/成本。",
    "风险预算不可行月的默认降级为回退 legacy gmv_con + 0.8 haircut；"
    "haircut 只缩放 L、不改变因子份额，因此不是对预算超限的修复，仅回到旧行为并告警/审计；"
    "`relaxation` 默认关闭，开启须显式 opt-in + 已确认审批。",
    "cap85/cap80 为研究原型复算（毛收益，未计成本/停牌/涨跌停；非可上线业绩）；"
    "成本代理为线性代理 `avg_turnover_one_side×2×12×13.47bp`，非真实回测/非业绩；"
    "管道旧默认 L/净值对比为 demo 量级、非 S3 OOS 策略净值。",
    "B3 为通用风险模型口径修复与能力建设，当前无活跃策略消费者；"
    "不重开小盘多头转化（2026-12-20 FAIL 停止清单）；"
    "不改 S2 N=10、S4 冻结、S5/S6；不写生产库/旧 run/`experiments.jsonl`/`known_gaps.json`。",
)
