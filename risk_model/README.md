# risk_model — REQ-20261219-01 S3 风险模型独立子包（B3-A + B3-B）

> 版本：`0.1.0` ｜ 批次：**D1 = B3-A**（风险预算 schema / 惩罚迭代优化器 / 确定性降级与放松阶梯 / 审计与 parity 复核）+ **D2 = B3-B**（δ 额外对角收缩参数化 / 三套 C3 权重稳定性重算 / 确定性验收报告）+ **REQ-20261223-05 U4**（官方 C3 协议 v2：δ=0.50 固化 + legacy δ=0 回归）
> 落点：`代码/risk_model/` 独立可导入子包（`python -m risk_model`）；**不进 btf 核心**，btf 依赖预算 8/8 不变。

## 1. 定位与边界

- 通用风险模型口径修复与能力建设（当前无活跃策略消费者）；不宣称 S3 上线、不重开小盘多头转化。
- 只用根仓既有依赖：stdlib + `numpy` / `pandas` / `scipy` / `pyarrow`；**不 import `jsonschema` / `btf` / 根仓其它包**。
- `import risk_model` 无副作用（不读盘/不写盘/不读环境变量/不读墙钟）；无墙钟时间戳，同输入同参输出逐字节确定。
- 只读 `D:\全量数据\market_data` 与 `s3_weights.csv`；新产物只写 `D:\量化策略\数据\研究缓存\s3_risk_model\b3_v1\`（历史）/ `b3_v2\`、`b3_v2_rerun\`（REQ-20261223-05 官方协议 v2）。
- 默认 opt-in 关闭：`risk_budget.enabled=false`、`relaxation.enabled=false`；官方 C3 协议 v2 默认 δ=0.50（legacy δ=0 仅经 `--official-delta 0` 回归对照）。

## 2. 模块

| 模块 | 职责 |
|---|---|
| `__init__.py` / `__main__.py` | 公开导出、`__version__="0.1.0"`、`python -m risk_model` 入口 |
| `cli.py` | 子命令 `validate-config`、`run-b3a`（D2 追加 `run-b3b`/`report`）；退出码 0/1/2 |
| `config.py` | `load_risk_budget`、`RiskBudgetConfigError`、`RiskBudgetDisabledError`、`RiskBudgetConfig.meta()/profile()` |
| `constants.py` | 全部冻结常量（D1 风险预算 + D2 δ/C3 预注册/披露句；禁止散落魔数） |
| `c3.py` | B3-B：`ratio_stats`/`last_td`/`seed_for_date`/`stable_pass_verdict`、`run_c3_official`/`run_c3_single_month`/`run_c3_cross_month`（固定参数与只读 parity 对照） |
| `report.py` | B3-B：`render_report(in_dir)` 确定性 Markdown 报告（含 6 条固定披露句与产物 sha256 表） |
| `data.py` | 只读加载：`month_ends`/`load_universe`/`pool_symbols`/`load_market`/`load_mv`/`load_industry`/`load_gmv_con_weights`/`build_market_data` |
| `estimators.py` | `winsorize`/`lw_mu_cov`/`factor_model`/`shares_of`/`style_matrix` + D2 `apply_delta_shrink`/`DeltaValueError`（忠实移植原型） |
| `qp.py` | ADMM QP `solve_qp` / `solve_constrained_portfolio`（忠实移植 `s3_qp.py`） |
| `metrics.py` | `metrics_from_returns`（月收益 → cum/ann/vol/Sharpe/MDD） |
| `risk_budget.py` | `run_variant`、`run_b3a_suite`、`build_parity_check`、`build_stored_gmv_con`、`RiskBudgetSolverError` |
| `audit.py` | `check_feasible`、告警/消息模板、`build_summary`、`silent_count`、`sort_alerts` |
| `config/risk_budget.v1.json` | 默认风险预算配置（cap85/cap80 样例；`enabled=false`） |
| `schemas/risk_budget.v1.schema.json` | Draft 2020-12 schema（与加载器常量同构；加载器不 import jsonschema） |

## 3. CLI

```bash
cd D:\量化策略\代码
_venv\Scripts\python.exe -m risk_model --help
_venv\Scripts\python.exe -m risk_model validate-config --as-of 2026-12-20
_venv\Scripts\python.exe -m risk_model run-b3a --suite parity --as-of 2026-12-20 \
  --enable-risk-budget --out-dir "D:\量化策略\数据\研究缓存\s3_risk_model\b3_v1"
_venv\Scripts\python.exe -m risk_model run-b3a --suite degrade --as-of 2026-12-20 \
  --enable-risk-budget --out-dir "D:\量化策略\数据\研究缓存\s3_risk_model\b3_v1"
_venv\Scripts\python.exe -m risk_model run-b3b --suite official \
  --out-dir "D:\量化策略\数据\研究缓存\s3_risk_model\b3_v2"
_venv\Scripts\python.exe -m risk_model run-b3b --suite official --official-delta 0 \
  --out-dir "D:\量化策略\数据\研究缓存\s3_risk_model\b3_v2\legacy_delta0"
_venv\Scripts\python.exe -m risk_model run-b3b --suite single-month \
  --out-dir "D:\量化策略\数据\研究缓存\s3_risk_model\b3_v1"
_venv\Scripts\python.exe -m risk_model run-b3b --suite cross-month \
  --out-dir "D:\量化策略\数据\研究缓存\s3_risk_model\b3_v1"
_venv\Scripts\python.exe -m risk_model report \
  --in-dir "D:\量化策略\数据\研究缓存\s3_risk_model\b3_v1" \
  --out "D:\量化策略\文档\quant67精研\S3-组合与风险\S3-B3实现验收报告.md"
```

- `validate-config` 成功：stdout 输出确定性 JSON `{"ok": true, "meta": {...}}`，退出 0；失败：stderr `RISK_BUDGET_CONFIG_ERROR: ...`、stdout 无 JSON，退出 1。
- `run-b3b --suite official [--official-delta {0|0.5}]`：默认/`0.5` → 官方协议 v2（δ=0.50）；`0` → legacy δ=0 回归对照；其它值或非 official 套件传 `--official-delta` → stderr `RISK_MODEL_ERROR: ...` + 退出 2；入口名/产物文件名（`b3b_c3_official.json`）/退出码语义不变。
- `run-b3a` 不带 `--enable-risk-budget`：stderr `RISK_BUDGET_DISABLED: ...`，退出 1；`--out-dir` 指向 `s3_risk_model` 根被拒；输入池/月份漂移（N≠99、含 `600837.SH`、94 月首末非 `20190131/20261030`）直接停单（退出 1，`INPUT_DRIFT`）。
- `parity_check.all_pass` / `degradation_check.all_pass` 为 true 退出 0，否则写产物后退出 1。

## 4. `risk_budget.v1` 契约

- 顶层字段：`schema_version`（`risk_budget.v1`）/`file_version`/`effective_from`/`enabled`（默认 false）/`degradation`（固定 `legacy_haircut` + `0.8`）/`relaxation`/`profiles`（非空）。
- profile：`id`/`description`/`caps`（键集恰为 `PC1..PC5,residual`；每项 `0<cap<=1` 且 `sum(caps)>1.0`，拒绝 0.90 预算和与归一化 sum=1.0）/`owner`/`who`/`why`/`approver`/`effective_from`/`expiry`/`version`/`change_log`；`version == len(change_log)`；`change_log.at` 严格升序；`expiry <= effective_from` 报错。
- 过期：`expiry < as_of` → `expired=true, effective=false`，`warnings` 含 `WARN_EXPIRED:<id>`；`profile(id)` 对过期档抛 `RiskBudgetConfigError`。
- `relaxation.enabled=true`：`approver` 须非空且不含「待确认」、`why` 非空，否则 fail-loud；默认关闭。
- `enabled=false` 时 `config.profile(id)` 必须显式 `explicit_enable=True`（CLI `--enable-risk-budget`），否则 `RiskBudgetDisabledError`。
- 库入口 `run_b3a_suite`/`run_variant` 默认 `explicit_enable=False`（与 CLI `--enable-risk-budget` 一致，须显式 opt-in；库调用 `run_b3a_suite(suite=..., config=..., market=..., out_dir=...)` 不传 `explicit_enable` 时在 `enabled=false` 配置下被门禁拒绝）。
- `meta()` 输出 `schema_version/file_version/config_version/file_sha256/source/as_of/enabled/degradation/relaxation/approval_status`（`approver` 含「待确认」→ `pending_confirmation`）。
- 样例 cap85/cap80 与 `s3_opt_budget.json.caps` 逐位一致；审批状态当前为 `pending_confirmation`（占位披露）。

## 5. 优化器 / 降级 / 放松 / 审计

- 算法固定为原型逐因子方差惩罚迭代：`Σ_eff = Σ_LW + Σ μ_k B_kB_k' + μ_res diag(resid)`；初值 μ=0；breach 判据 `share[k] > cap[k] + 5e-4`；`μ[k]=max(2μ[k], 0.25)`；`MAX_ITER=15`；QP 传 `S_eff*252`、`lam_risk=1.0`、`lam_cost=0.0`、`max_iter=2000`、`tol=1e-5`、`sum_mode="eq"`；penalized 传 `x_init`，baseline 不传。
- 可行判定：`solver_status=="converged"` 且全部 6 因子 `share <= cap + 5e-4`。
- 不可行默认降级 `legacy_haircut`：回退 legacy gmv_con 基线解 × 0.8（haircut 只缩放 L、不改份额，仅为降级回旧行为）；`fallback_used=true`、`haircut_before=1.0`、`haircut_after=0.8`、`weights_source="legacy_haircut_fallback"`，同时生成 `RISK_BUDGET_INFEASIBLE` 告警（`max_iter`→P1、`qp_failed`→P0），`silent_count` 必须为 0。
- `prototype_keep` 仅 parity 工程复算档（保留迭代末次解、仍发告警），不得作为生产配置/候选。
- 放松阶梯（默认关闭；开启须已确认审批）：固定顺序 `R1_relax_cap`（breach 因子 cap +0.05 封顶 0.95）→ `R2_relax_turnover`（0.20→0.30）→ `R3_relax_single_weight`（0.05→0.06）；每步重置 μ=0 重跑至多 15 次并记 `relaxation_steps`；全失败按 `legacy_haircut` 降级。永不放松行业±1%、风格±0.10、杠杆≤1、`sum_mode`、窗口、PCA K、tol。
- 月度审计字段（JSON/CSV 对应）：`month/variant/profile/factor_shares/caps/feasible/fallback_used/relaxation_used/haircut_before/haircut_after/iterations/solver_status/config_version/config_sha256/weights_source/applied_shares/relaxation_steps/turnover/mret/ex_ante_vol/max_weight/sum_w/max_violation`。
- 汇总 `summary`：原型字段名对齐 + `feasible_months/fallback_months/relaxation_months/alert_counts`；baseline 的 `feasible/caps_met_months/feasible_months` 为 `null`。

## 6. parity 与 degrade 产物

- `b3a_parity.json` / `b3a_parity_monthly.csv`：`baseline_self`/`cap85`/`cap80` + `stored_gmv_con` 对照 `s3_opt_budget.json`；整数字段/布尔/null 完全一致，浮点绝对差 ≤1e-9，`max_constraint_violation` ≤1e-6；`meta.evidence_policy="prototype_keep"`。
- `b3a_degrade.json` / `b3a_degrade_monthly.csv`：`cap85`/`cap80` 降级语义全审计；`degradation_check.all_pass`（不可行月数 == 降级月数 == 告警数 且 `silent_count==0`）；`disclosure` 固定标注混合口径、非策略候选/非业绩/非可上线净值。
- 确定性：JSON `ensure_ascii=False, indent=2` 固定键序；CSV 固定列序、`float_format="%.12g"`、LF 换行、UTF-8 无 BOM；不含墙钟/耗时/随机。

## 6A. B3-B：δ 参数化与 C3 三套重算（REQ-20261223-05 U4 起：官方 C3 协议 v2）

- `estimators.apply_delta_shrink(S, delta)`：δ=0.0 原样返回入参（不改入参）；否则 `(1-δ)S + δ·diag(S)`；`ALLOWED_DELTAS=(0.0, 0.25, 0.5)`，其它值（含 bool/字符串/None）抛 `DeltaValueError(ValueError)`；不新增 δ/网格。
- `c3.py` 三套入口（固定参数，互不混用）：`official`（**协议 v2**：每次 bootstrap `lw_mu_cov` 后仅一次 `apply_delta_shrink(s_bl, 0.50)` 再 `*252` 求 QP；boot_date=20261130、B=100、seed=20261217、window=252、仅 gmv_con、五约束不变；`n_feasible_boot` 判据 `max_violation<=1e-4`；legacy δ=0 经 `official_delta=0` / `--official-delta 0` 保留）；`single-month`（boot_date=20261030、B=150、seed=20261217、M0/M3/M4、`Sfull` 也施加 δ）；`cross-month`（9 日 OOS 7 年末 + ANCHOR 20261030 + FORWARD 20261130、B=100、`seed_d=20261217+int(YYYYMMDD)`、同日共用索引、`ex_ante_vol` 用未施加 δ 的 `Sfull`）。
- 官方协议 v2 常量（`constants.py`）：`C3_OFFICIAL_DELTA=0.5`、`C3_OFFICIAL_ALLOWED_DELTAS=(0.0, 0.5)`、`C3_SCHEMA_OFFICIAL_V2="b3b.c3.official.v2"`、`C3_OFFICIAL_V2_ANCHORS`（`n_assets=99`、`ratio_max=0.937292560258492`、`share_lt_1=1.0`、`n_ratio_ge_1=0`、`n_feasible_boot=100`、`worst_asset="002142.SZ"`）、`C3_OFFICIAL_V2_APPROVAL`（`protocol="c3_official_v2"`、`approver="用户（卡夏）"`、`effective_date="2026-12-23"`、`review_by="2027-03-31"`、`decision="采纳官方 C3 协议 v2（C3_OFFICIAL_DELTA=0.50）"`）。
- 官方状态：v2 `OFFICIAL_STATUS_V2` = `protocol_version="c3_official_v2"`、`official_delta=0.5`、`c3_strict="PASS"`、`n_ratio_ge_1=0`、`ratio_max=0.937292560258492`、`five_launch_checks="4/5"`、`overall_launch_checks_pass=false`、`multi_boot_sensitivity="5/8"`；legacy `OFFICIAL_STATUS`（FAIL/1/1.0627430542/3/5/false）保留不动，仅 `official_delta=0` 输出。v2 返回含 `preregistration.delta=0.5`/`protocol="c3_official_v2"` 与顶层 `approval`，`result` 键集不变；v2 `parity_check` 对 `C3_OFFICIAL_V2_ANCHORS` 锚点逐键对照（scope `official_v2`、`reference_files={"constants.py": "C3_OFFICIAL_V2_ANCHORS"}`、浮点容差 1e-9），不读 `s3_wrapup_metrics.json`。
- 判据：严格判据全部有效资产（mean>1e-8）`std/mean<1.0`；稳定判据 `OOS pass>=5/7 且 max ratio 中位<1.0 且 FORWARD PASS（None 不阻塞）`；legacy δ=0 仍对 `s3_wrapup_metrics.json` 逐字段 + sha 锚点只读对照（`s3_wrapup_metrics.json` 只读未改，sha `fbb0f2b7…f536c5`）。
- 披露五条（`C3_DISCLOSURE` / `REPORT_FIXED_DISCLOSURES` 同步）：① 官方协议 v2 δ=0.50 单日 strict PASS（n=99、0/99、ratio_max 0.9373、worst 002142.SZ、n_feasible_boot=100；审批 approver=用户（卡夏）/生效 2026-12-23/复审 2027-03-31）；② 多 boot_date（8 历史月末 2023-06~2025-11）strict PASS 5/8（max 1.1216）→ **非跨时点稳健**，仅披露非硬判据；③ 94 月重优化经济性**近似中性**（毛年化 10.78%→10.78%、成本后净 10.64%→10.64%）；④ **C4 仍无 alpha FAIL、S3 五检 4/5、S3 整体未验收**（不表述为 S3 上线通过）；⑤ `s3_wrapup_metrics.json` 只读未改、δ=0 legacy parity 保留（`--official-delta 0`）。
- CLI：`run-b3b --suite official [--official-delta {0|0.5}]`（默认/0.5 → 官方 v2；0 → legacy δ=0 回归；其它值或非 official 套件传该参数 → rc=2）。
- 产物（REQ-20261223-05 U4）：`数据\研究缓存\s3_risk_model\b3_v2\b3b_c3_official.json`（v2）/ `b3_v2\legacy_delta0\b3b_c3_official.json`（legacy）/ `b3_v2_rerun\b3b_c3_official.json`（复跑确定性）/ `b3_v2\S3-B3-C3-v2验收报告.md`（新报告，**不覆盖** `文档\quant67精研\S3-组合与风险\S3-B3实现验收报告.md`）；`b3_v1\*` 与 `s3_wrapup_metrics.json` 只读未改。
- 产物：`b3b_c3_official.json` / `b3b_c3_single_month.json` / `b3b_c3_cross_month.json`（含 `parity_check`、`disclosure`）；`report --in-dir --out` 读 5 个 JSON 确定性渲染 Markdown 报告（固定披露句逐字入报告、产物 sha256 表运行时现算）；缺任一输入列缺项退出 1。

## 7. 测试

`tests/test_risk_model_config.py`（17 例，T1）、`tests/test_risk_model_risk_budget.py`（13 例，T2）、`tests/test_risk_model_package.py`（12 例，T8）、`tests/test_risk_model_c3.py`（15 例，T3；含 REQ-20261223-05 U4 官方协议 v2 7 例），共 **57 例**；全部使用 `tmp_path`/合成 fixture，不读 `D:\全量数据`。

```bash
cd D:\量化策略\代码
_venv\Scripts\python.exe -m pytest tests/test_risk_model_config.py tests/test_risk_model_risk_budget.py tests/test_risk_model_package.py tests/test_risk_model_c3.py -q
_venv\Scripts\python.exe -m ruff check risk_model tests/test_risk_model_c3.py tests/test_risk_model_package.py
_venv\Scripts\python.exe -m ruff format --check risk_model tests/test_risk_model_c3.py tests/test_risk_model_package.py
```

## 8. 回退

- **路径 A（配置关闭 / opt-out）**：保持 `risk_budget.v1.json` 的 `enabled=false`、`relaxation.enabled=false`；不启用风险预算档即走 legacy baseline / δ=0 路径，无需改代码；官方 C3 协议 v2 默认 δ=0.50，如需复现旧口径用 `--official-delta 0`（legacy δ=0，不替换 gmv_con）；不运行 `run-b3b`/`report` 即零影响。
- **路径 B（回退提交）**：D1 回退 = 删除新建 18 文件 + 撤销 `pyproject.toml` 两处（`packages.find.include` 的 `risk_model*`、`ruff src` 的 `risk_model`）与根 `README.md`/`tests/README.md` 两处增补；D2 回退 = 删除新建 3 文件（`c3.py`/`report.py`/`tests/test_risk_model_c3.py`）+ 撤销 D2 增补（`estimators.py` 的 `apply_delta_shrink`/`DeltaValueError`、`constants.py` D2 常量、`cli.py` 两子命令、`__init__.py` 导出、README/CHANGELOG/tests README）+ 删除 `b3_v1\b3b_*.json` 与 `S3-B3实现验收报告.md`；产物目录 `b3_v1` 可整体按「删除即归档」移入 `D:\量化策略\备份\_deleted-归档\`，不影响既有 S3 证据（M0 sha256 清单为证）。
