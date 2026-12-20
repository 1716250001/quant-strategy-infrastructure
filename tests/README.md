# tests\ — 主工程单元测试

> 事实锚点：2026-11-21 ｜ 测试文件：16 ｜ 框架：pytest（btf 子系统有独立测试集，见 `btf\tests\`）

## 分组清单

### 断点与落盘
| 文件 | 守卫内容 |
|---|---|
| `test_checkpoint_registry.py` | 断点登记门面（只读接口，扫描自检，域解析） |
| `test_checkpoint_timestamps.py` | 断点时间戳：旧文件兼容 + 新键写入 |
| `test_atomic_write_guard.py` | 落盘原子化守卫（临时文件 + replace） |
| `test_fail_not_mark_done.py` | **fail 不得标记完成**（防断点丢失导致重复拉取） |

### 调度
| 文件 | 守卫内容 |
|---|---|
| `test_schedule_config.py` | 调度频率表覆盖率与到期判定 |
| `test_schedule_runner_once.py` | `once` 断点语义 + 估算器参数序 / 预算 / 刷新拒绝 |
| `test_schedule_release_day.py` | `FREQ_DAYS` 日历月对齐（双条件） |

### 新鲜度与会话
| 文件 | 守卫内容 |
|---|---|
| `test_freshness_forward_looking.py` | 前置日历豁免、总数同源、豁免垫底 |
| `test_freshness_pending_refresh.py` | 「待补拉」判定档：只改写「黄 ∧ 命中登记」，strict 不受染 |

### 配置、路径与 CLI
| 文件 | 守卫内容 |
|---|---|
| `test_paths.py` | 三库路径 smoke |
| `test_config_api.py` | 配置公开面 smoke（`config\` 包 re-export） |
| `test_cli.py` | CLI 入口 smoke |
| `test_key_narrow_ack.py` | `KEY_NARROW_ACK` 显式裁定与增长护栏 |

### 数据契约
| 文件 | 守卫内容 |
|---|---|
| `test_meta_close_and_fetch_ts.py` | `mark_fetched` 行数 + meta-close 纯函数 + 补表重建口径 |
| `test_share_float_no_shrink.py` | `share_float` 折叠反例固化（禁止缩小） |
| `test_structural_empty.py` | 「结构性空」守卫 |

### 风险模型（REQ-20261219-01）
| 文件 | 守卫内容 |
|---|---|
| `test_risk_model_config.py` | `risk_budget.v1` 配置/加载器 fail-loud 契约、schema 同构、过期/审批/opt-in 门禁（17 例，T1） |
| `test_risk_model_risk_budget.py` | 风险预算优化器/可行判定/确定性降级/放松阶梯/告警审计（13 例，T2） |
| `test_risk_model_package.py` | 独立子包 import 无副作用、CLI 契约（含 run-b3b/report）、依赖红线 AST 扫描、无墙钟（12 例，T8） |
| `test_risk_model_c3.py` | δ 收缩公式/允许值、C3 预注册常量、`ratio_stats`/`stable_pass_verdict`/`last_td`/种子派生、报告确定性渲染与缺失输入（8 例，T3） |

### 静默失败治理（REQ-20261215-02）
| 文件 | 守卫内容 |
|---|---|
| `test_verify_landed_single.py` | `codes_from_store` single 分支（`ts_code`/`index_code`/无码 `[]`/多文件并集）、`_codes_from_year_files` 损坏文件 stderr 告警、`verify_landed --root` rc 0/1/2 与 `--json` 键（U1–U6，含 `slow` 真实只读 `index_weight`） |
| `test_scan_dup_dates.py` | 只读冲突日扫描：冲突日/冲突列（null vs 值）/整行重复、缺表·损坏·缺 `date` 列 rc=2 不写回执、运行前后 fixture 只读不变（V1–V3） |

## 运行方式

```bash
cd D:\量化策略\代码
_venv\Scripts\python.exe -m pytest tests -q
```

## 红线

测试是**契约**：断言中的数字与口径来自实证缺陷（注释里带批次号），不得为"让测试通过"而放宽断言；口径变更须先改文档再改测试。
