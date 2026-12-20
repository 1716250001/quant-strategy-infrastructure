# -*- coding: utf-8 -*-
"""btf 独立数据质量门禁（REQ-20261218-02 D3 / B2）。

**定位**：独立门禁工具（不改 `bt selfcheck` 30 条、不进 `bt check` 10 项、不新增 CLI
命令族/子命令）；只读 `D:\\全量数据` / 研究缓存 / `代码/tools/db/data/known_gaps.json`，
不写库、不改注册表、不改旧 run。依赖仅 stdlib + numpy + pyarrow + btf（+ 只读加载
`代码/config/tables.py` 常量模块）。

**CLI**
    python tools/check_data_assertions.py [--data-root <dir>] [--as-of YYYYMMDD]
                                          [--run <run_dir>] [--out <json>] [--json]
                                          [--only <ids>] [--self-test]
    - `--data-root` 缺省：`<工作区根>/全量数据`（若存在）否则 `btf.config.paths.MARKET_DATA_DIR.parent`
      （= 数据盘 `全量数据`，不硬编码盘符，可经 BTF_DATA_DIR 覆盖）；
      主库 = `<data-root>/market_data`；15m = `<data-root>/sina_15m/parquet/daily`。
    - `--as-of` 缺省：只读 `trade_cal` 最新开市日（≤ daily 最新交易日；缺则取 daily
      最新交易日；仍缺 → rc=2）；写入输出 `as_of`。
    - `--run <run_dir>`：启用 run 作用域断言 #1（PIT ST 数据面）/#4（report_date 静态 AST）
      /#5（center=True 静态 AST）/#8（可交易池/限价质检披露）/#9（VPP 披露）
      /#17（run 级 data_version + 表级指纹）；未提供 → 六项记 `UNKNOWN`
      （reason="no --run"，**不得静默 PASS**）。
    - `--only`：逗号分隔 id 子集（断言 `1,2,3,4,5,8,9,10,13,14,15,16,17,18,19` 与
      `alert_dup,alert_quiet,alert_monotonic`）；未知 id → rc=2。
    - `--self-test`：仅跑合成注入（3 类告警正/负 + 干净样本 + 白名单过期 + #19 退市
      一致性正/负），只写系统临时目录、不触生产数据；rc=0 全过 / 1 失败。
    - 退出码：**0 无 FAIL（可含 PASS/UNKNOWN/SKIP）/ 1 有 FAIL / 2 用法/配置/IO 错**。
    - `--out` 落确定性 JSON（键排序、无墙钟、无随机；同数据同参数逐字节一致）；
      `--json` stdout 输出同构 JSON。`results` 按固定 id 顺序稳定排序
      （数值断言 1→2→3→4→5→8→9→10→13→14→15→16→17→18→19，随后
      alert_dup/alert_monotonic/alert_quiet）。

**断言矩阵（15 项）**
    #1 PIT ST 历史口径 + 退市窗口数据面（仅 --run）：`data_quality_report.json`
       `st_source=="namechange"` 且 `st_pairs_count` 非 bool int ≥0，否则 FAIL；
       `metadata/stock_basic.parquet` 四列（ts_code/list_date/delist_date/list_status）与
       `namechange/` 年 parquet 四列（ts_code/name/start_date/end_date）缺表/缺列 →
       UNKNOWN；namechange `name` 列至少 1 行含 `ST`，否则 FAIL（PIT ST 历史无源）。
    #3 数据层复权字段命名守卫（非 run）：价格表 daily/fund_daily/index_daily 最新年 parquet
       schema 必含 nominal 列（ts_code/trade_date/open/high/low/close/pre_close），且列名
       （lower）不得含 qfq/hfq/fwd/bwd/复权 或前缀 adj_/adjusted_，命中 → FAIL；
       因子表 adj_factor/fund_adj 须存在且含 ts_code/trade_date/adj_factor（缺 → UNKNOWN）。
    #4 研究代码 report_date 静态守卫（仅 --run；仿 #5）：AST 扫描 strategy_paths +
       仓内 fixtures，命中 Name/Attribute/keyword/Constant `report_date` → FAIL
       （财报联表须按 ann_date）；无文件可扫 → UNKNOWN；SyntaxError 记 evidence 不 FAIL。
    #8 可交易池/限价质检披露（仅 --run）：`data_quality_report.json` 缺失/不可解析 → FAIL；
       `ok is True`；`rules` 含 CC-1/CC-2/CC-3/CC-5 且各 ok；CC-5 findings 仅允许
       `CC-5-NP`（非正限价剔除告警）；`extra.full_day_suspensions`（非 bool int ≥0）与
       `extra.clauses` 五键（missing_prev_row/ipo_anchor/bse_segment/neeq_period/
       delisting_period）齐备，缺失 → FAIL。
    #17 run 级 data_version + 表级指纹强制断言（仅 --run）：`manifest.json` 缺失/不可解析
       → FAIL；`data_version` 含 anchor_date（8 位数字）/content_hash（sha256:<hex>）/
       tables（非空 str 列表）/tables_detail（dict 覆盖 tables，每项 table==key、
       row_count 非 bool int >0、sample_hash 非空 hex len≥16、fingerprint_version ≥2）。
    #13 未来视图变质：tmp 合成 PIT fixture（年分区 parquet：metadata/trade_cal +
        income/fina_indicator/index_dailybasic/daily_basic/moneyflow）注入区间后未来行，
        经 `FundamentalPitLoader` / `DailyBasicLoader` / `MoneyflowLoader` /
        `IndexValuationLoader` 读取并做 ctx 同口径 as_of 截断 → as_of 前结果逐位不变。
    #14 decision_date 前挪一天子集：同 fixture，as_of=d−1 行集（按主键计数）⊆ as_of=d。
    #15 ann_date >= end_date：只读扫描 `config.tables.FINANCIAL_PIT_TABLES`；未登记负滞后
        → FAIL；`config.tables.NEGATIVE_LAG_EXCEPTIONS` 四元匹配放行，但登记项须含
        exception_id/reason/status=="known_exception"，否则 FAIL；缺表/缺列 → UNKNOWN。
    #16 fina_indicator 修订/latest-only：校验 `config.tables.REVISION_POLICY["fina_indicator"]`
        为非空单版本声明且 `PIT_DEDUPE["fina_indicator"]["latest_by"]==[]`（REQ-01 未落
        修订 schema：不伪造修订版本）。
    #19 stock_basic 退市一致性（REQ-20261218-01 D2-NF5）：`list_status='D' ⇒ delist_date
        非空`；`delist_date 非空 ∧ list_status!='D'` 须命中登记例外（`btf/tools/
        data_assertions_exceptions.json`；必填/四元缺失 → rc=2；`review_by < as_of` →
        过期 FAIL 不豁免；未使用例外记 stale_exception 注记不 FAIL）；缺表/缺列 → UNKNOWN。
    #18 known_gaps 注册表：只读解析 `代码/tools/db/data/known_gaps.json`（重复键/坏结构/
        非法桶/缺必填结构 → FAIL；`_comment*`/`_audit`/`market_e_count`/`fund_basic_status_nan`
        豁免）；前后 sha256 一致（不改写）。
    #2 组合内退市/并购/借壳计数：候选＝`--run` 快照标的并集（缺省取 daily ≤as_of 标的
        集合，scope="market"）；对账 `namechange.change_reason` 关键词清单（写死披露）：
        退市=退市/终止上市、并购=并购/重大资产重组、借壳=借壳/重组上市；明细 ≤20 条；
        缺源表 → UNKNOWN。
    #10 日历交集 + UTC：daily/daily_basic 全部日期 ⊆ trade_cal(is_open=1)；任何时区感知
        timestamp 列 → FAIL；缺 trade_cal → UNKNOWN。
    #5 center=True 必须失败：仅 --run：AST 扫描 strategy_paths 策略源 + 仓内策略模板
        （btf/tests/fixtures），命中 `rolling(..., center=True)`（关键字/第 3 位置参）或
        `center = True` 赋值 → FAIL；无 --run → UNKNOWN。
    #9 VPP 运行时/上限披露：仅 --run：`execution.handler_params.volume_participation`
        （缺省 0.05）有效值 ∈ (0, 0.30] 且 report.html/manifest 文本含 VPP 披露
        （VPP / 成交量参与率 / volume_participation）；超限/缺失/未披露 → FAIL。

**3 类分钟级告警（15m `sina_15m/parquet/daily/date=*/data.parquet` 流式只读）**
    - `alert_dup`：重复主键（code+day）行数 / 总行数 **> 1‰** 触发（恰 =1‰ 不触发；
      整数交叉相乘判定，无浮点误差）；命中主键明细 ≤3 条样本。
    - `alert_quiet`：**15m 等价语义**——真实分钟级「连续零成交量 > 5 分钟」在本库按
      「≥1 根零量 15m K 线」等价；**不能检测 <15 分钟静默**（docstring / evidence /
      顶层 `notes` 三处明示）。
    - `alert_monotonic`：同 code 时间戳非严格递增（乱序/回退；含跨分区首日 ≤ 上分区末日）。
    白名单 `tools/data_assertions_whitelist.json`：`entries:[{file,rule,reason,review_by}]`；
    四元组缺任一/类型错 → 配置错 rc=2；`review_by < as_of` → **过期 FAIL（不豁免）**；
    仅非过期条目生效（可按 code 或分区相对路径 fnmatch）。
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import hashlib
import importlib.util
import json
import sys
import tempfile
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

_TOOLS_DIR = Path(__file__).resolve().parent
_BTF_ROOT = _TOOLS_DIR.parent
_CODE_ROOT = _BTF_ROOT.parent
_WORKSPACE_ROOT = _CODE_ROOT.parent
for _p in (str(_BTF_ROOT), str(_CODE_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_SCHEMA_VERSION = "data_assertions.v1"
_WHITELIST_SCHEMA_VERSION = "data_assertions_whitelist.v1"
_EXCEPTIONS_SCHEMA_VERSION = "data_assertions_exceptions.v1"
_WHITELIST_PATH = _TOOLS_DIR / "data_assertions_whitelist.json"
_EXCEPTIONS_PATH = _TOOLS_DIR / "data_assertions_exceptions.json"
_KNOWN_GAPS_PATH = _CODE_ROOT / "tools" / "db" / "data" / "known_gaps.json"

PASS, FAIL, UNKNOWN, SKIP = "PASS", "FAIL", "UNKNOWN", "SKIP"
_KNOWN_STATUSES = {PASS, FAIL, UNKNOWN, SKIP}

#: 断言固定顺序（results 稳定排序：数值 id 升序 → 告警 id 字典序）
ASSERTION_IDS = ("1", "2", "3", "4", "5", "8", "9", "10", "13", "14", "15", "16", "17", "18", "19")
ALERT_IDS = ("alert_dup", "alert_monotonic", "alert_quiet")
ALL_IDS = ASSERTION_IDS + ALERT_IDS

_META: dict[str, tuple[str, str]] = {
    "1": ("L2", "PIT ST 历史口径 + 退市窗口数据面（namechange/stock_basic）"),
    "3": ("L2", "数据层复权字段命名守卫（价格表禁调整列；因子表承载）"),
    "4": ("L3", "研究代码 report_date 静态守卫（财报联表须按 ann_date）"),
    "8": ("L2", "可交易池/限价质检披露（CC-1/2/3/5 + 停牌/条款）"),
    "13": ("L2", "未来视图变质（PIT 访问器 as_of 前逐位不变）"),
    "14": ("L2", "decision_date 前挪一天子集（as_of=d−1 ⊆ as_of=d）"),
    "15": ("L2", "财务表 ann_date >= end_date（登记例外放行）"),
    "16": ("L2", "fina_indicator 修订/latest-only 声明一致"),
    "18": ("L1", "known_gaps 注册表结构断言（只读 sha 一致）"),
    "19": ("L1", "stock_basic 退市一致性（D⇒delist_date 非空；错位登记例外放行）"),
    "2": ("L2", "组合内退市/并购/借壳计数（namechange 对账）"),
    "10": ("L2", "日历交集（daily/daily_basic ⊆ trade_cal）＋ UTC 口径"),
    "5": ("L3", "center=True 必须失败（策略源 AST 静态扫描）"),
    "9": ("L4", "VPP 运行时有效值/上限披露"),
    "17": ("L2", "run 级 data_version + 表级指纹强制断言"),
    "alert_dup": ("L2", "15m 分钟级告警：重复主键 >1‰"),
    "alert_quiet": ("L2", "15m 分钟级告警：零成交量 K 线（15m 等价语义）"),
    "alert_monotonic": ("L2", "15m 分钟级告警：同 code 时间戳乱序/回退"),
}

_ALERT_SEMANTICS = {
    "alert_dup": "重复主键（code+day）行数/总行数 > 1‰ 触发；恰 =1‰ 不触发",
    "alert_quiet": (
        "15m 等价语义：连续零成交量 15m K 线以「≥1 根零量 15m K 线」判定"
        "（≈>5 分钟），不能检测 <15 分钟静默"
    ),
    "alert_monotonic": ("同 code 时间戳非严格递增（乱序/回退）触发；跨分区首日 ≤ 上分区末日亦计入"),
}

_VPP_UPPER_LIMIT = 0.30
_VPP_DEFAULT = 0.05
_NAME_KEYWORDS: dict[str, tuple[str, ...]] = {
    "delisting": ("退市", "终止上市"),
    "ma": ("并购", "重大资产重组"),
    "backdoor": ("借壳", "重组上市"),
}
_DUP_THRESHOLD_PER_MILLE = 1  # dup_rows * 1000 > total * 1（严格 > 1‰）

_FIXTURE_AS_OF = "20240430"
_FIXTURE_PREV = "20240429"
_FIXTURE_SYMBOL = "000001.SZ"
_FIXTURE_INDEX = "000300.SH"

_KNOWN_GAPS_META_KEYS = ("market_e_count", "fund_basic_status_nan")


class AssertionConfigError(ValueError):
    """用法/配置错（CLI 映射退出码 2）。"""


class RunArtifactError(ValueError):
    """run 产物缺失/不可读（CLI 映射退出码 2）。"""


def _result(
    check_id: str, status: str, evidence: dict[str, Any], reason: str = ""
) -> dict[str, Any]:
    assert status in _KNOWN_STATUSES
    layer, name = _META[check_id]
    return {
        "id": check_id,
        "layer": layer,
        "name": name,
        "status": status,
        "evidence": evidence,
        "reason": reason,
    }


# ═════════════════════════════════════════════════════════════
# 路径 / 通用读取（只读）
# ═════════════════════════════════════════════════════════════
def default_data_root() -> Path:
    """默认数据根：工作区根/全量数据（若存在）否则 btf.config.paths.MARKET_DATA_DIR.parent。"""
    ws_candidate = _WORKSPACE_ROOT / "全量数据"
    if ws_candidate.is_dir():
        return ws_candidate
    from btf.config.paths import MARKET_DATA_DIR

    return Path(MARKET_DATA_DIR).parent


def _market_dir(data_root: Path) -> Path:
    return Path(data_root) / "market_data"


def _15m_dir(data_root: Path) -> Path:
    return Path(data_root) / "sina_15m" / "parquet" / "daily"


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _normalize_as_of_ymd(value: Any) -> str:
    text = str(value).strip()
    if len(text) != 8 or not text.isdigit():
        raise AssertionConfigError(f"--as-of 须为 YYYYMMDD，得 {value!r}")
    try:
        datetime.strptime(text, "%Y%m%d")
    except ValueError:
        raise AssertionConfigError(f"--as-of 非法日期 {value!r}") from None
    return text


def _ymd_to_iso(ymd: str) -> str:
    return f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"


def _iso_to_ymd(iso: str) -> str:
    return iso.replace("-", "")


def _resolve_as_of(data_root: Path, explicit: str | None) -> str:
    """缺省 as_of：trade_cal 最新开市日（≤ daily 最新交易日）；缺则 daily 最新；仍缺 rc=2。"""
    if explicit is not None:
        return _normalize_as_of_ymd(explicit)
    market = _market_dir(data_root)
    open_days: list[str] = []
    cal_path = market / "metadata" / "trade_cal.parquet"
    if cal_path.is_file():
        try:
            t = pq.read_table(cal_path, columns=["cal_date", "is_open"])
            mask = pc.equal(t.column("is_open"), 1)
            open_days = sorted(str(x) for x in t.filter(mask).column("cal_date").to_pylist() if x)
        except Exception:
            open_days = []
    daily_max: str | None = None
    daily_dir = market / "daily"
    if daily_dir.is_dir():
        files = sorted(daily_dir.glob("*.parquet"))
        if files:
            try:
                last = pq.read_table(files[-1], columns=["trade_date"]).column("trade_date")
                vals = [str(x) for x in pc.unique(last).to_pylist() if x is not None]
                if vals:
                    daily_max = max(vals)
            except Exception:
                daily_max = None
    if open_days and daily_max:
        bounded = [d for d in open_days if d <= daily_max]
        return bounded[-1] if bounded else daily_max
    if daily_max:
        return daily_max
    if open_days:
        return open_days[-1]
    raise AssertionConfigError(
        f"无法推断 as_of：缺 trade_cal 且缺 daily 最新交易日（data_root={data_root}），请显式 --as-of"
    )


@contextmanager
def _config_tables_module():
    """只读加载 `代码/config/tables.py` 常量模块（绕过 config 包 __init__ 的其余 re-export）。"""
    path = _CODE_ROOT / "config" / "tables.py"
    if not path.is_file():
        raise AssertionConfigError(f"缺 config/tables.py：{path}")
    spec = importlib.util.spec_from_file_location("_btf_repo_config_tables", path)
    if spec is None or spec.loader is None:
        raise AssertionConfigError(f"无法加载 config/tables.py：{path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    yield module


def _load_config_tables() -> Any:
    with _config_tables_module() as module:
        return module


# ═════════════════════════════════════════════════════════════
# #13 / #14 合成 PIT fixture（年分区 parquet）
# ═════════════════════════════════════════════════════════════
def _fixture_trade_days(start: date, end: date) -> list[date]:
    days: list[date] = []
    cur = start
    while cur <= end:
        days.append(cur)
        cur += timedelta(days=1)
    return days


def _build_pit_fixture(market_dir: Path, *, inject_future: bool) -> None:
    """构造 PIT 合成 fixture（metadata/trade_cal + 年分区表）；inject_future 追加未来行。"""
    market_dir.mkdir(parents=True, exist_ok=True)
    # 交易日历覆盖到年末（未来行 ann_date 的 available_at 仍在历内，避免 loader 排除）
    all_days = _fixture_trade_days(date(2024, 1, 2), date(2024, 12, 31))
    open_days = [d for d in all_days if d.weekday() < 5]
    cal_rows = [
        {
            "exchange": "SSE",
            "cal_date": d.strftime("%Y%m%d"),
            "is_open": 1 if d.weekday() < 5 else 0,
        }
        for d in all_days
    ]
    meta_dir = market_dir / "metadata"
    meta_dir.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist(cal_rows), meta_dir / "trade_cal.parquet")

    as_of_d = date(2024, 4, 30)
    vis_days = [d for d in open_days if d <= as_of_d]
    fut_days = [d for d in open_days if as_of_d < d <= date(2024, 6, 28)]

    # fundamental（income / fina_indicator）
    income_rows = [
        {
            "ts_code": _FIXTURE_SYMBOL,
            "ann_date": "20240115",
            "end_date": "20231231",
            "report_type": "1",
            "update_flag": "0",
            "revenue": 100.0,
        },
        {
            "ts_code": _FIXTURE_SYMBOL,
            "ann_date": "20240120",
            "end_date": "20231231",
            "report_type": "1",
            "update_flag": "1",
            "revenue": 105.0,
        },
        {
            "ts_code": _FIXTURE_SYMBOL,
            "ann_date": "20240425",
            "end_date": "20240331",
            "report_type": "1",
            "update_flag": "0",
            "revenue": 120.0,
        },
    ]
    fina_rows = [
        {
            "ts_code": _FIXTURE_SYMBOL,
            "ann_date": "20240115",
            "end_date": "20231231",
            "roe": 10.0,
        },
        {
            "ts_code": _FIXTURE_SYMBOL,
            "ann_date": "20240425",
            "end_date": "20240331",
            "roe": 12.0,
        },
    ]
    if inject_future:
        income_rows.append(
            {
                "ts_code": _FIXTURE_SYMBOL,
                "ann_date": "20240725",
                "end_date": "20240630",
                "report_type": "1",
                "update_flag": "0",
                "revenue": 999.0,
            }
        )
        # 未来修订：同 end_date 更晚 ann_date（as_of 时不可见）
        income_rows.append(
            {
                "ts_code": _FIXTURE_SYMBOL,
                "ann_date": "20240805",
                "end_date": "20240331",
                "report_type": "1",
                "update_flag": "1",
                "revenue": 555.0,
            }
        )
        fina_rows.append(
            {
                "ts_code": _FIXTURE_SYMBOL,
                "ann_date": "20240725",
                "end_date": "20240630",
                "roe": 99.0,
            }
        )
        # fina_indicator 为单版本存量（同 (ts_code,end_date) 唯一）→ 不注入同键修订行，
        # 未来行只追加新报告期；修订/版本维度由 income 未来行覆盖。
    for tbl, rows in (("income", income_rows), ("fina_indicator", fina_rows)):
        d = market_dir / tbl
        d.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.Table.from_pylist(rows), d / "2024.parquet")

    def _daily_rows(symbol: str, base: float, extra: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        days = list(vis_days)
        if inject_future:
            days = days + fut_days
        for i, d in enumerate(days):
            ymd = d.strftime("%Y%m%d")
            if extra == "daily_basic":
                rows.append(
                    {
                        "ts_code": symbol,
                        "trade_date": ymd,
                        "pe_ttm": round(base + i * 0.01, 4),
                        "pb": round(base + i * 0.02, 4),
                    }
                )
            elif extra == "moneyflow":
                rows.append(
                    {
                        "ts_code": symbol,
                        "trade_date": ymd,
                        "net_mf_amount": round(base + i * 0.5, 4),
                    }
                )
            else:  # index_dailybasic
                rows.append(
                    {
                        "ts_code": symbol,
                        "trade_date": ymd,
                        "pb": round(base + i * 0.03, 4),
                        "pe_ttm": round(base + i * 0.04, 4),
                        "pe": round(base + i * 0.05, 4),
                    }
                )
        return rows

    for tbl, sym, base in (
        ("daily_basic", _FIXTURE_SYMBOL, 10.0),
        ("moneyflow", _FIXTURE_SYMBOL, 100.0),
        ("index_dailybasic", _FIXTURE_INDEX, 1.5),
    ):
        d = market_dir / tbl
        d.mkdir(parents=True, exist_ok=True)
        rows = _daily_rows(sym, base, tbl)
        pq.write_table(pa.Table.from_pylist(rows), d / "2024.parquet")


def _default_pit_accessors(market_dir: Path) -> dict[str, Any]:
    """真实 PIT 访问器封装（loader + ctx 同口径 as_of 截断）→ 4 个可调用 view(symbol, as_of)。"""
    from btf.data.core import YearTableStore
    from btf.data.daily_basic import DailyBasicLoader
    from btf.data.fundamentals_pit import FundamentalPitLoader
    from btf.data.moneyflow import MoneyflowLoader
    from btf.data.valuation import IndexValuationLoader
    from btf.domain.types import TradingDate

    store = YearTableStore(root=market_dir, max_entries=8)
    fund = FundamentalPitLoader(root=market_dir, store=store)
    db = DailyBasicLoader(root=market_dir, store=store)
    mf = MoneyflowLoader(root=market_dir, store=store)
    val = IndexValuationLoader(root=market_dir, store=store)

    def _fundamental_view(symbol: str, as_of: str) -> list[tuple[Any, ...]]:
        pts = fund(symbol, ["revenue", "roe"], as_of)
        return [
            (p.end_date.to_ymd(), p.available_at, p.values.get("revenue"), p.values.get("roe"))
            for p in pts
        ]

    def _truncated_view(loader: Any, field: str) -> Any:
        def _view(symbol: str, as_of: str) -> list[tuple[Any, ...]]:
            days, vals = loader(symbol, field)
            cutoff = TradingDate.from_ymd(as_of)
            return [(d.to_ymd(), v) for d, v in zip(days, vals, strict=True) if d <= cutoff]

        return _view

    return {
        "fundamental": _fundamental_view,
        "daily_basic": _truncated_view(db, "pe_ttm"),
        "moneyflow": _truncated_view(mf, "net_mf_amount"),
        "valuation": _truncated_view(val, "pb"),
    }


_FIXTURE_SYMBOLS: dict[str, str] = {
    "fundamental": _FIXTURE_SYMBOL,
    "daily_basic": _FIXTURE_SYMBOL,
    "moneyflow": _FIXTURE_SYMBOL,
    "valuation": _FIXTURE_INDEX,
}


def _run_pit_checks(
    check_id: str,
    *,
    accessors_factory: Any = None,
    fixture_as_of: str = _FIXTURE_AS_OF,
    fixture_prev: str = _FIXTURE_PREV,
) -> dict[str, Any]:
    factory = accessors_factory or _default_pit_accessors
    with tempfile.TemporaryDirectory(prefix="btf_pit_fixture_") as td:
        clean_root = Path(td) / "clean" / "market_data"
        future_root = Path(td) / "future" / "market_data"
        _build_pit_fixture(clean_root, inject_future=False)
        _build_pit_fixture(future_root, inject_future=True)
        if check_id == "13":
            acc_clean = factory(clean_root)
            acc_future = factory(future_root)
            names = sorted(_FIXTURE_SYMBOLS)
            per: dict[str, Any] = {}
            first_diff: dict[str, Any] | None = None
            for name in names:
                sym = _FIXTURE_SYMBOLS[name]
                try:
                    clean_view = acc_clean[name](sym, fixture_as_of)
                    future_view = acc_future[name](sym, fixture_as_of)
                except Exception as exc:  # 访问器异常 → FAIL（不得静默 PASS）
                    per[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                    continue
                identical = clean_view == future_view
                per[name] = {
                    "n_points": len(clean_view),
                    "identical": identical,
                }
                if not identical and first_diff is None:
                    first_diff = {
                        "accessor": name,
                        "clean_n": len(clean_view),
                        "future_n": len(future_view),
                        "clean_head": [list(x) for x in clean_view[:2]],
                        "future_head": [list(x) for x in future_view[:2]],
                    }
            ok = bool(per) and all(item.get("identical") is True for item in per.values())
            evidence = {
                "fixture_as_of": fixture_as_of,
                "future_injected": True,
                "accessors": per,
                "first_diff": first_diff,
            }
            if ok:
                return _result(
                    check_id, PASS, evidence, "四访问器 as_of 前视图在注入未来行后逐位不变"
                )
            reason = "未来行改变了 as_of 前读数（PIT 泄漏）"
            if any("error" in item for item in per.values()):
                reason = "访问器读取失败"
            return _result(check_id, FAIL, evidence, reason)
        acc = factory(clean_root)
        per = {}
        violations: list[dict[str, Any]] = []
        for name in sorted(_FIXTURE_SYMBOLS):
            sym = _FIXTURE_SYMBOLS[name]
            try:
                prev_view = acc[name](sym, fixture_prev)
                cur_view = acc[name](sym, fixture_as_of)
            except Exception as exc:
                per[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                continue
            keys_prev = Counter(row[0] for row in prev_view)
            keys_cur = Counter(row[0] for row in cur_view)
            subset = all(keys_cur[k] >= v for k, v in keys_prev.items())
            per[name] = {
                "subset": subset,
                "n_prev_keys": sum(keys_prev.values()),
                "n_cur_keys": sum(keys_cur.values()),
            }
            if not subset:
                missing = sorted(k for k, v in keys_prev.items() if keys_cur[k] < v)
                violations.append({"accessor": name, "missing_keys": missing[:3]})
        ok = bool(per) and all(item.get("subset") is True for item in per.values())
        evidence = {
            "as_of_d": fixture_as_of,
            "as_of_d_minus_1": fixture_prev,
            "accessors": per,
            "violations": violations[:3],
        }
        if ok:
            return _result(check_id, PASS, evidence, "as_of=d−1 行集（按主键计数）⊆ as_of=d")
        reason = "子集关系被破坏"
        if any("error" in item for item in per.values()):
            reason = "访问器读取失败"
        return _result(check_id, FAIL, evidence, reason)


def check_13(
    *, accessors_factory: Any = None, fixture_as_of: str = _FIXTURE_AS_OF
) -> dict[str, Any]:
    return _run_pit_checks(
        "13",
        accessors_factory=accessors_factory,
        fixture_as_of=fixture_as_of,
        fixture_prev=_FIXTURE_PREV,
    )


def check_14(
    *,
    accessors_factory: Any = None,
    fixture_as_of: str = _FIXTURE_AS_OF,
    fixture_prev: str = _FIXTURE_PREV,
) -> dict[str, Any]:
    return _run_pit_checks(
        "14",
        accessors_factory=accessors_factory,
        fixture_as_of=fixture_as_of,
        fixture_prev=fixture_prev,
    )


# ═════════════════════════════════════════════════════════════
# #15 ann_date >= end_date
# ═════════════════════════════════════════════════════════════
_NEG_LAG_REQUIRED_KEYS = (
    "table",
    "ts_code",
    "end_date",
    "ann_date",
    "exception_id",
    "reason",
    "status",
)


def check_15(market_dir: Path, *, table_cfg: Any = None) -> dict[str, Any]:
    cfg = table_cfg or _load_config_tables()
    exceptions = list(getattr(cfg, "NEGATIVE_LAG_EXCEPTIONS", ()) or ())
    tables = tuple(getattr(cfg, "FINANCIAL_PIT_TABLES", ()) or ())
    if not tables:
        tables = ("income", "balancesheet", "cashflow", "fina_indicator")
    valid_exc: set[tuple[str, str, str, str]] = set()
    problems: list[str] = []
    for idx, entry in enumerate(exceptions):
        if not isinstance(entry, dict):
            problems.append(f"NEGATIVE_LAG_EXCEPTIONS[{idx}] 非对象")
            continue
        missing = [k for k in _NEG_LAG_REQUIRED_KEYS if not str(entry.get(k) or "").strip()]
        if missing:
            problems.append(f"NEGATIVE_LAG_EXCEPTIONS[{idx}] 缺字段 {missing}")
            continue
        if entry.get("status") != "known_exception":
            problems.append(
                f"NEGATIVE_LAG_EXCEPTIONS[{idx}] status={entry.get('status')!r} 应为 known_exception"
            )
            continue
        valid_exc.add(
            (
                str(entry["table"]),
                str(entry["ts_code"]),
                str(entry["end_date"]),
                str(entry["ann_date"]),
            )
        )
    per_table: dict[str, Any] = {}
    missing_tables: list[str] = []
    missing_cols: list[str] = []
    unregistered_total = 0
    allowed_total = 0
    rows_total = 0
    samples: list[dict[str, str]] = []
    for table in tables:
        tdir = market_dir / table
        files = sorted(tdir.glob("*.parquet")) if tdir.is_dir() else []
        if not files:
            missing_tables.append(table)
            per_table[table] = {"files": 0}
            continue
        rows = violations = allowed = 0
        for path in files:
            try:
                schema_names = pq.ParquetFile(path).schema_arrow.names
            except Exception:
                missing_cols.append(f"{table}/{path.name}: 不可读")
                continue
            miss = [c for c in ("ts_code", "end_date", "ann_date") if c not in schema_names]
            if miss:
                missing_cols.append(f"{table}/{path.name}: 缺列 {miss}")
                continue
            t = pq.read_table(path, columns=["ts_code", "end_date", "ann_date"])
            rows += t.num_rows
            ts = pc.cast(t.column("ts_code"), pa.string())
            end_d = pc.cast(t.column("end_date"), pa.string())
            ann_d = pc.cast(t.column("ann_date"), pa.string())
            mask = pc.less(ann_d, end_d)
            mask = pc.and_(mask, pc.is_valid(ann_d))
            mask = pc.and_(mask, pc.is_valid(end_d))
            n_bad = pc.sum(pc.cast(mask, pa.int64())).as_py() or 0
            if not n_bad:
                continue
            violations += int(n_bad)
            bad_tbl = pa.table({"ts_code": ts, "end_date": end_d, "ann_date": ann_d}).filter(mask)
            for r in bad_tbl.to_pylist():
                code = str(r["ts_code"] or "")
                ed = str(r["end_date"] or "")
                ad = str(r["ann_date"] or "")
                if (table, code, ed, ad) in valid_exc:
                    allowed += 1
                else:
                    unregistered_total += 1
                    if len(samples) < 3:
                        samples.append(
                            {"table": table, "ts_code": code, "end_date": ed, "ann_date": ad}
                        )
        rows_total += rows
        allowed_total += allowed
        per_table[table] = {
            "files": len(files),
            "rows": rows,
            "violations": violations,
            "allowed": allowed,
        }
    evidence = {
        "tables": per_table,
        "n_rows": rows_total,
        "n_violations": allowed_total + unregistered_total,
        "n_allowed": allowed_total,
        "n_unregistered": unregistered_total,
        "n_registered_valid": len(valid_exc),
        "exception_problems": problems[:3],
        "samples": samples[:3],
        "missing_tables": missing_tables,
        "missing_columns": missing_cols[:3],
    }
    if problems:
        return _result("15", FAIL, evidence, f"登记例外结构/状态非法（{len(problems)} 处）")
    if unregistered_total:
        return _result(
            "15", FAIL, evidence, f"未登记负滞后 {unregistered_total} 行（ann_date < end_date）"
        )
    if missing_tables or missing_cols:
        return _result("15", UNKNOWN, evidence, "缺财务表或缺列，无法完整判定")
    return _result(
        "15",
        PASS,
        evidence,
        f"4 表 {rows_total} 行扫描：违规 {allowed_total} 行全部为已登记 known_exception",
    )


# ═════════════════════════════════════════════════════════════
# #16 fina_indicator 修订 / latest-only
# ═════════════════════════════════════════════════════════════
def check_16(*, table_cfg: Any = None) -> dict[str, Any]:
    cfg = table_cfg or _load_config_tables()
    revision = dict(getattr(cfg, "REVISION_POLICY", {}) or {})
    dedupe = dict(getattr(cfg, "PIT_DEDUPE", {}) or {})
    problems: list[str] = []
    policy_val = revision.get("fina_indicator")
    if not isinstance(policy_val, str) or not policy_val.strip():
        problems.append("REVISION_POLICY['fina_indicator'] 缺失或非空字符串")
    fin = dedupe.get("fina_indicator")
    if not isinstance(fin, dict):
        problems.append("PIT_DEDUPE 缺 fina_indicator")
        fin = {}
    latest_by = fin.get("latest_by")
    if latest_by != []:
        problems.append(f"PIT_DEDUPE['fina_indicator']['latest_by'] 应为 []，得 {latest_by!r}")
    for other in ("income", "balancesheet", "cashflow"):
        pol = revision.get(other)
        if not isinstance(pol, str) or not pol.strip():
            problems.append(f"REVISION_POLICY[{other!r}] 缺失或非空字符串")
        lb = (dedupe.get(other) or {}).get("latest_by")
        if not isinstance(lb, list) or not lb:
            problems.append(f"PIT_DEDUPE[{other!r}]['latest_by'] 应非空，得 {lb!r}")
    declared = not problems
    evidence = {
        "revision_policy_fina_indicator": policy_val,
        "latest_by_fina_indicator": latest_by,
        "single_version_declared": declared,
        "pit_dedupe_key_fina_indicator": fin.get("key"),
        "note": "REQ-01 未落修订 schema：不伪造修订版本，仅做声明/latest-only 校验",
        "problems": problems[:3],
    }
    if problems:
        return _result("16", FAIL, evidence, "fina_indicator 单版本/latest-only 声明不一致")
    return _result(
        "16",
        PASS,
        evidence,
        "REVISION_POLICY 声明与 PIT_DEDUPE(fina latest_by=[]) 一致（单版本存量）",
    )


# ═════════════════════════════════════════════════════════════
# #19 stock_basic 退市一致性（REQ-20261218-01 D2-NF5）
# ═════════════════════════════════════════════════════════════
_EXCEPTION_REQUIRED_KEYS = ("id", "table", "rule", "ts_code", "reason", "review_by")


def _normalize_rule_id(raw: Any) -> str:
    return str(raw or "").strip().lstrip("#")


def _load_assertion_exceptions(as_of: str, *, path: Path | None = None) -> dict[str, Any]:
    """读取 `data_assertions_exceptions.json`（#19 例外登记，只读）。

    - 文件缺失 → 视为无例外（entries=[]，不加 rc=2）；
    - 结构错/必填缺失/重复 id/review_by 非法 → AssertionConfigError（CLI rc=2）；
    - `review_by < as_of` → expired（过期不豁免，check_19 直接 FAIL）。
    """
    target = Path(path) if path is not None else _EXCEPTIONS_PATH
    if not target.is_file():
        return {"entries": [], "effective": [], "expired": [], "path": str(target)}
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AssertionConfigError(f"例外登记不可读：{target}（{exc}）") from None
    if not isinstance(payload, dict):
        raise AssertionConfigError(f"例外登记顶层须为对象：{target}")
    if payload.get("schema_version") != _EXCEPTIONS_SCHEMA_VERSION:
        raise AssertionConfigError(
            f"例外登记 schema_version 须为 {_EXCEPTIONS_SCHEMA_VERSION!r}，"
            f"得 {payload.get('schema_version')!r}"
        )
    entries = payload.get("entries")
    if not isinstance(entries, list):
        raise AssertionConfigError("例外登记 entries 须为列表")
    seen_ids: set[str] = set()
    effective: list[dict[str, str]] = []
    expired: list[dict[str, str]] = []
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise AssertionConfigError(f"例外登记 entries[{idx}] 非对象")
        missing = [k for k in _EXCEPTION_REQUIRED_KEYS if not str(entry.get(k) or "").strip()]
        if missing:
            raise AssertionConfigError(f"例外登记 entries[{idx}] 缺必填字段 {missing}")
        eid = str(entry["id"]).strip()
        if eid in seen_ids:
            raise AssertionConfigError(f"例外登记重复 id：{eid}")
        seen_ids.add(eid)
        try:
            review_by = _normalize_as_of_ymd(entry["review_by"])
        except AssertionConfigError:
            raise AssertionConfigError(
                f"例外登记 {eid} review_by 须为 YYYYMMDD，得 {entry['review_by']!r}"
            ) from None
        normalized = {
            "id": eid,
            "table": str(entry["table"]).strip(),
            "rule": _normalize_rule_id(entry["rule"]),
            "ts_code": str(entry["ts_code"]).strip(),
            "reason": str(entry["reason"]).strip(),
            "review_by": review_by,
        }
        (effective if review_by >= as_of else expired).append(normalized)
    return {
        "entries": effective + expired,
        "effective": effective,
        "expired": expired,
        "path": str(target),
    }


def check_19(
    market_dir: Path,
    as_of: str,
    *,
    exceptions_path: Path | None = None,
) -> dict[str, Any]:
    """#19 stock_basic 退市状态一致性（D2-NF5）。

    规则：
      ① `list_status == 'D'` ⇒ `delist_date` 非空（违例无豁免）；
      ② `delist_date` 非空 ∧ `list_status != 'D'` 须命中登记例外，否则 FAIL。
    缺表/缺列/不可读 → UNKNOWN；例外文件结构错 → AssertionConfigError（rc=2）。
    """
    exc = _load_assertion_exceptions(as_of, path=exceptions_path)
    path = market_dir / "metadata" / "stock_basic.parquet"
    base_ev: dict[str, Any] = {
        "table": "stock_basic",
        "path": "metadata/stock_basic.parquet",
        "as_of": as_of,
        "exception_file": exc["path"],
        "expired_exceptions": [e["id"] for e in exc["expired"]],
    }
    if not path.is_file():
        return _result(
            "19",
            UNKNOWN,
            {**base_ev, "missing": "stock_basic.parquet"},
            "缺 metadata/stock_basic.parquet",
        )
    try:
        schema_names = pq.ParquetFile(path).schema_arrow.names
    except Exception as exc_read:
        return _result(
            "19",
            UNKNOWN,
            {**base_ev, "error": f"{type(exc_read).__name__}: {exc_read}"},
            "stock_basic.parquet 不可读",
        )
    need = ("ts_code", "list_status", "delist_date")
    miss = [c for c in need if c not in schema_names]
    if miss:
        return _result(
            "19", UNKNOWN, {**base_ev, "missing_columns": miss}, f"stock_basic 缺列 {miss}"
        )
    t = pq.read_table(path, columns=list(need))
    codes = t.column("ts_code").to_pylist()
    statuses = t.column("list_status").to_pylist()
    delists = t.column("delist_date").to_pylist()
    status_counts: dict[str, int] = {}
    n_delist_nonnull = 0
    n_violations = 0
    n_allowed = 0
    n_unregistered = 0
    used: set[str] = set()
    samples: list[dict[str, str]] = []
    for code_raw, status_raw, delist_raw in zip(codes, statuses, delists, strict=True):
        code = str(code_raw or "").strip()
        status = str(status_raw or "").strip()
        delist = str(delist_raw or "").strip()
        key = status or "<null>"
        status_counts[key] = status_counts.get(key, 0) + 1
        if delist:
            n_delist_nonnull += 1
        kind = ""
        if status == "D" and not delist:
            kind = "D_missing_delist_date"
        elif delist and status != "D":
            kind = "delist_date_not_D"
        if not kind:
            continue
        n_violations += 1
        hit = next(
            (
                e
                for e in exc["effective"]
                if e["table"] == "stock_basic" and e["rule"] == "19" and e["ts_code"] == code
            ),
            None,
        )
        if hit is not None and kind == "delist_date_not_D":
            n_allowed += 1
            used.add(hit["id"])
        else:
            n_unregistered += 1
            if len(samples) < 3:
                samples.append(
                    {
                        "ts_code": code,
                        "list_status": status,
                        "delist_date": delist,
                        "kind": kind,
                    }
                )
    evidence = {
        **base_ev,
        "sha256": _sha256_file(path),
        "rows": len(codes),
        "list_status_counts": dict(sorted(status_counts.items())),
        "n_delist_nonnull": n_delist_nonnull,
        "n_violations": n_violations,
        "n_allowed": n_allowed,
        "n_unregistered": n_unregistered,
        "n_exception_effective": len(exc["effective"]),
        "used_exceptions": sorted(used),
        "stale_exceptions": [e["id"] for e in exc["effective"] if e["id"] not in used],
        "samples": samples,
    }
    if n_unregistered or exc["expired"]:
        parts: list[str] = []
        if n_unregistered:
            parts.append(f"未登记退市状态错位 {n_unregistered} 行")
        if exc["expired"]:
            ids = [e["id"] for e in exc["expired"]][:3]
            parts.append(f"例外过期 {len(exc['expired'])} 条（review_by < as_of={as_of}）：{ids}")
        return _result("19", FAIL, evidence, "；".join(parts))
    if n_allowed:
        return _result(
            "19",
            PASS,
            evidence,
            f"stock_basic {len(codes)} 行扫描：错位 {n_allowed} 行均为已登记例外",
        )
    return _result("19", PASS, evidence, f"stock_basic {len(codes)} 行扫描：退市状态一致（0 违例）")


# ═════════════════════════════════════════════════════════════
# #18 known_gaps 注册表断言
# ═════════════════════════════════════════════════════════════
class _DuplicateKeyError(ValueError):
    pass


def _no_dup_pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise _DuplicateKeyError(f"重复键 {key!r}")
        out[key] = value
    return out


def _bucket_key_ok(key: str) -> bool:
    if key in {
        "A",
        "B",
        "source",
        "note",
        "real_gap_backfill",
        "empty_as_done",
        "source_empty_count",
    }:
        return True
    for prefix in ("source_empty", "source_late_start", "calendar_drift", "ee_"):
        if key.startswith(prefix):
            return True
    return False


def _bucket_value_ok(key: str, value: Any) -> bool:
    if key in {"A", "B"}:
        return isinstance(value, int) and not isinstance(value, bool) and value >= 0
    if key == "source":
        return isinstance(value, str)
    if key == "empty_as_done":
        return isinstance(value, bool)
    if key == "source_empty_count":
        return isinstance(value, int) and not isinstance(value, bool)
    if key == "real_gap_backfill":
        return isinstance(value, list)
    if "note" in key:
        return isinstance(value, str)
    if key.startswith(("source_empty", "source_late_start", "calendar_drift")):
        return isinstance(value, (list, dict, bool, int))
    return False


def check_18(*, known_gaps_path: Path | None = None) -> dict[str, Any]:
    path = Path(known_gaps_path) if known_gaps_path is not None else _KNOWN_GAPS_PATH
    if not path.is_file():
        return _result("18", UNKNOWN, {"path": str(path)}, "known_gaps.json 缺失")
    before = _sha256_file(path)
    problems: list[str] = []
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text, object_pairs_hook=_no_dup_pairs_hook)
    except _DuplicateKeyError as exc:
        after0 = _sha256_file(path)
        return _result(
            "18",
            FAIL,
            {
                "path": str(path),
                "sha256_before": before,
                "sha256_after": after0,
                "problems": [str(exc)],
            },
            f"known_gaps 非法：{exc}",
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return _result(
            "18", FAIL, {"path": str(path), "problems": [str(exc)]}, f"known_gaps 解析失败：{exc}"
        )
    if not isinstance(data, dict):
        return _result(
            "18",
            FAIL,
            {"path": str(path), "sha256_before": before},
            "known_gaps 顶层须为 JSON dict",
        )
    n_tables = 0
    bucket_counts: dict[str, int] = {}
    n_comment = 0
    max_problem_samples = 3
    for key in data:
        value = data[key]
        if key.startswith("_"):
            n_comment += 1
            continue
        if key == "market_e_count":
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                problems.append(f"{key}: 应为非负整数")
            continue
        if key == "fund_basic_status_nan":
            if not isinstance(value, list):
                problems.append(f"{key}: 应为 list")
            continue
        if not isinstance(value, dict):
            if len(problems) < max_problem_samples:
                problems.append(f"{key}: 顶层项非 dict（非法顶层项）")
            continue
        n_tables += 1
        entry = value
        if not entry:
            if len(problems) < max_problem_samples:
                problems.append(f"{key}: 空表条目（缺必填结构）")
            continue
        has_primary = False
        for bkey, bval in entry.items():
            bucket_counts[bkey] = bucket_counts.get(bkey, 0) + 1
            if bkey in {"A", "B", "note"} or bkey.startswith(
                ("source_empty", "source_late_start", "calendar_drift")
            ):
                has_primary = True
            if not _bucket_key_ok(bkey):
                if len(problems) < max_problem_samples:
                    problems.append(f"{key}.{bkey}: 非法桶")
                continue
            if not _bucket_value_ok(bkey, bval):
                if len(problems) < max_problem_samples:
                    problems.append(f"{key}.{bkey}: 桶值类型非法（{type(bval).__name__}）")
        if not has_primary and len(problems) < max_problem_samples:
            problems.append(
                f"{key}: 缺必填结构（无 A/B/source_empty/source_late_start/calendar_drift/note）"
            )
    after = _sha256_file(path)
    if before != after:
        problems.append("known_gaps.json sha256 前后不一致（被改写）")
    evidence = {
        "path": str(path),
        "sha256_before": before,
        "sha256_after": after,
        "sha256_unchanged": before == after,
        "n_tables": n_tables,
        "n_comment_keys": n_comment,
        "meta_keys": [k for k in _KNOWN_GAPS_META_KEYS if k in data],
        "bucket_counts": {k: bucket_counts[k] for k in sorted(bucket_counts)},
        "problems": problems[:3],
    }
    if problems:
        return _result("18", FAIL, evidence, f"known_gaps 结构断言失败（{len(problems)} 处）")
    return _result(
        "18",
        PASS,
        evidence,
        f"{n_tables} 表条目结构合法、桶计数可识别、只读 sha256 前后一致",
    )


# ═════════════════════════════════════════════════════════════
# #2 组合内退市/并购/借壳计数
# ═════════════════════════════════════════════════════════════
def _unique_dates_and_check_tz(
    files: list[Path], date_col: str = "trade_date"
) -> tuple[set[str], list[str]]:
    """逐文件只读日期集合 + 时区感知 timestamp 列检测。"""
    dates: set[str] = set()
    tz_hits: list[str] = []
    for path in files:
        pf = pq.ParquetFile(path)
        schema = pf.schema_arrow
        for fname in schema.names:
            ftype = schema.field(fname).type
            if pa.types.is_timestamp(ftype) and ftype.tz is not None:
                tz_hits.append(f"{path.name}:{fname}")
        if date_col not in schema.names:
            continue
        col = pq.read_table(path, columns=[date_col]).column(date_col)
        if pa.types.is_string(col.type) or pa.types.is_large_string(col.type):
            vals = pc.unique(pc.cast(col, pa.string())).to_pylist()
        elif pa.types.is_integer(col.type):
            vals = pc.unique(pc.cast(col, pa.string())).to_pylist()
        elif pa.types.is_timestamp(col.type):
            # 时间戳列出现即属口径违规（非 YYYYMMDD 字符串）；日期集合按日期部分展开
            vals = sorted({str(x)[:10].replace("-", "") for x in col.to_pylist() if x is not None})
        else:
            vals = pc.unique(pc.cast(col, pa.string())).to_pylist()
        dates.update(str(v) for v in vals if v is not None)
    return dates, tz_hits


def check_10(market_dir: Path, as_of: str) -> dict[str, Any]:
    cal_path = market_dir / "metadata" / "trade_cal.parquet"
    if not cal_path.is_file():
        return _result(
            "10", UNKNOWN, {"trade_cal": str(cal_path)}, "缺表: trade_cal（日历交集无法判定）"
        )
    try:
        cal = pq.read_table(cal_path, columns=["cal_date", "is_open"])
    except Exception as exc:
        return _result("10", UNKNOWN, {"trade_cal": str(cal_path)}, f"trade_cal 不可读：{exc}")
    if "cal_date" not in cal.schema.names or "is_open" not in cal.schema.names:
        return _result(
            "10", UNKNOWN, {"trade_cal": str(cal_path)}, "trade_cal 缺 cal_date/is_open 列"
        )
    mask = pc.equal(cal.column("is_open"), 1)
    open_days = {str(x) for x in cal.filter(mask).column("cal_date").to_pylist() if x is not None}
    per: dict[str, Any] = {}
    violations: list[str] = []
    tz_hits: list[str] = []
    missing: list[str] = []
    for table in ("daily", "daily_basic"):
        tdir = market_dir / table
        files = sorted(tdir.glob("*.parquet")) if tdir.is_dir() else []
        if not files:
            missing.append(table)
            per[table] = {"files": 0}
            continue
        dates, tz_cols = _unique_dates_and_check_tz(files)
        tz_hits.extend(f"{table}/{x}" for x in tz_cols)
        bad = sorted(d for d in dates if d not in open_days)
        if bad and len(violations) < 3:
            violations.extend(f"{table}:{d}" for d in bad[:3])
        per[table] = {
            "files": len(files),
            "n_dates": len(dates),
            "n_violations": len(bad),
            "violation_samples": bad[:3],
        }
    evidence = {
        "n_open_days": len(open_days),
        "as_of": as_of,
        "tables": per,
        "tz_aware_columns": tz_hits[:3],
        "n_tz_violations": len(tz_hits),
        "violation_samples": violations[:3],
        "timezone_statement": "交易日口径 Asia/Shanghai；日期列为 YYYYMMDD 字符串，不得出现时区感知 timestamp",
        "missing_tables": missing,
    }
    if tz_hits:
        return _result(
            "10", FAIL, evidence, f"出现时区感知 timestamp 列（UTC 混用风险）：{tz_hits[:2]}"
        )
    if violations:
        return _result("10", FAIL, evidence, f"日期不在 trade_cal 开市日：{violations[:2]}")
    if missing:
        return _result("10", UNKNOWN, evidence, f"缺表 {missing} 无法完整判定")
    return _result(
        "10",
        PASS,
        evidence,
        "daily/daily_basic 全部日期 ⊆ trade_cal 开市日；无时区感知 timestamp 列",
    )


def _run_snapshot_symbols(run_dir: Path) -> set[str]:
    snaps_path = run_dir / "snapshots.jsonl"
    if not snaps_path.is_file():
        return set()
    symbols: set[str] = set()
    try:
        with snaps_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                text = line.strip()
                if not text:
                    continue
                row = json.loads(text)
                if not isinstance(row, dict):
                    continue
                for sym in (row.get("positions_qty") or {}).keys():
                    symbols.add(str(sym))
                for sym in (row.get("weights") or {}).keys():
                    if sym != "@CASH":
                        symbols.add(str(sym))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return set()
    return symbols


def check_2(market_dir: Path, as_of: str, *, run_dir: Path | None = None) -> dict[str, Any]:
    nc_dir = market_dir / "namechange"
    nc_files = sorted(nc_dir.glob("*.parquet")) if nc_dir.is_dir() else []
    if not nc_files:
        return _result(
            "2",
            UNKNOWN,
            {
                "missing_tables": ["namechange"],
                "keywords": {k: list(v) for k, v in _NAME_KEYWORDS.items()},
            },
            "缺表: namechange",
        )
    scope = "market"
    candidates: set[str]
    if run_dir is not None:
        scope = "run"
        candidates = _run_snapshot_symbols(run_dir)
        if not candidates:
            return _result("2", UNKNOWN, {"scope": scope}, "run 快照缺失或无标的（无法确定候选集）")
    else:
        daily_dir = market_dir / "daily"
        daily_files = sorted(daily_dir.glob("*.parquet")) if daily_dir.is_dir() else []
        if not daily_files:
            return _result(
                "2", UNKNOWN, {"scope": scope}, "缺表: daily（market 作用域无法确定候选集）"
            )
        candidates = set()
        for path in daily_files:
            if path.stem.isdigit() and int(path.stem) > int(as_of[:4]):
                continue
            try:
                t = pq.read_table(path, columns=["ts_code", "trade_date"])
            except Exception:
                continue
            codes = pc.cast(t.column("ts_code"), pa.string())
            dates = pc.cast(t.column("trade_date"), pa.string())
            mask = pc.less_equal(dates, as_of)
            filtered = pc.unique(codes.filter(mask)).to_pylist()
            candidates.update(str(c) for c in filtered if c is not None)
    counts = {cat: 0 for cat in ("delisting", "ma", "backdoor")}
    details: list[dict[str, Any]] = []
    n_rows = 0
    try:
        for path in nc_files:
            schema = pq.ParquetFile(path).schema_arrow.names
            need = [c for c in ("ts_code", "name", "change_reason") if c in schema]
            if "ts_code" not in need or "change_reason" not in need:
                continue
            cols = [
                c
                for c in ("ts_code", "name", "change_reason", "start_date", "end_date", "ann_date")
                if c in schema
            ]
            t = pq.read_table(path, columns=cols)
            n_rows += t.num_rows
            for row in t.to_pylist():
                code = str(row.get("ts_code") or "")
                if code not in candidates:
                    continue
                reason_text = str(row.get("change_reason") or "")
                if not reason_text:
                    continue
                for cat, kws in _NAME_KEYWORDS.items():
                    if any(kw in reason_text for kw in kws):
                        counts[cat] += 1
                        if len(details) < 2000:
                            details.append(
                                {
                                    "category": cat,
                                    "ts_code": code,
                                    "name": row.get("name"),
                                    "change_reason": reason_text,
                                    "start_date": row.get("start_date"),
                                    "end_date": row.get("end_date"),
                                    "ann_date": row.get("ann_date"),
                                }
                            )
    except Exception as exc:
        return _result("2", UNKNOWN, {"scope": scope}, f"namechange 读取失败：{exc}")
    details.sort(
        key=lambda d: (
            d["category"],
            d["ts_code"],
            str(d["start_date"]),
            str(d["end_date"]),
            str(d["change_reason"]),
        )
    )
    evidence = {
        "scope": scope,
        "as_of": as_of,
        "n_candidates": len(candidates),
        "n_namechange_rows": n_rows,
        "counts": counts,
        "n_matched_details": sum(counts.values()),
        "details": details[:20],
        "details_truncated": len(details) > 20,
        "keywords": {k: list(v) for k, v in _NAME_KEYWORDS.items()},
    }
    return _result(
        "2",
        PASS,
        evidence,
        f"scope={scope} 候选 {len(candidates)}：退市 {counts['delisting']} / 并购 {counts['ma']} / 借壳 {counts['backdoor']}",
    )


# ═════════════════════════════════════════════════════════════
# #5 center=True AST 静态检查
# ═════════════════════════════════════════════════════════════
def _is_const_true(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def _scan_center_true(path: Path) -> tuple[list[dict[str, Any]], str | None]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(text, filename=str(path))
    except SyntaxError as exc:
        return [], f"SyntaxError: {exc}"
    except OSError as exc:
        return [], f"OSError: {exc}"
    lines = text.splitlines()
    hits: list[dict[str, Any]] = []

    def _add(node: ast.AST, kind: str) -> None:
        lineno = int(getattr(node, "lineno", 0) or 0)
        snippet = lines[lineno - 1].strip()[:120] if 0 < lineno <= len(lines) else ""
        hits.append({"file": path.name, "line": lineno, "kind": kind, "snippet": snippet})

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            is_rolling = (isinstance(func, ast.Attribute) and func.attr == "rolling") or (
                isinstance(func, ast.Name) and func.id == "rolling"
            )
            if not is_rolling:
                continue
            for kw in node.keywords:
                if kw.arg == "center" and _is_const_true(kw.value):
                    _add(node, "rolling_kw_center_true")
            if len(node.args) >= 3 and _is_const_true(node.args[2]):
                _add(node, "rolling_pos_center_true")
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                name = None
                if isinstance(target, ast.Name):
                    name = target.id
                elif isinstance(target, ast.Attribute):
                    name = target.attr
                if name == "center" and _is_const_true(node.value):
                    _add(node, "assign_center_true")
        elif isinstance(node, ast.AnnAssign):
            target = node.target
            name = target.id if isinstance(target, ast.Name) else getattr(target, "attr", None)
            if name == "center" and node.value is not None and _is_const_true(node.value):
                _add(node, "assign_center_true")
    return hits, None


def check_5(run_dir: Path | None, manifest: dict[str, Any] | None) -> dict[str, Any]:
    if run_dir is None or manifest is None:
        return _result("5", UNKNOWN, {"run": False}, "no --run")
    cfg = manifest.get("config_effective") or {}
    run_cfg = cfg.get("run") or {}
    raw_paths = run_cfg.get("strategy_paths") or []
    roots: list[Path] = []
    for item in raw_paths:
        roots.append(Path(str(item)))
    builtin_template = _BTF_ROOT / "tests" / "fixtures"
    if builtin_template.is_dir():
        roots.append(builtin_template)
    files: list[Path] = []
    seen: set[str] = set()
    missing_roots: list[str] = []
    for root in roots:
        if root.is_file():
            cand = [root]
        elif root.is_dir():
            cand = sorted(root.rglob("*.py"))
        else:
            missing_roots.append(str(root))
            continue
        for p in cand:
            key = str(p.resolve())
            if key not in seen:
                seen.add(key)
                files.append(p)
    hits: list[dict[str, Any]] = []
    parse_errors: list[str] = []
    for path in files:
        got, err = _scan_center_true(path)
        if err is not None:
            parse_errors.append(f"{path.name}: {err}")
        hits.extend(got)
    hits.sort(key=lambda h: (h["file"], h["line"], h["kind"]))
    evidence = {
        "strategy_paths": [str(x) for x in raw_paths],
        "missing_roots": missing_roots[:3],
        "files_scanned": len(files),
        "parse_errors": parse_errors[:3],
        "n_hits": len(hits),
        "samples": hits[:3],
    }
    if not files:
        return _result("5", UNKNOWN, evidence, "无可扫描策略源（strategy_paths 为空/不存在）")
    if hits:
        return _result("5", FAIL, evidence, f"命中 center=True {len(hits)} 处")
    return _result("5", PASS, evidence, f"{len(files)} 个策略源文件 AST 扫描：无 center=True")


# ═════════════════════════════════════════════════════════════
# #9 VPP 运行时/上限披露
# ═════════════════════════════════════════════════════════════
def check_9(
    run_dir: Path | None,
    manifest: dict[str, Any] | None,
    *,
    manifest_text: str = "",
) -> dict[str, Any]:
    if run_dir is None or manifest is None:
        return _result("9", UNKNOWN, {"run": False}, "no --run")
    cfg = manifest.get("config_effective") or {}
    exec_cfg = cfg.get("execution") or {}
    params = exec_cfg.get("handler_params") or {}
    if not isinstance(params, dict):
        params = {}
    default_applied = "volume_participation" not in params
    raw = params.get("volume_participation", _VPP_DEFAULT)
    source = "default" if default_applied else "handler_params.volume_participation"
    disclosed_tokens = ("VPP", "成交量参与率", "volume_participation")
    report_path = Path(run_dir) / "report.html"
    report_text = ""
    if report_path.is_file():
        try:
            report_text = report_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            report_text = ""
    found_in: list[str] = []
    if report_text and any(tok in report_text for tok in disclosed_tokens):
        found_in.append("report.html")
    if manifest_text and any(tok in manifest_text for tok in disclosed_tokens):
        found_in.append("manifest.json")
    disclosed = bool(found_in)
    problems: list[str] = []
    value: float | None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        value = None
        problems.append(f"VPP 有效值缺失/非法（{raw!r}）")
    else:
        value = float(raw)
        if not (0.0 < value <= _VPP_UPPER_LIMIT):
            problems.append(f"VPP 有效值 {value} 不在 (0, {_VPP_UPPER_LIMIT}]")
    if not disclosed:
        problems.append("缺 VPP 披露（report.html/manifest 文本无 VPP/成交量参与率 字样）")
    evidence = {
        "value": value,
        "source": source,
        "default_applied": default_applied,
        "upper_limit": _VPP_UPPER_LIMIT,
        "within_limit": value is not None and 0.0 < value <= _VPP_UPPER_LIMIT,
        "disclosed": disclosed,
        "disclosure_found_in": found_in,
        "report_exists": report_path.is_file(),
    }
    if problems:
        return _result("9", FAIL, evidence, "；".join(problems))
    return _result(
        "9",
        PASS,
        evidence,
        f"VPP 有效值 {value} ∈ (0, {_VPP_UPPER_LIMIT}] 且已披露（{','.join(found_in)}）",
    )


# ═════════════════════════════════════════════════════════════
# 白名单（四元组；过期 FAIL）
# ═════════════════════════════════════════════════════════════
def _load_whitelist(as_of: str, *, whitelist_path: Path | None = None) -> dict[str, Any]:
    path = Path(whitelist_path) if whitelist_path is not None else _WHITELIST_PATH
    if not path.is_file():
        return {"entries": [], "effective": [], "expired": [], "path": str(path)}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AssertionConfigError(f"白名单 JSON 解析失败：{path}（{exc}）") from None
    if not isinstance(payload, dict) or payload.get("schema_version") != _WHITELIST_SCHEMA_VERSION:
        raise AssertionConfigError(
            f"白名单 schema_version 须为 {_WHITELIST_SCHEMA_VERSION!r}：{path}"
        )
    entries = payload.get("entries")
    if not isinstance(entries, list):
        raise AssertionConfigError(f"白名单 entries 须为 list：{path}")
    as_of_iso = _ymd_to_iso(as_of)
    effective: list[dict[str, str]] = []
    expired: list[dict[str, str]] = []
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise AssertionConfigError(f"白名单 entries[{idx}] 非对象")
        four: dict[str, str] = {}
        for key in ("file", "rule", "reason", "review_by"):
            val = entry.get(key)
            if not isinstance(val, str) or not val.strip():
                raise AssertionConfigError(
                    f"白名单 entries[{idx}] 四元组缺/空字段 {key!r}（须 file/rule/reason/review_by）"
                )
            four[key] = val.strip()
        if four["rule"] not in ALL_IDS:
            raise AssertionConfigError(
                f"白名单 entries[{idx}].rule={four['rule']!r} 不在已知 id 集合"
            )
        if len(four["review_by"]) != 10:
            raise AssertionConfigError(
                f"白名单 entries[{idx}].review_by 须为 YYYY-MM-DD，得 {four['review_by']!r}"
            )
        try:
            date.fromisoformat(four["review_by"])
        except ValueError:
            raise AssertionConfigError(
                f"白名单 entries[{idx}].review_by 非法日期 {four['review_by']!r}"
            ) from None
        if four["review_by"] < as_of_iso:
            expired.append(four)
        else:
            effective.append(four)
    return {
        "entries": entries,
        "effective": effective,
        "expired": expired,
        "path": str(path),
    }


def _pattern_matches(pattern: str, code: str, rel_file: str) -> bool:
    if pattern in (code, rel_file):
        return True
    if fnmatch.fnmatchcase(code, pattern) or fnmatch.fnmatchcase(rel_file, pattern):
        return True
    partition = rel_file.split("/", 1)[0] if "/" in rel_file else rel_file
    return pattern == partition


def _hit_whitelisted(hit: dict[str, Any], rule_id: str, effective: list[dict[str, str]]) -> bool:
    for entry in effective:
        if entry["rule"] != rule_id:
            continue
        if _pattern_matches(entry["file"], str(hit.get("code", "")), str(hit.get("file", ""))):
            return True
    return False


# ═════════════════════════════════════════════════════════════
# 3 类 15m 告警检测
# ═════════════════════════════════════════════════════════════
def _new_15m_stats() -> dict[str, Any]:
    return {
        "n_rows": 0,
        "n_files": 0,
        "n_partitions": 0,
        "dup_rows": 0,
        "dup_hits": [],
        "quiet_rows": 0,
        "quiet_hits": [],
        "mono_violations": 0,
        "mono_hits": [],
        "truncated": False,
    }


def _collect_hit(
    stats: dict[str, Any], list_key: str, hit: dict[str, Any], *, collect_all: bool
) -> None:
    hits = stats[list_key]
    if collect_all:
        if len(hits) < 200000:
            hits.append(hit)
        else:
            stats["truncated"] = True
    elif len(hits) < 3:
        hits.append(hit)


def scan_15m_alerts(
    data_root: Path,
    *,
    collect_all_hits: bool = False,
) -> dict[str, Any]:
    """只读流式扫描 15m 全部分区，返回 3 类告警原始统计（不读白名单）。"""
    base = _15m_dir(data_root)
    stats = _new_15m_stats()
    if not base.is_dir():
        stats["missing"] = True
        return stats
    parts = sorted(p for p in base.iterdir() if p.is_dir())
    stats["n_partitions"] = len(parts)
    prev_max_day: dict[str, str] = {}
    for part in parts:
        files = sorted(part.glob("*.parquet"))
        if not files:
            continue
        for path in files:
            rel = f"{part.name}/{path.name}"
            stats["n_files"] += 1
            t = pq.read_table(path, columns=["code", "day", "volume"])
            n = t.num_rows
            stats["n_rows"] += n
            if n == 0:
                continue
            code_s = pc.cast(t.column("code"), pa.string())
            day_s = pc.cast(t.column("day"), pa.string())
            vol = pc.cast(t.column("volume"), pa.float64())
            # ── dup：重复主键（code+day）──
            key = pc.binary_join_element_wise(code_s, day_s, "|")
            uniq = pc.count_distinct(key).as_py() or 0
            dup = n - int(uniq)
            if dup > 0:
                stats["dup_rows"] += dup
                gt = (
                    pa.table({"code": code_s, "day": day_s})
                    .group_by(["code", "day"])
                    .aggregate([("day", "count")])
                )
                cmask = pc.greater(gt.column("day_count"), 1)
                for r in gt.filter(cmask).to_pylist():
                    extra = int(r["day_count"]) - 1
                    _collect_hit(
                        stats,
                        "dup_hits",
                        {"code": r["code"], "day": r["day"], "file": rel, "count": extra},
                        collect_all=collect_all_hits,
                    )
            # ── quiet：零成交量 K 线（15m 等价语义）──
            valid = pc.is_valid(vol)
            zmask = pc.and_(valid, pc.equal(vol, 0.0))
            zc = int(pc.sum(pc.cast(zmask, pa.int64())).as_py() or 0)
            if zc > 0:
                stats["quiet_rows"] += zc
                zt = pa.table({"code": code_s, "day": day_s}).filter(pa.array(zmask))
                for r in zt.slice(0, 3 if not collect_all_hits else zc).to_pylist():
                    _collect_hit(
                        stats,
                        "quiet_hits",
                        {"code": r["code"], "day": r["day"], "file": rel, "count": 1},
                        collect_all=collect_all_hits,
                    )
            # ── monotonic：同 code 时间戳非严格递增（保持文件原始顺序；含跨文件/跨分区）──
            # (code, 原始行号) 排序保留同 code 内文件顺序，再比较相邻 day 是否 <= 前值
            idx_col = pa.array(np.arange(n, dtype=np.int64))
            t2 = pa.table({"code": code_s, "day": day_s, "idx": idx_col}).sort_by(
                [("code", "ascending"), ("idx", "ascending")]
            )
            sc = np.asarray(t2.column("code").to_pylist(), dtype=object)
            sd = np.asarray(t2.column("day").to_pylist(), dtype=object)
            if len(sd) > 1:
                same = sc[1:] == sc[:-1]
                le = sd[1:] <= sd[:-1]
                bad_idx = np.nonzero(same & le)[0]
                if len(bad_idx):
                    stats["mono_violations"] += len(bad_idx)
                    for i in bad_idx[: 3 if not collect_all_hits else len(bad_idx)]:
                        _collect_hit(
                            stats,
                            "mono_hits",
                            {
                                "code": str(sc[i + 1]),
                                "day": str(sd[i + 1]),
                                "prev_day": str(sd[i]),
                                "file": rel,
                                "count": 1,
                            },
                            collect_all=collect_all_hits,
                        )
            grp = (
                pa.table({"code": code_s, "day": day_s})
                .group_by("code")
                .aggregate([("day", "min"), ("day", "max")])
                .to_pylist()
            )
            for r in grp:
                code = str(r["code"])
                dmin = str(r["day_min"])
                dmax = str(r["day_max"])
                prev = prev_max_day.get(code)
                if prev is not None and dmin <= prev:
                    stats["mono_violations"] += 1
                    _collect_hit(
                        stats,
                        "mono_hits",
                        {
                            "code": code,
                            "day": dmin,
                            "prev_day": prev,
                            "file": rel,
                            "count": 1,
                        },
                        collect_all=collect_all_hits,
                    )
                if prev is None or dmax > prev:
                    prev_max_day[code] = dmax
    return stats


def _alert_result(
    alert_id: str,
    stats: dict[str, Any],
    *,
    effective_whitelist: list[dict[str, str]],
    collect_all: bool,
) -> dict[str, Any]:
    n_rows = stats["n_rows"]
    if alert_id == "alert_dup":
        triggered_raw = n_rows > 0 and stats["dup_rows"] * 1000 > n_rows * _DUP_THRESHOLD_PER_MILLE
        hits_list = stats["dup_hits"] if triggered_raw else []
        n_hits = stats["dup_rows"] if triggered_raw else 0
        samples = [{"code": h["code"], "day": h["day"], "extra": h["count"]} for h in hits_list[:3]]
        extra_evidence = {
            "dup_rows": stats["dup_rows"],
            "dup_ratio": (stats["dup_rows"] / n_rows) if n_rows else 0.0,
            "threshold_per_mille": _DUP_THRESHOLD_PER_MILLE,
        }
    elif alert_id == "alert_quiet":
        n_hits = stats["quiet_rows"]
        hits_list = stats["quiet_hits"]
        samples = [{"code": h["code"], "day": h["day"]} for h in hits_list[:3]]
        extra_evidence = {"quiet_rows": stats["quiet_rows"]}
    else:
        n_hits = stats["mono_violations"]
        hits_list = stats["mono_hits"]
        samples = [
            {"code": h["code"], "day": h["day"], "prev_day": h["prev_day"]} for h in hits_list[:3]
        ]
        extra_evidence = {"mono_violations": stats["mono_violations"]}
    n_whitelisted = 0
    if n_hits and collect_all and effective_whitelist:
        for hit in hits_list:
            if _hit_whitelisted(hit, alert_id, effective_whitelist):
                n_whitelisted += int(hit.get("count", 1))
    elif n_hits and effective_whitelist:
        # 非 collect_all 模式：仅样本可判断；无样本可覆盖视为未豁免（保守 fail-closed）
        for hit in hits_list:
            if _hit_whitelisted(hit, alert_id, effective_whitelist):
                n_whitelisted += int(hit.get("count", 1))
    n_unwhitelisted = max(0, n_hits - n_whitelisted)
    evidence = {
        "n_rows": n_rows,
        "n_files": stats["n_files"],
        "n_partitions": stats["n_partitions"],
        "n_hits": n_hits,
        "n_whitelisted": n_whitelisted,
        "n_unwhitelisted": n_unwhitelisted,
        "samples": samples[:3],
        "semantics": _ALERT_SEMANTICS[alert_id],
        "truncated": bool(stats["truncated"]),
        **extra_evidence,
    }
    if stats.get("missing"):
        return _result(alert_id, UNKNOWN, evidence, "缺 15m 分区目录")
    if n_unwhitelisted > 0:
        return _result(
            alert_id,
            FAIL,
            evidence,
            f"未豁免命中 {n_unwhitelisted}（共 {n_hits}，白名单 {n_whitelisted}）",
        )
    if n_hits > 0:
        return _result(alert_id, PASS, evidence, f"命中 {n_hits} 全部被生效白名单豁免")
    return _result(alert_id, PASS, evidence, "0 命中")


# ═════════════════════════════════════════════════════════════
# --self-test（仅合成注入，只写系统临时目录）
# ═════════════════════════════════════════════════════════════
def _write_15m_table(root: Path, part: str, rows: list[dict[str, Any]]) -> None:
    d = root / "sina_15m" / "parquet" / "daily" / part
    d.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pylist(
        [
            {
                "code": r["code"],
                "day": r["day"],
                "open": 10.0,
                "high": 10.1,
                "low": 9.9,
                "close": 10.0,
                "volume": r["volume"],
                "date": part.replace("date=", ""),
                "slot": r["day"][-8:-3],
            }
            for r in rows
        ]
    )
    pq.write_table(table, d / "data.parquet")


def _selftest_clean_rows() -> list[dict[str, Any]]:
    rows = []
    for code in ("000001.SZ", "000002.SZ"):
        for slot in ("09:45:00", "10:00:00", "10:15:00"):
            rows.append({"code": code, "day": f"2024-01-02 {slot}", "volume": 100.0})
    return rows


def run_self_test() -> dict[str, Any]:
    cases: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="btf_data_assertions_selftest_") as td:
        root = Path(td)
        clean = _selftest_clean_rows()

        def _run_case(name: str, rows: list[dict[str, Any]], expect: dict[str, bool]) -> None:
            case_root = root / name
            _write_15m_table(case_root, "date=2024-01-02", rows)
            stats = scan_15m_alerts(case_root, collect_all_hits=True)
            results = {
                aid: _alert_result(aid, stats, effective_whitelist=[], collect_all=True)
                for aid in ALERT_IDS
            }
            fired = {aid: results[aid]["status"] == FAIL for aid in ALERT_IDS}
            ok = all(fired[aid] == exp for aid, exp in expect.items())
            cases.append(
                {
                    "case": name,
                    "status": PASS if ok else FAIL,
                    "fired": fired,
                    "expect": expect,
                }
            )

        _run_case(
            "clean_sample_no_alert",
            clean,
            {"alert_dup": False, "alert_quiet": False, "alert_monotonic": False},
        )
        dup_rows = [*clean, {"code": "000001.SZ", "day": "2024-01-02 09:45:00", "volume": 100.0}]
        # 注：重复主键 = 同 code+day 相等 ⇒ 按「非严格递增」字面同时命中 monotonic（回退/相等均违规）
        _run_case(
            "dup_positive",
            dup_rows,
            {"alert_dup": True, "alert_quiet": False, "alert_monotonic": True},
        )
        quiet_rows = [*clean, {"code": "000003.SZ", "day": "2024-01-02 09:45:00", "volume": 0.0}]
        _run_case(
            "quiet_positive",
            quiet_rows,
            {"alert_dup": False, "alert_quiet": True, "alert_monotonic": False},
        )
        mono_rows = [
            {"code": "000001.SZ", "day": "2024-01-02 09:45:00", "volume": 100.0},
            {"code": "000001.SZ", "day": "2024-01-02 10:15:00", "volume": 100.0},
            {"code": "000001.SZ", "day": "2024-01-02 10:00:00", "volume": 100.0},
        ]
        _run_case(
            "monotonic_positive",
            mono_rows,
            {"alert_dup": False, "alert_quiet": False, "alert_monotonic": True},
        )
        # 白名单过期 FAIL（不豁免）
        case_root = root / "whitelist_expired"
        _write_15m_table(case_root, "date=2024-01-02", quiet_rows)
        wl_path = root / "whitelist_expired.json"
        wl_path.write_text(
            json.dumps(
                {
                    "schema_version": _WHITELIST_SCHEMA_VERSION,
                    "entries": [
                        {
                            "file": "000003.SZ",
                            "rule": "alert_quiet",
                            "reason": "合成注入白名单（过期样例）",
                            "review_by": "2024-01-01",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        wl = _load_whitelist("20240102", whitelist_path=wl_path)
        stats = scan_15m_alerts(case_root, collect_all_hits=True)
        expired_fail = bool(wl["expired"])
        result_quiet = _alert_result(
            "alert_quiet", stats, effective_whitelist=wl["effective"], collect_all=True
        )
        ok = expired_fail and result_quiet["status"] == FAIL
        cases.append(
            {
                "case": "whitelist_expired_fail",
                "status": PASS if ok else FAIL,
                "expired": expired_fail,
                "alert_quiet_status": result_quiet["status"],
            }
        )
    n_pass = sum(1 for c in cases if c["status"] == PASS)
    n_fail = len(cases) - n_pass
    return {
        "schema_version": "data_assertions.selftest.v1",
        "n_cases": len(cases),
        "n_pass": n_pass,
        "n_fail": n_fail,
        "cases": cases,
        "notes": [_ALERT_SEMANTICS[k] for k in ALERT_IDS],
    }


def run_self_test_19() -> dict[str, Any]:
    """#19 stock_basic 退市一致性合成注入自检（正/负向；只写系统临时目录）。"""
    cases: list[dict[str, Any]] = []

    def _mk_market(td: Path, name: str, rows: list[dict[str, Any]]) -> Path:
        market = td / name / "market_data"
        (market / "metadata").mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.Table.from_pylist(rows), market / "metadata" / "stock_basic.parquet")
        return market

    def _mk_exc(td: Path, name: str, entries: list[dict[str, Any]]) -> Path:
        path = td / f"{name}.json"
        path.write_text(
            json.dumps(
                {"schema_version": _EXCEPTIONS_SCHEMA_VERSION, "entries": entries},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return path

    def _rec(name: str, res: dict[str, Any], expect: str, brief: dict[str, Any]) -> None:
        cases.append(
            {
                "case": name,
                "status": PASS if res["status"] == expect else FAIL,
                "expect": expect,
                "got": res["status"],
                "brief": brief,
            }
        )

    clean_rows = [
        {"ts_code": "000001.SZ", "list_status": "L", "delist_date": None},
        {"ts_code": "600001.SH", "list_status": "D", "delist_date": "20240102"},
    ]
    mismatch_rows = [
        *clean_rows,
        {"ts_code": "688496.SH", "list_status": "L", "delist_date": "20261211"},
    ]
    with tempfile.TemporaryDirectory(prefix="btf_data_assertions_st19_") as td:
        root = Path(td)
        as_of = "20261219"
        no_exc = root / "no_exceptions.json"

        res = check_19(_mk_market(root, "clean", clean_rows), as_of, exceptions_path=no_exc)
        _rec(
            "st19_clean_pass", res, PASS, {"n_unregistered": res["evidence"].get("n_unregistered")}
        )

        res = check_19(_mk_market(root, "mismatch", mismatch_rows), as_of, exceptions_path=no_exc)
        _rec(
            "st19_injected_mismatch_fail",
            res,
            FAIL,
            {"n_unregistered": res["evidence"].get("n_unregistered")},
        )

        exc_ok = _mk_exc(
            root,
            "exc_ok",
            [
                {
                    "id": "NF5-688496-20261219",
                    "table": "stock_basic",
                    "rule": "#19",
                    "ts_code": "688496.SH",
                    "reason": "自检合成注入（有效）",
                    "review_by": "20270331",
                }
            ],
        )
        res = check_19(
            _mk_market(root, "mismatch_exc", mismatch_rows), as_of, exceptions_path=exc_ok
        )
        _rec(
            "st19_registered_exception_pass",
            res,
            PASS,
            {"n_allowed": res["evidence"].get("n_allowed")},
        )

        exc_expired = _mk_exc(
            root,
            "exc_expired",
            [
                {
                    "id": "NF5-688496-20261219",
                    "table": "stock_basic",
                    "rule": "#19",
                    "ts_code": "688496.SH",
                    "reason": "自检合成注入（过期）",
                    "review_by": "20260101",
                }
            ],
        )
        res = check_19(
            _mk_market(root, "mismatch_exp", mismatch_rows), as_of, exceptions_path=exc_expired
        )
        _rec(
            "st19_expired_exception_fail",
            res,
            FAIL,
            {"expired_exceptions": res["evidence"].get("expired_exceptions")},
        )

        d_missing_rows = [
            {"ts_code": "000001.SZ", "list_status": "L", "delist_date": None},
            {"ts_code": "600002.SH", "list_status": "D", "delist_date": None},
        ]
        res = check_19(_mk_market(root, "d_missing", d_missing_rows), as_of, exceptions_path=no_exc)
        _rec(
            "st19_d_missing_delist_fail",
            res,
            FAIL,
            {"n_unregistered": res["evidence"].get("n_unregistered")},
        )
    n_pass = sum(1 for c in cases if c["status"] == PASS)
    n_fail = len(cases) - n_pass
    return {
        "schema_version": "data_assertions.selftest.v1",
        "n_cases": len(cases),
        "n_pass": n_pass,
        "n_fail": n_fail,
        "cases": cases,
        "notes": ["#19 例外登记过期不豁免（review_by < as_of → FAIL）；未使用例外不 FAIL"],
    }


# ═════════════════════════════════════════════════════════════
# #1 PIT ST 历史口径 + 退市窗口数据面（仅 --run）
# ═════════════════════════════════════════════════════════════
def check_1(run_dir: Path | None, market_dir: Path) -> dict[str, Any]:
    """#1：run 质检报告的 ST 口径 + stock_basic/namechange 数据面（PIT ST 历史无源即 FAIL）。"""
    if run_dir is None:
        return _result("1", UNKNOWN, {"run": False}, "no --run")
    evidence: dict[str, Any] = {
        "st_source": None,
        "st_pairs_count": None,
        "namechange_st_rows": None,
        "stock_basic_columns": None,
    }
    dq_path = Path(run_dir) / "data_quality_report.json"
    try:
        dq = json.loads(dq_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return _result("1", FAIL, evidence, f"data_quality_report.json 缺失/不可解析：{exc}")
    if not isinstance(dq, dict):
        return _result("1", FAIL, evidence, "data_quality_report.json 顶层非对象")
    st_source = dq.get("st_source")
    st_pairs = dq.get("st_pairs_count")
    evidence["st_source"] = st_source
    evidence["st_pairs_count"] = st_pairs
    problems: list[str] = []
    if st_source != "namechange":
        problems.append(f"st_source={st_source!r} 非 'namechange'（PIT ST 历史口径缺失）")
    if isinstance(st_pairs, bool) or not isinstance(st_pairs, int) or st_pairs < 0:
        problems.append(f"st_pairs_count 须为非 bool int ≥0，得 {st_pairs!r}")
    if problems:
        return _result("1", FAIL, evidence, "；".join(problems))
    sb_path = market_dir / "metadata" / "stock_basic.parquet"
    if not sb_path.is_file():
        return _result("1", UNKNOWN, evidence, "缺 metadata/stock_basic.parquet")
    try:
        sb_cols = list(pq.ParquetFile(sb_path).schema_arrow.names)
    except Exception as exc_read:
        return _result("1", UNKNOWN, evidence, f"stock_basic.parquet 不可读：{exc_read}")
    evidence["stock_basic_columns"] = sb_cols
    need_sb = ("ts_code", "list_date", "delist_date", "list_status")
    miss_sb = [c for c in need_sb if c not in sb_cols]
    if miss_sb:
        return _result("1", UNKNOWN, evidence, f"stock_basic 缺列 {miss_sb}")
    nc_dir = market_dir / "namechange"
    nc_files = sorted(p for p in nc_dir.glob("*.parquet") if p.is_file()) if nc_dir.is_dir() else []
    if not nc_files:
        return _result("1", UNKNOWN, evidence, "缺 namechange 年分区 parquet")
    need_nc = ("ts_code", "name", "start_date", "end_date")
    st_rows = 0
    for path in nc_files:
        try:
            schema_names = pq.ParquetFile(path).schema_arrow.names
        except Exception as exc_read:
            return _result("1", UNKNOWN, evidence, f"namechange 不可读（{path.name}）：{exc_read}")
        miss_nc = [c for c in need_nc if c not in schema_names]
        if miss_nc:
            return _result("1", UNKNOWN, evidence, f"namechange 缺列 {miss_nc}（{path.name}）")
        try:
            names = pq.read_table(path, columns=["name"]).column("name").to_pylist()
        except Exception as exc_read:
            return _result(
                "1", UNKNOWN, evidence, f"namechange name 列读取失败（{path.name}）：{exc_read}"
            )
        st_rows += sum(1 for name in names if name is not None and "ST" in str(name))
    evidence["namechange_st_rows"] = st_rows
    if st_rows < 1:
        return _result("1", FAIL, evidence, "PIT ST 历史无源：namechange name 列无含 ST 行")
    return _result(
        "1",
        PASS,
        evidence,
        f"st_source=namechange；namechange 含 ST 行 {st_rows}；stock_basic 四列齐备",
    )


# ═════════════════════════════════════════════════════════════
# #3 数据层复权字段命名守卫（非 run）
# ═════════════════════════════════════════════════════════════
_PRICE_TABLES = ("daily", "fund_daily", "index_daily")
_PRICE_NOMINAL_COLUMNS = (
    "ts_code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
)
_FACTOR_TABLES = ("adj_factor", "fund_adj")
_FACTOR_COLUMNS = ("ts_code", "trade_date", "adj_factor")
_ADJ_FORBIDDEN_TOKENS = ("qfq", "hfq", "fwd", "bwd", "复权")


def _latest_year_parquet(directory: Path) -> Path | None:
    """取目录下最新年 parquet（优先纯数字年份 stem；无则字典序末位）。"""
    if not directory.is_dir():
        return None
    files = [p for p in directory.glob("*.parquet") if p.is_file()]
    if not files:
        return None
    numeric = [p for p in files if p.stem.isdigit()]
    pool = numeric or files
    return max(pool, key=lambda p: (int(p.stem) if p.stem.isdigit() else -1, p.name))


def _is_forbidden_adjusted_column(name: str) -> bool:
    low = str(name).lower()
    if any(token in low for token in _ADJ_FORBIDDEN_TOKENS):
        return True
    return low.startswith("adj_") or low.startswith("adjusted_")


def check_3(market_dir: Path) -> dict[str, Any]:
    """#3：价格表禁调整后/前复权列（只看 schema）；因子表承载复权。"""
    tables_checked: list[str] = []
    forbidden_hits: list[dict[str, str]] = []
    factor_tables: list[str] = []
    missing: list[str] = []
    for table in _PRICE_TABLES:
        path = _latest_year_parquet(market_dir / table)
        if path is None:
            missing.append(f"{table}:缺表/无年 parquet")
            continue
        try:
            cols = list(pq.ParquetFile(path).schema_arrow.names)
        except Exception as exc_read:
            missing.append(f"{table}:不可读（{type(exc_read).__name__}）")
            continue
        miss = [c for c in _PRICE_NOMINAL_COLUMNS if c not in cols]
        if miss:
            missing.append(f"{table}:缺 nominal 列 {miss}")
            continue
        tables_checked.append(table)
        for col in cols:
            if _is_forbidden_adjusted_column(col):
                forbidden_hits.append({"table": table, "column": col})
    for table in _FACTOR_TABLES:
        path = _latest_year_parquet(market_dir / table)
        if path is None:
            missing.append(f"{table}:缺表/无年 parquet")
            continue
        try:
            cols = list(pq.ParquetFile(path).schema_arrow.names)
        except Exception as exc_read:
            missing.append(f"{table}:不可读（{type(exc_read).__name__}）")
            continue
        miss = [c for c in _FACTOR_COLUMNS if c not in cols]
        if miss:
            missing.append(f"{table}:缺列 {miss}")
            continue
        factor_tables.append(table)
    evidence = {
        "tables_checked": tables_checked,
        "forbidden_hits": forbidden_hits,
        "factor_tables": factor_tables,
    }
    if forbidden_hits:
        detail = "；".join(f"{h['table']}.{h['column']}" for h in forbidden_hits[:5])
        return _result("3", FAIL, evidence, f"禁止落库调整后/前复权价格列：{detail}")
    if missing:
        return _result("3", UNKNOWN, evidence, "缺表/缺列：" + "；".join(missing))
    return _result(
        "3",
        PASS,
        evidence,
        f"3 价格表 nominal 列齐备且无复权命名；因子表 {factor_tables} 承载复权",
    )


# ═════════════════════════════════════════════════════════════
# #4 研究代码 report_date 静态守卫（仅 --run；仿 #5）
# ═════════════════════════════════════════════════════════════
def _scan_report_date(path: Path) -> tuple[list[dict[str, Any]], str | None]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(text, filename=str(path))
    except SyntaxError as exc:
        return [], f"SyntaxError: {exc}"
    except OSError as exc:
        return [], f"OSError: {exc}"
    lines = text.splitlines()
    hits: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()

    def _add(node: ast.AST, kind: str) -> None:
        lineno = int(getattr(node, "lineno", 0) or 0)
        key = (lineno, kind)
        if key in seen:
            return
        seen.add(key)
        snippet = lines[lineno - 1].strip()[:120] if 0 < lineno <= len(lines) else ""
        hits.append({"file": path.name, "line": lineno, "kind": kind, "snippet": snippet})

    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "report_date":
            _add(node, "name")
        elif isinstance(node, ast.Attribute) and node.attr == "report_date":
            _add(node, "attribute")
        elif isinstance(node, ast.keyword) and node.arg == "report_date":
            _add(node, "keyword")
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value.lower() == "report_date"
        ):
            _add(node, "constant")
    return hits, None


def check_4(run_dir: Path | None, manifest: dict[str, Any] | None) -> dict[str, Any]:
    """#4：研究代码 AST 静态扫描，禁止 report_date（财报联表须按 ann_date）。"""
    if run_dir is None or manifest is None:
        return _result("4", UNKNOWN, {"run": False}, "no --run")
    cfg = manifest.get("config_effective") or {}
    run_cfg = cfg.get("run") or {}
    raw_paths = run_cfg.get("strategy_paths") or []
    roots: list[Path] = [Path(str(item)) for item in raw_paths]
    builtin_template = _BTF_ROOT / "tests" / "fixtures"
    if builtin_template.is_dir():
        roots.append(builtin_template)
    files: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        if root.is_file():
            cand = [root]
        elif root.is_dir():
            cand = sorted(root.rglob("*.py"))
        else:
            continue
        for p in cand:
            key = str(p.resolve())
            if key not in seen:
                seen.add(key)
                files.append(p)
    hits: list[dict[str, Any]] = []
    parse_errors: list[str] = []
    for path in files:
        got, err = _scan_report_date(path)
        if err is not None:
            parse_errors.append(f"{path.name}: {err}")
        hits.extend(got)
    hits.sort(key=lambda h: (h["file"], h["line"], h["kind"]))
    evidence = {
        "files_scanned": len(files),
        "parse_errors": parse_errors[:3],
        "n_hits": len(hits),
        "samples": hits[:3],
    }
    if not files:
        return _result("4", UNKNOWN, evidence, "无可扫描策略源（strategy_paths 为空/不存在）")
    if hits:
        return _result(
            "4", FAIL, evidence, f"财报联表须按 ann_date，禁止 report_date（命中 {len(hits)} 处）"
        )
    return _result("4", PASS, evidence, f"{len(files)} 个研究源文件 AST 扫描：无 report_date")


# ═════════════════════════════════════════════════════════════
# #8 可交易池/限价质检披露（仅 --run）
# ═════════════════════════════════════════════════════════════
def check_8(run_dir: Path | None) -> dict[str, Any]:
    """#8：data_quality_report 的 ok/rules(CC-1/2/3/5)/CC-5-NP/停牌/条款披露。"""
    if run_dir is None:
        return _result("8", UNKNOWN, {"run": False}, "no --run")
    evidence: dict[str, Any] = {
        "ok": None,
        "rules_checked": [],
        "cc5_np_findings": 0,
        "full_day_suspensions": None,
        "clauses_present": [],
    }
    dq_path = Path(run_dir) / "data_quality_report.json"
    try:
        dq = json.loads(dq_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return _result("8", FAIL, evidence, f"data_quality_report.json 缺失/不可解析：{exc}")
    if not isinstance(dq, dict):
        return _result("8", FAIL, evidence, "data_quality_report.json 顶层非对象")
    problems: list[str] = []
    ok = dq.get("ok")
    evidence["ok"] = ok
    if ok is not True:
        problems.append(f"ok={ok!r} 非 true")
    rules = dq.get("rules")
    rules_by_name: dict[str, dict[str, Any]] = {}
    if isinstance(rules, list):
        for item in rules:
            if isinstance(item, dict) and isinstance(item.get("rule"), str):
                rules_by_name.setdefault(item["rule"], item)
    else:
        problems.append("rules 非 list")
    required_rules = ("CC-1", "CC-2", "CC-3", "CC-5")
    checked: list[str] = []
    cc5_np = 0
    for name in required_rules:
        entry = rules_by_name.get(name)
        if entry is None:
            problems.append(f"缺 {name}")
            continue
        if entry.get("ok") is not True:
            problems.append(f"{name} ok={entry.get('ok')!r} 非 true")
        checked.append(name)
        if name == "CC-5":
            findings = entry.get("findings")
            if findings is None:
                findings = []
            if not isinstance(findings, list):
                problems.append("CC-5 findings 非 list")
            else:
                for finding in findings:
                    rule_tag = finding.get("rule") if isinstance(finding, dict) else None
                    if rule_tag == "CC-5-NP":
                        cc5_np += 1
                    else:
                        problems.append(f"CC-5 含阻断 finding（rule={rule_tag!r}）")
    evidence["rules_checked"] = checked
    evidence["cc5_np_findings"] = cc5_np
    extra = dq.get("extra")
    if not isinstance(extra, dict):
        problems.append("extra 缺失/非 dict")
    else:
        fds = extra.get("full_day_suspensions")
        if isinstance(fds, bool) or not isinstance(fds, int) or fds < 0:
            problems.append(f"extra.full_day_suspensions 非法：{fds!r}")
        else:
            evidence["full_day_suspensions"] = fds
        clauses = extra.get("clauses")
        if not isinstance(clauses, dict):
            problems.append("extra.clauses 缺失/非 dict")
        else:
            required_clauses = (
                "missing_prev_row",
                "ipo_anchor",
                "bse_segment",
                "neeq_period",
                "delisting_period",
            )
            present = [key for key in required_clauses if key in clauses]
            evidence["clauses_present"] = present
            missing_clauses = [key for key in required_clauses if key not in clauses]
            if missing_clauses:
                problems.append(f"extra.clauses 缺键 {missing_clauses}")
    if problems:
        return _result("8", FAIL, evidence, "；".join(problems))
    return _result(
        "8",
        PASS,
        evidence,
        (
            f"质检披露齐备：ok=true；规则 {checked} 均 ok；CC-5-NP {cc5_np} 条；"
            f"full_day_suspensions={evidence['full_day_suspensions']}；条款 5/5"
        ),
    )


# ═════════════════════════════════════════════════════════════
# #17 run 级 data_version + 表级指纹强制断言（仅 --run）
# ═════════════════════════════════════════════════════════════
def check_17(run_dir: Path | None, manifest: dict[str, Any] | None = None) -> dict[str, Any]:
    """#17：manifest.data_version 与 tables_detail 表级指纹强制齐备。"""
    if run_dir is None:
        return _result("17", UNKNOWN, {"run": False}, "no --run")
    evidence: dict[str, Any] = {
        "anchor_date": None,
        "content_hash": None,
        "n_tables": 0,
        "tables": [],
    }
    if manifest is None:
        manifest_path = Path(run_dir) / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return _result("17", FAIL, evidence, f"manifest.json 缺失/不可解析：{exc}")
    if not isinstance(manifest, dict):
        return _result("17", FAIL, evidence, "manifest.json 顶层非对象")
    data_version = manifest.get("data_version")
    if not isinstance(data_version, dict):
        return _result("17", FAIL, evidence, "manifest 缺 data_version（或非 dict）")
    anchor = data_version.get("anchor_date")
    content_hash = data_version.get("content_hash")
    tables = data_version.get("tables")
    tables_detail = data_version.get("tables_detail")
    evidence["anchor_date"] = anchor
    evidence["content_hash"] = content_hash
    problems: list[str] = []
    if not (isinstance(anchor, str) and len(anchor) == 8 and anchor.isdigit()):
        problems.append(f"anchor_date 须为 8 位数字串，得 {anchor!r}")
    if not (
        isinstance(content_hash, str)
        and content_hash.startswith("sha256:")
        and len(content_hash) > len("sha256:")
        and all(ch in "0123456789abcdefABCDEF" for ch in content_hash[len("sha256:") :])
    ):
        problems.append(f"content_hash 须为 sha256:<hex>，得 {content_hash!r}")
    tables_list: list[str] = []
    if (
        isinstance(tables, list)
        and len(tables) > 0
        and all(isinstance(item, str) and item for item in tables)
    ):
        tables_list = list(tables)
    else:
        problems.append(f"tables 须为非空 str 列表，得 {tables!r}")
    evidence["n_tables"] = len(tables_list)
    evidence["tables"] = tables_list[:5]
    if not isinstance(tables_detail, dict):
        problems.append("tables_detail 缺失/非 dict")
        tables_detail = {}
    for key in tables_list:
        entry = tables_detail.get(key)
        if not isinstance(entry, dict):
            problems.append(f"tables_detail 缺 {key}")
            continue
        if entry.get("table") != key:
            problems.append(f"{key}: table={entry.get('table')!r} 与 key 不一致")
        row_count = entry.get("row_count")
        if isinstance(row_count, bool) or not isinstance(row_count, int) or row_count <= 0:
            problems.append(f"{key}: row_count 须为非 bool int >0，得 {row_count!r}")
        sample_hash = entry.get("sample_hash")
        if not (
            isinstance(sample_hash, str)
            and len(sample_hash) >= 16
            and all(ch in "0123456789abcdefABCDEF" for ch in sample_hash)
        ):
            problems.append(f"{key}: sample_hash 须为非空 hex 串（len≥16），得 {sample_hash!r}")
        fpv = entry.get("fingerprint_version")
        if isinstance(fpv, bool) or not isinstance(fpv, int) or fpv < 2:
            problems.append(f"{key}: fingerprint_version 须为非 bool int ≥2，得 {fpv!r}")
    if problems:
        return _result("17", FAIL, evidence, "；".join(problems[:6]))
    return _result(
        "17",
        PASS,
        evidence,
        f"data_version 齐备：anchor_date={anchor}；{len(tables_list)} 表指纹覆盖完整",
    )


# ═════════════════════════════════════════════════════════════
# 运行编排
# ═════════════════════════════════════════════════════════════
def _parse_only(raw: str | None) -> list[str]:
    if raw is None:
        return list(ALL_IDS)
    tokens = [t.strip() for t in raw.split(",") if t.strip()]
    if not tokens:
        raise AssertionConfigError("--only 为空")
    unknown = [t for t in tokens if t not in ALL_IDS]
    if unknown:
        raise AssertionConfigError(f"--only 含未知 id：{unknown}（合法：{list(ALL_IDS)}）")
    return list(dict.fromkeys(tokens))


def _read_run(run_dir: Path) -> tuple[dict[str, Any], str]:
    if not run_dir.is_dir():
        raise RunArtifactError(f"--run 目录不存在：{run_dir}")
    manifest_path = run_dir / "manifest.json"
    if not manifest_path.is_file():
        raise RunArtifactError(f"run 缺 manifest.json：{run_dir}")
    try:
        text = manifest_path.read_text(encoding="utf-8")
        manifest = json.loads(text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RunArtifactError(f"manifest.json 不可读：{exc}") from None
    if not isinstance(manifest, dict):
        raise RunArtifactError("manifest.json 顶层非对象")
    return manifest, text


def _order_results(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    order = {cid: i for i, cid in enumerate(ALL_IDS)}
    return sorted(results, key=lambda r: order.get(r["id"], len(ALL_IDS)))


def run_checks(
    *,
    data_root: Path,
    as_of: str,
    only: list[str],
    run_dir: Path | None = None,
    manifest: dict[str, Any] | None = None,
    manifest_text: str = "",
    whitelist_path: Path | None = None,
    known_gaps_path: Path | None = None,
) -> dict[str, Any]:
    """执行选定断言 + 告警，组装 data_assertions.v1 载荷（确定性）。"""
    market = _market_dir(data_root)
    wanted = set(only)
    results: list[dict[str, Any]] = []
    alerts_summary: dict[str, Any] = {}
    notes = [_ALERT_SEMANTICS[k] for k in ALERT_IDS]

    if "1" in wanted:
        results.append(check_1(run_dir, market))
    if "3" in wanted:
        results.append(check_3(market))
    if "4" in wanted:
        results.append(check_4(run_dir, manifest))
    if "8" in wanted:
        results.append(check_8(run_dir))
    if "17" in wanted:
        results.append(check_17(run_dir, manifest))
    if "13" in wanted:
        results.append(check_13())
    if "14" in wanted:
        results.append(check_14())
    if "15" in wanted:
        results.append(check_15(market))
    if "16" in wanted:
        results.append(check_16())
    if "18" in wanted:
        results.append(check_18(known_gaps_path=known_gaps_path))
    if "19" in wanted:
        results.append(check_19(market, as_of))
    if "2" in wanted:
        results.append(check_2(market, as_of, run_dir=run_dir))
    if "10" in wanted:
        results.append(check_10(market, as_of))
    if "5" in wanted:
        results.append(check_5(run_dir, manifest))
    if "9" in wanted:
        results.append(check_9(run_dir, manifest, manifest_text=manifest_text))

    selected_alerts = [aid for aid in ALERT_IDS if aid in wanted]
    whitelist_out: list[dict[str, str]] = []
    if selected_alerts:
        wl = _load_whitelist(as_of, whitelist_path=whitelist_path)
        whitelist_out = list(wl["effective"])
        collect_all = bool(wl["effective"])
        stats = scan_15m_alerts(data_root, collect_all_hits=collect_all)
        for aid in selected_alerts:
            res = _alert_result(
                aid, stats, effective_whitelist=wl["effective"], collect_all=collect_all
            )
            results.append(res)
            alerts_summary[aid] = {
                "n_hits": res["evidence"]["n_hits"],
                "n_whitelisted": res["evidence"]["n_whitelisted"],
                "n_unwhitelisted": res["evidence"]["n_unwhitelisted"],
                "triggered": res["evidence"]["n_hits"] > 0,
                "status": res["status"],
                "n_rows": res["evidence"]["n_rows"],
                "n_partitions": res["evidence"]["n_partitions"],
                "n_files": res["evidence"]["n_files"],
            }
        if wl["expired"]:
            results.append(
                {
                    "id": "whitelist",
                    "layer": "L1",
                    "name": "十五分钟告警白名单有效期（过期不豁免）",
                    "status": FAIL,
                    "evidence": {
                        "n_expired": len(wl["expired"]),
                        "expired": wl["expired"][:3],
                        "as_of": as_of,
                    },
                    "reason": f"白名单 {len(wl['expired'])} 条已过期（review_by < as_of），过期不豁免",
                }
            )
        alerts_summary["_meta"] = {
            "n_rows": stats["n_rows"],
            "n_files": stats["n_files"],
            "n_partitions": stats["n_partitions"],
            "missing": bool(stats.get("missing")),
            "truncated": bool(stats.get("truncated")),
        }
    ordered = _order_results(results)
    summary = {
        "n_pass": sum(1 for r in ordered if r["status"] == PASS),
        "n_fail": sum(1 for r in ordered if r["status"] == FAIL),
        "n_unknown": sum(1 for r in ordered if r["status"] == UNKNOWN),
        "n_skip": sum(1 for r in ordered if r["status"] == SKIP),
        "n_total": len(ordered),
    }
    return {
        "schema_version": _SCHEMA_VERSION,
        "as_of": as_of,
        "data_root": str(data_root),
        "results": ordered,
        "alerts": alerts_summary,
        "whitelist": whitelist_out,
        "notes": notes,
        "summary": summary,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="btf 独立数据质量门禁（rc 0 无 FAIL / 1 有 FAIL / 2 用法/配置/IO 错）"
    )
    parser.add_argument(
        "--data-root", help="数据根（默认 工作区根/全量数据 或 MARKET_DATA_DIR.parent）"
    )
    parser.add_argument("--as-of", dest="as_of", help="YYYYMMDD（缺省取只读主库最新开市日）")
    parser.add_argument("--run", help="run 目录（启用 #1/#4/#5/#8/#9/#17；未提供则六项 UNKNOWN）")
    parser.add_argument("--out", help="输出 JSON 路径（确定性；键排序/无墙钟）")
    parser.add_argument("--json", action="store_true", help="stdout 输出完整 JSON")
    parser.add_argument("--only", help="逗号分隔 id 子集，如 13,14,15 或 alert_dup,alert_quiet")
    parser.add_argument("--self-test", action="store_true", help="仅跑合成注入（不触生产数据）")
    return parser


def _dump(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.self_test:
        try:
            payload_alert = run_self_test()
            payload_19 = run_self_test_19()
        except Exception as exc:  # 自检异常按失败处理
            print(f"[error] self-test 异常：{type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        payload = {
            **payload_alert,
            "cases": [*payload_alert["cases"], *payload_19["cases"]],
            "n_cases": payload_alert["n_cases"] + payload_19["n_cases"],
            "n_pass": payload_alert["n_pass"] + payload_19["n_pass"],
            "n_fail": payload_alert["n_fail"] + payload_19["n_fail"],
            "notes": [*payload_alert["notes"], *payload_19["notes"]],
        }
        if args.out:
            try:
                out_path = Path(args.out)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(_dump(payload) + "\n", encoding="utf-8", newline="\n")
            except OSError as exc:
                print(f"[error] 写出失败：{exc}", file=sys.stderr)
                return 2
        if args.json:
            print(_dump(payload))
        else:
            for case in payload_alert["cases"]:
                print(f"[{case['status']}] {case['case']}")
            print(f"self-test: {payload_alert['n_pass']}/{payload_alert['n_cases']} pass")
            for case in payload_19["cases"]:
                print(f"[{case['status']}] {case['case']}")
            print(f"self-test #19: {payload_19['n_pass']}/{payload_19['n_cases']} pass")
        return 0 if payload["n_fail"] == 0 else 1
    try:
        only = _parse_only(args.only)
        data_root = Path(args.data_root) if args.data_root else default_data_root()
        if args.data_root is not None and not data_root.is_dir():
            raise AssertionConfigError(f"--data-root 不存在：{data_root}")
        as_of = _resolve_as_of(data_root, args.as_of)
        run_dir = Path(args.run) if args.run else None
        manifest: dict[str, Any] | None = None
        manifest_text = ""
        if run_dir is not None:
            manifest, manifest_text = _read_run(run_dir)
        payload = run_checks(
            data_root=data_root,
            as_of=as_of,
            only=only,
            run_dir=run_dir,
            manifest=manifest,
            manifest_text=manifest_text,
        )
    except (AssertionConfigError, RunArtifactError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"[error] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    if args.out:
        try:
            out_path = Path(args.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(_dump(payload) + "\n", encoding="utf-8", newline="\n")
        except OSError as exc:
            print(f"[error] 写出失败：{exc}", file=sys.stderr)
            return 2
    if args.json:
        print(_dump(payload))
    else:
        for r in payload["results"]:
            print(f"[{r['status']}] {r['id']} {r['name']} — {r['reason']}")
        s = payload["summary"]
        print(
            f"summary: PASS={s['n_pass']} FAIL={s['n_fail']} UNKNOWN={s['n_unknown']} "
            f"SKIP={s['n_skip']} TOTAL={s['n_total']}"
        )
    return 1 if payload["summary"]["n_fail"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
