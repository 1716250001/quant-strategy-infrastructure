# -*- coding: utf-8 -*-
"""BTFRuntime：单进程运行时门面（04 §8.3.8；M1 任务 4.1 最小纵切）。

链路：load_config（四层合并 + Schema 校验）→ build（registry 契约
协商 + 组件组装 + 策略 module:Class 动态加载）→ run（Engine 执行 +
RunStore 落盘：manifest 骨架→产物→指标补全）→ load_run（产物重载）。

M2 任务 5.5 接线：run() 默认落盘（store 可注入以便测试隔离）；异常时
manifest 落 FAILED 终态（崩溃 run 可审计，08 §13.2）。

留白显式化（防止静默跳过——装配期显式日志/报错；M1 留白已随 M2/M3 兑现）：
    - risk.rules 装配为规则链 + 引擎⑧步接线（M2 5.2 已交付；非空链 → info 日志）；
    - rules.source：static（可用）/ mirror_json（**G3/D7 起退役**，工厂显式
      ConfigError「mirror_json 已随 v7.7 资产退役」；缺参数仍先报 rules.path）；
    - seed 记录进 manifest，引擎确定性；随机策略消费路径 M2 起；
    - universe 源支持 explicit/all；hs300 等指数成分（index_weight 机器复算）归 v0.5。

分层：本模块属外层（cli | viz | registry | runtime），可组装全部内层。
"""

from __future__ import annotations

import importlib
import inspect
import logging
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from btf import registry
from btf.analytics.metrics import DEFAULT_ANNUALIZATION
from btf.analytics.run_metrics import compute_run_metrics
from btf.config.paths import RUNS_DIR
from btf.config.validation import ConfigError
from btf.data.coverage import check_coverage, check_etf_adjust_coverage
from btf.data.daily_basic import DailyBasicLoader
from btf.data.fundamentals_pit import FundamentalPitLoader
from btf.data.index_prices import IndexPriceLoader
from btf.data.industry import IndustryLoader
from btf.data.margin import MarginLoader
from btf.data.memory import MemoryFeed  # noqa: F401  # 类型注记
from btf.data.moneyflow import MoneyflowLoader
from btf.data.stk_holdertrade import StkHoldertradeLoader
from btf.data.top_list import TopListLoader
from btf.data.unlock import UnlockLoader
from btf.data.valuation import IndexValuationLoader
from btf.domain.contracts import CONTRACT_VERSION
from btf.domain.orders import Fee, Fill, OrderSide
from btf.domain.types import (
    AssetClass,
    Instrument,
    TradingDate,
)
from btf.engine.loop import Engine
from btf.experiment.manifest import RunManifest, metrics_digest_of
from btf.experiment.store import LocalRunStore, RunBundle
from btf.risk.manager import RuleChainManager
from btf.runtime.component_assembler import (  # 再导出对外异常
    ComponentAssembler,
    DataQualityError,
)
from btf.runtime.config_resolver import ConfigResolver
from btf.runtime.run_orchestrator import RunOrchestrator
from btf.runtime.universe_resolver import UniverseResolver
from btf.strategy.base import StrategyBase
from btf.strategy.rules import StaticRulesProvider

logger = logging.getLogger(__name__)


# R4：产物常量 `DATA_QUALITY` 的唯一归属在 `btf.runtime.run_orchestrator`
# （落盘编排的产物清单随编排一处，避免"常量在原处、用法在新处"的漂移）。
# R4：异常类随装配期门一并下沉到 `component_assembler`，此处**再导出**
# （`btf.runtime.DataQualityError` 对外不变，且只有一个类对象）

#: 极短区间阈值（交易日；BB-4，19 号 §33.6④/OBS-1）：低于此值告警（不阻断）。
#: 单源：CLI 打印与 runtime 日志共用本常量。
SHORT_PERIOD_TRADING_DAYS = 20

#: `optimize` 样本下限（**交易日**；CL-1，19 号 §72.2 / 报告 D 篇 P2-5）：低于此值
#: `bt optimize` **默认拒绝给出排序结论**（非零退出；显式 `--allow-short` 放行并把
#: override 记入产物）。取值依据：A 股近十年年均交易日约 242–244（2024 起节假日
#: 新规略增），取 **250** ＝「≥1 个完整交易年」的保守整取口径（与业界惯例一致）；
#: 与 `SHORT_PERIOD_TRADING_DAYS`（20，**告警**、不阻断）语义正交、互不改动。
MIN_OPTIMIZE_TRADING_DAYS = 250

#: 数据指纹进程内 memo 的唯一归属在 `btf.runtime.component_assembler`
#: （D11：原此处同名副本零引用，已删除——双份 memo 会各自缓存、互相不可见）。


def _ymd(s: str) -> TradingDate:
    return TradingDate.from_ymd(s.replace("-", ""))


def make_store(root: str | Path | None = None) -> LocalRunStore:
    """RunStore 工厂（CLI/外部经本门面取——铁律 5：cli 不直连 experiment）。"""
    return LocalRunStore(Path(root) if root else RUNS_DIR)


def fee_segments() -> list[dict[str, Any]]:
    """费率分段明细（假设与披露章节；CLI/报告经本门面取——cli 不直连 execution）。

    铁律 5（表现层只认契约）：``btf.cli``/``btf.viz`` 不得 import
    ``btf.execution``，分段表经 runtime 门面序列化后供给。
    """
    from btf.execution.cost import A_SHARE_SEGMENTS

    return [
        {
            "effective_from": (s.effective_from.to_ymd() if s.effective_from else None),
            "stamp_duty_sell": s.stamp_duty_sell,
            "transfer_fee_rate": s.transfer_fee_rate,
            "transfer_scope": s.transfer_scope,
            "transfer_basis": s.transfer_basis,
        }
        for s in A_SHARE_SEGMENTS
    ]


def _fill_from_row(row: Mapping[str, Any]) -> Fill:
    """落盘 fills 行 → Fill（R1 复核重算用）。"""
    fee = row.get("fee") or {}
    return Fill(
        fill_id=row["fill_id"],
        order_id=row.get("order_id", ""),
        symbol=row["symbol"],
        side=OrderSide(row["side"]),
        qty=int(row["qty"]),
        price=float(row["price"]),
        fee=Fee(
            commission=float(fee.get("commission", 0.0)),
            stamp_duty=float(fee.get("stamp_duty", 0.0)),
            transfer_fee=float(fee.get("transfer_fee", 0.0)),
            total=float(fee.get("total", 0.0)),
        ),
        fill_date=TradingDate.from_ymd(row["fill_date"]),
        fill_timing=row.get("fill_timing", "open"),
    )


def inject_strategy_paths(run_cfg: Mapping[str, Any]) -> list[Path]:
    """按 `run.strategy_paths` **幂等**注入 `sys.path`，返回已注入目录列表。

    **T-18（19 号 §149 D-2）**：`_load_strategy` 与 `optimize.walkforward.
    declared_lookback` **共用本函数**——后者原用裸 `importlib.import_module`
    读策略声明，仓外模块（`cc_strategies`）在 runtime 注入前必然 `ImportError`
    ⇒ `--warmup auto` 静默回落 252（LL 批策略出仓带来的回归）。
    口径与 `_load_strategy` 完全一致：**绝对路径、存在且为目录、去重、只加不删**。
    """
    injected: list[Path] = []
    for raw in run_cfg.get("strategy_paths") or []:
        path = Path(str(raw))
        if not path.is_absolute():
            raise ConfigError([f"run.strategy_paths: 须为绝对路径，得 {raw!r}"])
        path = path.resolve()
        if not path.is_dir():
            raise ConfigError([f"run.strategy_paths: 路径不存在或不是目录 {path}"])
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))
        injected.append(path)
    return injected


class BTFRuntime:
    """运行时门面（04 §8.3.8 签名；M1 内核纵切）。

    用法：
        rt = BTFRuntime().load_config("backtest.yaml").build()
        result = rt.run()
    """

    contract_version = CONTRACT_VERSION

    def __init__(self) -> None:
        self.config: dict[str, Any] | None = None
        #: **B5-1（REQ-20261218-02 D4）**：执行算法与归一化生效参数（缺省 next_open）
        self.algo: str = "next_open"
        self.algo_params: dict[str, Any] = {}
        self.feed: Any = None
        self.strategy: StrategyBase | None = None
        self.cost_model: Any = None
        self.slippage: Any = None
        self.handler: Any = None
        self.rebalancer: Any = None
        self.risk_manager: RuleChainManager | None = None
        self.rules_provider: Any = None
        self.instruments: dict[str, Instrument] = {}
        #: 逐月指数权重（REQ-20261212-01）：`{YYYYMM: {code: w/Σw}}`；仅
        #: `source=index` 时非 None（无有效权重 ⇒ `{}`）。**必须在 `__init__`
        #: 初始化**——两个直接构造 runtime 的单测（`test_load_conflict_mm2` /
        #: `test_strategy_paths`）不走 `build()`，只置 `index_universe=None`。
        self.index_universe_weights: dict[str, dict[str, float]] | None = None
        self.last_run_id: str | None = None  # 最近一次落盘 run（M2 5.5）
        # 披露与守卫状态（19 号审查：P1-11 覆盖度 / P1-6 成本 / P0-3 风控）
        self.coverage: Any = None
        self.cost_model_name: str = "zero"
        self.risk_allow_empty: bool = False
        #: 装配期披露（非致命；如 P0-NEW-4「跨期新增 N 只」）——与 coverage
        #: 的降级通道分开：本列表是**信息**而非降级。**随产物落盘**（P1-NEW-5：
        #: 经 manifest 进报告披露区，不再只落日志）
        self.assembly_notes: list[str] = []
        #: 基准代码（P0-NEW-7：元信息不混入数值指标集；报告披露区消费）
        self.benchmark_symbol: str = ""
        #: 基准对照明细（**MM-6**，19 号 §137 B）：每个基准一条
        #: `{symbol, primary, <相对指标…>}`——主基准数值与 metrics.json 同源，
        #: 其余基准**只**在此披露（P0-NEW-7：metrics 只许数值）；随 manifest
        #: 落盘 `report.benchmarks[]`，报告渲染多基准对照表。
        self.benchmark_details: tuple[dict[str, Any], ...] = ()
        #: 数据指纹真值（BB-1 重路：装配期实算；落 manifest.data_version）
        self.data_version_info: dict[str, Any] = {}
        #: **P3（19 号 §242）**：质检结果的来源——`"命中"`／`"重算"`／空串
        #: （未走质检）。只用于 `bt run --verbose` 观测，**不进产物**（产物字段
        #: 与 P3 前逐位一致）。
        self.data_quality_cache: str = ""
        #: 数据版本门禁的跳过声明（**T-18 / 19 号 §149 D-1**）：默认 `None`＝正常
        #: 门禁；`run_walk_forward` 在每折装配前置 `"skipped_walk_forward"` ⇒
        #: 只跳**哈希**门禁（水位门禁照旧）。是否**实际**跳过由
        #: `version_gate_skipped_hash` 记录——未声明版本的配置不会误报"已跳过"。
        self.version_gate_skip_reason: str | None = None
        self.version_gate_skipped_hash: bool = False
        #: 数据不变量校验结果（批 8 CC-1..CC-6；装配期实算，落 run 目录 + 报告）
        self.data_quality: dict[str, Any] = {}
        #: 分步耗时（R5-4 / P2-4：`bt run --verbose` 与 optimize 观测；
        #: 键为阶段名，值为秒——**实测值**，不得恒空，铁律新 16）
        self.step_timings: dict[str, float] = {}
        #: 指纹计算耗时（秒；BB-1 验收「须实测启动开销增量」留痕）
        self.data_fingerprint_seconds: float = 0.0
        #: 共享表级缓存（Z-3，19 号 §26.3）：基准守卫（装配期）与相对指标
        #: 取数（run 期）**必须共用同一 store**——原实现两处各自 `new` 一个
        #: `YearTableStore` → 同一批年份 `index_daily` 读两遍，且与
        #: `index_series` 模块 docstring「不造私有缓存」的声明不符。
        #: max_entries=16：覆盖十年基准区间逐年谓词下推条目且不触发 FIFO 淘汰。
        self._data_store: Any = None
        #: 解禁外部缓存装载器（REQ-20261223-05 U3-C）：装配期解析一次并缓存
        #: （未声明且无 env 覆盖 → None，零读盘）。生效值回写 config 留痕。
        self.unlock_loader: UnlockLoader | None = None
        self._unlock_loader_resolved: bool = False

    # ── ① 配置 ──
    def load_config(
        self,
        source: str | Path | Mapping[str, Any] | None = None,
        *,
        environ: Mapping[str, str] | None = None,
        overrides: Mapping[str, Any] | None = None,
    ) -> BTFRuntime:
        """四层合并 + Schema 校验（失败即抛，不进入 build）。

        R4 拆分：逻辑下沉到 `ConfigResolver`（本方法只做状态赋值与链式返回）。
        """
        self.config = ConfigResolver().resolve(source, environ=environ, overrides=overrides)
        return self

    # ── ② 组装 ──
    def build(self, *, quality: bool = True) -> BTFRuntime:
        """组装运行时。

        `quality=False`（**D8**）：跳过装配期数据质检（CC-1..CC-5）——供
        `persist=False` 的网格/内存回测路径使用（质检只对落盘产物有意义）。
        默认 `quality=True`，与既有单跑/落盘路径逐字一致；跳过时
        `data_quality` 显式置空字典（RunOrchestrator 仅在落盘路径写载荷）。
        """
        if self.config is None:
            raise RuntimeError("先 load_config 再 build")
        cfg = self.config

        data_cfg = cfg["data"]
        from time import perf_counter as _pc

        self.feed = registry.create(
            registry.DATA_FEED, data_cfg["feed"], data_cfg.get("feed_params")
        )
        # ── 状态面板**构造期注入**（R4；19 号 §47.4 余项 ①）─────────────
        # 反转 `feed → state` 例外边（契约新 8 的最后一条豁免）：feed 不再
        # import state，改由装配根注入 `StateSynthesizer` —— 状态面板是撮合
        # （涨跌停/停牌/ST/退市）与风控的唯一可交易性依据，故**必须**注入；
        # 自定义 Feed（MemoryFeed/场景源）自带状态实现，无本方法即跳过。
        attach = getattr(self.feed, "attach_state_provider", None)
        if callable(attach):
            from btf.data.state import StateSynthesizer

            attach(StateSynthesizer(getattr(self.feed, "root", None)))
        self.step_timings.clear()  # R5-4：重复 build 不累积（幂等）
        _t = _pc()

        run_cfg = cfg["run"]
        period = run_cfg["period"]
        # 区间覆盖度守卫（19 号 P1-11 / §C.3.2）：区间早于必需表起点（如
        # stk_limit 20080102）默认 **ConfigError**——原实现对数据起点零校验，
        # 2008 年前的涨跌停约束静默失效（成交系统性偏乐观且不披露）；
        # 显式 `data.allow_degraded_limit=true` 可放行（报告强制披露）
        self.coverage = check_coverage(_ymd(period["start"]).to_ymd(), _ymd(period["end"]).to_ymd())
        allow_degraded = bool((cfg.get("data") or {}).get("allow_degraded_limit", False))
        if self.coverage.fatal:
            if not allow_degraded:
                raise ConfigError(
                    [
                        f"回测区间覆盖度校验失败：{note}（如确需降级运行，显式设置 "
                        f"data.allow_degraded_limit=true——报告将披露该降级）"
                        for note in self.coverage.fatal
                    ]
                )
            logger.warning(
                "区间覆盖度降级运行（allow_degraded_limit=true）：%s",
                "；".join(self.coverage.fatal),
            )
        elif self.coverage.degraded:
            logger.info("区间覆盖度提示：%s", "；".join(self.coverage.degraded))

        # RC-13（2026-10-05）：**危机区间披露**——区间与危机窗重叠即登记装配
        # 披露（"跨危机/平静期的结论不可直接对比"）。清单外置于
        # `btf/analytics/windows.py`（常量表 + `analysis.crisis_windows` 可覆盖）；
        # **只披露、不改数、不阻断**。纪律项"基准必须在跑前定死"属 20 号域。
        from btf.analytics.windows import from_config as _crisis_from_config
        from btf.analytics.windows import intersect as _crisis_intersect

        _crisis_hits = _crisis_intersect(
            str(period["start"]), str(period["end"]), _crisis_from_config(cfg)
        )
        if _crisis_hits:
            self.assembly_notes.append(
                "危机区间覆盖（RC-13）：本次区间与 "
                + "、".join(f"{w.name}（{w.start}~{w.end}）" for w in _crisis_hits)
                + " 重叠——**跨危机/平静期的结论不可直接对比**"
                "（分段解读或配合危机窗清单；窗口可经 analysis.crisis_windows 覆盖）"
            )

        # 基准装配期守卫（P1-NEW-6，19 号 §23.1/§23.3）：基准号拼错/区间不覆盖
        # 原须**跑完整段回测**才在 `_benchmark_metrics` 报错（长区间 = 白烧）；
        # 与"区间已有装配期守卫"的既有标准不一致 → 现装配期即探测（fail-closed）。
        self._guard_benchmark(period)
        self.step_timings["装配·前置与守卫"] = _pc() - _t
        _t = _pc()

        # 数据指纹（BB-1「重路」，19 号 §39.4 / 裁决六-3）**在落盘路径计算**
        # （见 `run()`）——披露字段只在有产物时有意义：不落盘路径（网格搜索
        # 每组合 build+persist=False、内存回测）**零成本**。此处仅提示档位。
        # 规则单一真源（H2）必须**先于策略加载**装配——策略构造签名注入
        # （`rules` / `liq_series`）依赖它（19 号审查实证 bug：原顺序在策略
        # 之后 → 注入恒不生效；该路径从未端到端跑通故未暴露）
        if isinstance(cfg.get("rules"), dict):
            self.rules_provider = self._build_rules_provider(cfg["rules"])
        self.index_universe: dict[str, list[str]] | None = None  # V5-4
        self.index_universe_weights: dict[str, dict[str, float]] | None = None  # REQ-20261212-01
        self.instruments = self._resolve_instruments(
            run_cfg.get("universe") or {}, _ymd(period["start"]), _ymd(period["end"])
        )

        # RC-14（2026-10-05）：数据版本门禁——声明版本/水位才生效（opt-in）。
        # **MM-7 顺序订正**：本守卫原在 `_resolve_instruments` **之前**调用，
        # 而它按 `_data_tables()` 取表集 —— 宇宙未解析 ⇒ 表集退化为字面
        # `{"daily"}`（实测 ETF 宇宙：门禁哈希在 `daily` 上算，实际用的是
        # `fund_daily`）⇒ 门禁与 `bt dataset freeze`/manifest 的指纹**不同源**，
        # 冻结值钉不住（钉了必报不匹配）。今移到宇宙解析之后：门禁、冻结清单、
        # manifest `data_version` 三者同一表集（纯股票宇宙下逐位不变）。
        # C-2（19 号 §163）：feed↔标的路由校验——必须在宇宙解析之后、
        # 数据版本门禁之前；不匹配即 ConfigError（不悄悄改 daily_table）。
        self._guard_feed_routing()
        # **REQ-20261223-05 U3-C**：解禁外部缓存装配（声明/ env 覆盖 → 校验 +
        # preflight fail-closed；生效值回写 config，随 manifest config_effective/
        # config_hash 留痕）。未声明且无覆盖 → None（零读盘）。
        self._ensure_unlock_loader()
        self._guard_dataset_version(period)

        # §172（19 号）口径披露：`is_suspended` 判定版本——事后可判定某 run
        # 属于「R/盘中停牌也算停牌」的旧侧还是「仅全日停牌」的新侧。
        self.assembly_notes.append(
            "is_suspended 口径：v7.0.0（仅 `suspend_type=S` 且 `suspend_timing` "
            "为空 ⇒ 不可交易；`R` 复牌与盘中停牌放行）——**跨 7.0.0 边界回测"
            "结果不可直接比较**"
        )

        # ETF 复权因子覆盖守卫（**RC-04，2026-10-05**）：**条件降级**——仅当
        # 宇宙含 ETF 时检查 `fund_adj` 起点（19991022）。为什么不并入
        # `DEGRADED_TABLES`：该表与股票结论无关，无条件检查会让 1999 年前的
        # **纯股票**回测误报降级。命中 ⇒ warn + 降级登记 + 装配披露，不阻断
        # （与 `etf_limit` 同机制）。
        if any(inst.asset_class is AssetClass.ETF for inst in self.instruments.values()):
            _fa_note = check_etf_adjust_coverage(_ymd(period["start"]).to_ymd())
            if _fa_note:
                logger.warning("ETF 复权因子覆盖降级：%s", _fa_note)
                self.coverage = replace(self.coverage, degraded=(*self.coverage.degraded, _fa_note))
                self.assembly_notes.append(_fa_note)

        # 数据不变量校验（**批 8：CC-1..CC-6**，§39.2 裁决六-1）：装配期**一次**
        # （区间 + 宇宙裁剪；走 data.core 唯一入口 + 谓词下推）。三条设计要点
        # 的落地：① fail-closed 边界 = 本处 `strict` 决定硬失败/告警+记入；
        # ② 性能 = 区间化 + 标的裁剪（`max_symbols` 上限，抽样即披露）；
        # ③ 新 15/新 16 = 机检含负向对照 + `checked_rows` 不为 0。
        # ⚠ 必须在 `self.instruments` 解析**之后**（依赖宇宙标的；首版置于
        # `_guard_benchmark` 之后 → 宇宙为空 → 空标集短路、校验静默退化为 0 行，
        # 由集成测试 `test_default_records_and_discloses` 抓出）。
        # D8：`quality=False` 时跳过（网格/内存回测不付质检成本）；
        # 落盘路径由 run_orchestrator 只读 `data_quality`，空字典即不写载荷。
        self.data_quality = self._run_data_quality(period) if quality else {}
        self.step_timings["装配·数据质检"] = _pc() - _t
        _t = _pc()

        self.strategy = self._load_strategy(run_cfg)

        exec_cfg = cfg.get("execution")
        if not isinstance(exec_cfg, dict):
            exec_cfg = {}
            cfg["execution"] = exec_cfg
        # 成本模型显式化（19 号审查 P1-6）：未显式配置 = 系统性零费用回测
        # ——记录名字 + 警告；报告侧由 `_derived_disclosures` 强制披露
        self.cost_model_name = exec_cfg.get("cost_model", "zero")
        if self.cost_model_name == "zero":
            logger.warning(
                "execution.cost_model 未配置（默认 zero）：本回测为**零费用"
                "基线**，实盘需按分段费率（tiered_v1）重估——报告将披露"
            )
        # 成本模型构造参数（**RC-05，2026-10-05**）：原实现调 `registry.create`
        # 不传 params ⇒ "把成本翻倍跑一遍"只能靠写插件代码（schema 亦无参数位）。
        # `zero` 是"零费用基线"调试模型（无字段）⇒ 传参无意义且会 TypeError，
        # 故显式忽略 + warn（不静默）。
        cost_params = exec_cfg.get("cost_model_params")
        if self.cost_model_name == "zero" and cost_params:
            logger.warning(
                "execution.cost_model=zero 时忽略 cost_model_params（%s）："
                "零费用模型无参数（报告将披露零成本口径）",
                sorted(cost_params),
            )
            cost_params = None
        self.cost_model = registry.create(registry.COST_MODEL, self.cost_model_name, cost_params)
        # 滑点显式化（**RC-01，2026-10-05**）：默认层已改 `pct 0.001`（非零
        # 摩擦），故 `model == "none"` 只可能来自**用户显式声明**（或旧配置
        # 继承）—— 与 `cost_model == "zero"` 同款对称告警 + 报告披露
        # （`viz.report._derived_disclosures` 消费 config_effective）。
        slip_cfg = exec_cfg.get("slippage", {}) or {}
        slip_model_name = str(slip_cfg.get("model", "pct"))
        slip_params = slip_cfg.get("params")
        # ⚠ 深合并残留（RC-01 引入的必答题）：默认层为 `pct` 且自带
        # `{"pct": 0.001}`，而配置合并是**深合并** ⇒ 用户显式把 model 换成
        # 其它值时，默认层的 `pct` 键会**残留**在 params 里
        # （`defaults.params` ⊕ `user.params`）。该键对其它模型无意义
        # （NoSlippage 无参 / FixedSlippage 用 amount）——透传即 `TypeError`。
        # 规则：**模型非 pct ⇒ 剥离 params 中的 `pct` 键**（用户显式给的
        # 其它键原样保留；剥空则视为无参数）。
        if slip_model_name != "pct" and isinstance(slip_params, dict) and "pct" in slip_params:
            slip_params = {k: v for k, v in slip_params.items() if k != "pct"} or None
        if slip_model_name == "none":
            logger.warning(
                "execution.slippage.model=none（显式声明）：本回测为**零摩擦"
                "基线**——默认已为 pct 0.001（单边 10bp）；报告将披露该口径"
            )
        self.slippage = registry.create(registry.SLIPPAGE_MODEL, slip_model_name, slip_params)
        # **B4-1（REQ-20261218-02）**：执行时点现金缩量开关（缺省 True）——
        # 生效值写回配置（随 manifest `config_effective`/`config_hash` 留痕；
        # 旧 run 只读、其产物无该键）。
        self.cash_shrink = bool(exec_cfg.get("cash_shrink", True))
        exec_cfg["cash_shrink"] = self.cash_shrink
        # **B5-1（REQ-20261218-02 D4）**：执行算法装配/校验（缺省 next_open；
        # 非法枚举/未知参数/POV rate > 0.30 → 装配期 ConfigError）。生效值
        # 写回配置随 manifest `config_effective` 留痕（新 run config_hash 变化；
        # next_open 成交路径逐位不变）。
        from btf.execution import algos as _algos

        raw_algo = exec_cfg.get("algo", _algos.DEFAULT_ALGO)
        if raw_algo is None or raw_algo == "":
            raw_algo = _algos.DEFAULT_ALGO
        try:
            algo_norm = _algos.validate_algo(raw_algo, exec_cfg.get("algo_params"))
        except _algos.AlgoConfigError as exc:
            raise ConfigError([f"execution.algo/algo_params 非法：{exc}"]) from exc
        self.algo = str(raw_algo)
        self.algo_params = dict(algo_norm)
        exec_cfg["algo"] = self.algo
        if algo_norm:
            exec_cfg["algo_params"] = dict(algo_norm)
        handler_cls = registry.resolve(
            registry.EXECUTION_HANDLER, exec_cfg.get("handler", "next_open")
        )
        handler_kwargs = dict(exec_cfg.get("handler_params") or {})
        handler_sig = inspect.signature(handler_cls).parameters
        if "cash_shrink" in handler_sig:
            handler_kwargs["cash_shrink"] = self.cash_shrink
        if "algo" in handler_sig:
            handler_kwargs["algo"] = self.algo
            handler_kwargs["algo_params"] = dict(self.algo_params)
        self.handler = handler_cls(
            cost_model=self.cost_model,
            slippage_model=self.slippage,
            instruments=self.instruments,
            **handler_kwargs,
        )
        rebalancer_params = {"instruments": self.instruments}
        rebalancer_params.update(exec_cfg.get("rebalancer_params") or {})
        self.rebalancer = registry.create(
            registry.REBALANCER, exec_cfg.get("rebalancer", "full"), rebalancer_params
        )

        risk_cfg = cfg.get("risk", {}) or {}
        rules = [
            registry.create(registry.RISK_RULE, r["name"], r.get("params"))
            for r in risk_cfg.get("rules", []) or []
        ]
        # fail-closed（19 号审查 P0-3；**Q1 裁决 A —— X-7，2026-09-28**）：
        # 空风控链**默认拒绝运行**（默认 False）——原实现仅 warning 后全量
        # 订单裸奔；v0.5.1 曾把默认层写成 True（实为 fail-open，与 CHANGELOG
        # 措辞矛盾，见 19 号 §17.4.2）。逃生开关须显式声明调试意图，并经
        # manifest 配置回显 + 报告假设章节披露（`viz.report._derived_disclosures`）
        self.risk_allow_empty = bool(risk_cfg.get("allow_empty_chain", False))
        if not rules and not self.risk_allow_empty:
            raise ConfigError(
                [
                    "risk.rules 为空且 risk.allow_empty_chain=false：拒绝以无风控"
                    "状态运行（fail-closed）。如确需裸奔回测（仅调试），"
                    "显式设置 risk.allow_empty_chain=true——该标记将在报告中披露。"
                ]
            )
        self.risk_manager = RuleChainManager(rules)
        if rules:
            logger.info("风控链已装配（%d 条，M2 5.2 引擎时序已接线）", len(rules))
        elif self.risk_allow_empty:
            logger.warning(
                "风控链为空且 risk.allow_empty_chain=true：全部订单放行（调试模式，报告将披露）"
            )

        if "seed" in cfg:
            logger.info("seed=%s 已记录（引擎确定性路径——随机策略 M2 起消费）", cfg["seed"])
        self.step_timings["装配·组件与策略"] = _pc() - _t
        return self

    def _resolve_instruments(
        self,
        universe_cfg: Mapping[str, Any],
        start: TradingDate,
        end: TradingDate | None = None,
    ) -> dict[str, Instrument]:
        """宇宙解析（explicit / all / index——v0.5 V5-4 指数成分）。

        R4 拆分：三种口径与两条回退/披露路径已下沉到 `UniverseResolver`；
        本方法只做**委托 + 回写** `index_universe`（月度 PIT 映射）与
        `index_universe_weights`（逐月权重；REQ-20261212-01，经 resolver
        只读属性取——`resolve()` 二元组契约不变）。
        """
        resolver = UniverseResolver(self.feed, notes=self.assembly_notes)
        instruments, monthly = resolver.resolve(universe_cfg, start, end)
        if monthly is not None:
            self.index_universe = monthly
            self.index_universe_weights = resolver.monthly_weights
        return instruments

    def _load_strategy(self, run_cfg: Mapping[str, Any]) -> StrategyBase:
        """module:Class 动态加载 + 构造参数注入（装配期，非 doc 的 init 期）。"""
        # LL-2（19 号 §133.2）：外部策略搜索路径；**幂等、去重、只加不删**。
        # 须为绝对路径（相对路径会随 CWD 漂移，破坏跨机可复现）；不存在即拒载。
        # T-18（§149 D-2）：逻辑抽到 `inject_strategy_paths`，与 WF 的
        # `declared_lookback` 共用同一份实现（禁第三份拷贝）。
        injected = inject_strategy_paths(run_cfg)
        spec = run_cfg["strategy"]
        module_name, _, class_name = spec.partition(":")
        # MM-2（19 号 §135.2）：同名包冲突检测（防御层）。sys.path 注入**不清洗
        # sys.modules**——若顶层包已被同进程从别处装载缓存（如真源
        # `代码/strategies`），importlib 会静默沿用缓存模块（MM-3 前 D-1 守卫
        # 空转的根因），故装载前显式拒绝；**禁止** `del sys.modules` 后重导
        # （同进程两套模块状态）。判定口径：缓存模块的 `__path__`（普通模块取
        # `__file__` 父目录）须位于某个注入目录**之下**——同源复用放行、异源
        # 同名拒载；未声明 `strategy_paths` 时不检测（无注入即无本批冲突面）。
        if injected:
            top = module_name.partition(".")[0]
            cached = sys.modules.get(top)
            if cached is not None:
                known = [Path(p).resolve() for p in getattr(cached, "__path__", [])]
                origin = getattr(cached, "__file__", None)
                if origin is not None:
                    known.append(Path(origin).resolve().parent)
                same_origin = any(p.is_relative_to(root) for p in known for root in injected)
                if not same_origin:
                    raise ConfigError(
                        [
                            f"run.strategy: 包名冲突：顶层包 {top!r} 已从"
                            f" {[str(p) for p in known]} 缓存装载，与配置声明的"
                            f" strategy_paths={[str(p) for p in injected]} 不符；"
                            f"包名冲突：请使用唯一包名（拒载，不静默沿用缓存）"
                        ]
                    )
        try:
            cls = getattr(importlib.import_module(module_name), class_name)
        except (ImportError, AttributeError) as exc:
            raise ConfigError([f"run.strategy: 加载失败 {spec!r}（{exc}）"]) from exc
        # 版本协商（19 号审查 P1-2/EX-2）：策略是最高频扩展点，原实现
        # importlib 直载**不校验 contract_version**（版本不兼容静默通过）；
        # 与 registry 插件同口径——未声明/主版本不符 → 拒载
        from btf.domain.contracts import negotiate

        negotiate(f"strategy:{spec}", getattr(cls, "contract_version", None))
        params = dict(run_cfg.get("params") or {})
        # 规则单一真源（H2）：策略声明 rules 参数 → 注入 RulesProvider
        # （YAML 不得出现规则参数字面量）
        signature = inspect.signature(cls.__init__).parameters
        if self.rules_provider is not None and "rules" in signature:
            params["rules"] = self.rules_provider
        # 指数成分宇宙（v0.5 V5-4）：策略声明 index_universe → 注入月度映射
        if self.index_universe is not None and "index_universe" in signature:
            params["index_universe"] = self.index_universe
        # 逐月指数权重（REQ-20261212-01）：与 index_universe **成对注入**——
        # 仅在非 None（source=index）且签名声明时注入；explicit/all 下不注入
        # （策略须给 `None` 默认值，否则 TypeError）。
        if self.index_universe_weights is not None and "index_universe_weights" in signature:
            params["index_universe_weights"] = self.index_universe_weights
        # LIQ 序列预计算（19 号报告 P0-1/§9.2）：策略声明 liq_series → 注入
        # 区间序列（阈值取 RulesProvider「L0_LIQ」，与策略消费同源）
        if "liq_series" in signature and self.rules_provider is not None and "run" in self.config:
            thresholds = self.rules_provider.get("L0_LIQ")
            period = (self.config.get("run") or {}).get("period") or {}
            if thresholds and period.get("start") and period.get("end"):
                from btf.data.liq import precompute_liq_series

                params["liq_series"] = precompute_liq_series(
                    _ymd(period["start"]).to_ymd(), _ymd(period["end"]).to_ymd(), thresholds
                )
                logger.info(
                    "LIQ 序列预计算注入：%d 交易日（%s~%s）",
                    len(params["liq_series"]),
                    period["start"],
                    period["end"],
                )
        return cls(**params)

    def _build_rules_provider(self, rules_cfg: Mapping[str, Any]) -> Any:
        """规则参数提供者（H2 单一真源）——**经 registry 名字表**（19 号
        P1-1/EX-1：原 if 硬分派 → 自定义 provider 注册后零源码改动生效）。"""
        src = rules_cfg.get("source")
        if src == "static":
            # 保留既有无参构造语义（version/params 由名字表工厂默认值决定）
            return StaticRulesProvider(params={}, version=rules_cfg.get("rules_version", "static"))
        if src == "mirror_json":
            path = rules_cfg.get("path")
            if not path:
                raise ConfigError(
                    [
                        "rules.path 必填（source=mirror_json）："
                        "镜像 JSON 由 tools/export_rules_mirror.py 导出"
                    ]
                )
            raise ConfigError(["mirror_json 已随 v7.7 资产退役"])
        # 扩展点兜底（19 号 P1-1/EX-1）：自定义 provider 经
        # `registry.register(RULES_PROVIDER, name, factory)` 注册后，
        # 配置 `rules.source: <name>` **零源码改动即生效**
        try:
            return registry.create(registry.RULES_PROVIDER, str(src), rules_cfg)
        except Exception as exc:
            raise ConfigError(
                [
                    f"rules.source: {src!r} 未支持（内置: static | mirror_json；"
                    f"扩展：经 registry.register 注册后即可用）：{exc}"
                ]
            ) from exc

    # ── ③ 执行 ──
    def _guard_feed_routing(self) -> None:
        """feed↔标的路由守卫（C-2 / 19 号 §163）。"""
        return ComponentAssembler(self).guard_feed_routing()

    def _guard_benchmark(self, period: Mapping[str, Any]) -> None:
        """装配期基准守卫（R4：逻辑下沉到 `component_assembler`）。"""
        return ComponentAssembler(self).guard_benchmark(period)

    def _guard_dataset_version(self, period: Mapping[str, Any]) -> None:
        """数据版本门禁（**RC-14**；R4：逻辑下沉到 `component_assembler`）。"""
        return ComponentAssembler(self).guard_dataset_version(period)

    def _data_tables(self) -> list[str]:
        """本次实际用到的表集（R4：逻辑下沉到 `component_assembler`）。"""
        return ComponentAssembler(self).data_tables()

    def _run_data_quality(self, period: Mapping[str, Any]) -> dict[str, Any]:
        """数据不变量校验（R4：逻辑下沉到 `component_assembler`）。"""
        return ComponentAssembler(self).run_data_quality(period)

    def _compute_data_version(self, period: Mapping[str, Any]) -> dict[str, Any]:
        """数据内容指纹（R4：逻辑下沉到 `component_assembler`）。"""
        return ComponentAssembler(self).compute_data_version(period)

    def dataset_fingerprint(self, period: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """数据指纹（BB-1 **实算**）只读入口——**CL-4** 冻结清单与 manifest 同源。

        为什么公开：`_compute_data_version` 原为落盘编排的内部步骤（只在
        `run()` 的落盘路径触发）；`bt dataset freeze`（19 号 §72.5）需要在
        **不跑回测**的前提下取得**同一实算**——R2「单一真值源」要求冻结清单的
        `content_hash` 与 RC-14 门禁 / `manifest.data_version` 逐字同源
        （`btf.data.version.compute` 同一函数），**不得另起一套哈希**。
        进程内 memo 与档位语义（`data.fingerprint_mode`）与 run 路径完全一致。
        """
        if getattr(self, "feed", None) is None:
            raise RuntimeError("先 build 再取数据指纹（CL-4 dataset_fingerprint）")
        period = period or (self.config.get("run") or {}).get("period")
        if not period:
            raise ConfigError(["run.period 未声明：无法确定冻结口径（CL-4）"])
        return self._compute_data_version(period)

    def run(self, *, store: LocalRunStore | None = None, persist: bool = True) -> Any:
        """Engine 执行 + RunStore 落盘（04 §8.3.8；08 §13.3）。

        R4 第二刀：落盘编排已下沉到 `RunOrchestrator`（本方法只做委托）；
        时序、异常终态与产物纪律见该类文档。
        """
        return RunOrchestrator(self).run(store=store, persist=persist)

    @staticmethod
    def _warn_if_short_period(result: Any) -> None:
        """极短区间告警（BB-4 / OBS-1，19 号 §33.6④）：**不阻断**。

        极短区间的部分指标"数学有定义、业务无意义"（实测：3 日区间
        `information_ratio = −31.83`），会污染 `optimize --objective` 排序；
        API 侧记 warning，CLI 侧另行打印到 stdout（用户可见）。
        """
        n_days = getattr(result, "n_days", 0) or 0
        if n_days == 0:
            logger.warning(
                "未读到任何交易日（检查 feed↔标的路由/数据区间）——"
                "本次运行不含策略信息（C-3 / 19 号 §163）"
            )
        elif n_days < SHORT_PERIOD_TRADING_DAYS:
            logger.warning(
                "极短区间：%d 个交易日（< %d）——部分指标数学有定义但业务无意义，"
                "勿用于 optimize --objective 排序（19 号 OBS-1/BB-4）",
                n_days,
                SHORT_PERIOD_TRADING_DAYS,
            )

    def _analyzer_names(self) -> list[str] | None:
        """`analysis.metrics` 名字表（19 号 EX-1：注册自定义 Analyzer 后
        经配置指定即生效——零源码改动；缺省 None = 内置全集）。"""
        names = ((self.config or {}).get("analysis") or {}).get("metrics")
        return [str(n) for n in names] if names else None

    #: 基准代码形制（schema 同步：`^\d{6}\.(SH|SZ|BJ)$`）
    _BENCHMARK_RE = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")

    def step_timings_line(self) -> str:
        """分步耗时单行摘要（R5-4：`bt run --verbose` 消费；**不得恒空**）。"""
        if not self.step_timings:
            return "（无分步计时）"
        parts = [f"{k}={v:.2f}s" for k, v in self.step_timings.items()]
        parts.append(f"合计={sum(self.step_timings.values()):.2f}s")
        return " | ".join(parts)

    def _table_store(self) -> Any:
        """共享表级缓存（Z-3）：懒建一次，基准守卫与取数共用（免双重 IO）。

        root 取 feed 的 root（MemoryFeed 等无 root → `YearTableStore` 默认
        主库路径，与 `index_series` 原行为一致）。
        """
        if self._data_store is None:
            from btf.data.core import YearTableStore

            self._data_store = YearTableStore(root=getattr(self.feed, "root", None), max_entries=16)
        return self._data_store

    @staticmethod
    def _snapshot_ymd(snap: Any) -> str:
        """快照日期 → YMD（容忍 `TradingDate` 与已序列化字符串两种形态）。"""
        date = getattr(snap, "date", None)
        if date is None and isinstance(snap, Mapping):
            date = snap.get("date")
        return date.to_ymd() if hasattr(date, "to_ymd") else str(date)

    @staticmethod
    def _snapshot_value(snap: Any) -> float:
        """快照 NAV（同上双形态容忍）。"""
        value = getattr(snap, "total_value", None)
        if value is None and isinstance(snap, Mapping):
            value = snap.get("total_value")
        return float(value)

    def _benchmark_metrics(self, snapshots: Sequence[Any]) -> dict[str, Any]:
        """基准相对指标（19 号 R2.5 / P1-10）：配置 `report.benchmark` 才计算。

        死键转活键——原 `report.benchmark` 校验通过但零消费、不报错、无痕迹。
        基准缺日 → `BenchmarkError`（fail-closed，禁止前向填充）。

        R4 剩余：参数改为 **`snapshots`**（以便作为 `compute_run_metrics(extras=…)`
        的可调用对象——三处链共用同一形态）；**兼容旧形态**：传入 `RunResult`
        （有 `.snapshots`）时自动取值——与 `compute_all` / `_snapshot_ymd` 的
        "双形态容忍"口径一致（复核路径是 `SnapshotRecord`，运行路径是
        `PortfolioSnapshot`，本处则可能是整个 result）。

        **MM-6（19 号 §137 B）**：`report.benchmark` 可为 1–3 个代码的数组。
        **首个＝主基准**：只有主基准的数值进 `metrics.json`（键名/数值口径
        **逐字不变** ⇒ R1 digest 不受影响）；其余基准只算**披露明细**存
        `self.benchmark_details`（随 manifest 落 `report.benchmarks[]`，报告
        渲染对照表）——P0-NEW-7：metrics 只许数值，第二基准不得污染。
        """
        if hasattr(snapshots, "snapshots"):
            snapshots = snapshots.snapshots
        from btf.config.loader import benchmark_symbols

        symbols = benchmark_symbols(self.config.get("report") or {})
        self.benchmark_details = ()
        if not symbols:
            return {}
        # 主基准（首个）——唯一进 metrics 的一条
        metrics = self._relative_metrics_for(symbols[0], snapshots)
        if not metrics:
            return {}
        details = [dict(metrics, symbol=symbols[0], primary=True)]
        for symbol in symbols[1:]:
            row = self._compute_relative(symbol, snapshots)
            details.append(dict(row, symbol=symbol, primary=False))
        self.benchmark_details = tuple(details)
        return metrics

    def _relative_metrics_for(
        self,
        symbol: Any,
        snapshots: Sequence[Any],
        *,
        analysis: Mapping[str, Any] | None = None,
    ) -> dict[str, float]:
        """数值型相对指标（**元信息已剥离**；run 与 R1 复核共用同一实现）。

        P0-NEW-7（19 号 §24.3）后：返回 dict **只含数值**——`benchmark_symbol`
        属元信息，混入数值指标集会让 `save_metrics` 的 `float()` 在回测**跑完
        之后**崩（长区间白烧）；现元信息留 `self.benchmark_symbol`（披露用）。

        本助手同时供 `verify_run` 使用（R1 复核须与落盘口径一致：原复核只算
        基础 15 项、落盘含基准项 → 配了基准的 run 复核摘要必然不符）。

        MM-6（19 号 §137 B）：本助手只算**一个**基准；多基准分发在
        `_benchmark_metrics`（主基准经本助手进 metrics，其余经 `_compute_relative`
        只进披露）——单一计算真源不变。
        """
        metrics = self._compute_relative(symbol, snapshots, analysis=analysis)
        if metrics:
            self.benchmark_symbol = str(symbol)
        return metrics

    def _compute_relative(
        self,
        symbol: Any,
        snapshots: Sequence[Any],
        *,
        analysis: Mapping[str, Any] | None = None,
    ) -> dict[str, float]:
        """单个基准的数值型相对指标（MM-6 拆出的纯计算半边，无身份副作用）。"""
        if not symbol or not snapshots:
            return {}
        from btf.analytics.benchmark import relative_metrics
        from btf.data.index_series import load_index_closes

        # 快照两种形态都要吃（复核路径 `bundle.snapshots` 是 `SnapshotRecord`，
        # 其 `date` 已是 YMD 字符串；运行路径是 PortfolioSnapshot，date 为
        # TradingDate）——与 `compute_all` 的双形态容忍口径一致
        days = [self._snapshot_ymd(s) for s in snapshots]
        _days, bench_closes = load_index_closes(
            str(symbol), days[0], days[-1], trading_days=days, store=self._table_store()
        )
        navs = [self._snapshot_value(s) for s in snapshots]
        # 配置来源双通道：run 取当前 config；**verify** 取 manifest 生效配置
        # （复核路径 `self.config` 为 None——原写法会 AttributeError）
        if analysis is None:
            analysis = dict((self.config or {}).get("analysis") or {})
        metrics = relative_metrics(
            navs,
            bench_closes,
            symbol=str(symbol),
            risk_free_rate=float(analysis.get("risk_free_rate", 0.0)),
            annualization_factor=int(analysis.get("annualization_factor", DEFAULT_ANNUALIZATION)),
        )
        metrics.pop("benchmark_symbol", None)  # 元信息剥离（P0-NEW-7）
        logger.info(
            "基准对比：%s（%d 日对齐）→ %d 项相对指标已计算", symbol, len(days), len(metrics)
        )
        return metrics

    def _run_engine(self, event_log_path) -> Any:
        """Engine 构造与执行（落盘与否共用）。"""
        run_cfg = self.config["run"]
        period = run_cfg["period"]
        # 截面限制 = 交易宇宙（V3-1 混合表必需；v0.5 V5-3 起对所有 Feed
        # 生效——标的谓词下推令子集宇宙场景（B2/B4）免扫全市场年表）
        # ⚠️ 注释订正（19 号 §20.3.4 / §20.5）：原写「全市场宇宙（source=all）
        # **语义不变**」与事实**相反**——source=all 原在起点冻结宇宙，十年
        # 损失 48.3% 标的（P0-NEW-4，已修：`_resolve_all_universe` 期间并集）。
        # 现状口径：截面恒 = 装配期宇宙（静态），跨期新增由装配期披露。
        cross = sorted(self.instruments) if self.instruments else None
        # **REQ-20261211-01**：策略层估值访问器的装载器——**run 级单例**（按
        # `(symbol, field)` 缓存全历史；ctx 每 bar 重建，缓存放 ctx 会逐日重读
        # 23 个年文件）。构造零 IO：真实读盘只在策略调用
        # `ctx.valuation_history` 时发生（未使用的策略/配置零开销）。
        valuation_loader = IndexValuationLoader(root=getattr(self.feed, "root", None))
        # **REQ-20261212-02**：策略层指数价格访问器的装载器——同型 run 级单例
        # （按 `symbol` 缓存 `index_daily` 全历史；构造零 IO，仅在策略调用
        # `ctx.index_history` 时读盘）。
        index_loader = IndexPriceLoader(root=getattr(self.feed, "root", None))
        # **REQ-20261216-01**：策略层基本面/估值/行业访问器的装载器——同型
        # run 级单例（构造零 IO；未使用新访问器的策略/配置零额外读盘）。
        # **REQ-20261217-02**：+moneyflow_loader（同一生命周期）。
        _root = getattr(self.feed, "root", None)
        fundamental_loader = FundamentalPitLoader(root=_root)
        daily_basic_loader = DailyBasicLoader(root=_root)
        moneyflow_loader = MoneyflowLoader(root=_root)
        industry_loader = IndustryLoader(root=_root)
        # **REQ-20261222-01**：策略层龙虎榜/股东增减持访问器的装载器——同型
        # run 级单例（构造零 IO；未使用新访问器的策略/配置零额外读盘）。
        top_list_loader = TopListLoader(root=_root)
        holder_trade_loader = StkHoldertradeLoader(root=_root)
        # **REQ-20261223-05 U3**：策略层两融/解禁访问器的装载器——同型 run 级
        # 单例（构造零 IO）。解禁外部缓存：未声明且无 env 覆盖 → None（零读盘）；
        # 声明（config 或 BTFTOOL_UNLOCK_CACHE_PATH/SHA256 覆盖）→ 校验 + preflight
        # fail-closed（UnlockDataError 透传）；生效值回写 config 随 manifest 留痕。
        margin_loader = MarginLoader(root=_root)
        unlock_loader = self._ensure_unlock_loader()
        engine = Engine(
            self.feed,
            self.strategy,
            start=_ymd(period["start"]),
            end=_ymd(period["end"]),
            initial_cash=run_cfg.get("initial_cash", 1_000_000.0),
            handler=self.handler,
            rebalancer=self.rebalancer,
            risk_manager=self.risk_manager,
            instruments=self.instruments,
            cross_section=cross,
            event_log_path=event_log_path,
            # CL-3（19 号 §72.4 Q-2(b)）：退市清算口径（schema 声明；默认 carry
            # ＝ 现状，零回归；writeoff 供压力口径显式选择——CLI
            # `--delisted-settlement writeoff` / `--set run__delisted_settlement=…`）
            delisted_settlement=str(run_cfg.get("delisted_settlement") or "carry"),
            # **R62′（N64，19 号 §118）**：消费侧价格视图（schema 声明；
            # 缺省 `adjusted`＝喂给策略的 bar 走 qfq（ref＝区间起点）——
            # 记账侧恒名义价（ADR-6 不动）；`nominal` 供对照与回归比对。
            price_view=str(run_cfg.get("price_view") or "adjusted"),
            valuation_loader=valuation_loader,
            index_loader=index_loader,
            fundamental_loader=fundamental_loader,
            daily_basic_loader=daily_basic_loader,
            moneyflow_loader=moneyflow_loader,
            industry_loader=industry_loader,
            top_list_loader=top_list_loader,
            holder_trade_loader=holder_trade_loader,
            margin_loader=margin_loader,
            unlock_loader=unlock_loader,
        )
        return engine.run()

    def _ensure_unlock_loader(self) -> UnlockLoader | None:
        """解禁外部缓存装载器（装配期解析一次；幂等）。"""
        if not self._unlock_loader_resolved:
            self.unlock_loader = self._build_unlock_loader()
            self._unlock_loader_resolved = True
        return self.unlock_loader

    def _build_unlock_loader(self) -> UnlockLoader | None:
        """解禁外部缓存装配（REQ-20261223-05 U3-C；声明即读盘 / fail-closed）。

        读取 `data.unlock_cache` 后套 `BTFTOOL_UNLOCK_CACHE_PATH` /
        `BTFTOOL_UNLOCK_CACHE_SHA256` 覆盖（仅 `BTFTOOL_` 前缀）；未声明且无
        env 覆盖 → None（零读盘、旧配置零影响）。声明时校验 dict/path/sha256
        （非法 → ConfigError，文案含 `data.unlock_cache`）→ `UnlockLoader` →
        `preflight()`（失败 `UnlockDataError` 透传）。生效值（含 env 覆盖）写回
        `self.config["data"]["unlock_cache"]`，随 `config_effective`/`config_hash`
        留痕。
        """
        data_cfg = (self.config or {}).get("data") or {}
        raw_uc = data_cfg.get("unlock_cache")
        env_path = os.environ.get("BTFTOOL_UNLOCK_CACHE_PATH")
        env_sha = os.environ.get("BTFTOOL_UNLOCK_CACHE_SHA256")
        override_path = env_path.strip() if isinstance(env_path, str) and env_path.strip() else None
        override_sha = env_sha.strip() if isinstance(env_sha, str) and env_sha.strip() else None
        if raw_uc is None and override_path is None and override_sha is None:
            return None
        if raw_uc is not None and not isinstance(raw_uc, dict):
            raise ConfigError(
                [f"data.unlock_cache 必须为对象（含 path 与 sha256），收到 {type(raw_uc).__name__}"]
            )
        effective: dict[str, Any] = dict(raw_uc or {})
        if override_path is not None:
            effective["path"] = override_path
        if override_sha is not None:
            effective["sha256"] = override_sha
        path = effective.get("path")
        if not isinstance(path, str) or not path.strip():
            raise ConfigError(
                ["data.unlock_cache.path 必须是非空字符串（解禁缓存 parquet 文件路径）"]
            )
        sha = effective.get("sha256")
        if (
            not isinstance(sha, str)
            or len(sha) != 64
            or any(c not in "0123456789abcdef" for c in sha)
        ):
            raise ConfigError([f"data.unlock_cache.sha256 须为 64 位小写 hex 字符串，收到 {sha!r}"])
        path = path.strip()
        # 生效值写回配置（随 manifest `config_effective`/`config_hash` 留痕）
        cfg_data = dict(self.config.get("data") or {})
        cfg_data["unlock_cache"] = {"path": path, "sha256": sha}
        self.config["data"] = cfg_data
        loader = UnlockLoader(path, expected_sha256=sha)
        loader.preflight()
        return loader

    def _rules_version(self) -> str:
        """规则源版本指纹（H2：RulesProvider 提供；无 → "none"）。"""
        provider = getattr(self, "rules_provider", None)
        return provider.rules_version() if provider is not None else "none"

    def _rules_overrides(self) -> list[dict[str, Any]]:
        """显式 override 清单（覆盖即留痕，04 §8.3.7）。"""
        rules_cfg = self.config.get("rules") or {}
        overrides = rules_cfg.get("overrides") or []
        return [dict(o) for o in overrides]

    def _analysis_config(self) -> dict[str, Any]:
        """指标配置（annualization_factor / risk_free_rate；04 §8.5）。"""
        return dict(self.config.get("analysis") or {})

    # ── ④ 加载历史 run ──
    def load_run(self, run_id: str, *, store: LocalRunStore | None = None) -> RunBundle:
        """产物重载（04 §8.3.8；报告再生成与 R1 对账入口）。"""
        return (store or LocalRunStore()).load(run_id)

    def load_manifest(self, run_id: str, store: LocalRunStore | None = None) -> RunManifest:
        """只读取 manifest（R1 复核：四版本 + metrics_digest 比对）。"""
        return (store or LocalRunStore()).read_manifest(run_id)

    # ── ⑤ R1 复核（08 §13.1）──
    def verify_run(self, run_id: str, *, store: LocalRunStore | None = None) -> dict[str, Any]:
        """R1 复核：从**落盘产物**重算指标 → 与 manifest.metrics_digest 比对。

        复核路径与 run() 的落盘路径分离（报告/归档后仍可自校验）：产物
        snapshots/fills → compute_all → metrics_digest_of → 比对。
        """
        bundle = self.load_run(run_id, store=store)
        fills = [_fill_from_row(row) for row in bundle.fills]
        # 基准相对指标（P0-NEW-7 衍生修复）：落盘 metrics 含基准项，复核原只算
        # 基础 15 项 → 配了基准的 run 摘要**必然不符**（假告警）；基准号取自
        # manifest 生效配置（与落盘同源，不依赖当前 runtime.config）。
        # **MM-6（19 号 §137 B）**：多基准时只复核**主基准**（首个）——落盘
        # metrics 只含主基准数值，其余基准在披露区（不进 digest）。
        from btf.config.loader import benchmark_symbols

        symbols = benchmark_symbols(bundle.manifest.config_effective.get("report") or {})
        symbol = symbols[0] if symbols else None

        # **R61′（N63；§114.2 第 1 条）**：复核路径的折算序列**从产物还原**
        # （`events.jsonl` 的已应用 `corporate_action`——与落盘路径同源；
        # 采样降级日志缺事件时 WARN，见 `consolidations_from_events`）。
        from btf.runtime.run_orchestrator import consolidations_from_events

        metrics = compute_run_metrics(
            bundle.snapshots,
            fills,
            self._metrics_config(bundle),
            analyzer_names=self._analyzer_names(),
            resolver=lambda name: registry.resolve(registry.ANALYZER, name),
            extras=lambda snaps: self._relative_metrics_for(
                symbol, snaps, analysis=self._metrics_config(bundle)
            ),
            consolidations=consolidations_from_events(store.events_path(run_id)),
        )
        digest = metrics_digest_of(metrics)
        expected = bundle.manifest.metrics_digest
        # 产物完整性：metrics.json 回读的摘要亦须与 manifest 一致（篡改可检出）
        stored = metrics_digest_of(bundle.metrics) if bundle.metrics else None
        return {
            "run_id": run_id,
            "status": bundle.manifest.status,
            "digest": digest,
            "expected": expected,
            "stored_digest": stored,
            "match": digest == expected and stored == expected,
            "recompute_match": digest == expected,
            "stored_match": stored == expected,
            "n_snapshots": len(bundle.snapshots),
            "n_fills": len(fills),
            "metrics": metrics,
        }

    def _metrics_config(self, bundle: RunBundle) -> dict[str, Any]:
        """复核用指标配置（取自 manifest 生效配置的 analysis 段）。"""
        return dict(bundle.manifest.config_effective.get("analysis") or {})


__all__ = ["BTFRuntime", "DataQualityError", "fee_segments", "make_store"]
