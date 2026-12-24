# -*- coding: utf-8 -*-
"""回测 30 条上线自检（**REQ-20261217-01**）：纯计算模块（零文件 IO）。

分层纪律（铁律 5 / New 10）：
    本模块位于 `btf.analytics`，**只 import 标准库 + `btf.analytics.inference`**；
    不 import `experiment`/`data`/`app`/`cli`/`viz`，不读文件、不写文件、无全局状态。
    文件读取与编排归 `btf.app.services::run_selfcheck`；台账写归 `btf.experiment.ledger`。

输入（`evaluate(payload)` 的 plain dict 契约；由 app 层组装）：
    run_id / as_of
    manifest            manifest.json 原样 dict（取 config_effective / metrics_digest / config_hash）
    metrics             metrics.json 的 metrics dict（数值可为 NaN/None）
    snapshots/fills/trades/events   jsonl 原始行 dict 列表
    n                   `experiment.ledger.compute_n` 的返回值
    ledger              {"error": str | None}（台账读取错误；None=可读/不存在）
    junit               [{"classname","name","status": "passed"|"failed"|"skipped"}]
    junit_errors        [str]（junit XML 解析错误；非空 ⇒ errors）
    evidence            {文件名: {"ok": bool, "data": dict | None, "error": str}}
    signoffs            [{"file": 文件名, "ok": bool, "data": dict | None, "error": str}]
    sources             {相对路径: 源码文本}（lint 扫描根 + 策略模块源码）
    scan                {"scanned_files": int, "strategy_source_missing": bool}
    whitelist           {"source": str, "ok": bool, "data": dict | None, "error": str}
    evidence_files      [相对路径]（evidence 目录下存在且非空的文件，用于签字 evidence_path 校验）
    evidence_root       evidence 目录根（可选；用于签字 evidence_path resolve 后的越界判定）

输出：`selfcheck_report.json` 的结构 dict（`selfcheck.v1`，§3.9）。同输入 ⇒ 同输出
（不读墙钟/环境；JSON 由调用方 `sort_keys=True` 落盘）。
"""

from __future__ import annotations

import ast
import math
import re
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from btf.analytics import inference

__all__ = [
    "DECISIONS",
    "GROUPS",
    "SELFCHECK_ITEMS",
    "SELFCHECK_SCHEMA_VERSION",
    "SIGNOFF_ROLES",
    "VALID_MODES",
    "VALID_STATUSES",
    "WHITELIST_SCHEMA_VERSION",
    "evaluate",
    "exit_code",
    "format_summary",
    "lint_sources",
    "parse_as_of",
    "summary_counts",
]

SELFCHECK_SCHEMA_VERSION = "selfcheck.v1"
WHITELIST_SCHEMA_VERSION = "selfcheck_whitelist.v1"
VALID_STATUSES = ("PASS", "FAIL", "WAIVED", "NOT_APPLICABLE")
VALID_MODES = ("T", "L", "R", "S", "N/A")
SIGNOFF_ROLES = ("risk", "compliance", "operations", "strategy_owner")
DECISIONS = ("PASS", "WAIVED", "NOT_APPLICABLE")
GROUPS = (
    ("syntax", 1, 5),
    ("logic_data", 6, 15),
    ("inference", 16, 25),
    ("reality", 26, 30),
)
_GROUP_OF: dict[int, str] = {}
for _g, _lo, _hi in GROUPS:
    for _i in range(_lo, _hi + 1):
        _GROUP_OF[_i] = _g

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DEFAULT_ANNUALIZATION = 252.0
_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_ALLOWED_EVIDENCE_SCHEMAS: dict[str, str] = {
    "nested_cv.json": "nested_cv.v1",
    "fill_policy.json": "fill_policy.v1",
    "coverage_report.json": "coverage.v1",
    "na_5_margin.json": "na_margin.v1",
    "na_8_rating_esg.json": "na_rating_esg.v1",
    "na_15_identifier.json": "na_identifier.v1",
    "capacity_curve.json": "reality.capacity.v1",
    "tca_calibration.json": "reality.tca.v1",
    "exit_policy.json": "reality.exit.v1",
    "paper_live.json": "reality.paper_live.v1",
    "dsr_limitations.json": "reality.dsr.v1",
}

# ─────────────────────────────────────────────────────────────
# 30 条机读矩阵（单一真源；T1 机验）
# ─────────────────────────────────────────────────────────────
SELFCHECK_ITEMS: list[dict[str, Any]] = [
    {
        "id": 1,
        "group": "syntax",
        "title": "随机事件流 reference 对拍",
        "modes": ["R", "T"],
        "owner": "engine",
        "threshold": "seeded 随机事件流经 golden_refcalc 独立循环 vs 引擎：PnL 误差 <0.01% NAV 且无 panic",
        "evidence": ["junit:test_selfcheck_reference", "junit:test_golden_refcalc"],
        "required_tests": [
            "tests.unit.test_selfcheck_reference::test_random_event_stream_matches_reference",
            "tests.unit.test_golden_refcalc::test_no_btf_import",
        ],
        "required_signoff_roles": [],
        "required_decision": None,
        "evidence_files": [],
    },
    {
        "id": 2,
        "group": "syntax",
        "title": "交易规则事件触发（T+1/停牌/涨跌停/ST）",
        "modes": ["T"],
        "owner": "engine",
        "threshold": "规则测试全过；新股/次新无独立执行规则（仅 universe 过滤+quality CC-2 披露）",
        "evidence": [
            "junit:test_execution_handler",
            "junit:test_r172_suspension",
            "junit:test_state",
            "junit:test_selfcheck_rules",
        ],
        "required_tests": [
            "tests.unit.test_execution_handler::test_t_plus_1",
            "tests.integration.test_r172_suspension::test_full_day_suspension_still_suspended",
            "tests.integration.test_state::test_suspended_day_true",
            "tests.unit.test_selfcheck_rules::test_new_stock_disclosure",
        ],
        "required_signoff_roles": [],
        "required_decision": None,
        "evidence_files": [],
    },
    {
        "id": 3,
        "group": "syntax",
        "title": "价格水平口径（未复权价格决策）",
        "modes": ["L", "R", "T"],
        "owner": "strategy",
        "threshold": "price_view=nominal 且 ADJ_PRICE_FIELD 未豁免命中=0；adjusted 须 risk WAIVED",
        "evidence": [
            "junit:test_price_view_r62",
            "lint:ADJ_PRICE_FIELD",
            "manifest:run.price_view",
        ],
        "required_tests": [
            "tests.unit.test_price_view_r62::test_e3_accounting_bitwise_identical_between_views",
        ],
        "required_signoff_roles": ["risk"],
        "required_decision": "WAIVED",
        "evidence_files": [],
    },
    {
        "id": 4,
        "group": "syntax",
        "title": "成本分项与滑点敏感性",
        "modes": ["R", "S", "T"],
        "owner": "cost",
        "threshold": "cost_model 非 zero；分项级仅 flat_rate 可分别置零；价差未建模/跨夜现金账户 N/A；risk WAIVED",
        "evidence": [
            "junit:test_cost_tiered",
            "junit:test_cost_model_params_rc05",
            "junit:test_slippage_rc12",
            "junit:test_selfcheck_cost",
        ],
        "required_tests": [
            "tests.unit.test_cost_tiered::test_on_20230828_sell_half",
            "tests.integration.test_cost_model_params_rc05::test_flat_rate_variant",
            "tests.unit.test_slippage_rc12::test_buy_price_formula",
            "tests.unit.test_selfcheck_cost::test_cost_model_sensitivity_direction",
        ],
        "required_signoff_roles": ["risk"],
        "required_decision": "WAIVED",
        "evidence_files": [],
    },
    {
        "id": 5,
        "group": "syntax",
        "title": "保证金/维持保证金/强平",
        "modes": ["N/A", "S"],
        "owner": "risk",
        "threshold": "现金账户：无融资/杠杆/保证金/强平（账户类型声明+书面理由+risk/strategy_owner 签字）",
        "evidence": ["na_5_margin.json", "signoff:risk,strategy_owner"],
        "required_tests": [],
        "required_signoff_roles": ["risk", "strategy_owner"],
        "required_decision": "NOT_APPLICABLE",
        "evidence_files": ["na_5_margin.json"],
    },
    {
        "id": 6,
        "group": "logic_data",
        "title": "PIT 接入与 knowledge_time 映射",
        "modes": ["R", "T"],
        "owner": "data",
        "threshold": "root test_financial_pit/test_pit_conformance + btf loader/ctx 全过；披露 available_at≡knowledge_time",
        "evidence": [
            "junit:test_financial_pit",
            "junit:test_pit_conformance",
            "junit:test_ctx_fundamentals",
            "junit:test_fundamental_loader",
        ],
        "required_tests": [
            "tests.test_financial_pit::test_u2_real_cross_year_boundary",
            "tests.test_pit_conformance::test_cf3_fundamental_loader_matches_common_reader",
            "tests.unit.test_ctx_fundamentals::test_not_injected_fail_loud",
            "tests.unit.test_fundamental_loader::test_available_at_cross_weekend",
        ],
        "required_signoff_roles": [],
        "required_decision": None,
        "evidence_files": [],
    },
    {
        "id": 7,
        "group": "logic_data",
        "title": "披露日≠报告期末（ann_date+1 交易日）",
        "modes": ["T"],
        "owner": "data",
        "threshold": "ann_date+1 交易日四界点（CF3）与 PIT 访问器测试全过",
        "evidence": ["junit:test_financial_pit", "junit:test_pit_conformance"],
        "required_tests": [
            "tests.test_financial_pit::test_u2_real_cross_year_boundary",
            "tests.test_pit_conformance::test_cf3_fundamental_loader_matches_common_reader",
        ],
        "required_signoff_roles": [],
        "required_decision": None,
        "evidence_files": [],
    },
    {
        "id": 8,
        "group": "logic_data",
        "title": "行业/指数分类 PIT；评级/ESG 未接入",
        "modes": ["R", "S", "T"],
        "owner": "data",
        "threshold": "行业/指数 PIT 测试全过 + na_8_rating_esg.json 合法 + risk/strategy_owner WAIVED",
        "evidence": [
            "junit:test_industry_pit",
            "junit:test_pit_conformance",
            "junit:test_industry_loader",
            "junit:test_ctx_industry",
            "na_8_rating_esg.json",
        ],
        "required_tests": [
            "tests.test_industry_pit::test_ind1_args_validation",
            "tests.test_pit_conformance::test_cf6_industry_loader_matches_reader",
            "tests.unit.test_industry_loader::test_constants_match",
            "tests.unit.test_ctx_industry::test_not_injected_fail_loud",
        ],
        "required_signoff_roles": ["risk", "strategy_owner"],
        "required_decision": "WAIVED",
        "evidence_files": ["na_8_rating_esg.json"],
    },
    {
        "id": 9,
        "group": "logic_data",
        "title": "特征统计不得全样本",
        "modes": ["L"],
        "owner": "strategy",
        "threshold": "FULL_SAMPLE_STAT/SCALER_FIT/WINSORIZE_FULL 未豁免命中=0 且 scanned_files>0",
        "evidence": ["lint:FULL_SAMPLE_STAT", "lint:SCALER_FIT", "lint:WINSORIZE_FULL"],
        "required_tests": [],
        "required_signoff_roles": [],
        "required_decision": None,
        "evidence_files": [],
    },
    {
        "id": 10,
        "group": "logic_data",
        "title": "横截面按日标准化；expanding 显式 min_periods",
        "modes": ["L", "T"],
        "owner": "strategy",
        "threshold": "ROLLING_NO_MIN_PERIODS 未豁免命中=0 且 min_periods 夹具测试全过",
        "evidence": ["lint:ROLLING_NO_MIN_PERIODS", "junit:test_selfcheck_lint"],
        "required_tests": [
            "tests.unit.test_selfcheck_lint::test_cross_section_standardization_and_expanding_min_periods",
        ],
        "required_signoff_roles": [],
        "required_decision": None,
        "evidence_files": [],
    },
    {
        "id": 11,
        "group": "logic_data",
        "title": "双时间戳 schema（decision<execution）",
        "modes": ["R", "T"],
        "owner": "engine",
        "threshold": "RC-10 双时间戳断言测试过 + events.payload.order.created_at < fills.fill_date（按 order_id）",
        "evidence": ["junit:test_engine_loop", "run:events.created_at<fills.fill_date"],
        "required_tests": [
            "tests.integration.test_engine_loop::test_double_timestamp_assertion_fails_closed",
        ],
        "required_signoff_roles": [],
        "required_decision": None,
        "evidence_files": [],
    },
    {
        "id": 12,
        "group": "logic_data",
        "title": "标签/特征/信号时间对齐（无 off-by-one）",
        "modes": ["T"],
        "owner": "strategy",
        "threshold": "next_open/history 截止测试 + 策略级 off-by-one 夹具测试全过",
        "evidence": ["junit:test_engine_loop", "junit:test_selfcheck_rules"],
        "required_tests": [
            "tests.integration.test_engine_loop::test_lookahead_block",
            "tests.integration.test_engine_loop::test_history_within_current_ok",
            "tests.unit.test_selfcheck_rules::test_strategy_off_by_one_fixture",
        ],
        "required_signoff_roles": [],
        "required_decision": None,
        "evidence_files": [],
    },
    {
        "id": 13,
        "group": "logic_data",
        "title": "缺失值填充策略与范围披露",
        "modes": ["L", "R", "S"],
        "owner": "strategy",
        "threshold": "BFILL_FFILL 未豁免命中=0 + fill_policy.json（covers_future_observations=false）+ strategy_owner 签字",
        "evidence": ["lint:BFILL_FFILL", "fill_policy.json", "signoff:strategy_owner"],
        "required_tests": [],
        "required_signoff_roles": ["strategy_owner"],
        "required_decision": None,
        "evidence_files": ["fill_policy.json"],
    },
    {
        "id": 14,
        "group": "logic_data",
        "title": "退市/合并/摘牌覆盖率对账",
        "modes": ["R", "T"],
        "owner": "data",
        "threshold": "退市披露测试过 + coverage_report.json（run_id 一致、reconciled=true、n_delisted_missing=0）",
        "evidence": ["junit:test_rc11a_delist_disclosure", "coverage_report.json"],
        "required_tests": [
            "tests.integration.test_rc11a_delist_disclosure::test_stock_codes_classified_and_noted",
            "tests.unit.test_selfcheck_coverage::test_coverage_report_valid_passes",
        ],
        "required_signoff_roles": [],
        "required_decision": None,
        "evidence_files": ["coverage_report.json"],
    },
    {
        "id": 15,
        "group": "logic_data",
        "title": "CUSIP/ISIN 换码跟踪",
        "modes": ["N/A", "S"],
        "owner": "risk",
        "threshold": "无 CUSIP/ISIN 映射（ts_code 主键）+ na_15_identifier.json + risk/strategy_owner NOT_APPLICABLE",
        "evidence": ["na_15_identifier.json", "signoff:risk,strategy_owner"],
        "required_tests": [],
        "required_signoff_roles": ["risk", "strategy_owner"],
        "required_decision": "NOT_APPLICABLE",
        "evidence_files": ["na_15_identifier.json"],
    },
    {
        "id": 16,
        "group": "inference",
        "title": "中央实验台账与 N 记录",
        "modes": ["R", "T"],
        "owner": "experiment",
        "threshold": "台账可读且本策略有 counted_in_N 记录（available=true）",
        "evidence": ["ledger:experiments.jsonl", "junit:test_ledger"],
        "required_tests": ["tests.unit.test_ledger::test_compute_n_narrow_broad_and_used"],
        "required_signoff_roles": [],
        "required_decision": None,
        "evidence_files": [],
    },
    {
        "id": 17,
        "group": "inference",
        "title": "狭义 N / 广义 N 与保守取值",
        "modes": ["R", "T"],
        "owner": "experiment",
        "threshold": "narrow/broad/used 输出完整且 used == max(narrow, broad) 且 available",
        "evidence": ["ledger:experiments.jsonl", "junit:test_selfcheck_inference"],
        "required_tests": [
            "tests.unit.test_selfcheck_inference::test_n_used_is_max_of_narrow_and_broad",
        ],
        "required_signoff_roles": [],
        "required_decision": None,
        "evidence_files": [],
    },
    {
        "id": 18,
        "group": "inference",
        "title": "PSR(0)≥0.95 且 DSR(N)≥0.95",
        "modes": ["R", "S", "T"],
        "owner": "risk",
        "threshold": "PSR(0)>=0.95 且 DSR(N_used)>=0.95（否则 risk WAIVED，不达标数值如实披露）",
        "evidence": [
            "run:snapshots.daily_return",
            "ledger:experiments.jsonl",
            "junit:test_selfcheck_inference",
        ],
        "required_tests": [
            "tests.unit.test_selfcheck_inference::test_psr_dsr_thresholds_and_waiver_boundaries",
        ],
        "required_signoff_roles": ["risk"],
        "required_decision": "WAIVED",
        "evidence_files": [],
    },
    {
        "id": 19,
        "group": "inference",
        "title": "单次 IS Sharpe vs zero-skill 上界",
        "modes": ["R", "S", "T"],
        "owner": "analytics",
        "threshold": "sr_period > E[max SR | N_used, T]（否则 risk WAIVED）",
        "evidence": ["run:snapshots.daily_return", "junit:test_selfcheck_inference"],
        "required_tests": [
            "tests.unit.test_selfcheck_inference::test_zero_skill_bound_positive_and_negative",
        ],
        "required_signoff_roles": ["risk"],
        "required_decision": "WAIVED",
        "evidence_files": [],
    },
    {
        "id": 20,
        "group": "inference",
        "title": "IS-OOS Sharpe 差与辅助指标一致",
        "modes": ["R", "S", "T"],
        "owner": "analytics",
        "threshold": "|IS-OOS|<1.0 且 win_rate/盈亏比/最大回撤量级一致（否则 risk WAIVED；缺 WF 证据 FAIL）",
        "evidence": ["walkforward_report.json", "junit:test_selfcheck_inference"],
        "required_tests": [
            "tests.unit.test_selfcheck_inference::test_is_oos_missing_evidence_and_helpers",
        ],
        "required_signoff_roles": ["risk"],
        "required_decision": "WAIVED",
        "evidence_files": ["walkforward_report.json"],
    },
    {
        "id": 21,
        "group": "inference",
        "title": "参数 ±10% 扰动与覆盖",
        "modes": ["R", "S", "T"],
        "owner": "analytics",
        "threshold": "δ=0.1、sensitive=false 且全数值参数覆盖（否则 risk WAIVED，不得冒充全参数通过）",
        "evidence": ["optimize_report.json", "junit:test_selfcheck_inference"],
        "required_tests": [
            "tests.unit.test_selfcheck_inference::test_perturbation_states_and_coverage",
        ],
        "required_signoff_roles": ["risk"],
        "required_decision": "WAIVED",
        "evidence_files": ["optimize_report.json"],
    },
    {
        "id": 22,
        "group": "inference",
        "title": "月度前 5 正贡献占比 ≤50%",
        "modes": ["R", "S", "T"],
        "owner": "analytics",
        "threshold": "top5 正贡献月之和 / 总收益 <= 0.50（否则 risk WAIVED）",
        "evidence": ["run:snapshots.daily_return", "junit:test_selfcheck_inference"],
        "required_tests": [
            "tests.unit.test_selfcheck_inference::test_monthly_top5_share_states",
        ],
        "required_signoff_roles": ["risk"],
        "required_decision": "WAIVED",
        "evidence_files": [],
    },
    {
        "id": 23,
        "group": "inference",
        "title": "偏度/峰度/最大回撤/回撤恢复天数披露",
        "modes": ["R"],
        "owner": "analytics",
        "threshold": "skew/kurt/max_drawdown/longest_underwater_days/max_recovery_days/unrecovered_days 全部可算并披露",
        "evidence": ["run:snapshots"],
        "required_tests": [],
        "required_signoff_roles": [],
        "required_decision": None,
        "evidence_files": [],
    },
    {
        "id": 24,
        "group": "inference",
        "title": "walk-forward 分段方向一致性",
        "modes": ["R", "S", "T"],
        "owner": "analytics",
        "threshold": "OOS 方向为正 ⇒ 每折 test Sharpe>0（反向亦然），否则 risk WAIVED；缺 WF 证据 FAIL",
        "evidence": ["walkforward_report.json", "junit:test_selfcheck_inference"],
        "required_tests": [
            "tests.unit.test_selfcheck_inference::test_walkforward_direction_consistency",
        ],
        "required_signoff_roles": ["risk"],
        "required_decision": "WAIVED",
        "evidence_files": ["walkforward_report.json"],
    },
    {
        "id": 25,
        "group": "inference",
        "title": "N 计入 DSR 且 nested CV 隔离声明",
        "modes": ["R", "S", "T"],
        "owner": "risk",
        "threshold": "N 一致（narrow>=n_trials_optimize、used>=optimize.n_trials）+ nested_cv.json performed=true（否则 risk WAIVED）",
        "evidence": ["nested_cv.json", "optimize_report.json", "junit:test_selfcheck_inference"],
        "required_tests": [
            "tests.unit.test_selfcheck_inference::test_nested_cv_states_and_understated_n",
        ],
        "required_signoff_roles": ["risk"],
        "required_decision": "WAIVED",
        "evidence_files": ["nested_cv.json"],
    },
    {
        "id": 26,
        "group": "reality",
        "title": "容量估计（成交额上限/冲击/参与率/衰减曲线）",
        "modes": ["R", "S"],
        "owner": "release",
        "threshold": "capacity_curve.json 合法 + risk/compliance/operations 三方签字",
        "evidence": ["capacity_curve.json", "signoff:risk,compliance,operations"],
        "required_tests": [],
        "required_signoff_roles": ["risk", "compliance", "operations"],
        "required_decision": None,
        "evidence_files": ["capacity_curve.json"],
    },
    {
        "id": 27,
        "group": "reality",
        "title": "真实 TCA 标定",
        "modes": ["R", "S"],
        "owner": "release",
        "threshold": "tca_calibration.json 合法 + 三方签字（现 run 5bp 为假设 → 预期 WAIVED/N/A）",
        "evidence": ["tca_calibration.json", "signoff:risk,compliance,operations"],
        "required_tests": [],
        "required_signoff_roles": ["risk", "compliance", "operations"],
        "required_decision": None,
        "evidence_files": ["tca_calibration.json"],
    },
    {
        "id": 28,
        "group": "reality",
        "title": "退出机制触发阈值",
        "modes": ["R", "S"],
        "owner": "release",
        "threshold": "exit_policy.json（四类触发条件齐全）+ 三方签字",
        "evidence": ["exit_policy.json", "signoff:risk,compliance,operations"],
        "required_tests": [],
        "required_signoff_roles": ["risk", "compliance", "operations"],
        "required_decision": None,
        "evidence_files": ["exit_policy.json"],
    },
    {
        "id": 29,
        "group": "reality",
        "title": "纸面≥1月 + 小额实盘≥1月",
        "modes": ["R", "S"],
        "owner": "release",
        "threshold": "paper_live.json（纸面/小额实盘各≥28 天且 oos_consistent=true）+ 三方签字",
        "evidence": ["paper_live.json", "signoff:risk,compliance,operations"],
        "required_tests": [],
        "required_signoff_roles": ["risk", "compliance", "operations"],
        "required_decision": None,
        "evidence_files": ["paper_live.json"],
    },
    {
        "id": 30,
        "group": "reality",
        "title": "DSR 局限说明书与取值",
        "modes": ["R", "S"],
        "owner": "release",
        "threshold": "dsr_limitations.json（acknowledged=true、limitations 非空）+ 自检自动填 N/σ_SR/T/skew/kurt + 三方签字",
        "evidence": ["dsr_limitations.json", "signoff:risk,compliance,operations"],
        "required_tests": [],
        "required_signoff_roles": ["risk", "compliance", "operations"],
        "required_decision": None,
        "evidence_files": ["dsr_limitations.json"],
    },
]


# ─────────────────────────────────────────────────────────────
# 基础校验辅助
# ─────────────────────────────────────────────────────────────
def parse_as_of(value: Any) -> str:
    """校验 `--as-of YYYY-MM-DD`；非法 ⇒ `ValueError`（CLI 映射 rc=2）。"""
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise ValueError(f"--as-of 须为 YYYY-MM-DD，得 {value!r}")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"--as-of 非法日期：{value!r}") from exc
    return value


def _parse_date(value: Any) -> date | None:
    if not isinstance(value, str) or not _DATE_RE.match(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_num(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    out = float(value)
    return out if math.isfinite(out) else None


def _clean(value: Any) -> Any:
    """输出清洗：非有限浮点 → None；dict 递归；保证严格 JSON 可序列化。"""
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return _num(value)
    if isinstance(value, Mapping):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return str(value)


def _nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


# ─────────────────────────────────────────────────────────────
# 静态 lint（AST + 轻量来源追踪；§3.8）
# ─────────────────────────────────────────────────────────────
_SAFE_METHODS = frozenset({"rolling", "expanding", "groupby", "resample", "ewm"})
_STAT_ATTRS = frozenset({"mean", "std", "var", "median", "quantile", "skew", "kurt"})
_SCALERS = frozenset({"StandardScaler", "MinMaxScaler", "RobustScaler", "PCA"})
_ADJ_SUBSTRINGS = ("adj_close", "adj_open", "adj_high", "adj_low", "adj_factor")
_FILL_METHOD_VALUES = frozenset({"bfill", "backfill", "ffill", "pad"})
#: 模块级数值函数接收者（`np.std(x)`/`math.fsum(...)` 等）不属「DataFrame/Series 全样本统计」
_MODULE_RECEIVERS = frozenset({"np", "numpy", "math", "statistics", "pd", "pandas"})
KNOWN_LINT_RULES = (
    "FULL_SAMPLE_STAT",
    "SCALER_FIT",
    "WINSORIZE_FULL",
    "ROLLING_NO_MIN_PERIODS",
    "BFILL_FFILL",
    "ADJ_PRICE_FIELD",
    "PARSE_ERROR",
)
#: 仓内核心包相对前缀：ADJ_PRICE_FIELD 只约束策略代码（清单 #3「策略级 lint」）；
#: `btf/data/adjust.py` 等核心数据层合法引用 `adj_factor`（复权因子），不在此规则内。
CORE_PREFIX = "btf/"


def _call_attr(node: ast.AST) -> str | None:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _is_windowish(node: ast.AST) -> bool:
    """调用链是否含 `.rolling/.expanding/.groupby/.resample/.ewm`（或源自 safe 名）。"""
    cur: ast.AST = node
    while True:
        if isinstance(cur, ast.Call):
            fn = cur.func
            if isinstance(fn, ast.Attribute):
                if fn.attr in _SAFE_METHODS:
                    return True
                cur = fn.value
                continue
            if isinstance(fn, ast.Name):
                return fn.id in _SAFE_METHODS
            return False
        if isinstance(cur, ast.Attribute):
            cur = cur.value
            continue
        if isinstance(cur, ast.Subscript):
            cur = cur.value
            continue
        return False


def _is_safe_expr(node: ast.AST, safe: set[str]) -> bool:
    """赋值源表达式是否属于「窗口/切片/分组」来源（保守判定，宁可不 safe）。"""
    if isinstance(node, ast.Subscript):
        # 下标/切片/布尔掩码所得视为窗口切片来源
        return True
    if isinstance(node, ast.Name):
        return node.id in safe
    if isinstance(node, ast.Call):
        return _is_windowish(node)
    if isinstance(node, ast.Attribute):
        return _is_safe_expr(node.value, safe)
    if isinstance(node, ast.UnaryOp):
        return _is_safe_expr(node.operand, safe)
    if isinstance(node, ast.BinOp):
        return _is_safe_expr(node.left, safe) and _is_safe_expr(node.right, safe)
    if isinstance(node, ast.IfExp):
        return _is_safe_expr(node.body, safe) and _is_safe_expr(node.orelse, safe)
    return False


def _receiver_safe(node: ast.AST, safe: set[str]) -> bool:
    if isinstance(node, ast.Name):
        return node.id in safe or node.id in _MODULE_RECEIVERS
    if isinstance(node, ast.Attribute):
        return _receiver_safe(node.value, safe)
    if isinstance(node, ast.Subscript):
        return _receiver_safe(node.value, safe)
    if isinstance(node, ast.Call):
        return _is_windowish(node)
    return True


def _collect_scope_nodes(scope: ast.AST) -> list[ast.AST]:
    """收集当前作用域节点（不深入嵌套函数/类定义——它们单独成域）。"""
    out: list[ast.AST] = []

    def visit(node: ast.AST) -> None:
        out.append(node)
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            visit(child)

    body = getattr(scope, "body", [])
    for stmt in body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        visit(stmt)
    return out


def _collect_safe_names(nodes: Sequence[ast.AST], initial: set[str]) -> set[str]:
    safe = set(initial)
    for _ in range(6):
        changed = False
        for node in nodes:
            targets: list[ast.AST] = []
            value: ast.AST | None = None
            if isinstance(node, ast.Assign):
                targets, value = list(node.targets), node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets, value = [node.target], node.value
            elif isinstance(node, ast.AugAssign):
                targets, value = [node.target], node.value
            elif isinstance(node, ast.NamedExpr):
                targets, value = [node.target], node.value
            if value is None or not isinstance(value, ast.AST):
                continue
            if not _is_safe_expr(value, safe):
                continue
            for target in targets:
                for name_node in ast.walk(target):
                    if isinstance(name_node, ast.Name) and name_node.id not in safe:
                        safe.add(name_node.id)
                        changed = True
        if not changed:
            break
    return safe


def _scan_nodes(nodes: Sequence[ast.AST], *, path: str, safe: set[str]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    adj_applicable = not path.startswith(CORE_PREFIX)

    def add(rule: str, node: ast.AST, detail: str) -> None:
        findings.append(
            {"path": path, "rule": rule, "line": int(getattr(node, "lineno", 0)), "detail": detail}
        )

    for node in nodes:
        # FULL_SAMPLE_STAT
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in _STAT_ATTRS:
                receiver = node.func.value
                if isinstance(receiver, (ast.Name, ast.Attribute, ast.Subscript)) and not (
                    _receiver_safe(receiver, safe)
                ):
                    add(
                        "FULL_SAMPLE_STAT",
                        node,
                        f"全样本统计 .{node.func.attr}() 的接收者不在滚动/扩展/分组/切片来源集合",
                    )
        # SCALER_FIT
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id in _SCALERS:
                add("SCALER_FIT", node, f"{fn.id}(...) 全样本拟合器调用")
            elif isinstance(fn, ast.Attribute) and fn.attr in {"fit", "fit_transform"}:
                if any(
                    (isinstance(n, ast.Name) and n.id in _SCALERS)
                    or (isinstance(n, ast.Attribute) and n.attr in _SCALERS)
                    for n in ast.walk(fn.value)
                ):
                    add("SCALER_FIT", node, f".{fn.attr}(...) 于全样本缩放/降维器")
        # WINSORIZE_FULL
        if isinstance(node, ast.Attribute) and "winsor" in node.attr.lower():
            add("WINSORIZE_FULL", node, f"winsorize 属性：{node.attr}")
        if isinstance(node, ast.Name) and "winsor" in node.id.lower():
            add("WINSORIZE_FULL", node, f"winsorize 标识符：{node.id}")
        # ROLLING_NO_MIN_PERIODS
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in {"rolling", "expanding"} and not any(
                kw.arg == "min_periods" for kw in node.keywords
            ):
                add(
                    "ROLLING_NO_MIN_PERIODS",
                    node,
                    f".{node.func.attr}(...) 未显式传 min_periods=",
                )
        # BFILL_FFILL
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            if attr in {"bfill", "ffill"}:
                add("BFILL_FFILL", node, f".{attr}(...) 越界填充调用")
            elif attr == "fillna":
                for kw in node.keywords:
                    if kw.arg == "method" and isinstance(kw.value, ast.Constant):
                        if kw.value.value in _FILL_METHOD_VALUES:
                            add(
                                "BFILL_FFILL",
                                node,
                                f".fillna(method={kw.value.value!r}) 越界填充调用",
                            )
        # ADJ_PRICE_FIELD（仅策略代码/仓外源码）
        if adj_applicable:
            if isinstance(node, ast.Name) and any(s in node.id for s in _ADJ_SUBSTRINGS):
                add("ADJ_PRICE_FIELD", node, f"复权价字段标识符：{node.id}")
            elif isinstance(node, ast.Attribute) and any(s in node.attr for s in _ADJ_SUBSTRINGS):
                add("ADJ_PRICE_FIELD", node, f"复权价字段属性：{node.attr}")
    return findings


def lint_sources(sources: Mapping[str, str]) -> list[dict[str, Any]]:
    """扫描 `{路径: 源码}`（AST + 轻量来源追踪；不执行/不 import 被扫代码）。

    返回按 `(path, line, rule, detail)` 稳定排序的 findings 列表。
    """
    findings: list[dict[str, Any]] = []
    for path in sorted(sources):
        text = sources[path]
        try:
            tree = ast.parse(text, filename=path)
        except SyntaxError as exc:
            findings.append(
                {
                    "path": path,
                    "rule": "PARSE_ERROR",
                    "line": int(exc.lineno or 0),
                    "detail": f"语法错误：{exc.msg}",
                }
            )
            continue
        # 按作用域（module / function / class）分别追踪 safe 名
        scopes: list[tuple[ast.AST, set[str]]] = [(tree, set())]
        seen: set[int] = {id(tree)}
        while scopes:
            scope, inherited = scopes.pop(0)
            nodes = _collect_scope_nodes(scope)
            safe = _collect_safe_names(nodes, inherited)
            findings.extend(_scan_nodes(nodes, path=path, safe=safe))
            for stmt in getattr(scope, "body", []):
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    if id(stmt) not in seen:
                        seen.add(id(stmt))
                        scopes.append((stmt, set(safe)))
    findings.sort(key=lambda f: (f["path"], f["line"], f["rule"], f["detail"]))
    return findings


def _validate_whitelist(payload: Mapping[str, Any] | None) -> tuple[list[dict], list[str]]:
    """校验白名单文件载荷（`selfcheck_whitelist.v1`）；返回 (entries, errors)。"""
    if payload is None:
        return [], []
    if not payload.get("ok"):
        return [], [f"白名单文件不可解析：{payload.get('error')}"]
    data = payload.get("data")
    if not isinstance(data, Mapping):
        return [], ["白名单文件顶层须为 object"]
    if data.get("schema_version") != WHITELIST_SCHEMA_VERSION:
        return [], [
            f"白名单 schema_version 须为 {WHITELIST_SCHEMA_VERSION!r}，"
            f"得 {data.get('schema_version')!r}"
        ]
    entries = data.get("entries")
    if not isinstance(entries, list):
        return [], ["白名单 entries 须为 list"]
    errors: list[str] = []
    for idx, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            errors.append(f"白名单 entries[{idx}] 须为 object")
            continue
        for key in ("file", "rule", "reason"):
            if not _nonempty_str(entry.get(key)):
                errors.append(f"白名单 entries[{idx}].{key} 须为非空字符串")
        if _parse_date(entry.get("expires")) is None:
            errors.append(f"白名单 entries[{idx}].expires 须为 YYYY-MM-DD")
    return ([] if errors else list(entries)), errors


def _apply_whitelist(
    findings: Sequence[Mapping[str, Any]],
    entries: Sequence[Mapping[str, Any]],
    *,
    as_of: str,
) -> dict[str, Any]:
    as_of_d = date.fromisoformat(as_of)
    warnings: list[str] = []
    for entry in entries:
        if entry.get("rule") not in KNOWN_LINT_RULES:
            warnings.append(f"白名单未知 rule 已忽略：{entry.get('rule')!r}（{entry.get('file')}）")
    expired = [
        {k: entry.get(k) for k in ("file", "rule", "expires", "reason")}
        for entry in entries
        if as_of_d > date.fromisoformat(str(entry["expires"]))
    ]
    active_entries = [e for e in entries if as_of_d <= date.fromisoformat(str(e["expires"]))]
    unwaived: list[dict[str, Any]] = []
    applied: list[dict[str, Any]] = []
    for finding in findings:
        match = None
        for entry in active_entries:
            path_ok = finding["path"] == entry["file"] or finding["path"].endswith(
                "/" + str(entry["file"])
            )
            if path_ok and finding["rule"] == entry["rule"]:
                match = entry
                break
        if match is not None:
            applied.append(
                {
                    "path": finding["path"],
                    "rule": finding["rule"],
                    "line": finding["line"],
                    "file": match["file"],
                    "expires": match["expires"],
                }
            )
        else:
            unwaived.append(dict(finding))
    return {
        "unwaived": unwaived,
        "applied": applied,
        "expired": sorted(expired, key=lambda e: (e["file"], e["rule"], e["expires"])),
        "warnings": sorted(warnings),
    }


# ─────────────────────────────────────────────────────────────
# 签字（signoff）校验（§3.5）
# ─────────────────────────────────────────────────────────────
def _safe_relative_evidence(
    raw: Any, evidence_files: set[str], evidence_root: Path | None = None
) -> tuple[str | None, str]:
    """evidence_path 安全校验：相对路径、无 `..`、非绝对、存在且非空、解析后不越出 evidence 根。

    evidence_root 缺省取当前工作目录；仅做路径 resolve 边界判定（读 symlink 元数据），
    不读/写文件内容。
    """
    if not _nonempty_str(raw):
        return None, "evidence_path 须为非空相对路径"
    text = str(raw)
    if text.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", text):
        return None, f"evidence_path 不得为绝对路径：{text!r}"
    parts = [p for p in text.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None, f"evidence_path 不得含 '..'：{text!r}"
    normalized = "/".join(parts)
    if normalized not in evidence_files:
        return None, f"evidence_path 不存在或为空：{normalized}"
    root = (evidence_root if evidence_root is not None else Path.cwd()).resolve()
    target = (root / normalized).resolve()
    if not target.is_relative_to(root):
        return None, f"evidence_path 解析后越出 evidence 目录：{normalized}"
    return normalized, ""


def validate_signoff_record(
    data: Any,
    *,
    as_of: str,
    evidence_files: set[str],
    evidence_root: Path | None = None,
) -> dict[str, Any]:
    """校验单条签字 JSON；返回校验结果 dict（含 item_id/role/decision/summary）。"""
    as_of_d = date.fromisoformat(as_of)

    def fail(
        code: str,
        msg: str,
        *,
        item_id: int | None = None,
        role: str | None = None,
        decision: str | None = None,
        structural: bool = False,
    ) -> dict[str, Any]:
        return {
            "item_id": item_id,
            "role": role,
            "decision": decision,
            "ok": False,
            "reason_code": code,
            "message": msg,
            "summary": None,
            "structural": structural,
            "reason": "",
        }

    if not isinstance(data, Mapping):
        return fail("invalid_signoff", "签字文件顶层须为 JSON object")
    item_id = data.get("item_id")
    if not _is_int(item_id) or not 1 <= item_id <= 30:
        return fail("invalid_signoff", f"item_id 须为 1..30 的整数，得 {item_id!r}")
    role = data.get("role")
    decision = data.get("decision")
    base = {
        "item_id": item_id,
        "role": role if isinstance(role, str) else None,
        "decision": decision if isinstance(decision, str) else None,
    }
    if data.get("schema_version") != "signoff.v1":
        return fail(
            "invalid_signoff",
            f"schema_version 须为 'signoff.v1'，得 {data.get('schema_version')!r}",
            **base,
        )
    if role not in SIGNOFF_ROLES:
        return fail("invalid_signoff", f"role 须 ∈ {SIGNOFF_ROLES}，得 {role!r}", **base)
    owner = data.get("owner")
    if not _nonempty_str(owner):
        return fail("invalid_signoff", f"owner 须为非空字符串，得 {owner!r}", **base)
    if decision not in DECISIONS:
        return fail("invalid_signoff", f"decision 须 ∈ {DECISIONS}，得 {decision!r}", **base)
    reason = data.get("reason")
    if reason is None:
        reason = ""
    if not isinstance(reason, str):
        return fail("invalid_signoff", "reason 须为字符串", **base)
    if decision in ("WAIVED", "NOT_APPLICABLE") and not reason.strip():
        return fail("invalid_signoff", f"decision={decision} 时 reason 必填非空", **base)
    signed_raw = data.get("signed_at")
    signed_d = _parse_date(signed_raw)
    if signed_d is None:
        return fail("invalid_signoff", f"signed_at 须为 YYYY-MM-DD，得 {signed_raw!r}", **base)
    expires_raw = data.get("expires_at")
    if expires_raw is None:
        expires_d = signed_d + timedelta(days=180)
    else:
        expires_d = _parse_date(expires_raw)
        if expires_d is None:
            return fail(
                "invalid_signoff", f"expires_at 须为 YYYY-MM-DD，得 {expires_raw!r}", **base
            )
        if expires_d < signed_d:
            return fail("invalid_signoff", "expires_at 不得早于 signed_at", **base)
    normalized, ev_msg = _safe_relative_evidence(
        data.get("evidence_path"), evidence_files, evidence_root
    )
    if normalized is None:
        return fail("invalid_evidence_path", ev_msg, **base)
    structural = True
    summary = {
        "role": role,
        "owner": owner,
        "signed_at": signed_raw,
        "expires_at": expires_d.isoformat(),
        "decision": decision,
    }
    if signed_d > as_of_d:
        res = fail(
            "signoff_future_dated",
            f"signed_at {signed_raw} 晚于 as_of {as_of}",
            structural=structural,
            **base,
        )
        res["summary"] = summary
        return res
    if as_of_d > expires_d:
        res = fail(
            "signoff_expired",
            f"签字已于 {expires_d.isoformat()} 过期（as_of={as_of}）",
            structural=structural,
            **base,
        )
        res["summary"] = summary
        return res
    return {
        **base,
        "ok": True,
        "reason_code": None,
        "message": "",
        "summary": summary,
        "structural": structural,
        "reason": reason,
    }


def _validate_signoffs(
    raw_records: Sequence[Mapping[str, Any]],
    *,
    as_of: str,
    evidence_files: set[str],
    evidence_root: Path | None = None,
    global_errors: list[str],
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for entry in raw_records:
        filename = str(entry.get("file") or "?")
        if not entry.get("ok"):
            data = entry.get("data")
            item_id = data.get("item_id") if isinstance(data, Mapping) else None
            message = f"签字文件 {filename} 不可解析：{entry.get('error')}"
            if _is_int(item_id) and 1 <= item_id <= 30:
                records.append(
                    {
                        "file": filename,
                        "item_id": item_id,
                        "role": data.get("role") if isinstance(data, Mapping) else None,
                        "decision": data.get("decision") if isinstance(data, Mapping) else None,
                        "ok": False,
                        "reason_code": "invalid_signoff",
                        "message": message,
                        "summary": None,
                        "structural": False,
                        "reason": "",
                    }
                )
            else:
                global_errors.append(message)
            continue
        result = validate_signoff_record(
            entry.get("data"),
            as_of=as_of,
            evidence_files=evidence_files,
            evidence_root=evidence_root,
        )
        result["file"] = filename
        if result["item_id"] is None:
            global_errors.append(f"签字文件 {filename}：{result['message']}")
        else:
            records.append(result)
    # 同 (item_id, role) 多个结构有效文件 ⇒ duplicate_signoff
    groups: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for record in records:
        if record["item_id"] is not None and record["structural"] and record["role"]:
            groups.setdefault((record["item_id"], record["role"]), []).append(record)
    for (item_id, role), group in groups.items():
        if len(group) >= 2:
            for record in group:
                record["ok"] = False
                record["reason_code"] = "duplicate_signoff"
                record["message"] = f"item_id={item_id} role={role} 存在 {len(group)} 个重复签字"
    return records


def _signoff_records_for(records: Sequence[Mapping[str, Any]], item_id: int) -> list[dict]:
    return [dict(r) for r in records if r["item_id"] == item_id]


def _require_signoffs(
    records: Sequence[Mapping[str, Any]],
    item_id: int,
    required: Sequence[tuple[str, str]],
) -> tuple[list[dict[str, Any]] | None, tuple[str, str] | None]:
    """要求每个 (role, decision) 各有一条有效签字；返回 (summaries, 错误(code,msg))。"""
    for_records = _signoff_records_for(records, item_id)
    if not for_records:
        return None, ("missing_signoff", f"缺少签字（需 {required}）")
    invalid = [r for r in for_records if not r["ok"]]
    if invalid:
        return None, (invalid[0]["reason_code"], invalid[0]["message"])
    summaries: list[dict[str, Any]] = []
    for role, decision in required:
        valid = [
            r for r in for_records if r["ok"] and r["role"] == role and r["decision"] == decision
        ]
        if valid:
            summaries.append(dict(valid[0]["summary"]))
            continue
        return None, (
            "missing_signoff",
            f"缺少 role={role} decision={decision} 的有效签字",
        )
    return summaries, None


def _waiver_for(
    records: Sequence[Mapping[str, Any]],
    item_id: int,
    *,
    role: str = "risk",
    decision: str = "WAIVED",
    keywords: Sequence[str] = (),
    require_all: bool = False,
) -> tuple[dict[str, Any] | None, tuple[str, str] | None]:
    """不达标时的豁免查询：返回 (采纳的签字摘要, 失效/非法签字错误或 None)。

    `keywords`：签字理由须覆盖的口径词表；`require_all=False`（缺省）为任一命中，
    `require_all=True` 为**全部同时命中**（#4 成本口径：分项级/价差/跨夜三项均须覆盖）。
    """

    def _keywords_ok(reason: str) -> bool:
        if not keywords:
            return True
        hits = [k for k in keywords if k in reason]
        return len(hits) == len(keywords) if require_all else bool(hits)

    def _kw_msg(filename: str) -> str:
        joined = "/".join(keywords)
        scope = "须同时覆盖三项口径" if require_all else "未覆盖必需口径"
        return f"签字理由{scope}（{joined}）：{filename}"

    for_records = _signoff_records_for(records, item_id)
    invalid = [r for r in for_records if not r["ok"]]
    if invalid:
        return None, (invalid[0]["reason_code"], invalid[0]["message"])
    for r in for_records:
        if not r["ok"]:
            continue
        if r["role"] == role and r["decision"] == decision:
            reason = str(r.get("reason") or "")
            if not _keywords_ok(reason):
                return None, ("invalid_signoff", _kw_msg(str(r["file"])))
            return dict(r["summary"]), None
    kw_bad = [
        r
        for r in for_records
        if r["ok"]
        and r["role"] == role
        and r["decision"] == decision
        and keywords
        and not _keywords_ok(str(r.get("reason") or ""))
    ]
    if kw_bad:
        return None, ("invalid_signoff", _kw_msg(str(kw_bad[0]["file"])))
    return None, None


def _signoff_any_decision(
    records: Sequence[Mapping[str, Any]],
    item_id: int,
    roles: Sequence[str],
) -> tuple[list[dict[str, Any]] | None, tuple[str, str] | None]:
    """第 4 组：每角色各需一条有效签字（decision 由证据一致性判定）。"""
    for_records = _signoff_records_for(records, item_id)
    if not for_records:
        return None, ("missing_signoff", f"缺少三方签字（需 {list(roles)}）")
    invalid = [r for r in for_records if not r["ok"]]
    if invalid:
        return None, (invalid[0]["reason_code"], invalid[0]["message"])
    summaries: list[dict[str, Any]] = []
    for role in roles:
        valid = [r for r in for_records if r["ok"] and r["role"] == role]
        if valid:
            summaries.append(dict(valid[0]["summary"]))
            continue
        return None, ("missing_signoff", f"缺少 role={role} 的有效签字")
    summaries.sort(key=lambda s: (str(s["role"]), str(s["signed_at"]), str(s["owner"])))
    return summaries, None


# ─────────────────────────────────────────────────────────────
# 证据 JSON 校验（§3.4）
# ─────────────────────────────────────────────────────────────
def _evidence_entry(
    evidence: Mapping[str, Any], name: str
) -> tuple[dict[str, Any] | None, tuple[str, str] | None]:
    entry = evidence.get(name)
    if entry is None:
        return None, ("missing_evidence", f"证据文件缺失：{name}")
    if not entry.get("ok"):
        return None, ("missing_evidence", f"证据文件不可解析：{name}：{entry.get('error')}")
    data = entry.get("data")
    if not isinstance(data, Mapping):
        return None, ("invalid_evidence", f"{name} 顶层须为 JSON object")
    return dict(data), None


def _check_schema(name: str, data: Mapping[str, Any], want: str) -> tuple[str, str] | None:
    if data.get("schema_version") != want:
        return (
            "invalid_evidence",
            f"{name}: schema_version 须为 {want!r}，得 {data.get('schema_version')!r}",
        )
    return None


def _require_completed_reason(
    name: str, data: Mapping[str, Any], completed: bool
) -> tuple[str, str] | None:
    if not completed and not _nonempty_str(data.get("reason")):
        return ("invalid_evidence", f"{name}: completed=false 时 reason 必填非空")
    return None


def _validate_nested_cv(name: str, data: Mapping[str, Any]) -> tuple[str, str] | None:
    err = _check_schema(name, data, "nested_cv.v1")
    if err:
        return err
    if not isinstance(data.get("performed"), bool):
        return ("invalid_evidence", f"{name}: performed 须为 bool")
    if not isinstance(data.get("method"), str):
        return ("invalid_evidence", f"{name}: method 须为 str")
    if not _nonempty_str(data.get("reason")):
        return ("invalid_evidence", f"{name}: reason 须为非空 str")
    n_opt = data.get("n_trials_optimize")
    if n_opt is not None and (not _is_int(n_opt) or n_opt < 0):
        return ("invalid_evidence", f"{name}: n_trials_optimize 须为 int≥0 或 null")
    if data.get("performed") is True and not _nonempty_str(data.get("method")):
        return ("invalid_evidence", f"{name}: performed=true 时 method 必填非空")
    return None


def _validate_fill_policy(name: str, data: Mapping[str, Any]) -> tuple[str, str] | None:
    err = _check_schema(name, data, "fill_policy.v1")
    if err:
        return err
    if data.get("policy") not in {"none", "ffill", "bfill", "zero", "drop", "mixed"}:
        return ("invalid_evidence", f"{name}: policy 非法：{data.get('policy')!r}")
    if not _nonempty_str(data.get("scope")):
        return ("invalid_evidence", f"{name}: scope 须为非空 str")
    if data.get("covers_future_observations") is not False:
        return ("invalid_evidence", f"{name}: covers_future_observations 必须为 false")
    if not isinstance(data.get("reason"), str):
        return ("invalid_evidence", f"{name}: reason 须为 str")
    return None


def _validate_coverage(
    name: str, data: Mapping[str, Any], *, run_id: str
) -> tuple[str, str] | None:
    err = _check_schema(name, data, "coverage.v1")
    if err:
        return err
    if data.get("run_id") != run_id:
        return ("invalid_evidence", f"{name}: run_id 与当前 run 不一致")
    universe = data.get("universe")
    if not universe:
        return ("invalid_evidence", f"{name}: universe 不得为空")
    for key in ("n_listed_total", "n_delisted_included", "n_delisted_missing"):
        val = data.get(key)
        if not _is_int(val) or val < 0:
            return ("invalid_evidence", f"{name}: {key} 须为 int≥0")
    if data.get("reconciled") is not True:
        return ("invalid_evidence", f"{name}: reconciled 必须为 true")
    if data.get("n_delisted_missing") != 0:
        return ("invalid_evidence", f"{name}: n_delisted_missing 必须为 0")
    if not _nonempty_str(data.get("method")):
        return ("invalid_evidence", f"{name}: method 须为非空 str")
    if _parse_date(data.get("as_of")) is None:
        return ("invalid_evidence", f"{name}: as_of 须为 YYYY-MM-DD")
    return None


def _validate_na_margin(name: str, data: Mapping[str, Any]) -> tuple[str, str] | None:
    err = _check_schema(name, data, "na_margin.v1")
    if err:
        return err
    if data.get("account_type") != "cash":
        return ("invalid_evidence", f"{name}: account_type 必须为 'cash'")
    if data.get("leverage") is not False:
        return ("invalid_evidence", f"{name}: leverage 必须为 false")
    if data.get("margin") is not False:
        return ("invalid_evidence", f"{name}: margin 必须为 false")
    if not _nonempty_str(data.get("reason")):
        return ("invalid_evidence", f"{name}: reason 须为非空 str")
    return None


def _validate_na_rating_esg(name: str, data: Mapping[str, Any]) -> tuple[str, str] | None:
    err = _check_schema(name, data, "na_rating_esg.v1")
    if err:
        return err
    if data.get("credit_rating_available") is not False:
        return ("invalid_evidence", f"{name}: credit_rating_available 必须为 false")
    if data.get("esg_available") is not False:
        return ("invalid_evidence", f"{name}: esg_available 必须为 false")
    if not _nonempty_str(data.get("industry_pit_evidence")):
        return ("invalid_evidence", f"{name}: industry_pit_evidence 须为非空 str")
    if not _nonempty_str(data.get("reason")):
        return ("invalid_evidence", f"{name}: reason 须为非空 str")
    return None


def _validate_na_identifier(name: str, data: Mapping[str, Any]) -> tuple[str, str] | None:
    err = _check_schema(name, data, "na_identifier.v1")
    if err:
        return err
    if data.get("cusip_isin_available") is not False:
        return ("invalid_evidence", f"{name}: cusip_isin_available 必须为 false")
    if data.get("primary_key") != "ts_code":
        return ("invalid_evidence", f"{name}: primary_key 必须为 'ts_code'")
    if not _nonempty_str(data.get("reason")):
        return ("invalid_evidence", f"{name}: reason 须为非空 str")
    return None


def _validate_reality(item_id: int, name: str, data: Mapping[str, Any]) -> tuple[str, str] | None:
    """第 4 组证据 schema 校验（completed 分支字段）。"""
    schemas = {
        26: "reality.capacity.v1",
        27: "reality.tca.v1",
        28: "reality.exit.v1",
        29: "reality.paper_live.v1",
        30: "reality.dsr.v1",
    }
    err = _check_schema(name, data, schemas[item_id])
    if err:
        return err
    completed = data.get("completed")
    if not isinstance(completed, bool):
        return ("invalid_evidence", f"{name}: completed 须为 bool")
    if not isinstance(data.get("reason"), str):
        return ("invalid_evidence", f"{name}: reason 须为 str")
    err = _require_completed_reason(name, data, completed)
    if err:
        return err
    if not completed:
        return None
    if item_id == 26:
        for key in ("daily_turnover_cap", "max_impact_cost", "participation_cap"):
            if not _is_num(data.get(key)):
                return ("invalid_evidence", f"{name}: completed=true 时 {key} 须为数值")
        curve = data.get("decay_curve")
        if not isinstance(curve, list) or not curve:
            return ("invalid_evidence", f"{name}: completed=true 时 decay_curve 须为非空 list")
    elif item_id == 27:
        for key in ("benchmark_source", "sample_period"):
            if not _nonempty_str(data.get(key)):
                return ("invalid_evidence", f"{name}: completed=true 时 {key} 须为非空 str")
        buckets = data.get("buckets")
        if not isinstance(buckets, list) or not buckets:
            return ("invalid_evidence", f"{name}: completed=true 时 buckets 须为非空 list")
        if data.get("cost_model_calibrated") is not True:
            return (
                "invalid_evidence",
                f"{name}: completed=true 时 cost_model_calibrated 须为 true",
            )
    elif item_id == 28:
        triggers = data.get("triggers")
        if not isinstance(triggers, Mapping):
            return ("invalid_evidence", f"{name}: completed=true 时 triggers 须为 object")
        for key in (
            "consecutive_loss_days",
            "cumulative_drawdown",
            "sharpe_decay",
            "market_regime_change",
        ):
            val = triggers.get(key)
            if (
                val is None
                or (isinstance(val, str) and not val.strip())
                or (isinstance(val, (list, Mapping)) and not val)
            ):
                return ("invalid_evidence", f"{name}: triggers.{key} 必填非空")
    elif item_id == 29:
        for key in ("paper", "small_live"):
            span = data.get(key)
            if not isinstance(span, Mapping):
                return ("invalid_evidence", f"{name}: {key} 须为 object{{start,end}}")
            start_d = _parse_date(span.get("start"))
            end_d = _parse_date(span.get("end"))
            if start_d is None or end_d is None:
                return ("invalid_evidence", f"{name}: {key}.start/end 须为 YYYY-MM-DD")
            if (end_d - start_d).days < 28:
                return ("invalid_evidence", f"{name}: {key} 跨度须 ≥28 天")
        if data.get("oos_consistent") is not True:
            return ("invalid_evidence", f"{name}: completed=true 时 oos_consistent 须为 true")
    elif item_id == 30:
        if data.get("acknowledged") is not True:
            return ("invalid_evidence", f"{name}: completed=true 时 acknowledged 须为 true")
        lims = data.get("limitations")
        if not isinstance(lims, list) or not lims or not all(_nonempty_str(x) for x in lims):
            return ("invalid_evidence", f"{name}: limitations 须为非空 list[str]（每条非空）")
    return None


# ─────────────────────────────────────────────────────────────
# 推断层计算（§3.7）
# ─────────────────────────────────────────────────────────────
def _ordered_snapshots(snapshots: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows = [dict(s) for s in snapshots if isinstance(s, Mapping)]
    rows.sort(key=lambda s: str(s.get("date", "")))
    return rows


def _effective_returns(snapshots: Sequence[Mapping[str, Any]]) -> list[float]:
    ordered = _ordered_snapshots(snapshots)
    if len(ordered) <= 1:
        return []
    return [float(s.get("daily_return") or 0.0) for s in ordered[1:]]


def _monthly_top5_metrics(snapshots: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """月收益（月内 daily_return 复利）→ 前 5 正贡献月占比（同 charts.monthly_heatmap 口径）。"""
    ordered = _ordered_snapshots(snapshots)
    months: dict[str, float] = {}
    for snap in ordered:
        key = str(snap.get("date", "")).replace("-", "")[:6]
        if not key:
            continue
        factor = 1.0 + float(snap.get("daily_return") or 0.0)
        months[key] = months.get(key, 1.0) * factor
    month_returns = {k: v - 1.0 for k, v in sorted(months.items())}
    total_factor = 1.0
    for v in months.values():
        total_factor *= v
    total_return = total_factor - 1.0
    positives = sorted((r for r in month_returns.values() if r > 0.0), reverse=True)
    top5 = positives[:5]
    top5_sum = sum(top5)
    top5_share = (top5_sum / total_return) if total_return != 0.0 else None
    return {
        "n_months": len(month_returns),
        "n_positive_months": len(positives),
        "top5_months": top5,
        "top5_sum": top5_sum,
        "total_return": total_return,
        "top5_share": top5_share,
    }


def _drawdown_recovery_metrics(snapshots: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """回撤恢复天数：#23 定义（§3.7）——连续水下段/已恢复段/当前未恢复段。"""
    ordered = _ordered_snapshots(snapshots)
    dds = [float(s.get("drawdown") or 0.0) for s in ordered]
    n = len(dds)
    underwater = [d < 0.0 for d in dds]
    segments: list[tuple[int, int]] = []
    i = 0
    while i < n:
        if underwater[i]:
            start = i
            while i < n and underwater[i]:
                i += 1
            segments.append((start, i))
        else:
            i += 1
    longest = max((end - start for start, end in segments), default=0)
    recovered: list[int] = []
    for start, end in segments:
        if end < n:
            peak = max(0, start - 1)
            recovered.append(end - peak)
    if not segments:
        max_recovery: int | None = 0
    elif recovered:
        max_recovery = max(recovered)
    else:
        max_recovery = None
    unrecovered = 0
    if segments and segments[-1][1] == n:
        start = segments[-1][0]
        peak = max(0, start - 1)
        unrecovered = n - peak
    return {
        "max_drawdown": min(dds) if dds else None,
        "longest_underwater_days": longest,
        "max_recovery_days": max_recovery,
        "unrecovered_days": unrecovered,
        "n_snapshots": n,
    }


def _walkforward_valid_folds(
    evidence: Mapping[str, Any],
) -> tuple[list[dict[str, float]] | None, tuple[str, str] | None]:
    """读取/校验 walkforward_report.json；返回有效折列表（≥2）。"""
    data, err = _evidence_entry(evidence, "walkforward_report.json")
    if err:
        return None, ("missing_evidence", err[1])
    assert data is not None
    folds = data.get("folds")
    if not isinstance(folds, list) or not folds:
        return None, ("missing_evidence", "walkforward_report.json: folds 须为非空 list")
    valid: list[dict[str, float]] = []
    keys = ("sharpe_ratio", "win_rate", "profit_loss_ratio", "max_drawdown")
    for fold in folds:
        if not isinstance(fold, Mapping):
            continue
        tm = fold.get("test_metrics")
        if not isinstance(tm, Mapping):
            continue
        vals: dict[str, float] = {}
        ok = True
        for key in keys:
            val = tm.get(key)
            if not _is_num(val):
                ok = False
                break
            vals[key] = float(val)
        if ok:
            valid.append(vals)
    n_folds = data.get("n_folds")
    if n_folds is not None and n_folds != len(folds):
        return None, (
            "missing_evidence",
            f"walkforward_report.json: n_folds={n_folds} 与 folds 长度 {len(folds)} 不一致",
        )
    if len(valid) < 2:
        return None, (
            "missing_evidence",
            f"walkforward_report.json: 有效折仅 {len(valid)} 个（须 ≥2）",
        )
    return valid, None


# ─────────────────────────────────────────────────────────────
# evaluate：30 条逐条判定（§3.11）
# ─────────────────────────────────────────────────────────────
def _row(
    item: Mapping[str, Any],
    status: str,
    *,
    reason_code: str | None = None,
    reason: str = "",
    metrics: Mapping[str, Any] | None = None,
    evidence: Sequence[str] | None = None,
    signoff: Any = None,
) -> dict[str, Any]:
    return {
        "item_id": item["id"],
        "group": item["group"],
        "title": item["title"],
        "modes": list(item["modes"]),
        "owner": item["owner"],
        "status": status,
        "reason_code": reason_code,
        "reason": reason,
        "threshold": item["threshold"],
        "metrics": _clean(dict(metrics or {})),
        "evidence": sorted(
            str(e) for e in (evidence if evidence is not None else item["evidence"])
        ),
        "signoff": _clean(signoff) if signoff is not None else None,
    }


class _Evaluator:
    def __init__(self, payload: Mapping[str, Any]):
        self.payload = payload
        self.as_of = parse_as_of(payload.get("as_of"))
        self.run_id = str(payload.get("run_id") or "")
        manifest = payload.get("manifest") or {}
        self.manifest: dict[str, Any] = dict(manifest) if isinstance(manifest, Mapping) else {}
        metrics = payload.get("metrics") or {}
        self.metrics: dict[str, Any] = dict(metrics) if isinstance(metrics, Mapping) else {}
        self.snapshots = _ordered_snapshots(payload.get("snapshots") or [])
        self.fills = [dict(f) for f in (payload.get("fills") or []) if isinstance(f, Mapping)]
        self.trades = [dict(t) for t in (payload.get("trades") or []) if isinstance(t, Mapping)]
        self.events = [dict(e) for e in (payload.get("events") or []) if isinstance(e, Mapping)]
        self.n: dict[str, Any] = dict(payload.get("n") or {})
        self.ledger_error = payload.get("ledger_error")
        junit = payload.get("junit") or []
        self.junit = [dict(tc) for tc in junit if isinstance(tc, Mapping)]
        self.global_errors: list[str] = []
        for msg in payload.get("junit_errors") or []:
            self.global_errors.append(str(msg))
        evidence = payload.get("evidence") or {}
        self.evidence: dict[str, Any] = dict(evidence) if isinstance(evidence, Mapping) else {}
        self.evidence_files: set[str] = {str(x) for x in (payload.get("evidence_files") or [])}
        evidence_root_raw = payload.get("evidence_root")
        self.evidence_root: Path | None = (
            Path(str(evidence_root_raw)) if evidence_root_raw not in (None, "") else None
        )
        self.sources: dict[str, str] = {
            str(k): str(v) for k, v in (payload.get("sources") or {}).items()
        }
        scan = payload.get("scan") or {}
        self.scan: dict[str, Any] = dict(scan) if isinstance(scan, Mapping) else {}
        self.config = dict(self.manifest.get("config_effective") or {})
        run_cfg = self.config.get("run") or {}
        self.run_cfg: dict[str, Any] = dict(run_cfg) if isinstance(run_cfg, Mapping) else {}
        exec_cfg = self.config.get("execution") or {}
        self.exec_cfg: dict[str, Any] = dict(exec_cfg) if isinstance(exec_cfg, Mapping) else {}
        analysis_cfg = self.config.get("analysis") or {}
        self.analysis_cfg: dict[str, Any] = (
            dict(analysis_cfg) if isinstance(analysis_cfg, Mapping) else {}
        )
        self.price_view = str(self.run_cfg.get("price_view") or "adjusted")
        self.cost_model = str(self.exec_cfg.get("cost_model") or "zero")
        slip_cfg = self.exec_cfg.get("slippage") or {}
        self.slippage_model = str(
            (slip_cfg.get("model") if isinstance(slip_cfg, Mapping) else None) or "none"
        )

        # 签字（读入校验 + 全局错误归属）
        raw_signoffs = payload.get("signoffs") or []
        self.signoffs = _validate_signoffs(
            [dict(s) for s in raw_signoffs if isinstance(s, Mapping)],
            as_of=self.as_of,
            evidence_files=self.evidence_files,
            evidence_root=self.evidence_root,
            global_errors=self.global_errors,
        )

        # lint 扫描（一次计算，各条按规则消费）
        self.whitelist_source = ""
        whitelist_payload = payload.get("whitelist")
        entries, wl_errors = _validate_whitelist(
            dict(whitelist_payload) if isinstance(whitelist_payload, Mapping) else None
        )
        if isinstance(whitelist_payload, Mapping):
            self.whitelist_source = str(whitelist_payload.get("source") or "")
        self.global_errors.extend(wl_errors)
        findings = lint_sources(self.sources)
        wl = _apply_whitelist(findings, entries, as_of=self.as_of)
        self.lint_findings = findings
        self.lint_unwaived: list[dict[str, Any]] = wl["unwaived"]
        self.lint_applied: list[dict[str, Any]] = wl["applied"]
        self.lint_expired: list[dict[str, Any]] = wl["expired"]
        self.lint_warnings: list[str] = wl["warnings"]
        self.scanned_files = int(self.scan.get("scanned_files") or 0)
        self.strategy_source_missing = bool(self.scan.get("strategy_source_missing"))
        self.strategy_files = int(self.scan.get("strategy_files") or 0)

    # ── 通用辅助 ──
    def _required_tests_ok(
        self, item: Mapping[str, Any]
    ) -> tuple[bool, str | None, str, list[str]]:
        """返回 (ok, reason_code, reason, evidence_notes)。"""
        required = list(item["required_tests"])
        if not required:
            return True, None, "", []
        missing: list[str] = []
        failed: list[str] = []
        matched_notes: list[str] = []
        for spec in required:
            mod, _, fn = spec.partition("::")
            hits = []
            for tc in self.junit:
                classname = str(tc.get("classname") or "")
                name = str(tc.get("name") or "")
                if (classname == mod or classname.startswith(mod + ".")) and (
                    name == fn or name.startswith(fn + "[")
                ):
                    hits.append(tc)
            if not hits:
                missing.append(spec)
                continue
            if any(str(tc.get("status")) != "passed" for tc in hits):
                failed.append(spec)
            else:
                matched_notes.append(spec)
        if missing:
            return (
                False,
                "missing_evidence",
                f"junit 缺少必需测试证据：{', '.join(missing)}",
                matched_notes,
            )
        if failed:
            return (
                False,
                "test_failed",
                f"必需测试未通过/被跳过：{', '.join(failed)}",
                matched_notes,
            )
        return True, None, "", matched_notes

    def _lint_for(
        self, rules: Sequence[str]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        hits = [f for f in self.lint_unwaived if f["rule"] in rules]
        applied = [a for a in self.lint_applied if a["rule"] in rules]
        expired = [e for e in self.lint_expired if e["rule"] in rules]
        return hits, applied, expired

    def _lint_source_ok(self, metrics: Mapping[str, Any]) -> tuple[bool, str | None, str]:
        """检查策略源/扫描文件数；返回 (ok, code, msg)。"""
        if self.strategy_source_missing:
            return (
                False,
                "strategy_source_missing",
                ("manifest 声明的策略源文件未找到（strategy_paths 缺失/为空或模块不存在）"),
            )
        if self.scanned_files <= 0:
            return False, "no_source_scanned", "lint 扫描文件数为 0（空跑不得通过）"
        return True, None, ""

    def _n_available(self) -> bool:
        return bool(self.n.get("available")) and _is_int(self.n.get("used"))

    def _inference_inputs(self) -> tuple[list[float], int, float, float] | None:
        eff = _effective_returns(self.snapshots)
        ann = self.analysis_cfg.get("annualization_factor", _DEFAULT_ANNUALIZATION)
        ann_f = float(ann) if _is_num(ann) and float(ann) > 0 else _DEFAULT_ANNUALIZATION
        rf = self.analysis_cfg.get("risk_free_rate", 0.0)
        rf_f = float(rf) if _is_num(rf) else 0.0
        return eff, len(eff), ann_f, rf_f

    # ── 逐条 ──
    def item_1(self, item: Mapping[str, Any]) -> dict[str, Any]:
        ok, code, reason, _ = self._required_tests_ok(item)
        if not ok:
            return _row(item, "FAIL", reason_code=code, reason=reason)
        return _row(
            item,
            "PASS",
            metrics={"pnl_tol_nav": 0.0001, "no_panic": True},
        )

    def item_2(self, item: Mapping[str, Any]) -> dict[str, Any]:
        ok, code, reason, _ = self._required_tests_ok(item)
        m = {"new_stock_rule": "universe_filter+quality_cc2_disclosure_only"}
        if not ok:
            return _row(item, "FAIL", reason_code=code, reason=reason, metrics=m)
        return _row(item, "PASS", metrics=m)

    def item_3(self, item: Mapping[str, Any]) -> dict[str, Any]:
        metrics: dict[str, Any] = {
            "price_view": self.price_view,
            "price_view_source": (
                "manifest.config_effective.run.price_view"
                if self.run_cfg.get("price_view")
                else "schema_default"
            ),
        }
        ok, code, reason, _ = self._required_tests_ok(item)
        if not ok:
            return _row(item, "FAIL", reason_code=code, reason=reason, metrics=metrics)
        source_ok, source_code, source_msg = self._lint_source_ok(metrics)
        if not source_ok:
            return _row(item, "FAIL", reason_code=source_code, reason=source_msg, metrics=metrics)
        hits, applied, expired = self._lint_for(("ADJ_PRICE_FIELD",))
        metrics.update(
            {
                "lint_findings": hits,
                "whitelist_applied": applied,
                "whitelist_expired": expired,
            }
        )
        if hits:
            return _row(
                item,
                "FAIL",
                reason_code="lint_findings",
                reason=(
                    f"ADJ_PRICE_FIELD 未豁免命中 {len(hits)} 处："
                    + ", ".join(f"{h['path']}:{h['line']}" for h in hits[:5])
                ),
                metrics=metrics,
            )
        if self.price_view == "nominal":
            return _row(item, "PASS", metrics=metrics)
        summary, fail = _waiver_for(self.signoffs, 3)
        if summary is not None:
            return _row(
                item,
                "WAIVED",
                reason_code=None,
                reason=f"price_view={self.price_view} 经 risk WAIVED",
                metrics=metrics,
                signoff=summary,
            )
        if fail is not None:
            return _row(
                item,
                "FAIL",
                reason_code=fail[0],
                reason=fail[1],
                metrics=metrics,
                signoff=None,
            )
        return _row(
            item,
            "FAIL",
            reason_code="price_view_adjusted",
            reason=(
                f"price_view={self.price_view}（qfq 价格水平喂给策略）不满足「未复权价格水平」；"
                "须切换 nominal 或提交 risk WAIVED 签字"
            ),
            metrics=metrics,
        )

    def item_4(self, item: Mapping[str, Any]) -> dict[str, Any]:
        vpp = (self.exec_cfg.get("handler_params") or {}).get("volume_participation")
        if vpp is None and isinstance(self.exec_cfg.get("handler_params"), Mapping):
            vpp = self.exec_cfg["handler_params"].get("volume_participation")
        metrics: dict[str, Any] = {
            "cost_model": self.cost_model,
            "slippage_model": self.slippage_model,
            "vpp": _num(vpp) if vpp is not None else None,
            "component_switchable": (
                "flat_rate: commission_rate/stamp_duty_rate/transfer_rate 可分别置零"
                "（tiered_v1 分段内不可单项关）"
            ),
            "spread_model": "not_modeled",
            "overnight_rate": "not_applicable_cash",
        }
        ok, code, reason, _ = self._required_tests_ok(item)
        if not ok:
            return _row(item, "FAIL", reason_code=code, reason=reason, metrics=metrics)
        if self.cost_model == "zero":
            return _row(
                item,
                "FAIL",
                reason_code="cost_model_zero",
                reason="cost_model=zero（零费用基线）不满足成本按现实规则扣除",
                metrics=metrics,
            )
        if self.cost_model not in ("flat_rate", "tiered_v1"):
            return _row(
                item,
                "FAIL",
                reason_code="cost_model_unknown",
                reason=f"未知 cost_model={self.cost_model}",
                metrics=metrics,
            )
        summary, fail = _waiver_for(
            self.signoffs, 4, keywords=("分项", "价差", "跨夜"), require_all=True
        )
        if summary is not None:
            return _row(
                item,
                "WAIVED",
                reason=(
                    "模型级独立开关已成立；分项级仅 flat_rate 可分别置零、买卖价差无独立项、"
                    "跨夜利率现金账户 N/A（risk WAIVED）"
                ),
                metrics=metrics,
                signoff=summary,
            )
        if fail is not None:
            return _row(item, "FAIL", reason_code=fail[0], reason=fail[1], metrics=metrics)
        return _row(
            item,
            "FAIL",
            reason_code="missing_signoff",
            reason="成本已知限制（分项级/价差/跨夜）须 risk WAIVED 签字（理由含分项级/价差/跨夜口径）",
            metrics=metrics,
        )

    def item_5(self, item: Mapping[str, Any]) -> dict[str, Any]:
        data, err = _evidence_entry(self.evidence, "na_5_margin.json")
        if err:
            return _row(item, "FAIL", reason_code=err[0], reason=err[1])
        assert data is not None
        schema_err = _validate_na_margin("na_5_margin.json", data)
        if schema_err:
            return _row(item, "FAIL", reason_code=schema_err[0], reason=schema_err[1])
        summaries, sign_err = _require_signoffs(
            self.signoffs, 5, [("risk", "NOT_APPLICABLE"), ("strategy_owner", "NOT_APPLICABLE")]
        )
        if sign_err:
            return _row(item, "FAIL", reason_code=sign_err[0], reason=sign_err[1])
        return _row(
            item,
            "NOT_APPLICABLE",
            reason="现金账户：无融资/杠杆/保证金/强平（账户类型声明 cash + 理由 + 双角色签字）",
            metrics={"account_type": "cash", "leverage": False, "margin": False},
            signoff=summaries,
        )

    def item_6(self, item: Mapping[str, Any]) -> dict[str, Any]:
        extra_tables = list(((self.config.get("data") or {}).get("extra_tables")) or [])
        m = {
            "time_field": "available_at",
            "knowledge_time_mapping": "available_at≡knowledge_time",
            "extra_tables": extra_tables,
        }
        ok, code, reason, _ = self._required_tests_ok(item)
        if not ok:
            return _row(item, "FAIL", reason_code=code, reason=reason, metrics=m)
        return _row(item, "PASS", metrics=m)

    def item_7(self, item: Mapping[str, Any]) -> dict[str, Any]:
        ok, code, reason, _ = self._required_tests_ok(item)
        if not ok:
            return _row(item, "FAIL", reason_code=code, reason=reason)
        return _row(
            item,
            "PASS",
            metrics={"available_at_rule": "announcement_date + 1 交易日"},
        )

    def item_8(self, item: Mapping[str, Any]) -> dict[str, Any]:
        m = {
            "index_member_all": "not_wired",
            "credit_rating_available": False,
            "esg_available": False,
        }
        ok, code, reason, _ = self._required_tests_ok(item)
        if not ok:
            return _row(item, "FAIL", reason_code=code, reason=reason, metrics=m)
        data, err = _evidence_entry(self.evidence, "na_8_rating_esg.json")
        if err:
            return _row(item, "FAIL", reason_code=err[0], reason=err[1], metrics=m)
        assert data is not None
        schema_err = _validate_na_rating_esg("na_8_rating_esg.json", data)
        if schema_err:
            return _row(item, "FAIL", reason_code=schema_err[0], reason=schema_err[1], metrics=m)
        summaries, sign_err = _require_signoffs(
            self.signoffs, 8, [("risk", "WAIVED"), ("strategy_owner", "WAIVED")]
        )
        if sign_err:
            return _row(item, "FAIL", reason_code=sign_err[0], reason=sign_err[1], metrics=m)
        return _row(
            item,
            "WAIVED",
            reason="行业/指数 PIT 测试通过；信用评级/ESG 数据源未接入（N/A 盘点+双角色 WAIVED 签字）",
            metrics=m,
            signoff=summaries,
        )

    def item_9(self, item: Mapping[str, Any]) -> dict[str, Any]:
        metrics: dict[str, Any] = {}
        source_ok, source_code, source_msg = self._lint_source_ok(metrics)
        if not source_ok:
            return _row(
                item,
                "FAIL",
                reason_code=source_code,
                reason=source_msg,
                metrics={"scanned_files": self.scanned_files},
            )
        hits, applied, expired = self._lint_for(
            ("FULL_SAMPLE_STAT", "SCALER_FIT", "WINSORIZE_FULL")
        )
        metrics = {
            "scanned_files": self.scanned_files,
            "lint_findings": hits,
            "whitelist_applied": applied,
            "whitelist_expired": expired,
            "whitelist_source": self.whitelist_source,
            "whitelist_warnings": self.lint_warnings,
        }
        if hits:
            return _row(
                item,
                "FAIL",
                reason_code="lint_findings",
                reason=(
                    f"全样本统计/缩放/winsorize 未豁免命中 {len(hits)} 处："
                    + ", ".join(f"{h['path']}:{h['line']}:{h['rule']}" for h in hits[:5])
                ),
                metrics=metrics,
            )
        return _row(item, "PASS", metrics=metrics)

    def item_10(self, item: Mapping[str, Any]) -> dict[str, Any]:
        ok, code, reason, _ = self._required_tests_ok(item)
        if not ok:
            return _row(item, "FAIL", reason_code=code, reason=reason)
        source_ok, source_code, source_msg = self._lint_source_ok({})
        if not source_ok:
            return _row(
                item,
                "FAIL",
                reason_code=source_code,
                reason=source_msg,
                metrics={"scanned_files": self.scanned_files},
            )
        hits, applied, expired = self._lint_for(("ROLLING_NO_MIN_PERIODS",))
        metrics = {
            "scanned_files": self.scanned_files,
            "lint_findings": hits,
            "whitelist_applied": applied,
            "whitelist_expired": expired,
        }
        if hits:
            return _row(
                item,
                "FAIL",
                reason_code="lint_findings",
                reason=(
                    f"rolling/expanding 缺 min_periods 未豁免命中 {len(hits)} 处："
                    + ", ".join(f"{h['path']}:{h['line']}" for h in hits[:5])
                ),
                metrics=metrics,
            )
        return _row(item, "PASS", metrics=metrics)

    def item_11(self, item: Mapping[str, Any]) -> dict[str, Any]:
        ok, code, reason, _ = self._required_tests_ok(item)
        if not ok:
            return _row(item, "FAIL", reason_code=code, reason=reason)
        created: dict[str, str] = {}
        for ev in self.events:
            payload = ev.get("payload") if isinstance(ev.get("payload"), Mapping) else {}
            if ev.get("kind") in (None, "order_submitted", "order_rejected"):
                order = payload.get("order") if isinstance(payload, Mapping) else None
                if isinstance(order, Mapping):
                    oid = order.get("order_id")
                    if oid is not None and order.get("created_at") is not None:
                        created[str(oid)] = str(order.get("created_at"))
        violations: list[str] = []
        unjoinable: list[str] = []
        checked = 0
        for lineno, fill in enumerate(self.fills, 1):
            oid = fill.get("order_id")
            fill_date = fill.get("fill_date")
            if oid is None or fill_date is None:
                unjoinable.append(f"fill#{lineno}:order_id={oid!r},fill_date={fill_date!r}")
                continue
            c = created.get(str(oid))
            if c is None:
                unjoinable.append(f"fill#{lineno}:order_id={oid!r} 无 order.created_at")
                continue
            checked += 1
            if not str(c) < str(fill_date):
                violations.append(f"{oid}:{c}>={fill_date}")
        metrics = {
            "n_fills": len(self.fills),
            "n_timestamp_checked": checked,
            "n_unjoinable": len(unjoinable),
            "unjoinable_fills": unjoinable[:20],
            "violations": violations[:20],
            "n_violations": len(violations),
            "decision_field": "created_at",
            "execution_field": "fill_date",
        }
        if violations:
            return _row(
                item,
                "FAIL",
                reason_code="timestamp_order_violation",
                reason=f"created_at < fill_date 违规 {len(violations)} 笔：{', '.join(violations[:5])}",
                metrics=metrics,
            )
        if unjoinable:
            return _row(
                item,
                "FAIL",
                reason_code="missing_evidence",
                reason=(
                    f"events 缺 created_at 可联查：checked={checked}/"
                    f"unjoinable={len(unjoinable)}/n_fills={len(self.fills)}；"
                    + "; ".join(unjoinable[:5])
                ),
                metrics=metrics,
            )
        return _row(item, "PASS", metrics=metrics)

    def item_12(self, item: Mapping[str, Any]) -> dict[str, Any]:
        ok, code, reason, _ = self._required_tests_ok(item)
        if not ok:
            return _row(item, "FAIL", reason_code=code, reason=reason)
        return _row(
            item,
            "PASS",
            metrics={"strategy_level_alignment": "fixture_test"},
        )

    def item_13(self, item: Mapping[str, Any]) -> dict[str, Any]:
        source_ok, source_code, source_msg = self._lint_source_ok({})
        if not source_ok:
            return _row(item, "FAIL", reason_code=source_code, reason=source_msg)
        hits, _applied, _expired = self._lint_for(("BFILL_FFILL",))
        if hits:
            return _row(
                item,
                "FAIL",
                reason_code="lint_findings",
                reason=(
                    f"bfill/ffill 未豁免命中 {len(hits)} 处："
                    + ", ".join(f"{h['path']}:{h['line']}" for h in hits[:5])
                ),
                metrics={"lint_findings": hits},
            )
        data, err = _evidence_entry(self.evidence, "fill_policy.json")
        if err:
            return _row(item, "FAIL", reason_code=err[0], reason=err[1])
        assert data is not None
        schema_err = _validate_fill_policy("fill_policy.json", data)
        if schema_err:
            return _row(item, "FAIL", reason_code=schema_err[0], reason=schema_err[1])
        policy_metrics = {
            "policy": data.get("policy"),
            "scope": data.get("scope"),
            "covers_future_observations": data.get("covers_future_observations"),
        }
        if data.get("policy") == "none":
            return _row(item, "PASS", metrics=policy_metrics)
        for_records = _signoff_records_for(self.signoffs, 13)
        invalid = [r for r in for_records if not r["ok"]]
        if invalid:
            return _row(
                item,
                "FAIL",
                reason_code=invalid[0]["reason_code"],
                reason=invalid[0]["message"],
                metrics=policy_metrics,
            )
        valid = [
            r
            for r in for_records
            if r["ok"] and r["role"] == "strategy_owner" and r["decision"] in ("PASS", "WAIVED")
        ]
        if valid:
            r = valid[0]
            status = "PASS" if r["decision"] == "PASS" else "WAIVED"
            return _row(
                item,
                status,
                reason=f"fill_policy={data.get('policy')}（strategy_owner {r['decision']}）"
                if status == "WAIVED"
                else "",
                metrics=policy_metrics,
                signoff=dict(r["summary"]),
            )
        return _row(
            item,
            "FAIL",
            reason_code="missing_signoff",
            reason=f"fill_policy={data.get('policy')}（非 none）须 strategy_owner 有效签字",
            metrics=policy_metrics,
        )

    def item_14(self, item: Mapping[str, Any]) -> dict[str, Any]:
        ok, code, reason, _ = self._required_tests_ok(item)
        if not ok:
            return _row(item, "FAIL", reason_code=code, reason=reason)
        data, err = _evidence_entry(self.evidence, "coverage_report.json")
        if err:
            return _row(item, "FAIL", reason_code=err[0], reason=err[1])
        assert data is not None
        schema_err = _validate_coverage("coverage_report.json", data, run_id=self.run_id)
        if schema_err:
            return _row(item, "FAIL", reason_code=schema_err[0], reason=schema_err[1])
        return _row(
            item,
            "PASS",
            metrics={
                "universe": data.get("universe"),
                "n_listed_total": data.get("n_listed_total"),
                "n_delisted_included": data.get("n_delisted_included"),
                "n_delisted_missing": data.get("n_delisted_missing"),
                "reconciled": data.get("reconciled"),
            },
        )

    def item_15(self, item: Mapping[str, Any]) -> dict[str, Any]:
        data, err = _evidence_entry(self.evidence, "na_15_identifier.json")
        if err:
            return _row(item, "FAIL", reason_code=err[0], reason=err[1])
        assert data is not None
        schema_err = _validate_na_identifier("na_15_identifier.json", data)
        if schema_err:
            return _row(item, "FAIL", reason_code=schema_err[0], reason=schema_err[1])
        summaries, sign_err = _require_signoffs(
            self.signoffs, 15, [("risk", "NOT_APPLICABLE"), ("strategy_owner", "NOT_APPLICABLE")]
        )
        if sign_err:
            return _row(item, "FAIL", reason_code=sign_err[0], reason=sign_err[1])
        return _row(
            item,
            "NOT_APPLICABLE",
            reason="本地库无 CUSIP/ISIN 映射（ts_code 主键）+ 盘点证据 + 双角色签字",
            metrics={"primary_key": "ts_code", "cusip_isin_available": False},
            signoff=summaries,
        )

    def item_16(self, item: Mapping[str, Any]) -> dict[str, Any]:
        ok, code, reason, _ = self._required_tests_ok(item)
        if not ok:
            return _row(item, "FAIL", reason_code=code, reason=reason, metrics=dict(self.n))
        if self.ledger_error:
            return _row(
                item,
                "FAIL",
                reason_code="invalid_ledger",
                reason=f"台账不可读（fail-loud）：{self.ledger_error}",
                metrics=dict(self.n),
            )
        if int(self.n.get("records_for_strategy") or 0) < 1:
            return _row(
                item,
                "FAIL",
                reason_code="ledger_missing",
                reason="台账中无本策略记录（experiments.jsonl 缺失或无该 strategy 行）",
                metrics=dict(self.n),
            )
        if not self._n_available():
            return _row(
                item,
                "FAIL",
                reason_code="n_unavailable",
                reason="台账无 counted_in_N 记录（N 不可用；禁止默认 N=1）",
                metrics=dict(self.n),
            )
        return _row(item, "PASS", metrics=dict(self.n))

    def item_17(self, item: Mapping[str, Any]) -> dict[str, Any]:
        ok, code, reason, _ = self._required_tests_ok(item)
        if not ok:
            return _row(item, "FAIL", reason_code=code, reason=reason, metrics=dict(self.n))
        m = dict(self.n)
        if not self._n_available():
            return _row(
                item,
                "FAIL",
                reason_code="n_unavailable",
                reason="N 不可用（缺台账或 counted_in_N 为零；禁止默认 N=1）",
                metrics=m,
            )
        used = self.n.get("used")
        narrow = int(self.n.get("narrow") or 0)
        broad = int(self.n.get("broad") or 0)
        if not _is_int(used) or used != max(narrow, broad):
            return _row(
                item,
                "FAIL",
                reason_code="n_unavailable",
                reason=f"used={used!r} != max(narrow={narrow}, broad={broad})",
                metrics=m,
            )
        return _row(
            item,
            "PASS",
            metrics={
                **m,
                "narrow_definition": "本策略本报告选择过程试验数",
                "broad_definition": "团队/历史累计全部试验数",
            },
        )

    def _inference_moments(
        self,
    ) -> tuple[dict[str, float] | None, tuple[str, str] | None]:
        inputs = self._inference_inputs()
        if inputs is None:
            return None, ("insufficient_data", "缺少 snapshots")
        eff, n_periods, ann, rf = inputs
        if not self.snapshots or n_periods < 3:
            return None, (
                "insufficient_data",
                f"有效日收益样本不足（{n_periods} < 3），偏度/峰度与 PSR/DSR 不可算",
            )
        try:
            n_obs, sr_period, skew, kurt = inference.sharpe_moments(eff)
        except ValueError as exc:
            return None, ("insufficient_data", f"sharpe_moments 失败：{exc}")
        return (
            {
                "n_periods": float(n_obs),
                "sr_period": float(sr_period),
                "skew": float(skew),
                "kurt": float(kurt),
                "annualization_factor": ann,
                "risk_free_rate": rf,
                "sr_annual": float(sr_period) * math.sqrt(ann),
            },
            None,
        )

    def item_18(self, item: Mapping[str, Any]) -> dict[str, Any]:
        ok, code, reason, _ = self._required_tests_ok(item)
        if not ok:
            return _row(item, "FAIL", reason_code=code, reason=reason, metrics=dict(self.n))
        base = dict(self.n)
        if not self._n_available():
            return _row(
                item,
                "FAIL",
                reason_code="n_unavailable",
                reason="N 不可用（缺台账或 counted_in_N 为零；禁止默认 N=1）",
                metrics=base,
            )
        moments, err = self._inference_moments()
        if err:
            return _row(item, "FAIL", reason_code=err[0], reason=err[1], metrics=base)
        assert moments is not None
        n_periods = int(moments["n_periods"])
        sr_period = moments["sr_period"]
        skew = moments["skew"]
        kurt = moments["kurt"]
        n_used = int(self.n["used"])
        try:
            psr_zero = float(
                inference.probabilistic_sharpe(
                    sr_period, sr0=0.0, n_periods=n_periods, skew=skew, kurt=kurt
                )
            )
            dsr = float(
                inference.deflated_sharpe(
                    sr_period, n_periods=n_periods, skew=skew, kurt=kurt, n_trials=n_used
                )
            )
        except (ValueError, ZeroDivisionError) as exc:
            return _row(
                item,
                "FAIL",
                reason_code="insufficient_data",
                reason=f"PSR/DSR 计算失败：{exc}",
                metrics=base,
            )
        metrics = {
            "psr_zero": psr_zero,
            "dsr": dsr,
            "n_narrow": self.n.get("narrow"),
            "n_broad": self.n.get("broad"),
            "n_used": n_used,
            "sr_period": sr_period,
            "sr_annual": moments["sr_annual"],
            "n_periods": n_periods,
            "skew": skew,
            "kurt": kurt,
            "rf_unadjusted": True,
        }
        if psr_zero >= 0.95 and dsr >= 0.95:
            return _row(item, "PASS", metrics=metrics)
        summary, fail = _waiver_for(self.signoffs, 18)
        reason = f"PSR(0)={psr_zero:.4f} / DSR(N={n_used})={dsr:.4f} 未同时 ≥0.95"
        if summary is not None:
            return _row(item, "WAIVED", reason=reason, metrics=metrics, signoff=summary)
        if fail is not None:
            return _row(
                item,
                "FAIL",
                reason_code=fail[0],
                reason=f"{fail[1]}（{reason}）",
                metrics=metrics,
            )
        return _row(item, "FAIL", reason_code="threshold_exceeded", reason=reason, metrics=metrics)

    def item_19(self, item: Mapping[str, Any]) -> dict[str, Any]:
        ok, code, reason, _ = self._required_tests_ok(item)
        if not ok:
            return _row(item, "FAIL", reason_code=code, reason=reason, metrics=dict(self.n))
        base = dict(self.n)
        if not self._n_available():
            return _row(
                item,
                "FAIL",
                reason_code="n_unavailable",
                reason="N 不可用（缺台账或 counted_in_N 为零；禁止默认 N=1）",
                metrics=base,
            )
        moments, err = self._inference_moments()
        if err:
            return _row(item, "FAIL", reason_code=err[0], reason=err[1], metrics=base)
        assert moments is not None
        n_periods = int(moments["n_periods"])
        sr_period = moments["sr_period"]
        n_used = int(self.n["used"])
        try:
            e_max = float(
                inference.expected_max_sharpe(
                    n_periods=n_periods,
                    skew=moments["skew"],
                    kurt=moments["kurt"],
                    sr=sr_period,
                    n_trials=n_used,
                )
            )
        except (ValueError, ZeroDivisionError) as exc:
            return _row(
                item,
                "FAIL",
                reason_code="insufficient_data",
                reason=f"expected_max_sharpe 失败：{exc}",
                metrics=base,
            )
        ann = moments["annualization_factor"]
        metrics = {
            "sr_period": sr_period,
            "sr_annual": moments["sr_annual"],
            "e_max_sr_period": e_max,
            "e_max_sr_annual": e_max * math.sqrt(ann),
            "n_used": n_used,
        }
        if sr_period > e_max:
            return _row(item, "PASS", metrics=metrics)
        reason = f"sr_period={sr_period:.6f} 未超过 zero-skill 上界 E[max SR]={e_max:.6f}"
        summary, fail = _waiver_for(self.signoffs, 19)
        if summary is not None:
            return _row(item, "WAIVED", reason=reason, metrics=metrics, signoff=summary)
        if fail is not None:
            return _row(
                item,
                "FAIL",
                reason_code=fail[0],
                reason=f"{fail[1]}（{reason}）",
                metrics=metrics,
            )
        return _row(item, "FAIL", reason_code="threshold_exceeded", reason=reason, metrics=metrics)

    def _is_sharpe(self) -> float | None:
        return _num(self.metrics.get("sharpe_ratio"))

    def item_20(self, item: Mapping[str, Any]) -> dict[str, Any]:
        ok, code, reason, _ = self._required_tests_ok(item)
        if not ok:
            return _row(item, "FAIL", reason_code=code, reason=reason)
        folds, wf_err = _walkforward_valid_folds(self.evidence)
        if wf_err:
            return _row(item, "FAIL", reason_code=wf_err[0], reason=wf_err[1])
        assert folds is not None
        is_sharpe = self._is_sharpe()
        if is_sharpe is None:
            return _row(
                item,
                "FAIL",
                reason_code="insufficient_data",
                reason="metrics.json 缺 sharpe_ratio（IS 不可算）",
            )
        n = len(folds)

        def fold_mean(key: str) -> float:
            return sum(f[key] for f in folds) / n

        oos_sharpe = fold_mean("sharpe_ratio")
        aux: dict[str, dict[str, Any]] = {}
        criteria: dict[str, bool] = {}
        criteria["abs_diff_lt_1"] = abs(is_sharpe - oos_sharpe) < 1.0
        criteria["sharpe_same_sign"] = is_sharpe * oos_sharpe >= 0.0
        is_win = _num(self.metrics.get("win_rate"))
        oos_win = fold_mean("win_rate")
        criteria["win_rate"] = is_win is not None and abs(oos_win - is_win) <= 0.10
        aux["win_rate"] = {"is": is_win, "oos": oos_win, "pass": criteria["win_rate"]}
        is_plr = _num(self.metrics.get("profit_loss_ratio"))
        oos_plr = fold_mean("profit_loss_ratio")
        if is_plr is None:
            plr_ok = False
        elif is_plr == 0.0:
            plr_ok = (oos_plr >= 0.0) and abs(oos_plr) <= 0.10
        else:
            ratio = oos_plr / is_plr
            plr_ok = is_plr * oos_plr >= 0.0 and 0.5 <= ratio <= 2.0
        criteria["profit_loss_ratio"] = plr_ok
        aux["profit_loss_ratio"] = {"is": is_plr, "oos": oos_plr, "pass": plr_ok}
        is_mdd = _num(self.metrics.get("max_drawdown"))
        oos_mdd = fold_mean("max_drawdown")
        mdd_ok = (
            is_mdd is not None
            and is_mdd <= 0.0
            and oos_mdd <= 0.0
            and abs(oos_mdd - is_mdd) <= 0.10
        )
        criteria["max_drawdown"] = mdd_ok
        aux["max_drawdown"] = {"is": is_mdd, "oos": oos_mdd, "pass": mdd_ok}
        metrics = {
            "is_sharpe": is_sharpe,
            "oos_sharpe": oos_sharpe,
            "abs_diff": abs(is_sharpe - oos_sharpe),
            "aux": aux,
            "n_folds": n,
            "criteria": criteria,
        }
        if all(criteria.values()):
            return _row(item, "PASS", metrics=metrics)
        failed = [k for k, v in criteria.items() if not v]
        reason = f"IS/OOS 一致性判据未满足：{', '.join(failed)}"
        summary, fail = _waiver_for(self.signoffs, 20)
        if summary is not None:
            return _row(item, "WAIVED", reason=reason, metrics=metrics, signoff=summary)
        if fail is not None:
            return _row(
                item,
                "FAIL",
                reason_code=fail[0],
                reason=f"{fail[1]}（{reason}）",
                metrics=metrics,
            )
        return _row(item, "FAIL", reason_code="threshold_exceeded", reason=reason, metrics=metrics)

    def item_21(self, item: Mapping[str, Any]) -> dict[str, Any]:
        ok, code, reason, _ = self._required_tests_ok(item)
        if not ok:
            return _row(item, "FAIL", reason_code=code, reason=reason)
        data, err = _evidence_entry(self.evidence, "optimize_report.json")
        if err:
            return _row(item, "FAIL", reason_code="missing_evidence", reason=err[1])
        assert data is not None
        n_trials = data.get("n_trials")
        if not _is_int(n_trials) or n_trials < 1:
            return _row(
                item,
                "FAIL",
                reason_code="missing_evidence",
                reason=f"optimize_report.json: n_trials 须为 int≥1，得 {n_trials!r}",
            )
        pert = data.get("perturbation")
        if not isinstance(pert, Mapping):
            return _row(
                item,
                "FAIL",
                reason_code="missing_evidence",
                reason="optimize_report.json: 缺 perturbation 块（--perturb 0.1）",
            )
        deltas = pert.get("deltas")
        if not isinstance(deltas, list) or not any(
            _is_num(d) and abs(float(d) - 0.1) < 1e-9 for d in deltas
        ):
            return _row(
                item,
                "FAIL",
                reason_code="missing_evidence",
                reason=f"optimize_report.json: perturbation.deltas 不含 0.1（得 {deltas!r}）",
            )
        points = pert.get("points")
        n_points = pert.get("n_points")
        if not isinstance(points, list) or not points or not _is_int(n_points) or n_points < 1:
            return _row(
                item,
                "FAIL",
                reason_code="missing_evidence",
                reason="optimize_report.json: perturbation.points 为空或 n_points 非法",
            )
        sensitive = pert.get("sensitive")
        if sensitive is None:
            return _row(
                item,
                "FAIL",
                reason_code="insufficient_data",
                reason="optimize_report.json: perturbation.sensitive 为 null（数据不足）",
            )
        if not isinstance(sensitive, bool):
            return _row(
                item,
                "FAIL",
                reason_code="missing_evidence",
                reason=f"optimize_report.json: sensitive 须为 bool，得 {sensitive!r}",
            )
        rel_deg = pert.get("relative_degradation")
        if rel_deg is not None and not _is_num(rel_deg):
            return _row(
                item,
                "FAIL",
                reason_code="missing_evidence",
                reason="optimize_report.json: relative_degradation 须为数值或 null",
            )
        coverage = pert.get("coverage")
        cov_out: dict[str, Any] = dict(coverage) if isinstance(coverage, Mapping) else {}
        all_covered = cov_out.get("all_numeric_params_covered") is True
        metrics = {
            "deltas": list(deltas),
            "sensitive": sensitive,
            "relative_degradation": _num(rel_deg),
            "n_points": n_points,
            "coverage": cov_out
            or {"all_numeric_params_covered": False, "params_tested": [], "params_total": 0},
        }
        fail_reason: str | None = None
        fail_code = ""
        if sensitive:
            fail_code, fail_reason = "sensitive_parameter", "参数扰动敏感（sensitive=true）"
        elif not all_covered:
            fail_code, fail_reason = "missing_coverage", "扰动未覆盖全部数值参数（仅 top1）"
        if fail_reason is not None:
            summary, fail = _waiver_for(self.signoffs, 21)
            if summary is not None:
                return _row(item, "WAIVED", reason=fail_reason, metrics=metrics, signoff=summary)
            if fail is not None:
                return _row(
                    item,
                    "FAIL",
                    reason_code=fail[0],
                    reason=f"{fail[1]}（{fail_reason}）",
                    metrics=metrics,
                )
            return _row(item, "FAIL", reason_code=fail_code, reason=fail_reason, metrics=metrics)
        return _row(item, "PASS", metrics=metrics)

    def item_22(self, item: Mapping[str, Any]) -> dict[str, Any]:
        ok, code, reason, _ = self._required_tests_ok(item)
        if not ok:
            return _row(item, "FAIL", reason_code=code, reason=reason)
        computed = _monthly_top5_metrics(self.snapshots)
        if int(computed.get("n_months") or 0) == 0:
            return _row(
                item,
                "FAIL",
                reason_code="missing_evidence",
                reason="snapshots 为空：月度收益不可算",
            )
        share = computed.get("top5_share")
        metrics = {
            "n_months": computed["n_months"],
            "n_positive_months": computed["n_positive_months"],
            "top5_months": computed["top5_months"],
            "top5_sum": computed["top5_sum"],
            "total_return": computed["total_return"],
            "top5_share": share,
            "threshold": 0.50,
        }
        total = float(computed["total_return"])
        n_pos = int(computed["n_positive_months"])
        fail_code = ""
        fail_reason = ""
        if total <= 0.0:
            fail_code, fail_reason = "non_positive_total_return", f"total_return={total:.6f} <= 0"
        elif n_pos < 5:
            fail_code, fail_reason = (
                "insufficient_positive_months",
                f"正贡献月仅 {n_pos} 个（<5）",
            )
        elif share is None or float(share) > 0.50:
            fail_code = "threshold_exceeded"
            fail_reason = f"top5 正贡献占比 {share!r} 超过 0.50"
        if not fail_code:
            return _row(item, "PASS", metrics=metrics)
        summary, fail = _waiver_for(self.signoffs, 22)
        if summary is not None:
            return _row(item, "WAIVED", reason=fail_reason, metrics=metrics, signoff=summary)
        if fail is not None:
            return _row(
                item,
                "FAIL",
                reason_code=fail[0],
                reason=f"{fail[1]}（{fail_reason}）",
                metrics=metrics,
            )
        return _row(item, "FAIL", reason_code=fail_code, reason=fail_reason, metrics=metrics)

    def item_23(self, item: Mapping[str, Any]) -> dict[str, Any]:
        if not self.snapshots:
            return _row(item, "FAIL", reason_code="missing_evidence", reason="snapshots 为空")
        moments, err = self._inference_moments()
        if err:
            return _row(item, "FAIL", reason_code=err[0], reason=err[1])
        assert moments is not None
        dd = _drawdown_recovery_metrics(self.snapshots)
        metrics = {
            "skew": moments["skew"],
            "kurt": moments["kurt"],
            "max_drawdown": dd["max_drawdown"],
            "longest_underwater_days": dd["longest_underwater_days"],
            "max_recovery_days": dd["max_recovery_days"],
            "unrecovered_days": dd["unrecovered_days"],
            "n_snapshots": dd["n_snapshots"],
        }
        return _row(item, "PASS", metrics=metrics)

    def item_24(self, item: Mapping[str, Any]) -> dict[str, Any]:
        ok, code, reason, _ = self._required_tests_ok(item)
        if not ok:
            return _row(item, "FAIL", reason_code=code, reason=reason)
        folds, wf_err = _walkforward_valid_folds(self.evidence)
        if wf_err:
            return _row(item, "FAIL", reason_code=wf_err[0], reason=wf_err[1])
        assert folds is not None
        fold_sharpes = [f["sharpe_ratio"] for f in folds]
        oos_mean = sum(fold_sharpes) / len(fold_sharpes)
        metrics = {
            "oos_mean_sharpe": oos_mean,
            "fold_sharpes": fold_sharpes,
            "n_folds": len(fold_sharpes),
        }
        if oos_mean == 0.0:
            return _row(
                item,
                "FAIL",
                reason_code="direction_inconsistent",
                reason="OOS 折均值 Sharpe 为 0，方向不可判",
                metrics=metrics,
            )
        direction = 1 if oos_mean > 0.0 else -1
        metrics["direction"] = direction
        bad = [s for s in fold_sharpes if direction * s <= 0.0]
        if not bad:
            return _row(item, "PASS", metrics=metrics)
        reason = (
            f"方向一致性失败：direction={direction}，{len(bad)}/{len(fold_sharpes)} 折反向/为 0"
        )
        summary, fail = _waiver_for(self.signoffs, 24)
        if summary is not None:
            return _row(item, "WAIVED", reason=reason, metrics=metrics, signoff=summary)
        if fail is not None:
            return _row(
                item,
                "FAIL",
                reason_code=fail[0],
                reason=f"{fail[1]}（{reason}）",
                metrics=metrics,
            )
        return _row(
            item, "FAIL", reason_code="direction_inconsistent", reason=reason, metrics=metrics
        )

    def item_25(self, item: Mapping[str, Any]) -> dict[str, Any]:
        ok, code, reason, _ = self._required_tests_ok(item)
        if not ok:
            return _row(item, "FAIL", reason_code=code, reason=reason, metrics=dict(self.n))
        base = dict(self.n)
        if not self._n_available():
            return _row(
                item,
                "FAIL",
                reason_code="n_unavailable",
                reason="N 不可用（缺台账或 counted_in_N 为零；禁止默认 N=1）",
                metrics=base,
            )
        data, err = _evidence_entry(self.evidence, "nested_cv.json")
        if err:
            return _row(item, "FAIL", reason_code="missing_evidence", reason=err[1], metrics=base)
        assert data is not None
        schema_err = _validate_nested_cv("nested_cv.json", data)
        if schema_err:
            return _row(
                item, "FAIL", reason_code="missing_evidence", reason=schema_err[1], metrics=base
            )
        narrow_n = int(self.n.get("narrow") or 0)
        used_n = int(self.n["used"])
        opt_n = data.get("n_trials_optimize")
        metrics = {
            "n_trials_optimize": opt_n,
            "performed": data.get("performed"),
            "method": data.get("method"),
            "optimize_n_trials_used": None,
        }
        if opt_n is not None and narrow_n < int(opt_n):
            return _row(
                item,
                "FAIL",
                reason_code="n_trials_understated",
                reason=f"narrow_N={narrow_n} < n_trials_optimize={opt_n}（N 被低估）",
                metrics=metrics,
            )
        opt_entry = self.evidence.get("optimize_report.json")
        if isinstance(opt_entry, Mapping) and opt_entry.get("ok"):
            opt_data = opt_entry.get("data")
            if isinstance(opt_data, Mapping) and _is_int(opt_data.get("n_trials")):
                metrics["optimize_n_trials_used"] = int(opt_data["n_trials"])
                if used_n < int(opt_data["n_trials"]):
                    return _row(
                        item,
                        "FAIL",
                        reason_code="n_trials_understated",
                        reason=(
                            f"N_used={used_n} < optimize.n_trials={opt_data['n_trials']}（N 被低估）"
                        ),
                        metrics=metrics,
                    )
        if data.get("performed") is True:
            return _row(item, "PASS", metrics=metrics)
        fail_reason = "nested CV 未做（performed=false）且无 risk WAIVED 签字"
        summary, fail = _waiver_for(self.signoffs, 25)
        if summary is not None:
            return _row(
                item,
                "WAIVED",
                reason="nested CV 未做（performed=false，risk WAIVED）",
                metrics=metrics,
                signoff=summary,
            )
        if fail is not None:
            return _row(
                item,
                "FAIL",
                reason_code=fail[0],
                reason=f"{fail[1]}（{fail_reason}）",
                metrics=metrics,
            )
        return _row(
            item, "FAIL", reason_code="nested_cv_missing", reason=fail_reason, metrics=metrics
        )

    def _item_reality(self, item: Mapping[str, Any]) -> dict[str, Any]:
        item_id = int(item["id"])
        name = item["evidence_files"][0]
        data, err = _evidence_entry(self.evidence, name)
        if err:
            return _row(item, "FAIL", reason_code=err[0], reason=err[1])
        assert data is not None
        schema_err = _validate_reality(item_id, name, data)
        if schema_err:
            return _row(item, "FAIL", reason_code=schema_err[0], reason=schema_err[1])
        completed = bool(data.get("completed"))
        metrics: dict[str, Any] = {
            "completed": completed,
            "evidence_reason": data.get("reason") or "",
        }
        if item_id == 30:
            metrics.update(self._dsr_limitations_metrics())
        summaries, sign_err = _signoff_any_decision(
            self.signoffs, item_id, ("risk", "compliance", "operations")
        )
        if sign_err:
            return _row(item, "FAIL", reason_code=sign_err[0], reason=sign_err[1], metrics=metrics)
        assert summaries is not None
        decisions = [str(s["decision"]) for s in summaries]
        decided = set(decisions)
        if decided == {"NOT_APPLICABLE"}:
            return _row(
                item,
                "NOT_APPLICABLE",
                reason=f"三方签字均为 NOT_APPLICABLE：{data.get('reason') or ''}".strip(),
                metrics=metrics,
                signoff=summaries,
            )
        if "WAIVED" in decided and "NOT_APPLICABLE" not in decided:
            return _row(
                item,
                "WAIVED",
                reason=(
                    f"三方签字含 WAIVED（无 NA）：completed={completed}；{data.get('reason') or ''}"
                ).strip(),
                metrics=metrics,
                signoff=summaries,
            )
        if decided == {"PASS"}:
            if completed:
                return _row(item, "PASS", metrics=metrics, signoff=summaries)
            reason = f"证据 completed=false 但三方均签 PASS（不一致）：{data.get('reason')}"
            return _row(
                item,
                "FAIL",
                reason_code="inconsistent_evidence",
                reason=reason,
                metrics=metrics,
                signoff=summaries,
            )
        return _row(
            item,
            "FAIL",
            reason_code="inconsistent_signoff",
            reason=f"三方签字结论组合非法（PASS+NOT_APPLICABLE 混合）：{sorted(decided)}",
            metrics=metrics,
            signoff=summaries,
        )

    def _dsr_limitations_metrics(self) -> dict[str, Any]:
        metrics: dict[str, Any] = {
            "narrow": self.n.get("narrow"),
            "broad": self.n.get("broad"),
            "used": self.n.get("used"),
            "sigma_sr": None,
            "n_periods": None,
            "skew": None,
            "kurt": None,
            "annualization_factor": None,
            "risk_free_rate": None,
            "iid_assumed": True,
        }
        inputs = self._inference_inputs()
        if inputs is None:
            return metrics
        eff, n_periods, ann, rf = inputs
        metrics["annualization_factor"] = ann
        metrics["risk_free_rate"] = rf
        metrics["n_periods"] = n_periods
        if n_periods < 3:
            return metrics
        try:
            obs, sr_period, skew, kurt = inference.sharpe_moments(eff)
            metrics["skew"] = skew
            metrics["kurt"] = kurt
            metrics["n_periods"] = obs
            metrics["sigma_sr"] = float(
                inference.sharpe_stderr(sr_period, n_periods=obs, skew=skew, kurt=kurt)
            )
        except (ValueError, ZeroDivisionError):
            pass
        return metrics

    # ── 主入口 ──
    def evaluate(self) -> dict[str, Any]:
        handlers = {
            1: self.item_1,
            2: self.item_2,
            3: self.item_3,
            4: self.item_4,
            5: self.item_5,
            6: self.item_6,
            7: self.item_7,
            8: self.item_8,
            9: self.item_9,
            10: self.item_10,
            11: self.item_11,
            12: self.item_12,
            13: self.item_13,
            14: self.item_14,
            15: self.item_15,
            16: self.item_16,
            17: self.item_17,
            18: self.item_18,
            19: self.item_19,
            20: self.item_20,
            21: self.item_21,
            22: self.item_22,
            23: self.item_23,
            24: self.item_24,
            25: self.item_25,
        }
        rows: list[dict[str, Any]] = []
        for item in SELFCHECK_ITEMS:
            item_id = int(item["id"])
            handler = handlers.get(item_id, self._item_reality)
            rows.append(handler(item))
        summary = summary_counts(rows)
        period = self.run_cfg.get("period") or {}
        run_info = {
            "metrics_digest": self.manifest.get("metrics_digest"),
            "config_hash": self.manifest.get("config_hash"),
            "strategy": self.run_cfg.get("strategy"),
            "period": {
                "start": period.get("start") if isinstance(period, Mapping) else None,
                "end": period.get("end") if isinstance(period, Mapping) else None,
            },
            "n_snapshots": len(self.snapshots),
            "n_fills": len(self.fills),
            "n_trades": len(self.trades),
            "cost_model": self.cost_model,
            "slippage_model": self.slippage_model,
        }
        n_out = {
            "narrow": int(self.n.get("narrow") or 0),
            "broad": int(self.n.get("broad") or 0),
            "used": self.n.get("used") if _is_int(self.n.get("used")) else None,
            "records_total": int(self.n.get("records_total") or 0),
            "records_for_strategy": int(self.n.get("records_for_strategy") or 0),
            "available": bool(self.n.get("available")),
        }
        return _clean(
            {
                "schema_version": SELFCHECK_SCHEMA_VERSION,
                "run_id": self.run_id,
                "as_of": self.as_of,
                "price_view": self.price_view,
                "run": run_info,
                "n": n_out,
                "items": rows,
                "summary": summary,
                "errors": sorted(self.global_errors),
            }
        )


def summary_counts(items: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts = {
        "total": len(items),
        "pass": 0,
        "fail": 0,
        "waived": 0,
        "not_applicable": 0,
    }
    for item in items:
        status = item.get("status")
        if status == "PASS":
            counts["pass"] += 1
        elif status == "FAIL":
            counts["fail"] += 1
        elif status == "WAIVED":
            counts["waived"] += 1
        elif status == "NOT_APPLICABLE":
            counts["not_applicable"] += 1
    return counts


def exit_code(report: Mapping[str, Any]) -> int:
    """0 = 全部 PASS/合规 WAIVED/NA 且无全局错误；1 = 有 FAIL 或 errors 非空。"""
    summary = report.get("summary") or {}
    errors = report.get("errors") or []
    if int(summary.get("fail") or 0) > 0 or errors:
        return 1
    return 0


def format_summary(report: Mapping[str, Any], report_path: str) -> str:
    """可读摘要（30 行 + SUMMARY + report 路径；不得「通过即沉默」）。"""
    lines: list[str] = []
    for item in report.get("items") or []:
        status = str(item.get("status"))
        modes = ",".join(item.get("modes") or [])
        base = f"#{int(item['item_id']):02d} {status} {modes} [{item['owner']}] {item['title']}"
        if status != "PASS" and item.get("reason_code"):
            base += f" ({item['reason_code']})"
        lines.append(base)
    summary = report.get("summary") or {}
    code = exit_code(report)
    lines.append(
        f"SUMMARY total={summary.get('total', 0)} pass={summary.get('pass', 0)} "
        f"fail={summary.get('fail', 0)} waived={summary.get('waived', 0)} "
        f"not_applicable={summary.get('not_applicable', 0)} exit={code}"
    )
    lines.append(f"report: {report_path}")
    if report.get("errors"):
        lines.append(f"errors: {len(report['errors'])} 项（详见报告 errors 字段）")
    return "\n".join(lines)


def evaluate(payload: Mapping[str, Any]) -> dict[str, Any]:
    """30 条自检主入口（纯函数；payload 契约见模块 docstring）。"""
    return _Evaluator(payload).evaluate()
