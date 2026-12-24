# -*- coding: utf-8 -*-
"""应用服务层：CLI 与 API **共用**的编排逻辑（P2-3 / R4；19 号 §9.3）。

为什么需要（审计原话）：`cli/main.py` 与 `api.py` 存在 **8 组逐字重复**——
环境过滤、`--set` 类型推断、报告装配、dataset 子进程编排、`compute_all`
编排、日期 helper、嵌套路径写入……"改一处需同步多处"，且 api.py 承诺与
CLI **字节等价**（`api.py` 头部）→ 重复即分叉风险。

本模块是该承诺的落地形态：**唯一实现**放在 app，两个入口层只做参数解析与
转发（铁律新 10：cli/api 不得含编排逻辑）。已收敛的重复组：

| # | 重复组 | 原位置 | 现位置 |
|---|---|---|---|
| 1 | `_filtered_env` | `cli/main.py:34` ↔ `api.py:26` | `filter_btf_env()` |
| 2 | `--set` 嵌套解析 + 类型推断 | `cli/main.py:156-175` ↔ `grid.py` 第三份 | `parse_overrides()` / `parse_override_value()` |
| 3 | run 主链路（load→build→run） | `cli/main.py:186-214` ↔ `api.py:46-53` | `run_backtest()` |
| 4 | 报告装配（Assumptions+Builder+写盘） | `cli/main.py:260-285` ↔ `api.py:56-83` | `build_report_file()` |
| 5 | dataset 子进程编排 | `cli/main.py` ↔ `api.py:86-111` | `build_dataset()` |

**未收敛（明确留待后续批次）**：`compute_all` 三处调用链（runtime×2 +
grid）、日期 helper（runtime/store/state 各一）——二者与 R4 的
`BTFRuntime` 拆分同一批，见 19 号 §41.5 结论。
"""

from __future__ import annotations

import json
import os
import stat
import statistics
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

__all__ = [
    "RunDetail",
    "RunOutcome",
    "RunSummary",
    "SelfCheckError",
    "adhoc_run",
    "assemble_assumptions",
    "assemble_tca",
    "build_dataset",
    "build_report_file",
    "cold_backup",
    "collect_lint_sources",
    "compute_cost_split",
    "data_axis_problems",
    "default_selfcheck_report_path",
    "filter_btf_env",
    "format_selfcheck_json",
    "freeze_dataset",
    "freeze_payload",
    "list_runs",
    "load_selfcheck_report",
    "parse_override_value",
    "parse_overrides",
    "quality_blocking_findings",
    "run_backtest",
    "run_data_quality",
    "run_detail",
    "run_gate_check",
    "run_mc",
    "run_selfcheck",
    "run_walk_forward",
    "s0_disclosure_rows",
]


class SelfCheckError(ValueError):
    """回测 30 条自检的用法/IO 错误（CLI 映射退出码 2）。"""


@dataclass(frozen=True)
class RunOutcome:
    """一次回测编排的产物（runtime 供 CLI 披露用；result 供入口返回值）。

    `result is None` ⇔ dry-run（只装配）。
    """

    runtime: Any
    result: Any | None


def filter_btf_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """只把 `BTF_*` 环境变量交给配置层（测试/部署隔离；原两处逐字重复）。"""
    src = os.environ if environ is None else environ
    return {k: v for k, v in src.items() if k.startswith("BTF_")}


def data_axis_problems(cfg: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """`config-check` 的 data 轴**静态**校验（D-2；19 号 §255）。

    返回 `(problems, warnings)`：

    | 情形 | 处理 |
    |---|---|
    | `data.feed` 未知名 | problems（消息取自 `RegistryError`，与 `run` 同源） |
    | `universe.source=explicit` | feed↔标的 路由逐项比对（与 `run` 共用实现） |
    | `universe.source=all/index` | 需读数据 ⇒ **不判**，但 `[warn]` 声明边界 |
    | Feed 未声明 `daily_tables` | 与 `run` 一致地跳过（第三方 Feed 豁免） |

    纪律（派单 §2.4）：**不实例化 Feed、不读任何数据**——能力表走
    `registry.catalog.feed_daily_tables`（类属性）。放 app 层而非 cli：
    表现层契约禁止 `btf.cli` 直接 import `btf.data`/`btf.registry`。
    """
    from btf.data.tables_meta import format_routing_conflicts, routing_conflicts
    from btf.registry.catalog import RegistryError, feed_daily_tables

    feed_name = str((cfg.get("data") or {}).get("feed") or "?")
    try:
        caps = feed_daily_tables(feed_name)
    except RegistryError as exc:
        return [str(exc)], []
    if not caps:
        return [], []
    universe = (cfg.get("run") or {}).get("universe") or {}
    source = str(universe.get("source") or "?")
    if source != "explicit":
        return [], [f"[warn] feed↔标的 路由未校验（universe.source={source}，需数据）"]
    return format_routing_conflicts(
        routing_conflicts(universe.get("symbols") or [], caps), feed_name, caps
    ), []


def inject_strategy_paths(run_cfg: Mapping[str, Any]) -> list[Path]:
    """`run.strategy_paths` 注入（**单源转发**；D-4／19 号 §265）。

    实现归 `btf.runtime._runtime`（`_load_strategy`／`walkforward` 共用同一
    实现）；此处只暴露 facade 入口——表现层契约禁止 `btf.cli` 直接 import
    `btf.runtime`（import-linter 铁律 5／新 10）。
    """
    from btf.runtime._runtime import inject_strategy_paths as _inject

    return _inject(run_cfg)


def run_data_quality(
    root: str | Path | None,
    start_ymd: str,
    end_ymd: str,
    *,
    price_tables: Sequence[str] = ("daily",),
    limit_tables: Sequence[str] = ("stk_limit",),
    symbols: set[str] | None = None,
    st_symbols: set[tuple[str, str]] | None = None,
) -> Any:
    """`bt data quality`（**D-6**／19 号 §275）：把 `quality.run_checks` 暴露为 CLI。

    **零规则改动**——本函数只做三件外围事（判定逻辑全在 `btf.data.quality`）：

    1. 数据根缺省取 `paths.MARKET_DATA_DIR`（不新写探测）；目录不存在 ⇒
       `FileNotFoundError`（CLI 映射 RC=2）；
    2. **表名 typo 必须硬错**：逐个表检查磁盘分片，无分片 ⇒ `ValueError`
       （`表 <T> 在 <root> 下无分片…`）——否则一次拼错就是一次**假绿**；
    3. 未登记表（`ReaderError`）同样归一为 `ValueError`（表现层不 import data 层
       异常类型）。

    `st_symbols`：区间内 ST `(symbol, ymd)` 集合，原样透传给 `run_checks` 的
    CC-2 5% 上限分支。CLI 用 `derive_st_symbols` 从 `namechange` 推导；取不到
    时必须 WARN/JSON 披露（铁律新 16），不得静默按板块上限判。
    """
    from btf.config.paths import MARKET_DATA_DIR
    from btf.data.core import ReaderError, table_files
    from btf.data.quality import run_checks

    base = Path(root) if root else MARKET_DATA_DIR
    if not Path(base).is_dir():
        raise FileNotFoundError(f"数据根不可用：{base}")
    for table in (*price_tables, *limit_tables):
        try:
            files = [p for p in table_files(table, base) if p.is_file()]
        except ReaderError as exc:
            raise ValueError(f"{exc}（检查 --price-table/--limit-table）") from exc
        if not files:
            raise ValueError(f"表 {table} 在 {base} 下无分片（检查 --price-table/--limit-table）")
    return run_checks(
        base,
        start_ymd,
        end_ymd,
        symbols=symbols,
        price_tables=tuple(price_tables),
        limit_tables=tuple(limit_tables),
        st_symbols=st_symbols,
    )


def derive_st_symbols(
    root: str | Path | None,
    start_ymd: str,
    end_ymd: str,
    symbols: set[str] | None,
    *,
    override_codes: set[str] | None = None,
) -> tuple[str, set[tuple[str, str]]]:
    """推导区间内 ST `(symbol, ymd)` 集合（与装配期同源）。

    - `override_codes` 非 None：`st_source="override"`，把给定代码按区间内全部
      交易日展开（`--st-symbols` 语义）；
    - 否则读 `namechange`：`st_source="namechange"`（源表可用；集合可为空）或
      `"unavailable"`（源表缺失/损坏，集合恒空，调用方必须 WARN）。
    """
    from btf.config.paths import MARKET_DATA_DIR
    from btf.data.quality import calendar_days
    from btf.data.state import StateSynthesizer

    base = Path(root) if root else MARKET_DATA_DIR
    cal = calendar_days(base, start_ymd, end_ymd)
    if override_codes is not None:
        return "override", {(code, day) for code in override_codes for day in cal}
    synth = StateSynthesizer(base)
    source = synth.st_source()
    if source != "namechange":
        return source, set()
    return source, synth.st_pairs(start_ymd, end_ymd, symbols, cal=cal)


def quality_blocking_findings(report: Any) -> int:
    """阻断型 finding 行数（`NON_BLOCKING_RULES` **不计**；D6-3）。

    单一真源仍是 `btf.data.quality.NON_BLOCKING_RULES`——表现层**不得**自己写
    `rule == "CC-7"`（否则该常量一改就漂移）；`report.ok` 与本文同源。
    """
    from btf.data.quality import NON_BLOCKING_RULES

    return sum(r.n_findings for r in report.rules if r.rule not in NON_BLOCKING_RULES)


def parse_override_value(raw: str) -> Any:
    """CLI 字符串 → 配置值（**单源类型推断**：int → float → str）。

    与 `config.loader` 的合并层同口径（配置层负责最终类型校验）；`true/false`
    等布尔由配置层/`--set` 语义决定（此处不做隐式布尔化——避免 "1" 被误读）。
    """
    for caster in (int, float):
        try:
            return caster(raw)
        except ValueError:
            continue
    return raw


def parse_overrides(pairs: Sequence[str] | None) -> dict[str, Any]:
    """`--set a__b=1`（`__` 分隔嵌套）→ 覆盖 dict（L4 CLI 层）。"""
    out: dict[str, Any] = {}
    for pair in pairs or []:
        key, _, raw = pair.partition("=")
        if not key or not raw:
            raise ValueError(f"--set 需形如 a.b=1，得 {pair!r}")
        cursor = out
        parts = key.split("__")
        for part in parts[:-1]:
            cursor = cursor.setdefault(part, {})
        cursor[parts[-1]] = parse_override_value(raw)
    return out


def run_backtest(
    config: str | Path | Mapping[str, Any],
    *,
    overrides: Mapping[str, Any] | None = None,
    out: str | Path | None = None,
    dry_run: bool = False,
    environ: Mapping[str, str] | None = None,
) -> RunOutcome:
    """主链路（CLI/api 同源）：load_config → build → run（落盘）。

    返回 `RunOutcome`（runtime + result）：CLI 需要 runtime 打 `--verbose`
    分步耗时/披露摘要，api 只需要 result —— 同一次装配**不分叉**。
    `dry_run=True` → `result is None`（镜像 `bt run --dry-run`）。
    """
    from btf.runtime import BTFRuntime, make_store

    rt = BTFRuntime().load_config(config, environ=filter_btf_env(environ), overrides=overrides)
    rt.build()
    if dry_run:
        return RunOutcome(runtime=rt, result=None)
    return RunOutcome(runtime=rt, result=rt.run(store=make_store(out)))


def freeze_payload(
    info: Mapping[str, Any], *, period: Mapping[str, str], root: str, created_at: str | None = None
) -> dict[str, Any]:
    """冻结清单载荷（**CL-4**，19 号 §72.5 S-2）——字段即契约：

    `anchor_date` / `tables`（**名 ＋ 行数**＋日期域）/ `content_hash` /
    `mode` / `created_at`（＋ `period` / `root` / `btf_version` 与有效边界注）。

    `info` 必须来自 BB-1 实算（`BTFRuntime.dataset_fingerprint`）——R2
    单一真值源：`content_hash` 与 `manifest.data_version` / RC-14 门禁同源。
    """
    from btf._version import __version__

    detail = info.get("tables_detail") or {}
    tables = [
        {
            "name": str(name),
            "rows": int((detail.get(name) or {}).get("row_count") or 0),
            "date_min": (detail.get(name) or {}).get("date_min"),
            "date_max": (detail.get(name) or {}).get("date_max"),
        }
        for name in sorted(info.get("tables") or [])
    ]
    return {
        "anchor_date": info.get("anchor_date"),
        "tables": tables,
        "content_hash": info.get("content_hash"),
        "mode": info.get("mode"),
        "created_at": created_at or datetime.now().isoformat(timespec="seconds"),
        "period": {"start": str(period.get("start", "")), "end": str(period.get("end", ""))},
        "root": str(root),
        "btf_version": __version__,
        "schema": "freeze.v1",
        "source": "BB-1 实算（btf.data.version.compute；与 RC-14 门禁同源）",
        "validity": (
            "S-2 只冻结「表清单 ＋ content_hash ＋ anchor_date」，"
            "依赖原始库不被改写；原始库回填/重算后旧清单不可自证"
            "（有效边界见 08 号 / 20 号）"
        ),
    }


def write_freeze_manifest(payload: Mapping[str, Any], out_dir: str | Path) -> dict[str, Any]:
    """落盘冻结清单（**只读**；R3 幂等/冲突——不静默覆写）。

    返回 `{path, action, payload}`：`action` = `created`（新建）/
    `idempotent`（同 `anchor_date` 且 `content_hash` 一致 ⇒ **不覆写**）。
    同 `anchor_date` 但哈希不同 ⇒ `FileExistsError`（**显式冲突**，不追加版本）。
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    anchor = str(payload.get("anchor_date") or "unknown")
    path = out / f"{anchor}.json"
    if path.exists():
        old = json.loads(path.read_text(encoding="utf-8"))
        if old.get("content_hash") == payload.get("content_hash"):
            return {"path": path, "action": "idempotent", "payload": old}
        raise FileExistsError(
            f"冻结冲突：{path.name} 已存在且 content_hash 不一致——"
            f"旧 {old.get('content_hash')} / 新 {payload.get('content_hash')}；"
            f"S-2 不静默覆写（R3：显式冲突报错），请先归档旧清单"
        )
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    os.chmod(path, stat.S_IREAD)  # R3：落盘后置只读
    return {"path": path, "action": "created", "payload": dict(payload)}


def freeze_dataset(
    config: str | Path | Mapping[str, Any],
    *,
    out: str | Path | None = None,
    mode: str | None = None,
    overrides: Mapping[str, Any] | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """`bt dataset freeze`（**CL-4**，19 号 §72.5）：数据不可变快照（S-2）。

    触发方式**取独立命令**（不挂 `bt run`）——理由：① 每次回测落清单会与 R3
    的「同 anchor 冲突语义」纠缠（同区间重复跑即冲突）；② 冻结是**显式动作**，
    独立命令的时间/口径可追溯。用法：回测前（或结论定稿时）对所用区间执行一次。

    实算经 `BTFRuntime.dataset_fingerprint`（BB-1 同源）；内存 Feed
    （`mode=in-memory`）无法冻结 ⇒ 显式报错（不静默产出假清单）。

    **MM-7（19 号 §138.2）——冻结不受已钉指纹反噬**：`data.dataset` 里的
    `expected_hash`/`version` 是**上一次**冻结的结果，若让 RC-14 门禁先跑，
    换档（meta→fast）或重冻结永远不可能——实算值必然与旧声明不符即 ConfigError
    （实测：`声明 sha256:9faf17… ≠ 实算 sha256:4e4e74…（档位 fast）`）。故在本
    **进程内临时放开**这两个哈希键（只改内存 dict，不落盘、不写配置、不影响
    任何 `bt run` 路径）；数据水位（`anchor_date`）与表集口径照常实算。
    """
    from btf.config.paths import FREEZE_DIR
    from btf.runtime import BTFRuntime

    ovr: dict[str, Any] = {k: v for k, v in (overrides or {}).items()}
    if mode:
        ovr.setdefault("data", {})["fingerprint_mode"] = mode
    rt = BTFRuntime().load_config(config, environ=filter_btf_env(environ), overrides=ovr or None)
    dataset_cfg = rt.config.setdefault("data", {}).setdefault("dataset", {})
    dataset_cfg.pop("expected_hash", None)
    dataset_cfg.pop("version", None)
    rt.build()
    info = rt.dataset_fingerprint()
    if str(info.get("mode")) == "in-memory":
        raise ValueError(
            "内存 Feed 无文件级指纹（mode=in-memory）——冻结清单只对文件主库"
            "（tushare_parquet）有意义；不产出假清单（CL-4 / 铁律新 16）"
        )
    payload = freeze_payload(
        info, period=rt.config["run"]["period"], root=str(getattr(rt.feed, "root", "") or "")
    )
    return write_freeze_manifest(payload, out or FREEZE_DIR)


def assemble_assumptions(store: Any, bundle: Any) -> Any:
    """报告「假设与披露」装配（费率分段/规则版本/降级事件；CLI/api 同源）。

    **RC-03（2026-10-05）**：`matching` / `slippage` 一律读
    `manifest.config_effective`（生效配置）—— 原实现把两者**硬编码**为
    `"next_open（T+1 开盘撮合）"` / `"none（回测基线）"`：用户配了 `pct`
    报告仍显示 none，属**披露与事实相反**（13 §19.4 假设字段来源纪律）。
    """
    from btf.runtime import fee_segments
    from btf.viz.report import Assumptions, format_matching, format_slippage

    cfg = dict(getattr(bundle.manifest, "config_effective", None) or {})
    exec_cfg = cfg.get("execution") or {}
    slip_cfg = exec_cfg.get("slippage") or {}
    model = str(slip_cfg.get("model", "none"))
    degraded = (
        "事件日志已采样（replay 不完整）" if store.events_sampled(bundle.manifest.run_id) else ""
    )
    return Assumptions(
        matching=format_matching(exec_cfg.get("handler", "next_open")),
        slippage=format_slippage(model, slip_cfg.get("params")),
        slippage_cost=slippage_cost_text(bundle, model),
        fee_segments=tuple(fee_segments()),
        rules_version=bundle.manifest.rules_version,
        rules_overrides=tuple(bundle.manifest.rules_overrides),
        degraded=(degraded,) if degraded else (),
        disclosure=s0_disclosure_rows(bundle),
    )


def compute_cost_split(bundle: Any) -> dict[str, Any]:
    """成本三项拆分（**REQ-20261218-02 B1-3**；报告层确定性纯函数，复算源=fills+snapshots）。

    口径（与 `analytics.metrics.FeeRatio` 同源）：
        显性费用  total_fees   = Σ fill.fee.total                        （元）
        价内滑点  impact_cost  = Σ qty × (price − ref_price) × 方向号    （元，正=不利）
        总成本    total_cost   = total_fees + impact_cost（**仅显性费用+价内滑点**；
                    延迟/机会成本归 TCA 批，不在此口径内）
        分母      mean_nav     = mean(快照 total_value)（FeeRatio 同源）
                  turnover     = Σ fill.qty × fill.price（总成交额，双边）
    输出比率：`fee_ratio_explicit`（数值上等于 `fee_ratio`，不改 metrics 键名/口径）/
    `slippage_ratio` / `total_cost_ratio`（占 mean_nav），以及三项占 turnover 的
    `*_to_turnover`。

    **诚实边界**：存在 `ref_price is None` 的 fill ⇒ 价内滑点不可得
    （`impact_cost=None`、相关比率 None），同时给出可得笔数 `n_impact_available`
    与可得部分金额 `impact_cost_available`——不把缺项静默当 0。无快照（mean_nav
    为 None/0）⇒ 占 NAV 比率 None（除零不臆造）。
    """
    fills = list(getattr(bundle, "fills", None) or [])
    total_fees = 0.0
    turnover = 0.0
    impact = 0.0
    missing = 0
    for f in fills:
        if isinstance(f, Mapping):
            price = f.get("price")
            qty = f.get("qty")
            ref = f.get("ref_price")
            side = f.get("side")
            fee = (f.get("fee") or {}).get("total")
        else:
            price = getattr(f, "price", None)
            qty = getattr(f, "qty", None)
            ref = getattr(f, "ref_price", None)
            side = getattr(getattr(f, "side", None), "value", None)
            fee = getattr(getattr(f, "fee", None), "total", None)
        if fee is not None:
            total_fees += float(fee)
        if price is None or qty is None:
            missing += 1
            continue
        turnover += float(qty) * float(price)
        if ref is None:
            missing += 1
            continue
        delta = float(price) - float(ref)
        if side == "sell":
            delta = -delta
        impact += float(qty) * delta
    n_fills = len(fills)
    n_available = n_fills - missing
    impact_complete = missing == 0
    navs: list[float] = []
    for s in list(getattr(bundle, "snapshots", None) or []):
        val = s.get("total_value") if isinstance(s, Mapping) else getattr(s, "total_value", None)
        if val is not None:
            navs.append(float(val))
    mean_nav: float | None = statistics.fmean(navs) if navs else None

    def _ratio(num: float | None, den: float | None) -> float | None:
        if num is None or den is None or den == 0:
            return None
        return num / den

    impact_cost: float | None = impact if impact_complete else None
    total_cost: float | None = total_fees + impact_cost if impact_cost is not None else None
    return {
        "n_fills": n_fills,
        "n_impact_available": n_available,
        "mean_nav": mean_nav,
        "turnover": turnover,
        "total_fees": total_fees,
        "impact_cost": impact_cost,
        "impact_cost_available": impact,
        "total_cost": total_cost,
        "fee_ratio_explicit": _ratio(total_fees, mean_nav),
        "slippage_ratio": _ratio(impact_cost, mean_nav),
        "total_cost_ratio": _ratio(total_cost, mean_nav),
        "fee_to_turnover": _ratio(total_fees, turnover),
        "slippage_to_turnover": _ratio(impact_cost, turnover),
        "total_cost_to_turnover": _ratio(total_cost, turnover),
    }


def _fmt_ratio(value: float | None) -> str:
    return "N/A" if value is None else f"{value:.6f}"


def _fmt_amount(value: float | None) -> str:
    return "N/A" if value is None else f"{value:,.2f} 元"


def _cost_disclosure_rows(split: Mapping[str, Any]) -> list[tuple[str, str]]:
    """成本三项披露行（B1-3 输出 → 报告文本；占 NAV / 占成交额 / 金额）。"""

    def _row(label: str, nav: float | None, turn: float | None, amt: float | None) -> str:
        return (
            f"{_fmt_ratio(nav)}（占平均 NAV）/ {_fmt_ratio(turn)}（占成交额）/ {_fmt_amount(amt)}"
        )

    rows: list[tuple[str, str]] = [
        (
            "成本拆分 · 显性费用（fee_ratio_explicit）",
            _row(
                "fee",
                split["fee_ratio_explicit"],
                split["fee_to_turnover"],
                split["total_fees"],
            )
            + "（Σ fee.total；与 fee_ratio 同口径）",
        )
    ]
    if split["impact_cost"] is None:
        rows.append(
            (
                "成本拆分 · 价内滑点（slippage_ratio）",
                (
                    f"N/A（{split['n_fills']} 笔中 {split['n_impact_available']} 笔有 "
                    f"ref_price；可得部分 ≈ {split['impact_cost_available']:,.2f} 元；"
                    "缺 ref_price 不可得，不臆造）"
                ),
            )
        )
        rows.append(
            (
                "成本拆分 · 总成本（total_cost_ratio）",
                "N/A（价内滑点不可得；口径=显性费用+价内滑点）",
            )
        )
        return rows
    rows.append(
        (
            "成本拆分 · 价内滑点（slippage_ratio）",
            _row(
                "slip",
                split["slippage_ratio"],
                split["slippage_to_turnover"],
                split["impact_cost"],
            )
            + "（Σ qty×(price−ref_price)×方向号）",
        )
    )
    rows.append(
        (
            "成本拆分 · 总成本（total_cost_ratio）",
            _row(
                "total",
                split["total_cost_ratio"],
                split["total_cost_to_turnover"],
                split["total_cost"],
            )
            + "（口径=显性费用+价内滑点；延迟/机会成本归 TCA）",
        )
    )
    return rows


def s0_disclosure_rows(bundle: Any) -> tuple[tuple[str, str], ...]:
    """S0 口径与成本披露行（**REQ-20261218-02 B1-2/B1-3**；报告「假设与披露」固定行）。

    **渲染区分**：仅当 `bundle.manifest.analysis is not None`（新 run）返回行；
    旧产物（`from_dict` 缺键 ⇒ None）返回空元组 ⇒ 报告 HTML 逐字节不变。
    年化基数/Rf/Sharpe 样本口径/退市残值口径/订单类型 + 成本三项。
    """
    from btf.config.defaults import (
        DEFAULT_ANNUALIZATION,
        DEFAULT_DELISTED_SETTLEMENT,
        DEFAULT_RISK_FREE_RATE,
    )

    manifest = getattr(bundle, "manifest", None)
    analysis = getattr(manifest, "analysis", None)
    if analysis is None:
        return ()
    ann = int(analysis.get("annualization_factor", DEFAULT_ANNUALIZATION))
    rf = float(analysis.get("risk_free_rate", DEFAULT_RISK_FREE_RATE))
    ds = getattr(manifest, "delisted_settlement", None) or DEFAULT_DELISTED_SETTLEMENT
    rows: list[tuple[str, str]] = [
        (
            "年化基数（annualization_factor）",
            f"{ann}（口径：年化收益 (1+R)^(f/periods)−1；年化波动 std×√f；夏普 ×√f；换手 ×f/periods）",
        ),
        (
            "无风险利率（Rf）",
            f"{rf}（年化；几何日化 (1+rf)^(1/f)−1；Sharpe 用）",
        ),
        (
            "Sharpe 样本口径",
            "all_effective_days（全部有效日收益；排除首日）",
        ),
        (
            "退市残值口径（delisted_settlement）",
            f"{ds}（carry=末次已知收盘价携带 / writeoff=按 0 核销 / "
            "writeoff_at_delist=退市次日起逐日扣减；有退市持仓时另见退市持仓残值披露）",
        ),
        (
            "订单类型",
            "仅支持 MARKET；LIMIT 一律拒单（limit_unsupported），不撮合（fail-closed）",
        ),
    ]
    rows.extend(_cost_disclosure_rows(compute_cost_split(bundle)))
    return tuple(rows)


def slippage_cost_text(bundle: Any, model: str = "") -> str:
    """「价内滑点成本」披露串（**F9，2026-10-06**；13 §19.4 假设字段）。

    由 `bundle.fills` 的 `ref_price`（滑点前基准价）还原：

        Σ qty × |price − ref_price|   （按方向取不利侧，单位：元）

    并与**显性费用**（`Σ fee.total`）给出倍数——修正"`fee_ratio` 把占比较高的
    价内滑点成本排除在外"的披露缺口（19 号 §65.5；`final_nav` 差额 − 显性费用
    即为该项，实测 ≈2.08 倍于显性费用）。

    **诚实边界**：旧产物（无 `ref_price`）返回**明确不可得说明**，不静默算 0。
    """
    fills = list(getattr(bundle, "fills", None) or [])
    if not fills:
        return "无成交（0 元）"
    total = fees = 0.0
    missing = 0
    for f in fills:
        if isinstance(f, dict):
            ref, price, qty = f.get("ref_price"), f.get("price"), f.get("qty")
            side = f.get("side")
            fee = (f.get("fee") or {}).get("total")
        else:
            ref = getattr(f, "ref_price", None)
            price = getattr(f, "price", None)
            qty = getattr(f, "qty", None)
            side = getattr(getattr(f, "side", None), "value", None)
            fee = getattr(getattr(f, "fee", None), "total", None)
        if fee is not None:
            fees += float(fee)
        if ref is None or price is None or qty is None:
            missing += 1
            continue
        delta = float(price) - float(ref)
        if side == "sell":
            delta = -delta
        total += float(qty) * delta
    if missing == len(fills):
        return "不可得（产物未记录 ref_price——重跑后可披露）"
    notes: list[str] = []
    if model == "none":
        notes.append("零摩擦（滑点模型 none，显式声明）")
    if fees > 0:
        notes.append(f"= 显性费用 {fees:,.2f} 元的 {total / fees:.2f} 倍")
    if missing:
        notes.append(f"{missing}/{len(fills)} 笔无 ref_price 未计入")
    tail = f"（{'；'.join(notes)}）" if notes else ""
    return f"≈ {total:,.2f} 元{tail}"


def assemble_tca(bundle: Any) -> dict[str, Any] | None:
    """TCA 章节数据（**REQ-20261218-02 D4 / B5-2**）。

    仅当新 run 的生效配置 `execution.algo` 为 **非默认**（`twap`/`pov`）时返回
    dict（供 `viz.report.ReportBuilder(tca=...)` 渲染 TCA 章节）；旧 run/缺键/
    默认 `next_open` ⇒ `None`（报告不插章节，HTML 与旧版逐字节一致）。
    数据只读产物 `fills`/`rejections`（不依赖引擎内存态、不读盘行情）；不可得
    维度（venue/active_passive/无 L2、延迟需昨收 forward、机会成本需前向价格）
    **显式披露 N/A，不臆造**。
    """
    from btf.analytics.tca import tca_summary
    from btf.execution import algos

    mf = getattr(bundle, "manifest", None)
    cfg = getattr(mf, "config_effective", None) or {}
    if not isinstance(cfg, Mapping):
        cfg = {}
    exec_cfg = cfg.get("execution") or {}
    if not isinstance(exec_cfg, Mapping):
        exec_cfg = {}
    algo = str(exec_cfg.get("algo") or algos.DEFAULT_ALGO)
    if algo not in ("twap", "pov"):
        return None
    raw_params = exec_cfg.get("algo_params") or {}
    if not isinstance(raw_params, Mapping):
        raw_params = {}
    try:
        params: dict[str, Any] = algos.validate_algo(algo, dict(raw_params))
    except algos.AlgoConfigError:
        params = dict(raw_params)
    hp = exec_cfg.get("handler_params") or {}
    vpp_raw = hp.get("volume_participation") if isinstance(hp, Mapping) else None
    vpp: float | None = None
    if isinstance(vpp_raw, (int, float)) and not isinstance(vpp_raw, bool):
        vpp = float(vpp_raw)
    eff_rate: float | None = None
    if algo == "pov" and "rate" in params:
        eff_rate = algos.pov_effective_rate(float(params["rate"]), vpp)
    fills = list(getattr(bundle, "fills", None) or [])
    rejections = list(getattr(bundle, "rejections", None) or [])

    def _fget(f: Any, key: str, default: Any = None) -> Any:
        if isinstance(f, Mapping):
            return f.get(key, default)
        return getattr(f, key, default)

    twap_merged_orders = 0
    if algo == "twap":
        n_slices = int(params.get("n_slices", algos.TWAP_SLICES_DEFAULT))
        by_order: dict[str, int] = {}
        for f in fills:
            if _fget(f, "algo") != "twap":
                continue
            oid = str(_fget(f, "order_id", "") or "")
            by_order[oid] = by_order.get(oid, 0) + 1
        twap_merged_orders = sum(1 for c in by_order.values() if 0 < c < n_slices)
    summary = tca_summary(fills, rejections, forward=None)
    disclosures = [
        "无 L2 盘口：venue / active_passive 不可得，记 N/A（覆盖度见下表）",
        "无日内价格路径：TWAP/POV 为日 bar 级近似（各片价=bar.open 经滑点模型）；真实分钟回放等 REQ-20261218-01 D5",
        "延迟成本需信号日昨收（forward）输入：报告装配只读产物 fills/rejections → 延迟成本/合计标 N/A，证据 JSON 提供",
        "机会成本 h=1/5/20 需前向价格：报告不臆造；由证据工具输出（truncated 边界显式标记）",
    ]
    if algo == "pov":
        rate = float(params.get("rate", algos.POV_RATE_DEFAULT))
        if vpp is not None and eff_rate is not None and eff_rate < rate:
            disclosures.append(
                f"POV 与 handler_params.volume_participation 同时配置：取更严 min(rate={rate:g}, vpp={vpp:g}) = {eff_rate:g}"
            )
    return {
        "algo": algo,
        "algo_params": params,
        "vpp_config": vpp,
        "effective_pov_rate": eff_rate,
        "twap_merged_orders": twap_merged_orders,
        "summary": summary,
        "disclosures": disclosures,
    }


def build_report_file(
    run_id: str,
    *,
    out: str | Path | None = None,
    out_dir: str | Path | None = None,
    selfcheck_path: str | Path | None = None,
) -> Path:
    """由产物再生成 HTML 报告（幂等；返回写盘路径）。

    `selfcheck_path`（**opt-in**，REQ-20261217-01）：传入时读取
    `selfcheck_report.json` 并注入「回测自检」章节；不传 ⇒ HTML 与旧版逐字节一致。
    TCA 章节（**D4 / B5-2**）：仅新 run 且 `execution.algo` 非默认（twap/pov）时
    自动注入；旧 run / 默认 next_open ⇒ 不注入（HTML 零回归）。
    """
    from btf.runtime import BTFRuntime, make_store
    from btf.viz.report import ReportBuilder

    store = make_store(out_dir)
    bundle = BTFRuntime().load_run(run_id, store=store)
    selfcheck_data = load_selfcheck_report(selfcheck_path) if selfcheck_path is not None else None
    tca_data = assemble_tca(bundle)
    html = ReportBuilder(
        bundle,
        assemble_assumptions(store, bundle),
        selfcheck=selfcheck_data,
        tca=tca_data,
    ).build()
    target = Path(out) if out else Path(store.run_dir(run_id)) / "report.html"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(html, encoding="utf-8")
    return target


def _trading_days_of(config: Mapping[str, Any]) -> list[Any]:
    """交易日历（唯一真源；**RC-15**）：注入型 Feed 自带 `dates` 优先，否则 `trade_cal`。

    为什么不用自然月/区间天数：窗口切分必须落在**真实交易日**上（派单纪律：
    强制时间顺序、禁用随机划分）——`trade_cal`（is_open=1）是唯一真源；
    内存/注入型 Feed（测试）以其 `dates` 为准（同一语义）。
    """
    from btf import registry
    from btf.config.paths import MARKET_DATA_DIR
    from btf.data.quality import calendar_days
    from btf.domain.types import TradingDate

    data_cfg = dict(config.get("data") or {})
    period = dict((config.get("run") or {}).get("period") or {})
    start, end = str(period["start"]), str(period["end"])
    feed = None
    try:
        feed = registry.create(
            registry.DATA_FEED, str(data_cfg.get("feed")), dict(data_cfg.get("feed_params") or {})
        )
    except Exception as exc:  # 构造失败 ≠ 静默：走 trade_cal（缺失即 fail-closed）
        # B-P1-1 / G3/D7：打印 feed 名与参数，不吞异常类型/消息（仍回落）
        print(
            f"[WARN] feed 构造失败，回落 trade_cal：{type(exc).__name__}: {exc}"
            f"（feed={data_cfg.get('feed')!r}，"
            f"feed_params={dict(data_cfg.get('feed_params') or {})!r}）",
            file=sys.stderr,
        )
        feed = None
    dates = getattr(feed, "dates", None)
    if dates:
        return [d for d in dates if start <= d.to_ymd() <= end]
    root = dict(data_cfg.get("feed_params") or {}).get("root") or MARKET_DATA_DIR
    # `calendar_days` 的口径是 **YYYYMMDD**（与 runtime 质检同参——`start_ymd`），
    # 而 period 是 `YYYY-MM-DD`：不转换会得到**空日历**（证据脚本实测抓出）
    return [
        TradingDate.from_ymd(d)
        for d in sorted(calendar_days(root, start.replace("-", ""), end.replace("-", "")))
    ]


def run_walk_forward(
    config: str | Path,
    *,
    window: int,
    test: int | None = None,
    step: int | None = None,
    mode: str = "rolling",
    purge: int = 0,
    embargo: int = 0,
    persist: bool = True,
    warmup: int | None = None,
    out: str | Path | None = None,
    out_dir: str | Path | None = None,
    overrides: Mapping[str, Any] | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Walk-Forward 编排（**RC-15**）：交易日历 → 逐折标准执行 → 全量分布。

    - 窗口切分**只用交易日历**（`_trading_days_of`；MemoryFeed 用其 `dates`）；
    - 每折走 `BTFRuntime` 标准装配与执行（与单跑同一代码路径），
      窗口信息进该折 manifest 装配披露（`persist=True` 时落盘）；
    - `--out` 落 JSON：`folds` 全量（含最差折）+ `summary`（mean/median/min/max）。
    """
    from btf.config.loader import load_config
    from btf.optimize.walkforward import run_walk_forward as _run_wf
    from btf.runtime import make_store

    test_eff = test if test is not None else step
    if test_eff is None:
        raise ValueError("须提供测试窗长（--test 或 --step）")
    if window is None or int(window) < 1:
        raise ValueError(f"--window（训练窗长）须 ≥ 1，得 {window!r}")
    cfg = load_config(
        Path(config), environ=filter_btf_env(environ), overrides=dict(overrides or {})
    )
    days = _trading_days_of(cfg)
    report = _run_wf(
        cfg,
        days,
        train=int(window),
        test=int(test_eff),
        step=(int(step) if step is not None else None),
        mode=str(mode),
        purge=int(purge),
        embargo=int(embargo),
        persist=bool(persist),
        store=(make_store(out_dir) if persist else None),
        warmup=(None if warmup is None else int(warmup)),
    )  # R58′：warm-up 透传
    if out:
        target = Path(out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
        )
    return report


def run_mc(
    run_id: str,
    *,
    n_resamples: int = 1000,
    n_permutations: int = 1000,
    seed: int | None = None,
    out: str | Path | None = None,
    out_dir: str | Path | None = None,
) -> dict[str, Any]:
    """蒙特卡洛 / 置换检验编排（**RC-16**）：读 run 产物 → 分布披露。

    - **不进入引擎**（扰动只发生在收益序列层）⇒ 撮合规则逐位不变（09 #12）；
    - 种子取 `manifest.seed.master`（单源；`seed=` 显式覆盖）；
    - 产物：bootstrap CI（p05/p50/p95 + 是否跨 0）、置换检验双侧 p 值
      （sign/夏普 + order/最大回撤）、随机择时对照（需基准；无则 `null` 不伪造）。
    """
    from btf.analytics.bootstrap import (
        annualized_sharpe,
        bootstrap_ci,
        max_drawdown,
        noise_baseline,
        permutation_pvalue,
    )
    from btf.analytics.metrics import DEFAULT_ANNUALIZATION, build_nav_series
    from btf.runtime import BTFRuntime, make_store

    store = make_store(out_dir)
    bundle = BTFRuntime().load_run(run_id, store=store)
    cfg = dict(bundle.manifest.config_effective or {})
    ann = int((cfg.get("analysis") or {}).get("annualization_factor", DEFAULT_ANNUALIZATION))
    master = int((bundle.manifest.seed or {}).get("master", 0) or 0)
    seed_used = master if seed is None else int(seed)
    returns = list(build_nav_series(bundle.snapshots).effective_returns())
    if len(returns) < 3:
        raise ValueError(f"样本不足（有效日收益 {len(returns)} 个 < 3）——MC/置换不适用")
    observed = {
        "sharpe": annualized_sharpe(returns, annualization=ann),
        "max_drawdown": max_drawdown(returns),
        "metrics": {
            k: bundle.metrics.get(k)
            for k in (
                "sharpe_ratio",
                "annualized_return",
                "total_return",
                "max_drawdown",
                "information_ratio",
                "annualized_excess",
            )
            if k in bundle.metrics
        },
    }
    report: dict[str, Any] = {
        "run_id": run_id,
        "seed": {
            "master": master,
            "used": seed_used,
            "source": "manifest" if seed is None else "explicit",
        },
        "n_periods": len(returns),
        "annualization": ann,
        "observed": observed,
        "bootstrap": bootstrap_ci(
            returns, n_resamples=int(n_resamples), seed=seed_used, annualization=ann
        ),
        "permutation": {
            "sign_sharpe": permutation_pvalue(
                returns,
                scheme="sign",
                statistic="sharpe",
                n_permutations=int(n_permutations),
                seed=seed_used,
                annualization=ann,
            ),
            "order_max_drawdown": permutation_pvalue(
                returns,
                scheme="order",
                statistic="max_drawdown",
                n_permutations=int(n_permutations),
                seed=seed_used,
                annualization=ann,
            ),
        },
        "note": (
            "分布披露（p05/p50/p95 + 双侧 p 值）；只报数字不判定"
            "（ADR-13）；扰动在收益序列层，撮合规则逐位不变（09 #12）"
        ),
    }
    # MM-6（19 号 §137 B ④）：多基准时噪声对照**只用主基准**（首个）——其余
    # 基准不参与（避免语义分叉：噪声基线是单一对照分布，混入第二个基准即
    # "拿谁当随机世界"不可解释）。
    from btf.config.loader import benchmark_symbols

    _symbols = benchmark_symbols(cfg.get("report") or {})
    bench = _symbols[0] if _symbols else None
    n_hold = max(1, sum(1 for s in bundle.snapshots if getattr(s, "positions_qty", None)))
    if bench:
        from btf.data.index_series import load_index_closes

        days = [str(s.date) for s in bundle.snapshots]
        _days, closes = load_index_closes(str(bench), days[0], days[-1], trading_days=days)
        pool = [closes[i] / closes[i - 1] - 1.0 for i in range(1, len(closes)) if closes[i - 1]]
        report["noise_baseline"] = noise_baseline(
            pool,
            n_hold=n_hold,
            observed=observed["sharpe"],
            n_draws=int(n_resamples),
            seed=seed_used,
            statistic="sharpe",
            annualization=ann,
        )
    else:
        report["noise_baseline"] = None
        report["noise_note"] = (
            "无基准（report.benchmark 未配）⇒ 随机择时对照不可得——null 而非"
            "伪造；配基准后可用（RC-16）"
        )
    if out:
        target = Path(out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
        )
    return report


def scan_consolidation(
    config: str | Path,
    *,
    out: str | Path | None = None,
    tolerance: float = 0.005,
) -> dict[str, Any]:
    """`bt data scan-consolidation`（**R34′**；21 号 §4.13；ADR-20 第 5 条）。

    判据：**双证据**（证据 1 `pre_close(t)÷close(t−1)`；证据 2 `fund_adj`
    跳变**倒数** `f_{t−1}÷f_t`）＋容差 `tolerance`（缺省 0.5%）＋不符
    **fail-closed**（`ok=False`，不建模）；输出逐事件
    `ts_code / 事件日 / R / 证据1 / 证据2 / 偏差 / 结论` ＋**未建模项清单**。
    配置需 `run.universe.source='explicit'`（ETF/LOF 池）＋`run.period`。
    """
    import yaml

    from btf.config.paths import MARKET_DATA_DIR
    from btf.data.etf_corp_actions import scan_consolidations, trading_days_span
    from btf.domain.types import TradingDate, is_fund_code

    path = Path(config)
    if not path.is_file():
        raise FileNotFoundError(f"配置不存在：{path}")
    cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    run = cfg.get("run") or {}
    period = run.get("period") or {}
    start_s, end_s = str(period.get("start") or ""), str(period.get("end") or "")
    if not start_s or not end_s:
        raise ValueError("配置缺 run.period.start/end（scan-consolidation 前置）")
    uni = run.get("universe") or {}
    if uni.get("source") != "explicit":
        raise ValueError(
            "scan-consolidation 需 run.universe.source='explicit'（ETF/LOF 池）"
            "——全市场/指数宇宙无 ETF 分摊语义"
        )
    symbols = [str(s) for s in (uni.get("symbols") or [])]
    funds = [s for s in symbols if is_fund_code(s)]
    if not funds:
        raise ValueError("scan-consolidation：显式宇宙内无 ETF/LOF 标的（is_fund_code 判定）")

    start = TradingDate.from_ymd(start_s.replace("-", ""))
    end = TradingDate.from_ymd(end_s.replace("-", ""))
    # **R51′（N55）**：交叉防线失能标志（`fund_div` 表缺失/不可读 ⇒ 除息日
    # 交叉判别不可用——与 `trade_cal` 同强度降级：告警 ＋ 退出码 2，禁静默放行）。
    cross_state: dict[str, Any] = {}
    events, notes = scan_consolidations(
        MARKET_DATA_DIR, funds, start, end, tolerance=tolerance, cross_state=cross_state
    )
    # 顺延/回退提示也一并输出（扫描器只报折算；分红侧由 R32′ 装载时披露）
    # **R47′（N51，2026-10-08）**：`trade_cal` 缺失 ⇒ **降级为告警**（不得
    # 未捕获异常）——`n_trading_days` 不可算；CLI 以**退出码 2** 提示
    # 「前置不完整」（非静默；扫描本身不依赖日历——交叉判别 only ex_date）。
    degraded: list[str] = []
    try:
        cal = trading_days_span(MARKET_DATA_DIR, start.to_ymd(), end.to_ymd())
    except FileNotFoundError as exc:
        cal = []
        degraded.append(
            f"trade_cal 缺失 ⇒ `n_trading_days` 不可算（降级；扫描不依赖日历——R47′）：{exc}"
        )
    if cross_state.get("disabled"):
        degraded.append(
            "交叉防线**不可用**（`fund_div` 表缺失/不可读）⇒ 折算候选**未经"
            "除息日判别**（幅度阈值单防线——N46 威胁面回归；R51′/N55）"
            "——请补 `fund_div` 后重跑"
        )
    n_fail = sum(1 for e in events if not e.get("ok"))
    report = {
        "schema": "btf.data.scan_consolidation.v1",
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "config": str(path),
        "tolerance": tolerance,
        "start": start.to_ymd(),
        "end": end.to_ymd(),
        "n_symbols": len(funds),
        "n_trading_days": (len(cal) if cal else None),
        "n_events": len(events),
        "n_fail_closed": n_fail,
        "events": events,
        "notes": notes,
        "degraded": degraded,
        # R51′/N55：交叉防线状态（disabled=true ⇒ 折算未经除息判别）
        "cross_disabled": bool(cross_state.get("disabled")),
        "cross_stats": dict(cross_state.get("stats") or {}),
    }
    if out:
        target = Path(out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def build_dataset(
    cases: str = "g1",
    *,
    action: str = "build-golden",
    verify: bool = False,
    force: bool = False,
    list_only: bool = False,
    refcalc: bool = False,
    out: str | Path | None = None,
) -> int:
    """黄金集构建（委托 `tools/build_golden.py` 子进程；CLI/api 同源）。

    三个动作（CLI 审查报告-20260930 P3：把"构建/校验/重算"三条路显式化）：
        build-golden  构建（写盘；`force` 显式覆盖）
        verify        只与**主库**对账、不写盘（`--verify`）
        refcalc       只用**案例文件内嵌数据**独立重算断言（`--refcalc`，
                      不读主库——"黄金集自洽性"与"主库一致性"分开可证）
    """
    args: list[str] = []
    if refcalc:
        args += ["--cases", cases, "--refcalc"]
    elif list_only:
        args += ["--list"]
    else:
        args += ["--cases", cases]
        if verify:
            args.append("--verify")
        if force:
            args.append("--force")
    if out and (refcalc or not list_only):
        args += ["--out", str(out)]
    return _run_tool_script("build_golden.py", args)


# ─────────────────────────────────────────────────────────────
# 工具脚本委托（CLI 审查报告-20260930 P0/P2：门禁/冷备收编为子命令）
# ─────────────────────────────────────────────────────────────
def _run_tool_script(script_name: str, args: Sequence[str]) -> int:
    """子进程委托 `tools/<script_name>`（**单一真源**：CLI 只转发不做第二实现）。

    为什么不把判定逻辑搬进 `btf/`：门禁口径只能有一份——本项目文档长期写
    `bt check`，而它此前**不是** `bt` 子命令（文档与 CLI 脱节即是本函数要治
    的病）。委托保证 `bt check` 与 `python tools/check.py` 逐位同源，不存在
    "两条路各判一套"的漂移面。
    """
    script = Path(__file__).resolve().parents[2] / "tools" / script_name
    if not script.is_file():
        print(f"[error] 工具脚本缺失: {script}", file=sys.stderr)
        return 2
    return subprocess.call([sys.executable, str(script), *args])


def run_gate_check(*, full: bool = False) -> int:
    """`bt check`：十项架构门禁（委托 `tools/check.py`；退出码原样透传）。

    `full=True` 追加 L5 长测（22 例）；默认关闭，避免提交门禁被长测拖慢。
    """
    return _run_tool_script("check.py", ["--full"] if full else [])


def cold_backup(
    *,
    reason: str | None = None,
    out: str | Path | None = None,
    verify: str | Path | None = None,
) -> int:
    """`bt cold-backup`：跨版本源码冷备（委托 `tools/cold_backup.py`）。

    `--verify DIR`（校验既有冷备）与"新建备份"互斥——脚本如此，故此处二选一；
    未给 `--reason` 时**不传**该参数（保留脚本默认值，避免 CLI 与脚本两套默认）。
    """
    args: list[str] = []
    if verify:
        args += ["--verify", str(verify)]
    else:
        if reason:
            args += ["--reason", str(reason)]
        if out:
            args += ["--out", str(out)]
    return _run_tool_script("cold_backup.py", args)


def adhoc_run(
    *,
    name: str | None = None,
    script: str | Path | None = None,
    params: str | Path | None = None,
    tables: str = "",
    as_of: str = "",
    watch_dir: str | Path | None = None,
    out: str | Path | None = None,
    register_only: bool = False,
    list_only: bool = False,
    script_args: Sequence[str] = (),
) -> int:
    """`bt adhoc`：一次性/外部回测脚本的**产物契约封装**（委托 `tools/adhoc_run.py`）。

    **HH-3（19 号 §128，2026-10-14）**：L2 复算报告 §9 待办第 6 条落地——与
    `bt check` / `bt cold-backup` 同法（**只转发、不做第二实现**；入口统一、
    功能不变，产出的 `manifest.json`/登记台与直接跑工具逐位同源）。
    被封装脚本自身的参数经 `--` 分隔透传（工具侧 argparse.REMAINDER）。
    """
    args: list[str] = []
    if list_only:
        args.append("--list")
    else:
        if name:
            args += ["--name", str(name)]
        if script:
            args += ["--script", str(script)]
        if params:
            args += ["--params", str(params)]
        if tables:
            args += ["--tables", str(tables)]
        if as_of:
            args += ["--as-of", str(as_of)]
        if watch_dir:
            args += ["--watch-dir", str(watch_dir)]
        if out:
            args += ["--out", str(out)]
        if register_only:
            args.append("--register-only")
        # bt 侧 argparse REMAINDER **含分隔符 `--` 本身**（实测），先剔除再补
        # 唯一一个 —— 与工具侧同纪律（工具亦有 `a != "--"` 过滤，双重幂等）。
        passthrough = [a for a in script_args if a != "--"]
        if passthrough:
            args += ["--", *passthrough]
    return _run_tool_script("adhoc_run.py", args)


@dataclass(frozen=True)
class RunSummary:
    """`bt runs` 一行：run 目录摘要（只读；不改产物、不触发重算）。"""

    run_id: str
    status: str
    created: str  # run 目录 mtime（本地时间）
    metrics: Mapping[str, float]
    note: str = ""  # manifest/metrics 不可读时的原因


@dataclass(frozen=True)
class RunDetail:
    """`bt show --run <id>`：manifest + metrics 摘要（只读，不重算指标）。

    为什么不复用 `RunBundle`（`store.load`）：那会把 snapshots/fills 等
    全量 jsonl 读进内存（十年全市场 run 是百万行量级），而"看 manifest +
    指标"只需两个小文件——展示命令不应付读取全产物的代价。
    """

    run_id: str
    directory: Path
    manifest: Mapping[str, Any]
    metrics: Mapping[str, float]


def _dir_time(directory: Path) -> str:
    """run 目录 mtime → `YYYY-MM-DD HH:MM:SS`（不读 manifest：损坏目录也可列）。"""
    try:
        stamp = directory.stat().st_mtime
    except OSError:
        return "—"
    return datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M:%S")


def list_runs(
    *,
    out_dir: str | Path | None = None,
    latest: int | None = None,
) -> list[RunSummary]:
    """列 RunStore 下的 run 摘要（按目录时间**新→旧**；`latest` 取前 N）。

    Store 经 `runtime.make_store` 取（铁律 5 / 新 10：入口层不直连 experiment）。
    manifest 缺失/损坏**不静默**：该行照列，`status` 退化为 `?`、`note` 写明
    原因——"列不出来"与"列出来但读不了"是两件事，后者必须可见（fail-visible）。
    """
    from btf.runtime import make_store

    store = make_store(out_dir)
    rows: list[RunSummary] = []
    for run_id in store.list_runs():
        directory = Path(store.run_dir(run_id))
        try:
            status, note = store.read_manifest(run_id).status, ""
        except (OSError, ValueError) as exc:  # 缺失/坏 JSON/契约不兼容
            status, note = "?", f"{type(exc).__name__}: {exc}"
        try:
            metrics: dict[str, float] = dict(store.read_metrics(run_id))
        except (OSError, ValueError) as exc:
            metrics = {}
            note = note or f"{type(exc).__name__}: {exc}"
        rows.append(RunSummary(run_id, status, _dir_time(directory), metrics, note))
    rows.sort(key=lambda r: (r.created, r.run_id), reverse=True)
    return rows[:latest] if latest else rows


def run_detail(
    run_id: str,
    *,
    out_dir: str | Path | None = None,
) -> RunDetail:
    """读单个 run 的 manifest + metrics（只读；`run_id` 不存在 → FileNotFoundError）。"""
    from btf.runtime import make_store

    store = make_store(out_dir)
    manifest = store.read_manifest(run_id)
    return RunDetail(
        run_id=manifest.run_id,
        directory=Path(store.run_dir(run_id)),
        manifest=manifest.to_dict(),
        metrics=dict(store.read_metrics(run_id)),
    )


# ─────────────────────────────────────────────────────────────
# 回测 30 条自检（REQ-20261217-01）：编排（只读产物 + 写报告）
# ─────────────────────────────────────────────────────────────
#: lint 扫描排除目录名（§3.8：tests/tools/benchmarks/__pycache__/btf_datasets）
_LINT_EXCLUDED_PARTS = frozenset({"tests", "tools", "benchmarks", "__pycache__", "btf_datasets"})


def default_selfcheck_report_path(run_id: str) -> Path:
    """默认自检报告路径：`<OUTPUT_DIR>/selfcheck/<run_id>/selfcheck_report.json`。"""
    from btf.config.paths import SELFCHECK_DIR

    return SELFCHECK_DIR / run_id / "selfcheck_report.json"


def format_selfcheck_json(report: Mapping[str, Any]) -> str:
    """自检报告规范 JSON 文本（确定性：sort_keys + indent=2 + 结尾换行）。"""
    return json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"


def load_selfcheck_report(path: str | Path) -> dict[str, Any]:
    """读取 `selfcheck.v1` 报告（缺失 → FileNotFoundError；非法 → ValueError）。"""
    target = Path(path)
    if not target.is_file():
        raise FileNotFoundError(f"自检报告不存在：{target}")
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"自检报告不可解析：{target}：{exc}") from exc
    if not isinstance(data, dict) or data.get("schema_version") != "selfcheck.v1":
        raise ValueError(f"自检报告 schema 非法（期望 selfcheck.v1）：{target}")
    return data


def collect_lint_sources(
    run_cfg: Mapping[str, Any] | None,
    scan_roots: Sequence[str | Path] = (),
    *,
    package_root: str | Path | None = None,
) -> tuple[dict[str, str], dict[str, Any]]:
    """收集 lint 扫描源码（只读；不 import 被扫模块）。

    返回 `(sources, scan)`：
      - 仓内包：`<repo_root>/btf/**/*.py` + `<repo_root>/examples/**/*.py`
        （排除 tests/tools/benchmarks/__pycache__/btf_datasets）→ 标签 `btf/...`/`examples/...`；
      - `--scan-root` 追加目录（同排除规则）→ 标签 `scan/<root名>/<rel>`；
      - 仓外策略：manifest `run.strategy`（module:Class）+ `run.strategy_paths`
        → 标签 `strategy/<module 路径>.py`；找不到 ⇒ `strategy_source_missing=True`。
    """
    pkg_root = (
        Path(package_root) if package_root is not None else Path(__file__).resolve().parents[2]
    )
    sources: dict[str, str] = {}
    strategy_files = 0
    strategy_missing = False

    def _collect_dir(root: Path, label_prefix: str) -> None:
        if not root.is_dir():
            return
        for py in sorted(root.rglob("*.py")):
            rel = py.relative_to(root)
            if any(part in _LINT_EXCLUDED_PARTS for part in rel.parts):
                continue
            try:
                text = py.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise SelfCheckError(f"扫描源不可读：{py}：{exc}") from exc
            label = f"{label_prefix}{rel.as_posix()}"
            sources[label] = text

    _collect_dir(pkg_root / "btf", "btf/")
    _collect_dir(pkg_root / "examples", "examples/")
    for root in scan_roots:
        root_p = Path(root)
        if not root_p.is_dir():
            raise SelfCheckError(f"--scan-root 目录不存在：{root_p}")
        _collect_dir(root_p, f"scan/{root_p.name}/")

    cfg = dict(run_cfg or {})
    strategy = cfg.get("strategy")
    module = str(strategy).split(":", 1)[0].strip() if strategy else ""
    raw_paths = cfg.get("strategy_paths") or []
    paths = [Path(p) for p in raw_paths] if isinstance(raw_paths, (list, tuple)) else []
    found: Path | None = None
    if module and paths:
        rel_py = module.replace(".", "/") + ".py"
        for base in paths:
            candidate = base / rel_py
            if candidate.is_file():
                found = candidate
                break
    if found is None:
        strategy_missing = True
    else:
        try:
            sources[f"strategy/{module.replace('.', '/')}.py"] = found.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise SelfCheckError(f"策略源不可读：{found}：{exc}") from exc
        strategy_files = 1

    scan = {
        "scanned_files": len(sources),
        "strategy_files": strategy_files,
        "strategy_source_missing": strategy_missing,
    }
    return dict(sorted(sources.items())), scan


def _read_jsonl_rows(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        with path.open(encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                data = json.loads(line)
                if not isinstance(data, dict):
                    raise SelfCheckError(f"产物行非 object：{path}:{lineno}")
                rows.append(data)
    except json.JSONDecodeError as exc:
        raise SelfCheckError(f"产物 JSONL 不可解析：{path}：{exc}") from exc
    return rows


def _parse_junit_dir(
    evidence_root: Path,
) -> tuple[list[dict[str, str]], list[str]]:
    """读取 `junit*.xml` → testcase 状态列表（解析错误进 errors）。"""
    import xml.etree.ElementTree as ET

    cases: list[dict[str, str]] = []
    errors: list[str] = []
    if not evidence_root.is_dir():
        return cases, errors
    for xml_path in sorted(evidence_root.glob("junit*.xml")):
        try:
            tree = ET.parse(xml_path)
        except (ET.ParseError, OSError) as exc:
            errors.append(f"junit XML 不可解析：{xml_path.name}：{exc}")
            continue
        for tc in tree.getroot().iter("testcase"):
            classname = str(tc.attrib.get("classname") or "")
            name = str(tc.attrib.get("name") or "")
            status = "passed"
            if tc.find("failure") is not None or tc.find("error") is not None:
                status = "failed"
            elif tc.find("skipped") is not None:
                status = "skipped"
            cases.append({"classname": classname, "name": name, "status": status})
    return cases, errors


def run_selfcheck(
    run: str,
    *,
    out: str | Path | None = None,
    out_dir: str | Path | None = None,
    signoff_dir: str | Path | None = None,
    evidence_dir: str | Path | None = None,
    ledger: str | Path | None = None,
    scan_roots: Sequence[str | Path] = (),
    whitelist: str | Path | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    """`bt selfcheck --run <run_id|run_dir>` 核心编排（只读产物；只写 `--out` 报告）。

    返回 `{"report", "out_path", "exit_code", "summary_text"}`。
    用法/IO 错误抛 `SelfCheckError`/`OSError`（CLI 映射 rc=2）；30 条有 FAIL ⇒ rc=1。
    """
    from datetime import datetime, timedelta, timezone

    from btf.analytics.selfcheck import evaluate, exit_code, format_summary, parse_as_of
    from btf.config.paths import EXPERIMENT_LOG_PATH, RUNS_DIR, SELFCHECK_DIR, SIGNOFF_DIR
    from btf.experiment import ledger as ledger_mod
    from btf.experiment.store import atomic_write_text

    if as_of is None:
        as_of = datetime.now(timezone(timedelta(hours=8), "Asia/Shanghai")).strftime("%Y-%m-%d")
    try:
        as_of = parse_as_of(as_of)
    except ValueError as exc:
        raise SelfCheckError(str(exc)) from exc

    run_arg = Path(str(run))
    run_dir: Path
    manifest: dict[str, Any]
    if run_arg.is_dir() and (run_arg / "manifest.json").is_file():
        run_dir = run_arg
        try:
            manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SelfCheckError(f"manifest 不可读：{run_dir / 'manifest.json'}：{exc}") from exc
    else:
        from btf.runtime import make_store

        store = make_store(out_dir)
        run_dir = Path(store.run_dir(str(run)))
        manifest_path = run_dir / "manifest.json"
        if not manifest_path.is_file():
            raise SelfCheckError(f"run 不存在或 manifest 不可读：{run}（{run_dir}）")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SelfCheckError(f"manifest 不可读：{manifest_path}：{exc}") from exc
    if not isinstance(manifest, dict):
        raise SelfCheckError("manifest 顶层须为 JSON object")
    run_id = str(manifest.get("run_id") or run_dir.name)

    metrics: dict[str, Any] = {}
    metrics_path = run_dir / "metrics.json"
    if metrics_path.is_file():
        try:
            raw_metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
            metrics = dict(raw_metrics.get("metrics") or {})
        except (OSError, json.JSONDecodeError) as exc:
            raise SelfCheckError(f"metrics 不可读：{metrics_path}：{exc}") from exc

    snapshots = _read_jsonl_rows(run_dir / "snapshots.jsonl")
    fills = _read_jsonl_rows(run_dir / "fills.jsonl")
    trades = _read_jsonl_rows(run_dir / "trades.jsonl")
    events = _read_jsonl_rows(run_dir / "events.jsonl")

    evidence_root = (
        Path(evidence_dir) if evidence_dir is not None else SELFCHECK_DIR / run_id / "evidence"
    )
    evidence_files_map: dict[str, Any] = {}
    evidence_relative_files: set[str] = set()
    if evidence_root.is_dir():
        for p in sorted(evidence_root.rglob("*")):
            if p.is_file() and p.stat().st_size > 0:
                evidence_relative_files.add(p.relative_to(evidence_root).as_posix())
        for jp in sorted(evidence_root.glob("*.json")):
            try:
                parsed = json.loads(jp.read_text(encoding="utf-8"))
                evidence_files_map[jp.name] = {"ok": True, "data": parsed, "error": ""}
            except (OSError, json.JSONDecodeError) as exc:
                evidence_files_map[jp.name] = {
                    "ok": False,
                    "data": None,
                    "error": str(exc),
                }
    junit_cases, junit_errors = _parse_junit_dir(evidence_root)

    signoff_root = Path(signoff_dir) if signoff_dir is not None else SIGNOFF_DIR / run_id
    signoff_entries: list[dict[str, Any]] = []
    if signoff_root.is_dir():
        for sp in sorted(signoff_root.glob("*.json")):
            try:
                parsed = json.loads(sp.read_text(encoding="utf-8"))
                signoff_entries.append({"file": sp.name, "ok": True, "data": parsed, "error": ""})
            except (OSError, json.JSONDecodeError) as exc:
                signoff_entries.append(
                    {"file": sp.name, "ok": False, "data": None, "error": str(exc)}
                )

    ledger_path = Path(ledger) if ledger is not None else EXPERIMENT_LOG_PATH
    if out is not None:
        # 显式 --out 不得落入受管产物目录（OBS-20261217-11）；out=None 默认路径不受限
        out_resolved = Path(out).resolve()
        forbidden_roots = [
            ("runs", (Path(out_dir) if out_dir is not None else RUNS_DIR).resolve()),
            (
                "signoff",
                (Path(signoff_dir) if signoff_dir is not None else SIGNOFF_DIR).resolve(),
            ),
            ("evidence", evidence_root.resolve()),
            ("ledger", ledger_path.parent.resolve()),
        ]
        for label, root in forbidden_roots:
            if out_resolved.is_relative_to(root):
                raise SelfCheckError(f"--out 不得指向受管产物目录（{label}）：{out}")
    ledger_error: str | None = None
    try:
        records = ledger_mod.read_records(ledger_path)
    except ledger_mod.LedgerError as exc:
        ledger_error = str(exc)
        records = []
    run_cfg = (manifest.get("config_effective") or {}).get("run") or {}
    strategy_name = str(run_cfg.get("strategy") or "")
    n_stats = ledger_mod.compute_n(records, strategy=strategy_name)

    sources, scan = collect_lint_sources(run_cfg, scan_roots)
    wl_path: Path | None = None
    wl_source = ""
    if whitelist is not None:
        wl_path = Path(whitelist)
        if not wl_path.is_file():
            raise SelfCheckError(f"白名单文件不存在：{wl_path}")
        wl_source = wl_path.name
    else:
        per_run = evidence_root / "lint_whitelist.json"
        if per_run.is_file():
            wl_path = per_run
            wl_source = "evidence/lint_whitelist.json"
        else:
            repo_wl = Path(__file__).resolve().parents[2] / "tools" / "selfcheck_whitelist.json"
            if repo_wl.is_file():
                wl_path = repo_wl
                wl_source = "tools/selfcheck_whitelist.json"
    whitelist_payload: dict[str, Any] = {
        "source": wl_source,
        "ok": True,
        "data": {"schema_version": "selfcheck_whitelist.v1", "entries": []},
        "error": "",
    }
    if wl_path is not None:
        try:
            whitelist_payload["data"] = json.loads(wl_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            whitelist_payload.update({"ok": False, "data": None, "error": str(exc)})

    payload: dict[str, Any] = {
        "run_id": run_id,
        "as_of": as_of,
        "manifest": manifest,
        "metrics": metrics,
        "snapshots": snapshots,
        "fills": fills,
        "trades": trades,
        "events": events,
        "n": n_stats,
        "ledger_error": ledger_error,
        "junit": junit_cases,
        "junit_errors": junit_errors,
        "evidence": evidence_files_map,
        "evidence_files": sorted(evidence_relative_files),
        "evidence_root": str(evidence_root),
        "signoffs": signoff_entries,
        "sources": sources,
        "scan": scan,
        "whitelist": whitelist_payload,
    }
    report = evaluate(payload)
    out_path = Path(out) if out is not None else default_selfcheck_report_path(run_id)
    try:
        atomic_write_text(out_path, format_selfcheck_json(report), fsync=True)
    except OSError as exc:
        raise SelfCheckError(f"自检报告写盘失败：{out_path}：{exc}") from exc
    return {
        "report": report,
        "out_path": str(out_path),
        "exit_code": exit_code(report),
        "summary_text": format_summary(report, str(out_path)),
    }
