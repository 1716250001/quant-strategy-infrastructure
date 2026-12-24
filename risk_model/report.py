# -*- coding: utf-8 -*-
"""B3（D1+D2）实现验收报告确定性渲染（REQ-20261219-01 D2/B3-B）。

`render_report(in_dir) -> str`：读取 `in_dir` 下 5 个 JSON（`b3a_parity.json`、
`b3a_degrade.json`、`b3b_c3_official.json`、`b3b_c3_single_month.json`、
`b3b_c3_cross_month.json`；缺任一列缺项报错），确定性渲染 Markdown（无墙钟/无耗时/
无随机）；运行时对输入文件现算 sha256 写入产物表；§边界逐字包含 6 条固定披露句
（constants.REPORT_FIXED_DISCLOSURES）。

报告内容（03 §5.4）：① 标题/命令/配置 sha/输入边界/无墙钟声明；② 范围与冻结参数；
③ B3-A parity 表（computed/reference/diff/pass）；④ B3-A 降级审计统计；⑤ B3-B 三套
C3 结果表（official / single-month / cross-month 与 verdicts）；⑥ 成本代理与三分基线
（既有证据引用，标注线性代理/毛收益/demo 边界）；⑦ §5.6 固定披露句；⑧ 复现命令；
⑨ 产物 sha256 表。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .constants import REPORT_FIXED_DISCLOSURES

INPUT_FILES = (
    ("b3a_parity", "b3a_parity.json"),
    ("b3a_degrade", "b3a_degrade.json"),
    ("b3b_c3_official", "b3b_c3_official.json"),
    ("b3b_c3_single_month", "b3b_c3_single_month.json"),
    ("b3b_c3_cross_month", "b3b_c3_cross_month.json"),
)
OPTIONAL_FILES = ("b3a_parity_monthly.csv", "b3a_degrade_monthly.csv")


class ReportInputError(FileNotFoundError):
    """报告输入缺失/不可读（列出缺项）。"""


def _fmt(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return format(value, ".12g")
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_fmt(v) for v in value) + "]"
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _cell(value: Any) -> str:
    return _fmt(value).replace("|", "\\|").replace("\n", " ")


def _table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(_cell(v) for v in row) + " |")
    return lines


def _parity_summary(check: dict[str, Any]) -> list[str]:
    items = check.get("items", [])
    ref_files = check.get("reference_files", {})
    tol = check.get("tolerance", {})
    return [
        f"- `parity_check.all_pass` = `{_fmt(check.get('all_pass'))}`；items = {len(items)}；"
        f"reference_files = `{_fmt(ref_files)}`；tolerance = `{_fmt(tol)}`"
    ]


def _render_header(parity: dict[str, Any]) -> list[str]:
    meta = parity.get("meta", {})
    config_sha = meta.get("file_sha256", "—")
    config_version = meta.get("config_version", "—")
    approval = meta.get("approval_status", "—")
    return [
        "# S3 风险模型修复（B3 / REQ-20261219-01）实现验收报告",
        "",
        "> 生成入口：`python -m risk_model report --in-dir <IN_DIR> --out <OUT_PATH>`"
        "（确定性 Markdown；无墙钟/无耗时/无随机）。",
        f"> 配置：`risk_budget.v1` file_sha256=`{config_sha}`；config_version=`{_fmt(config_version)}`；"
        f"as_of=`{meta.get('as_of', '—')}`；enabled_in_config=`{_fmt(meta.get('enabled_in_config'))}`；"
        f"approval_status=`{_fmt(approval)}`。",
        "> 输入边界：固定池 N=99（剔除 600837.SH）；B3-A 94 月 20190131~20261030；"
        "B3-B official 协议 v2 δ=0.50 boot_date=20261130（B=100，seed=20261217；legacy δ=0 可经 "
        "`--official-delta 0` 回归）/ single-month "
        "boot_date=20261030（B=150，seed=20261217）/ cross-month 9 日（OOS 7 年末 + "
        "ANCHOR 20261030 + FORWARD 20261130，B=100，seed_d=20261217+int(YYYYMMDD)）；"
        "窗口 252；数据只读 `D:\\全量数据\\market_data` 与 `s3_weights.csv`。",
        "> 无墙钟声明：本报告由输入 JSON 与冻结常量确定性渲染，不含生成时刻/耗时字段；"
        "随机仅按预注册种子派生；同输入同参两次渲染逐字节一致。",
        "",
    ]


def _render_scope(
    official: dict[str, Any], single: dict[str, Any], cross: dict[str, Any]
) -> list[str]:
    off_pre = official.get("preregistration", {})
    sin_pre = single.get("preregistration", {})
    cro_pre = cross.get("preregistration", {})
    lines = [
        "## 1. 范围与冻结参数",
        "",
        "- **B3-A（D1）**：`risk_budget.v1` 配置/schema/加载器、逐因子方差惩罚迭代优化器、"
        "可行判定、确定性降级/放松阶梯、审计、固定参数 parity 与 degrade 证据。",
        "- **B3-B（D2）**：协方差额外对角收缩 δ 参数化 `(1-δ)S_LW + δ·diag(S_LW)` 与三套 C3 "
        "权重稳定性重算（official / single-month / cross-month）；官方 C3 协议 v2 固定 δ=0.50"
        "（REQ-20261223-05 U4；legacy δ=0 保留作回归对照）。",
        f"- **official 预注册**：boot_date={_fmt(off_pre.get('boot_date'))}、B={_fmt(off_pre.get('B'))}、"
        f"seed={_fmt(off_pre.get('seed'))}、window={_fmt(off_pre.get('window'))}、"
        f"criterion={_fmt(off_pre.get('criterion'))}；"
        f"protocol={_fmt(off_pre.get('protocol'))}、delta={_fmt(off_pre.get('delta'))}。",
        f"- **single-month 预注册**：boot_date={_fmt(sin_pre.get('boot_date'))}、"
        f"B={_fmt(sin_pre.get('B'))}、seed={_fmt(sin_pre.get('seed'))}、"
        f"window={_fmt(sin_pre.get('window'))}、methods={_fmt(sin_pre.get('methods'))}。",
        f"- **cross-month 预注册**：B={_fmt(cro_pre.get('B'))}、seed={_fmt(cro_pre.get('seed'))}、"
        f"seed_rule={_fmt(cro_pre.get('seed_rule'))}、window={_fmt(cro_pre.get('window'))}；"
        f"oos_dates={_fmt(cro_pre.get('oos_dates'))}；anchor={_fmt(cro_pre.get('anchor'))}；"
        f"forward={_fmt(cro_pre.get('forward'))}；"
        f"stable_pass_criterion={_fmt(cro_pre.get('stable_pass_criterion'))}。",
        "- **未新增试验/网格**：δ 仅 {0.0, 0.25, 0.50}（0.50=官方协议 v2 默认、0.0=legacy 回归对照、"
        "0.25 仅 single/cross-month 对照）；"
        "cap 仅 cap85/cap80 原型值；B 仅 150/100；seed 仅 20261217 及日期派生；"
        "不新增 cap/δ 档位、不扩样本、不做未定义「组合」变体；B3 为通用风险模型能力建设，"
        "非策略试验/非上线依据。",
        "",
    ]
    return lines


def _render_b3a(parity: dict[str, Any], degrade: dict[str, Any]) -> list[str]:
    check = parity.get("parity_check", {})
    items = check.get("items", [])
    rows = [
        [
            it.get("variant"),
            it.get("metric"),
            it.get("computed"),
            it.get("reference"),
            it.get("diff"),
            it.get("pass"),
        ]
        for it in items
    ]
    lines = [
        "## 2. B3-A parity 对照（b3a_parity.json）",
        "",
        *_parity_summary(check),
        "",
        *_table(["variant", "metric", "computed", "reference", "diff", "pass"], rows),
        "",
        "## 3. B3-A 降级审计统计（b3a_degrade.json）",
        "",
        f"- `degradation_check` = `{_fmt(degrade.get('degradation_check', {}))}`",
        f"- `disclosure` = {degrade.get('disclosure', '—')}",
        "",
    ]
    variants = degrade.get("variants", {})
    deg_rows = []
    for vid, vdata in variants.items():
        summary = vdata.get("summary", {})
        alerts = vdata.get("alerts", [])
        alert_counts = summary.get("alert_counts", {"RISK_BUDGET_INFEASIBLE": len(alerts)})
        monthly = vdata.get("monthly", [])
        sources: dict[str, int] = {}
        for row in monthly:
            src = str(row.get("weights_source"))
            sources[src] = sources.get(src, 0) + 1
        sources_text = ", ".join(f"{k}:{sources[k]}" for k in sorted(sources)) if sources else "—"
        deg_rows.append(
            [
                vid,
                summary.get("months"),
                summary.get("feasible_months"),
                summary.get("fallback_months"),
                summary.get("relaxation_months"),
                _fmt(alert_counts),
                sources_text,
            ]
        )
    lines += _table(
        [
            "variant",
            "months",
            "feasible_months",
            "fallback_months",
            "relaxation_months",
            "alerts",
            "weights_source",
        ],
        deg_rows,
    )
    lines.append("")
    return lines


def _render_c3(
    official: dict[str, Any], single: dict[str, Any], cross: dict[str, Any]
) -> list[str]:
    lines = ["## 4. B3-B C3 三套重算结果", ""]
    # official
    lines += [
        "### 4.1 official（b3b_c3_official.json）",
        "",
        f"- `schema` = `{official.get('schema', '—')}`",
        f"- `official_status` = `{_fmt(official.get('official_status', {}))}`",
        f"- `approval` = `{_fmt(official.get('approval'))}`",
        *_parity_summary(official.get("parity_check", {})),
        "",
    ]
    result = official.get("result", {})
    lines += _table(
        ["field", "value"],
        [[key, result[key]] for key in result],
    )
    lines.append("")
    # single-month
    lines += [
        "### 4.2 single-month（b3b_c3_single_month.json）",
        "",
        *_parity_summary(single.get("parity_check", {})),
        "",
    ]
    s_fields = [
        "id",
        "delta",
        "B",
        "n_assets",
        "ratio_median",
        "ratio_p95",
        "ratio_max",
        "n_ratio_ge_1",
        "share_lt_1",
        "worst_asset",
        "worst_mean_weight",
        "worst_std_weight",
        "worst_ratio",
        "strict_pass",
        "avg_weights_l1_vs_bench",
        "avg_max_weight",
        "ex_ante_vol_mean_w",
    ]
    s_rows = [[rec.get(f) for f in s_fields] for rec in single.get("results", [])]
    lines += _table(s_fields, s_rows)
    lines.append("")
    # cross-month
    lines += [
        "### 4.3 cross-month（b3b_c3_cross_month.json）",
        "",
        *_parity_summary(cross.get("parity_check", {})),
        "",
    ]
    p_fields = [
        "date",
        "role",
        "method",
        "delta",
        "n_assets",
        "ratio_median",
        "ratio_p95",
        "ratio_max",
        "n_ratio_ge_1",
        "share_lt_1",
        "worst_asset",
        "worst_mean_weight",
        "strict_pass",
        "avg_max_weight",
        "avg_l1_turnover",
        "ex_ante_vol",
    ]
    p_rows = [[rec.get(f) for f in p_fields] for rec in cross.get("per_date", [])]
    lines += _table(p_fields, p_rows)
    lines.append("")
    summary = cross.get("summary", {})
    sum_fields = [
        "months",
        "pass_months",
        "pass_rate",
        "ratio_max_median",
        "ratio_max_best",
        "ratio_max_worst",
        "ge1_total",
        "avg_max_weight",
        "avg_l1_turnover",
        "avg_ex_ante_vol",
        "worst_dates",
    ]
    sum_rows: list[list[Any]] = []
    for mid, roles in summary.items():
        for role in ("OOS", "ANCHOR", "FORWARD"):
            s = roles.get(role)
            if s:
                sum_rows.append([mid, role, *[s.get(f) for f in sum_fields]])
    lines += _table(["method", "role", *sum_fields], sum_rows)
    lines.append("")
    verdicts = cross.get("verdicts", {})
    v_fields = [
        "pass",
        "oos_pass_months",
        "oos_months",
        "ratio_max_median",
        "forward_pass",
    ]
    v_rows = [[mid, *[v.get(f) for f in v_fields]] for mid, v in verdicts.items()]
    lines += _table(["method", *v_fields], v_rows)
    lines.append("")
    if any(v.get("forward_pass") is None for v in verdicts.values()):
        lines.append("- 前向点数据缺失：按预注册稳定判据 `forward_pass=None` 不阻塞，特此披露。")
        lines.append("")
    return lines


def _render_cost_and_baselines() -> list[str]:
    headers = ["项", "baseline_self", "cap85", "cap80", "出处"]
    rows = [
        [
            "毛年化 / Sharpe / MDD",
            "10.78% / 0.633 / −24.82%",
            "9.99% / 0.567 / −27.33%",
            "9.80% / 0.551 / −26.55%",
            "`s3_opt_budget.json`",
        ],
        [
            "单边月换手（成本代理基准）",
            "0.0220",
            "0.1244",
            "0.1437",
            "同上",
        ],
        [
            "线性成本代理年拖累",
            "0.0712%",
            "0.4021%",
            "0.4646%",
            "`s3_b3_design_supplement.json`",
        ],
        [
            "净年化代理（线性代理）",
            "10.71%",
            "9.59%",
            "9.33%",
            "同上（**线性代理、非真实回测/非业绩**）",
        ],
        [
            "cap85 月度重算净代理",
            "—",
            "9.55% / Sharpe 0.543 / MDD −27.71%",
            "—",
            "同上",
        ],
        [
            "δ 换手/成本代理（M4 vs M0）",
            "—",
            "—",
            "—",
            "L1 换手 +0.00367、事前波动 +0.003pp、成本代理 +0.012%/年（线性代理，非业绩）",
        ],
    ]
    return [
        "## 5. 成本代理与三分基线（引用既有证据，不重算）",
        "",
        *_table(headers, rows),
        "",
        "- 三分基线分列（不得混用）：(a) 管道旧默认 haircut（L 均值 0.2864、净值 1.2168，"
        "demo 量级、非策略 OOS 净值）；(b) 优化器无预算 `baseline_self`/`stored_gmv_con`"
        "（毛收益，未计成本、非可上线净值）；(c) C3 基线 `M0`（δ=0，legacy 旧口径、跨月 0/7）。",
        "- 边界说明：cap85/cap80 为研究原型复算（毛收益，未计成本/停牌/涨跌停；非可上线业绩）；"
        "成本代理为线性代理 `avg_turnover_one_side×2×12×13.47bp`，非真实回测/非业绩；"
        "δ 收益/成本/回撤未重算；管道旧默认 L/净值对比为 demo 量级、非 S3 OOS 策略净值。",
        "",
    ]


def _render_disclosures() -> list[str]:
    lines = ["## 6. 边界与固定披露", ""]
    for idx, phrase in enumerate(REPORT_FIXED_DISCLOSURES, start=1):
        lines.append(f"{idx}. {phrase}")
    lines.append("")
    return lines


def _render_reproduce() -> list[str]:
    return [
        "## 7. 复现命令",
        "",
        "```powershell",
        "cd D:\\量化策略\\代码",
        "_venv\\Scripts\\python.exe -m risk_model validate-config --as-of 2026-12-20",
        "_venv\\Scripts\\python.exe -m risk_model run-b3a --suite parity --as-of 2026-12-20 "
        '--enable-risk-budget --out-dir "D:\\量化策略\\数据\\研究缓存\\s3_risk_model\\b3_v1"',
        "_venv\\Scripts\\python.exe -m risk_model run-b3a --suite degrade --as-of 2026-12-20 "
        '--enable-risk-budget --out-dir "D:\\量化策略\\数据\\研究缓存\\s3_risk_model\\b3_v1"',
        "_venv\\Scripts\\python.exe -m risk_model run-b3b --suite official "
        '--out-dir "D:\\量化策略\\数据\\研究缓存\\s3_risk_model\\b3_v2"',
        "_venv\\Scripts\\python.exe -m risk_model run-b3b --suite official --official-delta 0 "
        '--out-dir "D:\\量化策略\\数据\\研究缓存\\s3_risk_model\\b3_v2\\legacy_delta0"',
        "_venv\\Scripts\\python.exe -m risk_model run-b3b --suite single-month "
        '--out-dir "D:\\量化策略\\数据\\研究缓存\\s3_risk_model\\b3_v1"',
        "_venv\\Scripts\\python.exe -m risk_model run-b3b --suite cross-month "
        '--out-dir "D:\\量化策略\\数据\\研究缓存\\s3_risk_model\\b3_v1"',
        "_venv\\Scripts\\python.exe -m risk_model report --in-dir "
        '"D:\\量化策略\\数据\\研究缓存\\s3_risk_model\\b3_v1" --out '
        '"D:\\量化策略\\文档\\quant67精研\\S3-组合与风险\\S3-B3实现验收报告.md"',
        "```",
        "",
    ]


def render_report(in_dir: str | Path) -> str:
    """从 `in_dir` 的 5 个 JSON 渲染确定性验收报告 Markdown 文本。"""
    in_path = Path(in_dir)
    missing: list[str] = []
    raws: dict[str, bytes] = {}
    for key, name in INPUT_FILES:
        p = in_path / name
        if not p.is_file():
            missing.append(name)
            continue
        raws[key] = p.read_bytes()
    if missing:
        raise ReportInputError(
            "report 缺少输入 JSON（in_dir=" + str(in_path) + "）：" + ", ".join(missing)
        )
    data: dict[str, Any] = {}
    for key, name in INPUT_FILES:
        try:
            data[key] = json.loads(raws[key].decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ReportInputError(f"report 输入 JSON 非法：{name}（{exc}）") from None

    lines = _render_header(data["b3a_parity"])
    lines += _render_scope(
        data["b3b_c3_official"],
        data["b3b_c3_single_month"],
        data["b3b_c3_cross_month"],
    )
    lines += _render_b3a(data["b3a_parity"], data["b3a_degrade"])
    lines += _render_c3(
        data["b3b_c3_official"],
        data["b3b_c3_single_month"],
        data["b3b_c3_cross_month"],
    )
    lines += _render_cost_and_baselines()
    lines += _render_disclosures()
    lines += _render_reproduce()

    lines += [
        "## 8. 产物 sha256 表（report 运行时对 in-dir 文件现算）",
        "",
    ]
    sha_rows: list[list[Any]] = []
    for _key, name in INPUT_FILES:
        raw = raws[_key]
        sha_rows.append([name, len(raw), "sha256:" + hashlib.sha256(raw).hexdigest()])
    for name in OPTIONAL_FILES:
        p = in_path / name
        if p.is_file():
            raw = p.read_bytes()
            sha_rows.append([name, len(raw), "sha256:" + hashlib.sha256(raw).hexdigest()])
    lines += _table(["文件", "字节", "sha256"], sha_rows)
    lines.append("")
    return "\n".join(lines)


__all__ = [
    "INPUT_FILES",
    "OPTIONAL_FILES",
    "ReportInputError",
    "render_report",
]
