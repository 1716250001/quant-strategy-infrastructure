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
- REQ-20261223-05 U4：官方 C3 协议 v2（δ=0.50）——`constants.py` 新增 `C3_OFFICIAL_DELTA=0.5`、`C3_OFFICIAL_ALLOWED_DELTAS=(0.0, 0.5)`、`C3_SCHEMA_OFFICIAL_V2="b3b.c3.official.v2"`、`C3_OFFICIAL_V2_ANCHORS`、`C3_OFFICIAL_V2_APPROVAL`（approver=用户（卡夏）/生效 2026-12-23/复审 2027-03-31）；`c3.py` 新增 `OFFICIAL_STATUS_V2`（PASS/0/0.937292560258492/4/5/false + `multi_boot_sensitivity="5/8"`），`run_c3_official(..., official_delta=None)` 默认走 v2（每次 bootstrap 仅一次 `apply_delta_shrink(..., 0.50)` 后 `*252`，锚点 parity scope `official_v2`，不读 `s3_wrapup_metrics.json`），`official_delta=0` 保持 legacy v1 逐字段 parity；`cli.py` `run-b3b` 新增 `--official-delta`（仅 official 套件，0/0.5 合法，其它/错套件 rc=2）。
- `C3_DISCLOSURE`/`REPORT_FIXED_DISCLOSURES`/`report.py` 同步官方协议 v2 五条披露（单日 PASS 0/99、多 boot 5/8 非跨时点稳健、94 月经济性近似中性、C4 仍 FAIL 且 S3 整体未验收、`s3_wrapup_metrics.json` 只读未改 + legacy parity）；`tests/test_risk_model_c3.py` 由 8 例扩至 15 例（四测试文件共 57 例）；产物落 `数据\研究缓存\s3_risk_model\b3_v2\`（新验收报告另存，不覆盖 `S3-B3实现验收报告.md`）。

### Changed

- 根 `pyproject.toml`：`[tool.setuptools.packages.find].include` 增 `risk_model*`；`[tool.ruff].src` 增 `risk_model`（未动依赖/其它段落）。
- 根 `README.md` 与 `tests/README.md` 最小增补（目录树/分包表/测试分组）。
- REQ-20261223-05 U4：`run-b3b --suite official` 默认输出升级为官方 C3 协议 v2（schema `b3b.c3.official.v2`，`official_status` 五检 `4/5`、`overall_launch_checks_pass=false`）；入口名/产物文件名/退出码语义不变；legacy v1（δ=0）经 `--official-delta 0` 保留回归；`b3_v1\*` 与 `s3_wrapup_metrics.json` 只读未改。
