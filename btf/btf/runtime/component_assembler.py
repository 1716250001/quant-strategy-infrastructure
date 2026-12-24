# -*- coding: utf-8 -*-
"""**ComponentAssembler** —— 装配期的门与披露（R4 拆分；原 `BTFRuntime` 私有方法）。

收口的是"**装配期到底要过哪些门、产出哪些披露**"这一族职责：

| 函数 | 职责 |
|---|---|
| `guard_benchmark(rt, period)` | 基准装配期守卫（形制 + `index_daily` 零行即 `ConfigError`，避免跑完整段才报错——P1-NEW-6） |
| `data_tables(rt)` | 本次实际用到的表集（指纹只覆盖它；按宇宙标的路由——BB-1） |
| `run_data_quality(rt, period)` | 数据不变量校验（CC-1..CC-5）+ 装配期门 + 产物载荷（批 8） |
| `compute_data_version(rt, period)` | 数据内容指纹（三档 meta/fast/full；**仅在落盘路径**实算——BB-1） |

形态说明：本轮把它们落成**接受 `rt` 的函数**（而非持有 runtime 的类）——
方法体与拆分前**逐字一致**（由脚本搬移），故语义等价性由既有 824 测试直接验证；
后续子批可再收敛为持有显式依赖的类（配合 `RunOrchestrator` 一并做）。
"""

from __future__ import annotations

import copy
import hashlib
import logging
from collections import OrderedDict
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from btf.config.validation import ConfigError
from btf.domain.types import TradingDate, parse_trading_date

logger = logging.getLogger(__name__)


class DataQualityError(RuntimeError):
    """数据不变量校验失败（`data.quality.strict=true`，fail-closed）。

    BB-1/P2-NEW-8 系列后随装配期门一并下沉到本模块；`btf.runtime` **再导出**
    该名（对外 API 不变，调用方无需改动）。
    """


__all__ = ["ComponentAssembler", "DataQualityError"]


def _ymd(s: str) -> TradingDate:
    """`_runtime` 时期的私有别名 —— 现统一走 `domain.types` 单一真源（R4）。"""
    return parse_trading_date(s)


#: 数据指纹**进程内 memo**（BB-1；随 `compute_data_version` 一并下沉到此）：
#: 键 = (root, tables, years, mode)。同一进程内重复 build/run（网格/批量 `--set`）
#: 不应重复付算力；跨进程的 `bt run` 仍会重新实算 ⇒ 数据重写可检出。
#: D11：无界 dict → **有界 LRU（8 条）**，与 `_VERSION_INFO_MEMO` 同界——网格
#: 搜索的组合数远超保留价值，旧实现会随组合线性涨内存。
_FINGERPRINT_MEMO: OrderedDict[tuple, Any] = OrderedDict()
_FINGERPRINT_MEMO_MAX = 8

#: **P3（19 号 §242）**：装配结果**进程内** memo（甲档）——只缓存两份纯数据
#: （`data_quality` 载荷 + `data_version` 字典），**不缓存 runtime 对象**。
#: 键含 `expected_hash`（数据契约变了必须失效）；LRU 上限 8 条。
#: 收益：网格/多组同进程内，质检（≈8 s/组）与指纹只算一次。
_QUALITY_MEMO: OrderedDict[tuple, tuple[dict[str, Any], tuple[str, ...], str, str | None]] = (
    OrderedDict()
)
_QUALITY_MEMO_MAX = 8
#: 两份纯数据的另一份：`compute_data_version` 的**返回字典**（同样 LRU 8 条）。
#: 键另含 `end_ymd`（`anchor_date` 夹取区间末）与 `expected_hash`（契约变更即失效）。
_VERSION_INFO_MEMO: OrderedDict[tuple, dict[str, Any]] = OrderedDict()
_VERSION_INFO_MEMO_MAX = 8

#: **P16 ①（19 号 §165）**：数据水位**只取行情表**。`stock_basic.date_max` 是
#: 「最新一只股票的上市日」（实测 20260930），与数据水位语义无关——混进来会把
#: 水位顶到最新上市日，**掩盖行情表只到区间末**的事实（`suspend_d`／`adj_factor`
#: ／`stk_limit`／`etf_limit` 同理属状态/限价/复权侧，不是行情水位）。
_PRICE_TABLES = frozenset({"daily", "fund_daily", "index_daily"})


def _price_anchor(tables_detail: Mapping[str, Any], end_ymd: str) -> str:
    """行情表数据水位：`min` 聚合 ＋ 夹取区间末（**P16 ①②③**）。

    - ① 只看行情表（`_PRICE_TABLES`）：`stock_basic` 等不参与；
    - ② **min**（不是 max）：取最滞后的行情表为真实水位，避免最新表掩盖滞后表；
    - ③ 夹取区间末：静态/未来日期不把锚点写成未来（声明侧同口径夹取）。
    无行情表 `date_max` ⇒ 返回空串（调用方按各自语义兜底）。
    """
    marks = [
        d["date_max"]
        for name, d in tables_detail.items()
        if name in _PRICE_TABLES and d.get("date_max")
    ]
    if not marks:
        return ""
    return min(min(marks), end_ymd) if end_ymd else min(marks)


class ComponentAssembler:
    """装配期的**门与披露**（R4 第二刀：由模块函数升级为持有显式依赖的协作类）。

    依赖只有装配根 `rt`（显式传入，不再散落在门面里），对外四件事：

    | 方法 | 职责 |
    |---|---|
    | `guard_benchmark(period)` | 基准装配期守卫（形制 + `index_daily` 零行即 `ConfigError`——P1-NEW-6；避免跑完整段才报错） |
    | `data_tables()` | 本次实际用到的表集（指纹只覆盖它；按宇宙标的路由——BB-1） |
    | `run_data_quality(period)` | 数据不变量校验 CC-1..CC-5 + 装配期门 + 产物载荷（批 8） |
    | `compute_data_version(period)` | 数据内容指纹（三档 meta/fast/full；**仅在落盘路径**实算——BB-1） |

    纪律：四者都**可能改变运行是否继续**（抛 `ConfigError` / `DataQualityError`），
    故集中在一处便于审计"装配期到底过了哪些门"。
    """

    def __init__(self, rt: Any) -> None:
        self.rt = rt

    def data_tables(self) -> list[str]:
        """区间涉及的表（BB-1：指纹只覆盖"实际用到的数据"）。

        价格表按宇宙实际标的的 `daily_table_of` 取（股票/ETF/指数混合表场景）；
        另含身份与状态侧（stock_basic / suspend_d / adj_factor / 限价表）与
        基准（index_daily，配了 `report.benchmark` 才计入）；`source=index` 宇宙
        另纳入 `index_weight`（REQ-20261213-02），`data.extra_tables` 声明的表
        并入（白名单 + 声明即契约，见 `_declared_extra_tables`）。
        """
        from btf.data.tables_meta import daily_table_of
        from btf.domain.types import is_fund_code

        tables = {daily_table_of(sym) for sym in self.rt.instruments} or {"daily"}
        tables |= {"stock_basic", "suspend_d", "adj_factor"}
        tables |= {"stk_limit", "etf_limit"}
        # D-1（19 号 §255，裁决 R-1）：**仅当宇宙含基金代码**时纳入 fund_basic
        # ——纯股票配置（a1 类）的 data_version 必须逐字不变；无条件加入会让
        # a1 指纹无谓变化并触发版本门禁。
        if any(is_fund_code(sym) for sym in self.rt.instruments):
            tables.add("fund_basic")
        if (self.rt.config.get("report") or {}).get("benchmark"):
            tables.add("index_daily")
        # REQ-20261213-02（OBS-20261212-18）：**仅 `source=index` 宇宙**纳入
        # `index_weight`——成分宇宙由 `index_weight` 月末快照决定，权重快照变化
        # 必须反映到 `data_version`。判定对象是**宇宙来源**（`run.universe.source`）
        # 而非标的类型：`_index()` 展开后的 `instruments` 是成分并集（股票/ETF），
        # 本就不含指数码；纯股票/ ETF 配置逐字不变。
        if self._universe_source() == "index":
            tables.add("index_weight")
        tables |= self._declared_extra_tables()
        return sorted(tables)

    def _universe_source(self) -> str:
        """有效宇宙来源（与 `UniverseResolver.resolve` **同源同缺省**：explicit）。"""
        universe_cfg = (self.rt.config.get("run") or {}).get("universe") or {}
        return str(universe_cfg.get("source", "explicit"))

    def _declared_extra_tables(self) -> frozenset[str]:
        """`data.extra_tables`：白名单校验 + 「声明即契约」存在性/行数校验（A5）。

        白名单（`EXTRA_TABLES_ALLOWED`）语义＝策略经 ctx/注入可达、且不在基础
        表集内的表；已由既有分支纳入者（如 `report.benchmark` 的 `index_daily`）
        重复声明**幂等去重**（set 去重；与 Schema `uniqueItems` 的严格性不同，
        编程式 config 允许重复）。守卫挂在 `data_tables()` 入口 ⇒ 门禁 /
        `bt dataset freeze` / manifest 三路同源生效；内存 Feed 的指纹早退分支
        另在 `compute_data_version()` 内复用本方法（R1-1）。
        """
        declared = (self.rt.config.get("data") or {}).get("extra_tables") or []
        if not declared:
            return frozenset()
        if not isinstance(declared, (list, tuple)) or not all(isinstance(x, str) for x in declared):
            raise ConfigError(["data.extra_tables: 须为字符串数组（声明即契约）"])
        from btf.data.tables_meta import EXTRA_TABLES_ALLOWED

        unknown = sorted(set(declared) - EXTRA_TABLES_ALLOWED)
        if unknown:
            raise ConfigError(
                [
                    f"data.extra_tables: 表 {unknown} 不在白名单 "
                    f"{sorted(EXTRA_TABLES_ALLOWED)}"
                    "（基础表无需声明；未登记表不得声明）"
                ]
            )
        root = getattr(getattr(self.rt, "feed", None), "root", None)
        if root is None:
            raise ConfigError(
                [
                    f"data.extra_tables: 声明的表 {sorted(set(declared))} 无法核验——"
                    "内存 Feed 无文件主库（声明即契约，拒跑）"
                ]
            )
        from btf.data.core import YearTableStore

        store = YearTableStore(Path(root))
        for name in sorted(set(declared)):
            metas = store.file_metas(name)
            if not metas or sum(m.num_rows for m in metas) == 0:
                raise ConfigError(
                    [
                        f"data.extra_tables: 声明的表 {name!r} 在 {root} 不存在或零行"
                        "（声明即契约，拒跑）"
                    ]
                )
        return frozenset(declared)

    def guard_feed_routing(self) -> None:
        """装配期 feed↔标的路由校验（C-2 / 19 号 §163）。

        对宇宙逐标的取 `daily_table_of(sym)`，与当前 feed 的 `daily_tables`
        能力表比对；不匹配即 `ConfigError`，点名标的与所需表。**不采纳**
        自动路由（会改变同一配置历史 run 的数字，破坏可比性）。
        自定义 Feed 未声明 `daily_tables` ⇒ 跳过（不阻断第三方 Feed）。
        """
        from btf.data.tables_meta import (
            format_routing_conflicts,
            routing_conflicts,
        )

        # D-2（19 号 §255）：比对与消息格式化抽到 `tables_meta`，与
        # `config-check` **共用同一实现**；能力表仍取**实例**（第三方 Feed
        # 可写在 `__init__` 里——改名解析会静默跳过，属行为变更）。
        caps = getattr(self.rt.feed, "daily_tables", None)
        if not caps:
            return
        feed_name = str((self.rt.config.get("data") or {}).get("feed") or "?")
        bad = routing_conflicts(self.rt.instruments, caps)
        if bad:
            raise ConfigError(format_routing_conflicts(bad, feed_name, caps))
        logger.info(
            "feed 路由校验通过：%d 标的（%s 能力表 %s）",
            len(self.rt.instruments),
            feed_name,
            sorted(caps),
        )

    def guard_benchmark(self, period: Mapping[str, Any]) -> None:
        """装配期基准守卫（P1-NEW-6）：形制 + 区间覆盖（零行即 ConfigError）。

        **MM-6（19 号 §137 B）**：`report.benchmark` 可为 1–3 个代码的数组 ⇒
        **逐个**校验（任一个形制非法或区间零行即拒），错误信息点名是哪一个
        ——不允许「主基准过了、次基准跑完才崩」。
        """
        from btf.config.loader import benchmark_symbols

        symbols = benchmark_symbols(self.rt.config.get("report") or {})
        if not symbols:
            return
        from btf.data.index_series import probe_index_coverage

        for symbol in symbols:
            if not self.rt._BENCHMARK_RE.match(str(symbol)):
                raise ConfigError(
                    [
                        f"report.benchmark={symbol!r} 形制非法：应为"
                        f"「6 位数字.交易所」（如 000300.SH / 399006.SZ / 000905.SH）"
                    ]
                )

            n = probe_index_coverage(
                str(symbol),
                _ymd(period["start"]).to_ymd(),
                _ymd(period["end"]).to_ymd(),
                root=getattr(self.rt.feed, "root", None),
                store=self.rt._table_store(),
            )
            if n == 0:
                raise ConfigError(
                    [
                        f"report.benchmark={symbol} 在区间 {period['start']}~"
                        f"{period['end']} 内无任何行情（index_daily 零行）——"
                        f"请核对基准代码或区间；装配期即拒绝，避免跑完整段回测才报错"
                    ]
                )
            logger.info("基准装配期校验通过：%s（区间内 %d 个交易日有行情）", symbol, n)

    def run_data_quality(self, period: Mapping[str, Any]) -> dict[str, Any]:
        """装配期数据不变量校验（CC-1..CC-5；CC-6 产物/披露见 `run()` 与报告）。

        - `data.quality.enabled`（缺省 true）：关闭即记录 `enabled=false` 并披露
          （**不**静默跳过——铁律新 16）；
        - `data.quality.max_symbols`（缺省 200）：宇宙超限时按**字典序前缀**
          决定性抽样（可复核），并在报告/日志中标注 `sampled_symbols=true`；
        - `data.quality.strict`（缺省 false）：true → 发现异常即 `DataQualityError`
          （fail-closed）；false → 告警 + 记入产物（"个别脏点不阻断整轮"）。
        """
        from time import perf_counter

        qcfg = dict((self.rt.config.get("data") or {}).get("quality") or {})
        if not qcfg.get("enabled", True):
            logger.info("数据不变量校验：配置关闭（data.quality.enabled=false）")
            return {
                "enabled": False,
                "note": "已由配置关闭（data.quality.enabled=false）——"
                "本 run 未做 CC-1..CC-5 校验（披露而非静默）",
            }
        root = getattr(self.rt.feed, "root", None)
        if root is None:
            logger.info("数据不变量校验：内存 Feed（无文件可校验，标注 skipped）")
            return {
                "enabled": False,
                "mode": "in-memory",
                "note": "内存 Feed：无文件级数据可校验（非静默跳过）",
            }
        universe = sorted(self.rt.instruments)  # dict[symbol, Instrument] 的键
        cap = int(qcfg.get("max_symbols", 200) or 0)
        sampled = bool(cap) and len(universe) > cap
        symbols = universe[:cap] if sampled else universe
        classes = {i.asset_class.value for i in self.rt.instruments.values()}
        price_tables = ("daily",) + (("fund_daily",) if "etf" in classes else ())
        limit_tables = ("stk_limit",) + (("etf_limit",) if "etf" in classes else ())
        start_ymd = _ymd(period["start"]).to_ymd()
        end_ymd = _ymd(period["end"]).to_ymd()
        # ── P3（19 号 §242）：进程内装配结果 memo（甲档）──────────────────
        # 键含 `expected_hash` ⇒ 数据契约一变即失效（P3-5）；宇宙哈希覆盖
        # 「同进程内 `--set` 改 universe」；配置指纹覆盖 quality/strict 与基准。
        ds_cfg = (self.rt.config.get("data") or {}).get("dataset") or {}
        memo_key = (
            str(root),
            start_ymd,
            end_ymd,
            str(ds_cfg.get("expected_hash") or ""),
            tuple(sorted((k, repr(v)) for k, v in qcfg.items())),
            repr((self.rt.config.get("report") or {}).get("benchmark")),
            hashlib.sha1("\n".join(universe).encode("utf-8")).hexdigest(),
            price_tables,
            limit_tables,
        )
        t_hit = perf_counter()
        hit = _QUALITY_MEMO.get(memo_key)
        if hit is not None:
            _QUALITY_MEMO.move_to_end(memo_key)
            self.rt.data_quality_cache = "命中"
            payload, notes, summary, warn = copy.deepcopy(hit[0]), hit[1], hit[2], hit[3]
            self.rt.assembly_notes.extend(notes)
            logger.info(
                "数据不变量校验：**命中进程内缓存**（%s~%s）｜%s", start_ymd, end_ymd, summary
            )
            if warn:
                logger.warning("%s", warn)
            if qcfg.get("strict", False) and not payload.get("ok", True):
                raise DataQualityError(
                    "数据不变量校验未通过（strict=true，fail-closed）：" + summary
                )
            payload["seconds_assembly"] = round(perf_counter() - t_hit, 4)
            return payload
        logger.info("数据不变量校验：**重算**（未命中进程内缓存）")
        self.rt.data_quality_cache = "重算"
        t0 = perf_counter()
        from btf.data.quality import NON_BLOCKING_RULES, calendar_days, run_checks

        notes_start = len(self.rt.assembly_notes)
        warns: list[str] = []

        # ── ST 名单（批 9 / DD-1；P2-NEW-8）───────────────────────────────
        # 此前 `run_checks` **未传** `st_symbols` ⇒ CC-2 恒按板块上限（主板
        # 10%）⇒ ST 股 5%~10% 的越界**漏检**（功能未接线 + 零覆盖）。
        # 现经 `StateSynthesizer.st_pairs` 取区间内真实 ST 集合：
        #   · 日历同源：`cal` 用 `quality.calendar_days`（与 run_checks 内部同口径）；
        #   · 抽样一致：只在抽样后的 `symbols` 子集内保留（检查集一致 + 省内存）；
        #   · 只算一次（装配期），成本为 O(交易日 × log)。
        st_pairs: set[tuple[str, str]] = set()
        st_source = "unavailable"
        synth = getattr(self.rt.feed, "states", None)
        if synth is not None and hasattr(synth, "st_pairs"):
            try:
                cal = calendar_days(root, start_ymd, end_ymd)
                st_pairs = synth.st_pairs(start_ymd, end_ymd, symbols, cal=cal)
                st_source = synth.st_source()
            except Exception as exc:  # 取不到 = 不可用（不静默）
                logger.warning(
                    "数据不变量校验：ST 名单获取失败（%s: %s）——CC-2 将只按板块上限判定",
                    type(exc).__name__,
                    exc,
                )
        if st_source == "unavailable":
            st_warn = (
                "数据不变量校验：ST 名单不可用（namechange 缺失/取不到）→ CC-2 "
                "按板块上限判定，**会漏检 ST 股 5%~10% 的越界**（披露而非静默；"
                "铁律新 16）"
            )
            logger.warning("%s", st_warn)
            warns.append(st_warn)
            self.rt.assembly_notes.append(
                "CC-2 ST 上限：ST 名单不可用 → 只按板块上限判定，**可能漏检 ST 越界**（非静默）"
            )

        report = run_checks(
            root,
            start_ymd,
            end_ymd,
            symbols=set(symbols),
            price_tables=price_tables,
            limit_tables=limit_tables,
            st_symbols=st_pairs,
        )
        payload = report.as_dict()
        payload["sampled_symbols"] = sampled
        payload["checked_symbols"] = len(symbols)
        payload["mode"] = "assembly"
        # 新 16：ST 分支**必须可核**（不得恒空/占位）
        payload["st_source"] = st_source
        payload["st_pairs_count"] = len(st_pairs)
        logger.info("%s", report.summary_line())
        if not report.ok:
            dq_warn = (
                f"数据不变量校验发现 {report.n_findings} 行异常（"
                + "、".join(f"{r.rule}:{r.n_findings}" for r in report.rules if not r.ok)
                + "）——详见 run 目录 data_quality_report.json / "
                "报告「数据质量」章节"
            )
            logger.warning("%s", dq_warn)
            warns.append(dq_warn)
        # 报告披露（CC-6）：走既有**强制章节**「假设与披露」通道（assembly_notes
        # → manifest → 报告），不新增模板章节（避免动渲染器）
        self.rt.assembly_notes.append(
            "数据不变量校验（CC-1..CC-5 阻断 ＋ CC-7 只报，装配期）："
            + (
                "全部通过（阻断项）"
                if report.ok
                else f"发现 {report.n_findings} 行异常（"
                + "、".join(
                    f"{r.rule}:{r.n_findings}"
                    for r in report.rules
                    if not r.ok and r.rule not in NON_BLOCKING_RULES
                )
                + "）——明细见 run 目录 data_quality_report.json"
            )
            + (
                f"；标的抽样 {len(symbols)}/{len(self.rt.instruments)}（data.quality.max_symbols）"
                if sampled
                else ""
            )
        )
        # P14（19 号 §172 C）：CC-7 **只报不阻断**，但披露**不得省略**
        cc7 = next((r for r in report.rules if r.rule == "CC-7"), None)
        if cc7 is not None:
            if cc7.findings:
                self.rt.assembly_notes.append(
                    "CC-7 送转一致性（只报不阻断）："
                    + "；".join(f"{f.detail} → {f.n_rows} 条" for f in cc7.findings)
                    + "（明细见 run 目录 data_quality_report.json）"
                )
            else:
                self.rt.assembly_notes.append(
                    f"CC-7 送转一致性（只报不阻断）：{cc7.checked_rows} 个送转事件均检出因子跳变"
                )
        payload["seconds_assembly"] = round(perf_counter() - t0, 4)
        # ── P3（19 号 §242）：写进程内 memo（LRU 8 条）──────────────────
        # 只缓存**两份纯数据＋披露文本**（红线 1：不缓存 runtime 对象）；
        # `seconds_*` 属计时字段，命中时按当次耗时重算，不复用旧值。
        summary = report.summary_line()
        _QUALITY_MEMO[memo_key] = (
            copy.deepcopy(payload),
            tuple(self.rt.assembly_notes[notes_start:]),
            summary,
            "\n".join(warns) or None,
        )
        _QUALITY_MEMO.move_to_end(memo_key)
        while len(_QUALITY_MEMO) > _QUALITY_MEMO_MAX:
            _QUALITY_MEMO.popitem(last=False)
        if qcfg.get("strict", False) and not report.ok:
            raise DataQualityError(f"数据不变量校验未通过（strict=true，fail-closed）：{summary}")
        return payload

    def compute_data_version(self, period: Mapping[str, Any]) -> dict[str, Any]:
        """实算数据指纹（BB-1 重路）：content_hash / tables / anchor_date 全落真值。"""
        from time import perf_counter

        from btf.data.version import compute

        start_ymd = _ymd(period["start"]).to_ymd()
        end_ymd = _ymd(period["end"]).to_ymd()
        # **REQ-20261223-05 U3-C**：解禁外部缓存声明 → `external_sources` 纳入
        # 内容指纹（`ext = {"unlock_cache": "sha256:" + sha}`）；未声明 → ext 空、
        # info 无 `external_sources` 键、memo 键与 content_hash 与旧口径逐位一致。
        unlock = (self.rt.config.get("data") or {}).get("unlock_cache")
        ext: dict[str, str] = {}
        external_info: dict[str, Any] = {}
        if isinstance(unlock, Mapping):
            _uc_path = str(unlock.get("path") or "")
            _uc_sha = str(unlock.get("sha256") or "")
            if _uc_sha:
                ext["unlock_cache"] = "sha256:" + _uc_sha
                external_info["unlock_cache"] = {"path": _uc_path, "sha256": _uc_sha}
        ext_key = ("ext", tuple(sorted(ext.items()))) if ext else None
        root = getattr(self.rt.feed, "root", None)
        if root is None:
            # R1-1（04A 复审）：内存 Feed 无文件主库时本函数**早退**，`data_tables()`
            # （`_declared_extra_tables` 的守卫入口）永不被调用 ⇒ 必须在此复用同一
            # 守卫，否则 `data.extra_tables` 声明被静默忽略（「声明即契约」为假）。
            # 未声明 ⇒ 返回空集，零行为变化；已声明 ⇒ 同一文案的 `ConfigError`。
            self._declared_extra_tables()
            # 内存 Feed / 测试替身：无文件可指纹——**显式**标注来源（非
            # `unknown` 占位；铁律新 16 要的是"不恒空且不误导"）
            logger.info("数据指纹：内存 Feed（无文件指纹，标注 in-memory）")
            mem_hash = f"sha256:in-memory:{len(self.rt.instruments)}sym"
            if ext:
                mem_hash = mem_hash + f":{ext_key[1][0][0]}:{ext_key[1][0][1]}"
            info: dict[str, Any] = {
                "content_hash": mem_hash,
                "tables": [],
                "anchor_date": end_ymd,
                "mode": "in-memory",
                "fingerprint_version": None,
                "note": "内存 Feed：无文件级指纹（非占位 unknown）",
            }
            if external_info:
                info["external_sources"] = external_info
            return info
        tables = self.rt._data_tables()
        years = list(range(int(start_ymd[:4]), int(end_ymd[:4]) + 1))
        # 档位（§39.4「保留 full 开关」+ BB-1 实测修正缺省）：
        #   meta = Parquet 元数据（行数/行组统计/大小；**不含 mtime**）——
        #          **毫秒级**，缺省；fingerprint_version=2（G3/D6）；
        #   fast = 键列内容抽样——大表单次 ≈7.2s（10 年 6 表实测），显式开；
        #   full = 全列抽样——可检出**数值级修订**，重。
        # 缺省之所以从 fast 降到 meta：装配期指纹曾按"每组合一次"落到网格搜索
        # 路径上（12 组合 ×8 进程 8.0s → **43.8s**，B4 外推 3647s 超预算），
        # 且单次 `bt run` 亦 +7.2s 启动开销；meta 档把成本压到 ~0。
        mode = str((self.rt.config.get("data") or {}).get("fingerprint_mode") or "meta")
        if mode not in ("meta", "fast", "full"):
            raise ConfigError(
                [f"data.fingerprint_mode={mode!r} 非法（可选 meta（缺省）| fast | full）"]
            )
        t0 = perf_counter()
        # ── P3（19 号 §242）：指纹结果进程内 memo（LRU 8 条）───────────────
        # 键含 `end_ymd`（水位夹取依赖它）与 `expected_hash`（契约变更即失效）。
        ds_cfg = (self.rt.config.get("data") or {}).get("dataset") or {}
        vkey = (
            str(root),
            tuple(tables),
            tuple(years),
            end_ymd,
            mode,
            str(ds_cfg.get("expected_hash") or ""),
        )
        if ext_key is not None:
            vkey = (*vkey, ext_key)
        cached = _VERSION_INFO_MEMO.get(vkey)
        if cached is not None:
            _VERSION_INFO_MEMO.move_to_end(vkey)
            self.rt.data_fingerprint_seconds = perf_counter() - t0
            logger.info(
                "数据指纹（%s 档，%d 表 × %d 年，%.2fs）：%s | 数据水位 %s（**命中进程内缓存**）",
                mode,
                len(tables),
                len(years),
                self.rt.data_fingerprint_seconds,
                cached["content_hash"],
                cached["anchor_date"],
            )
            return copy.deepcopy(cached)
        key = (str(root), tuple(tables), tuple(years), mode)
        if ext_key is not None:
            key = (*key, ext_key)
        fp = _FINGERPRINT_MEMO.get(key)
        if fp is None:  # 进程内 memo：同输入只算一次
            fp = compute(
                tables,
                Path(root),
                mode=mode,
                years=years,
                external_sources=ext or None,
            )
            _FINGERPRINT_MEMO[key] = fp
            _FINGERPRINT_MEMO.move_to_end(key)
            while len(_FINGERPRINT_MEMO) > _FINGERPRINT_MEMO_MAX:
                _FINGERPRINT_MEMO.popitem(last=False)
        else:
            _FINGERPRINT_MEMO.move_to_end(key)
        self.rt.data_fingerprint_seconds = perf_counter() - t0
        detail = fp.as_dict()
        # **P16 ①②③（19 号 §165）**：水位 = 行情表 `date_max` 的 **min**
        # （最滞后表为真水位；排除 `stock_basic` 等静态/状态表），并夹取区间末
        # （部分表非年分片——如静态/单文件表——日期会延伸到未来，与本次回测
        # 无关；不裁剪会把锚点写成未来日期，误导"数据水位"语义）。
        anchor = _price_anchor(detail, end_ymd) or end_ymd
        info = {
            "content_hash": fp.digest,
            "tables": tables,
            "anchor_date": anchor,
            "tables_detail": detail,
            "mode": mode,
            # G3/D6：meta 档剔除 mtime；manifest.data_version 记录该口径版本
            "fingerprint_version": 2,
        }
        if external_info:
            info["external_sources"] = external_info
        _VERSION_INFO_MEMO[vkey] = copy.deepcopy(info)
        _VERSION_INFO_MEMO.move_to_end(vkey)
        while len(_VERSION_INFO_MEMO) > _VERSION_INFO_MEMO_MAX:
            _VERSION_INFO_MEMO.popitem(last=False)
        logger.info(
            "数据指纹（%s 档，%d 表 × %d 年，%.2fs）：%s | 数据水位 %s",
            mode,
            len(tables),
            len(years),
            self.rt.data_fingerprint_seconds,
            fp.digest,
            anchor,
        )
        return info

    def guard_dataset_version(self, period: Mapping[str, Any]) -> None:
        """数据版本门禁（**RC-14**，2026-10-05）：声明版本 → 运行前校验哈希一致。

        声明键：`data.dataset.version` / `data.dataset.expected_hash`（期望内容
        哈希；同时声明须一致，否则自相矛盾即拒）与 `data.dataset.anchor_date`
        （期望数据水位**下限**）。机制：

          - **哈希门禁（严格相等）**：装配期实算 `content_hash`（档位 =
            `data.fingerprint_mode`，缺省 meta）并比对；不一致 ⇒ ConfigError
            （附两端哈希与档位——"拒绝静默换数"）；
          - **水位门禁（≥ 声明）**：实算水位 = **行情表**（`daily`／`fund_daily`
            ／`index_daily`）`date_max` 的 **min**（P16 ①②：`stock_basic` 等
            静态/状态表不参与；最滞后表为真水位），并**双向夹取区间末**
            （`min(值, 区间末)`，P16 ③）——『跑 2016 却声明 2026』的历史配置
            不误伤，而**真正数据滞后仍照红**；
          - 内存 Feed（无文件指纹）声明任何版本键 ⇒ ConfigError（无法校验，
            拒绝静默放行）；
          - 通过 ⇒ 记装配披露（声明 vs 实算 + 档位）——"这条结论锚在哪份数据"。

        **只在声明时计算**（opt-in；meta 档毫秒级 + 进程内 memo）——未声明
        路径零成本（BB-1 纪律：网格搜索不因门禁变慢）。

        ⚠ `content_hash` 与 `anchor_date` **互不影响**：前者是数据内容哈希
        （`fp.digest`），本门禁**不得**改动它（§165 B 末）。
        """
        cfg = self.rt.config or {}
        # **T-18（19 号 §149 D-1）**：WF 折内允许**只跳哈希门禁**——折区间是整段
        # 冻结区间的子区间，实算指纹必然不同（机制冲突而非换数）；水位门禁照旧
        # （禁止一并放宽）。跳过由 run_walk_forward 显式置位，且**三处披露缺一即
        # 验收不通过**（本处 assembly_notes / manifest.version_gate / 结果 JSON+控制台）。
        skip_reason = getattr(self.rt, "version_gate_skip_reason", None)
        data_cfg = cfg.get("data") or {}
        ds_cfg = data_cfg.get("dataset") or {}
        declared_version = str(ds_cfg.get("version") or "").strip()
        declared_hash = str(ds_cfg.get("expected_hash") or "").strip()
        declared_anchor = str(ds_cfg.get("anchor_date") or "").strip()
        if not (declared_version or declared_hash or declared_anchor):
            return
        if declared_version and declared_hash and declared_version != declared_hash:
            raise ConfigError(
                [
                    "data.dataset.version 与 data.dataset.expected_hash 声明不一致"
                    f"（自相矛盾）：version={declared_version!r} / "
                    f"expected_hash={declared_hash!r}（RC-14）"
                ]
            )
        declared = declared_version or declared_hash

        info = self.compute_data_version(period)
        mode = str(info.get("mode") or "?")
        if mode == "in-memory" or not info.get("tables_detail"):
            raise ConfigError(
                [
                    "声明了 data.dataset.version/expected_hash/anchor_date，但当前 "
                    "Feed 为**内存 Feed**（无文件指纹）——数据版本门禁无法校验，"
                    "拒绝静默放行（RC-14：门禁的意义即「不一致即拒」）"
                ]
            )
        computed_hash = str(info.get("content_hash") or "")
        if declared and computed_hash != declared:
            if skip_reason:
                self.rt.version_gate_skipped_hash = True
                self.rt.assembly_notes.append(
                    "数据版本门禁（RC-14）：**哈希门禁按折跳过**"
                    f"（version_gate={skip_reason}）：声明 {declared} ≠ 实算 "
                    f"{computed_hash}（档位 {mode}）——折区间为整段子区间，"
                    "指纹必然不同（机制约束，非换数）；anchor_date 水位门禁仍生效"
                )
            else:
                raise ConfigError(
                    [
                        f"数据版本门禁未通过（RC-14）：声明 {declared} ≠ 实算 "
                        f"{computed_hash}（档位 {mode}）——数据快照与声明不一致；"
                        f"如确认换数，请更新 data.dataset.version/expected_hash"
                    ]
                )
        watermarks = [
            d.get("date_max")
            for name, d in info.get("tables_detail", {}).items()
            if name in _PRICE_TABLES and d.get("date_max")
        ]
        # 区间末缺失（WF 折/单测桩只给 period 子集）⇒ 不夹取，按原值比较。
        end_ymd = _ymd(period["end"]).to_ymd() if period.get("end") else ""
        # P16 ③：**双向夹取区间末**——声明超区间（如跑 2016 却声明 2026-09-18）
        # 后该声明无意义，夹到区间末后与实际水位同值 ⇒ 通过；而真实滞后
        # （actual < 声明且声明 ≤ 区间末）仍照红。
        # 声明值允许 `YYYY-MM-DD` / `YYYYMMDD` 两形：比较/夹取一律用 8 位。
        declared_ymd = declared_anchor.replace("-", "") if declared_anchor else ""
        actual_anchor = min(watermarks) if watermarks else ""
        if actual_anchor and end_ymd:
            actual_anchor = min(actual_anchor, end_ymd)
        declared_eff = min(declared_ymd, end_ymd) if (declared_ymd and end_ymd) else declared_ymd
        clamp_note = (
            ""
            if declared_eff in ("", declared_ymd)
            else f"（声明 {declared_anchor} 超区间末，按 {declared_eff} 夹取）"
        )
        if declared_anchor:
            if not actual_anchor:
                raise ConfigError(
                    [
                        "数据版本门禁未通过（RC-14）：声明了 "
                        f"data.dataset.anchor_date={declared_anchor}，但实算水位"
                        "为空（tables_detail 无行情表 date_max）"
                    ]
                )
            if actual_anchor < declared_eff:
                raise ConfigError(
                    [
                        f"数据版本门禁未通过（RC-14）：行情表数据水位 {actual_anchor} "
                        f"< 声明下限 {declared_eff}{clamp_note}——数据未更新到声明"
                        f"水位（P16：水位只取 daily/fund_daily/index_daily 的 min）；"
                        f"请先更新数据或下调声明"
                    ]
                )
        self.rt.assembly_notes.append(
            "数据版本门禁通过（RC-14）：声明哈希 "
            f"{declared or '（未声明）'} / 声明水位 "
            f"{declared_anchor or '（未声明）'}{clamp_note}；实算 {computed_hash}"
            f"（档位 {mode}）、水位 {actual_anchor or '—'}"
        )
