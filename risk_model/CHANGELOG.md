# Changelog

本项目遵循 Keep a Changelog 格式（https://keepachangelog.com/zh-CN/1.1.0/）。

## [未发布] - 2026-12-20

### Added

- REQ-20261219-01 D1/B3-A：独立可导入子包 `risk_model`（`python -m risk_model`），不进 btf 核心、不新增第三方依赖。
- `risk_budget.v1` 配置 + Draft 2020-12 schema + 独立加载器（fail-loud、治理字段、过期语义、`approval_status`、`file_sha256`、默认 `enabled=false` opt-in 门禁）。
- 逐因子方差惩罚迭代优化器（固定原型参数：`MAX_ITER=15`、`tol=5e-4`、`μ` 更新规则）与 legacy 无预算基线；可行判定 `share <= cap + 5e-4`。
- 确定性不可行降级：默认回退 legacy gmv_con + 0.8 haircut（只缩放敞口不改份额）+ `RISK_BUDGET_INFEASIBLE` 告警（P1/P0）+ 全审计字段；`prototype_keep` 仅 parity 工程复算档。
- 放松阶梯（默认关闭，开启须已确认审批）：固定顺序 `R1_relax_cap → R2_relax_turnover → R3_relax_single_weight`，逐步审计；行业/风格/杠杆/`sum_mode`/窗口/PCA K/tol 永不放松。
- `audit.py`：月度审计记录/汇总/告警消息模板/`silent_count`/确定性排序。
- CLI `validate-config` 与 `run-b3a --suite {parity|degrade}`；确定性 JSON/CSV 产物写 `数据\研究缓存\s3_risk_model\b3_v1\`。
- 单测 `tests/test_risk_model_config.py`（17）、`tests/test_risk_model_risk_budget.py`（13）、`tests/test_risk_model_package.py`（12）、`tests/test_risk_model_c3.py`（8，共 50 例）。
- REQ-20261219-01 D2/B3-B：`estimators.apply_delta_shrink(S, delta)`（δ 仅 `{0.0, 0.25, 0.5}`，δ=0 原样返回入参；非法值抛 `DeltaValueError`）与 `constants.py` δ/C3 预注册/报告披露常量。
- `c3.py`：`ratio_stats`、`last_td`、`seed_for_date`、`stable_pass_verdict` 与三套 C3 重算（official / single-month / cross-month，固定参数、只读参考 JSON parity 对照）。
- `report.py`：`render_report(in_dir)` 确定性 Markdown 报告（§5.6 六条固定披露句、成本代理/三分基线表、产物 sha256 表）。
- CLI 新增 `run-b3b`（三套 C3 重算写 `b3b_c3_*.json`）与 `report`（缺输入列缺项退出 1）；`__init__.py` 增导出。

### Changed

- 根 `pyproject.toml`：`[tool.setuptools.packages.find].include` 增 `risk_model*`；`[tool.ruff].src` 增 `risk_model`（未动依赖/其它段落）。
- 根 `README.md` 与 `tests/README.md` 最小增补（目录树/分包表/测试分组）。
