# -*- coding: utf-8 -*-
"""
alt/sources.py — 表级取数覆盖（REQ-20261204-01）
================================================
背景（详见 docs/需求过程/20261204-alt两表失败修复/02-审查意见.md）：
  akshare 1.18.95 有两个接口在**源端结构变更**后必失败，且异常发生在
  `limiter.call(fn)` 内部，本项目既有归一化/缺列回退都拿不到数据：

    · stock_ebs_lg（ebs_lg）：legulegu JSON 已删 `peSpreadAverage`，
      akshare 内部硬选 4 列 → 裸 `KeyError`；
      ⚠ REQ-20261210-04 起该表判重键改为 ["date"]：回填历史均线是
      防 `keep="last"` 用 NaN 覆盖的唯一防线；源端键近似改名改为
      抛 SOURCE_INCOMPLETE 停写待裁（不再本地映射）；
    · index_option_100etf_min_qvix（qvix_100etf_min）：vix100.csv 含
      `#NUM!` 非数值单元格 → pandas 3.0.3 把列推断为 str dtype，
      akshare 再 `df.loc[:, "qvix"] = to_numeric(...)` 原地赋值 →
      `TypeError: Invalid value ...`；且该文件自 2026-11-19 起已冻结。

本模块只做**最小取数适配**（不升级 akshare/pandas、不改 site-packages）：
  1. 按 akshare 函数名分派（`get_fetcher`）；未登记的函数一律返回 None，
     由 `alt/backfill.py` 回落 `getattr(ak, ...)`，未登记的表零变化
     （REQ-20261207-02 起扩为 9 张 qvix 分时表，见 `_QVIX_MIN_FILES`；
      REQ-20261208-02 起扩为 9 张 qvix 日频表，见 `_QVIX_DAILY_FUNCS`）；
  2. 覆盖函数返回**与 akshare 同形**的 DataFrame，仍经 `limiter.call`
     执行（限流/异常分类不变），归一化与落盘复用既有路径；
  3. 源端冻结/不完整时抛可读异常（类名即错误前缀，见下）。

⚠ 异常类名直接采用 `SOURCE_FROZEN` / `SOURCE_INCOMPLETE`：
  `AltRateLimiter.call` 把异常压成 `f"{type(e).__name__}: {str(e)[:160]}"`，
  故类名即最终错误文案的前缀，与 `03-路线图.md` 的验收判据逐字对齐。
  二者均非 `_BLOCK_SIGNS`/`_TRANSIENT_SIGNS`，属"立即失败"，不会重试。
"""

import io as _io
import os
from datetime import UTC, datetime, time, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import partial

import pandas as pd
import requests

from alt.config import ALT_HTTP_TIMEOUT, alt_table_dir


class SOURCE_FROZEN(RuntimeError):  # noqa: N801, N818 —— 类名即错误前缀（见文件头）
    """源端文件已确认冻结（如 vix100.csv）：非瞬态、立即失败、禁止写入当日快照。"""


class SOURCE_INCOMPLETE(RuntimeError):  # noqa: N801, N818 —— 类名即错误前缀
    """源端状态无法判定为"已更新"（歧义，如缺 Last-Modified / 日内不完整）：
    保守处理——不写库、只上报，不得猜测。"""


# ============================================================
# 一、覆盖分派
# ============================================================
def get_fetcher(func_name):
    """按 akshare 函数名返回本地覆盖取数函数；未登记返回 None（回落 akshare）。"""
    return _OVERRIDES.get(str(func_name))


# ============================================================
# 二、一次性告警（R1：单次运行内首次命中告警一次）
# ------------------------------------------------------------
# 不引入持久化告警状态（03 补正 3）；跨运行留痕由 spec.KNOWN_ISSUES +
# 04-编码记录.md 承担。drain 后 _pending 清空，_seen 保留到进程结束，
# 故同一进程内重复命中不会重复刷屏。
# ============================================================
_pending_warnings = []
_seen_warnings = set()


def _warn_once(msg):
    if msg in _seen_warnings:
        return
    _seen_warnings.add(msg)
    _pending_warnings.append(msg)


def drain_warnings():
    """取出并清空待上报的一次性告警（由 alt/backfill.run_spec 收集）。"""
    out = list(_pending_warnings)
    _pending_warnings.clear()
    return out


# ============================================================
# 三、ebs_lg（legulegu 股债利差）
# ============================================================
EBS_LG_URL = "https://legulegu.com/api/stockdata/equity-bond-spread"
EBS_LG_PAGE = "https://legulegu.com/stockdata/equity-bond-spread"

# akshare 原实现硬选的 4 列（本地适配必须同形）
_EBS_LG_AVG_EXACT = "peSpreadAverage"
_EBS_LG_REQUIRED = {"date": "日期", "close": "沪深300指数", "peSpread": "股债利差"}


def _find_avg_column(columns):
    """定位"股债利差均线"来源列，返回 (键名, 是否为近似改名)。

    R1 纪律：优先精确键 `peSpreadAverage`；若源端把它**改名**，只接受
    键名语义明确的近似形态（含 average/avg/mean 或 ma 后缀）；
    **禁止按位置回退**（JSON 键无语义顺序，缺中间列按位置映射必然错配）。

    ⚠ REQ-20261210-04 P0-3(b)：近似改名（renamed=True）一律**停写待裁**，
      不得本地映射。改判重键后同日覆盖为 keep="last"，一次语义不同的改名
      会静默改写全部历史均线（5,254 个值）；故由调用方抛 SOURCE_INCOMPLETE。
    """
    if _EBS_LG_AVG_EXACT in columns:
        return _EBS_LG_AVG_EXACT, False
    for c in columns:
        low = str(c).lower()
        if not low.startswith("pespread") or low == "pespread":
            continue
        if any(t in low for t in ("average", "avg", "mean")):
            return c, True
        if low.endswith("ma") or low.endswith("_ma"):
            return c, True
    return None, False


def _load_existing_avg():
    """读现有 ebs_lg 表的历史「股债利差均线」（date→值），供删除分支保留历史。

    ⚠ 改键后的唯一保值防线（REQ-20261210-04 P0-2）：
      `ebs_lg` 判重键已由全列 `"*"` 改为 `["date"]`，跨批同日覆盖由
      `merge_append keep="last"` 决定。源端自 2026-12-04 起已删除
      `peSpreadAverage` → 整批均线列全 NaN；若不回填，新批（同日全 NaN）
      会**静默覆盖**库里 5,254 个历史非空值（行数不变、无报错）。
      故删除分支必须把历史值带回本批数据，只有真正的新日期落 NaN。
      读失败时**报错停写**（宁可失败，不可静默丢历史）。
      **禁止删除/绕过本函数**；也禁止用 drop_empty_rows 代替它
      （后者按价格列/核心指标列判空，不判均线列）。
    """
    path = os.path.join(alt_table_dir("ebs_lg"), "ebs_lg.parquet")
    if not os.path.exists(path):
        return {}
    old = pd.read_parquet(path, columns=["date", "股债利差均线"])
    old = old.dropna(subset=["股债利差均线"])
    return dict(zip(old["date"].astype(str), old["股债利差均线"], strict=True))


def parse_legulegu_ebs(payload, history_avg=None) -> pd.DataFrame:
    """把 legulegu equity-bond-spread 的 JSON 解析为与 akshare 同形 DataFrame。

    列：`日期` / `沪深300指数` / `股债利差` / `股债利差均线`（4 列，顺序同 akshare）。
    缺 `peSpreadAverage`（删除分支）：保留该列；历史日期回填既有值（history_avg，
    None = 从 alt 库读取）、新行置 NaN + 一次性告警；
    近似改名（renamed）：抛 SOURCE_INCOMPLETE 停写待裁（REQ-20261210-04 P0-3b）；
    缺 `close`/`peSpread` 等必需键：抛可读 ValueError（不得裸 KeyError）。
    """
    rows = (payload or {}).get("data") or []
    if not rows:
        raise ValueError("legulegu equity-bond-spread 返回 data 为空（源端可能改版）")
    df = pd.DataFrame(rows)

    missing = [k for k in _EBS_LG_REQUIRED if k not in df.columns]
    if missing:
        raise ValueError(
            f"legulegu 返回缺少必需键 {missing}"
            f"（实际键集: {sorted(str(c) for c in df.columns)[:12]}）"
            "；源端结构变更且无本地适配规则，需人工裁定"
        )

    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.date
    df = df.rename(columns=dict(_EBS_LG_REQUIRED))

    avg_key, renamed = _find_avg_column(df.columns)
    if avg_key is None:
        hist = _load_existing_avg() if history_avg is None else dict(history_avg)
        date_key = df["日期"].map(lambda d: "" if pd.isna(d) else str(d).replace("-", ""))
        df["股债利差均线"] = date_key.map(hist)
        n_new = int(df["股债利差均线"].isna().sum())
        _warn_once(
            "ebs_lg: 源端 JSON 已无 peSpreadAverage（股债利差均线）→ 历史值回填、"
            f"本批 {n_new} 行为新日期置 NaN；见 alt/spec.py KNOWN_ISSUES"
        )
    else:
        if renamed:
            # REQ-20261210-04 P0-3(b)：近似改名 → 停写待裁（fail-closed）。
            # 改判重键后同日覆盖为 keep="last"，一次语义不同的改名会静默
            # 改写全部历史均线（5,254 个值）；本地映射不再是安全的默认。
            raise SOURCE_INCOMPLETE(
                f"ebs_lg: 源端键 {avg_key!r} 疑似改名（非精确 {_EBS_LG_AVG_EXACT!r}）"
                "→ 语义待人工裁定，本批不写库；核对语义后更新 "
                "alt/sources.py::_find_avg_column 再恢复日更"
            )
        df = df.rename(columns={avg_key: "股债利差均线"})

    out = df[["日期", "沪深300指数", "股债利差", "股债利差均线"]].copy()
    out["日期"] = pd.to_datetime(out["日期"], errors="coerce").dt.date
    for col in ("沪深300指数", "股债利差", "股债利差均线"):
        out[col] = pd.to_numeric(out[col], errors="coerce")
    return out


def fetch_stock_ebs_lg() -> pd.DataFrame:
    """复刻 akshare `stock_ebs_lg` 的 legulegu 请求（鉴权方式保持一致）。"""
    from akshare.stock_feature.stock_a_indicator import get_cookie_csrf, get_token_lg

    params = {"token": get_token_lg(), "code": "000300.SH"}
    r = requests.get(
        EBS_LG_URL,
        params=params,
        timeout=ALT_HTTP_TIMEOUT,
        **get_cookie_csrf(url=EBS_LG_PAGE),
    )
    r.raise_for_status()
    return parse_legulegu_ebs(r.json())


# ============================================================
# 四、qvix 分时表（optbbs vix*.csv 分时快照；REQ-20261207-02 起 9 张统一判定）
# ============================================================
QVIX_100ETF_MIN_URL = "http://1.optbbs.com/d/csv/d/vix100.csv"

_TZ_CN = timezone(timedelta(hours=8))  # 中国无夏令时，固定 UTC+8 足够
_FROZEN_AGE_DAYS = 3.0  # Last-Modified 早于 3 个自然日 ⇒ 确认冻结（R2）


def _parse_http_date(raw):
    """HTTP 日期头 → aware datetime（UTC）；无法解析返回 None。"""
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(str(raw))
    except (TypeError, ValueError):
        return None
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _allowed_update_dates():
    """「已更新」判定允许的 Last-Modified 日期 = 最近**已收盘**交易日（唯一值）。

    ⚠ 比 03 字面「当日或上一交易日」更严，理由同项目既有"静默污染"纪律：
      盘后采集时，只有"该交易日当天写入"的文件才是该日完整快照；
      若同时接受上一交易日，会把昨日文件错标成今日数据（不报错、日期看着对）。
    非交易日/盘前 → 最近已收盘交易日；交易日盘后 → 当日。

    REQ-20261207-02（02 P0-2）：日历不可用/候选为空时 fail-closed，
    不得退回 `{today}`——否则周末/节假日源端重传旧文件会被误收。
    """
    now = datetime.now()
    today = now.strftime("%Y%m%d")
    try:
        from common.calendar import recent_trade_dates

        ds = recent_trade_dates(3, end_date=today)
    except Exception as exc:
        raise SOURCE_INCOMPLETE(
            "交易日历不可用，无法确认最近已收盘交易日，保守不写库"
        ) from exc
    cand = [d for d in ds if d <= today] if now.hour >= 15 else [d for d in ds if d < today]
    if not cand:
        raise SOURCE_INCOMPLETE("交易日历候选为空，无法确认最近已收盘交易日，保守不写库")
    return {cand[-1]}


def _decode_body(content: bytes, label: str = "vix100.csv") -> str:
    """先取 bytes 再依次尝试 utf-8(BOM)/GBK 解码（不得改走第三方源）。"""
    for enc in ("utf-8-sig", "gbk", "utf-8", "latin-1"):
        try:
            return content.decode(enc)
        except UnicodeDecodeError:
            continue
    raise SOURCE_INCOMPLETE(f"{label} 正文无法按 utf-8/gbk 解码")


def _time_to_minutes(val):
    """'9:30:00' / '15:00' → 分钟数；无法解析返回 None。"""
    try:
        parts = str(val).strip().split(":")
        return int(parts[0]) * 60 + int(parts[1])
    except (ValueError, IndexError):
        return None


def parse_vix100(text: str, label: str = "vix100.csv") -> pd.DataFrame:
    """vix100.csv → 两列 DataFrame（time/qvix），与 akshare 同形。

    关键点（02 §2.2 根因）：`dtype=str` 读入后 `to_numeric(errors="coerce")`
    得到**新 Series**，再**构造新 DataFrame**——绝不在 str 列上原地赋值，
    否则 pandas 3.0.3 抛 `TypeError: Invalid value ... for dtype 'str'`。
    """
    df = pd.read_csv(_io.StringIO(text), dtype=str)
    if df.shape[1] < 2:
        raise SOURCE_INCOMPLETE(f"{label} 列数异常：{df.shape[1]}（至少需 2 列）")
    df = df.iloc[:, :2]
    df.columns = ["time", "qvix"]
    qvix = pd.to_numeric(df["qvix"], errors="coerce")
    return pd.DataFrame({"time": df["time"], "qvix": qvix})


def evaluate_vix100(headers, content: bytes, now=None, allowed_dates=None, label="vix100.csv"):
    """qvix 分时表统一判定（R2 / REQ-20261207-02；顺序判定，不得跳步）。

    顺序：缺/坏 Last-Modified → 冻结（>3 天）→ 日期允许集 → 时刻门槛（≥15:00）
    → 结构校验。冻结 → SOURCE_FROZEN；其余不可判定 → SOURCE_INCOMPLETE。
    返回：解析后的 DataFrame（仅"确认更新"分支）；拒绝路径不写库。
    """
    lm = _parse_http_date((headers or {}).get("Last-Modified"))
    now_utc = now or datetime.now(UTC)
    if lm is None:
        raise SOURCE_INCOMPLETE(
            f"{label} 缺少 Last-Modified 响应头，无法判定源端是否冻结（保守不写库）"
        )
    age_days = (now_utc - lm).total_seconds() / 86400.0
    lm_bj = lm.astimezone(_TZ_CN)

    # ① 冻结：Last-Modified 早于 3 个自然日
    if age_days > _FROZEN_AGE_DAYS:
        raise SOURCE_FROZEN(
            f"{label} 源端冻结：Last-Modified={lm_bj:%Y-%m-%d %H:%M}（北京时间，"
            f"距今 {age_days:.1f} 天 > {_FROZEN_AGE_DAYS:.0f} 天），"
            "按纪律不写入当日快照；见 alt/spec.py known_stale"
        )

    # ② 确认更新：Last-Modified 日期必须等于"最近已收盘交易日"
    allowed = allowed_dates if allowed_dates is not None else _allowed_update_dates()
    if lm_bj.strftime("%Y%m%d") not in allowed:
        raise SOURCE_INCOMPLETE(
            f"{label} 无法判定为已更新：Last-Modified={lm_bj:%Y-%m-%d %H:%M}（北京）"
            f"不等于最近已收盘交易日（允许 {sorted(allowed)}），保守不写库"
        )

    # ②b 时刻门槛（REQ-20261207-02）：同日但早于 15:00 ⇒ 盘前/未收盘文件
    if lm_bj.time() < time(15, 0):
        raise SOURCE_INCOMPLETE(
            f"{label} 未到收盘快照：Last-Modified={lm_bj:%Y-%m-%d %H:%M}（北京）"
            "早于 15:00，疑为盘前写入的上一交易日完整文件，保守不写库"
        )

    # ③ 结构性断言：行数 200–260、日内覆盖 9:30–15:00、数值列可解析
    df = parse_vix100(_decode_body(content, label), label)
    if not (200 <= len(df) <= 260):
        raise SOURCE_INCOMPLETE(
            f"{label} 行数异常：{len(df)}（预期 200–260，实测历史约 239 行/日）"
        )
    minutes = [m for m in (_time_to_minutes(t) for t in df["time"]) if m is not None]
    if not minutes:
        raise SOURCE_INCOMPLETE(f"{label} 无可用 time 值，无法确认日内完整性")
    if min(minutes) > 9 * 60 + 31:
        raise SOURCE_INCOMPLETE(
            f"{label} 首行时刻 {min(minutes) // 60}:{min(minutes) % 60:02d} 晚于 9:31，"
            "日内不完整"
        )
    if max(minutes) < 15 * 60:
        raise SOURCE_INCOMPLETE(
            f"{label} 末行时刻 {max(minutes) // 60}:{max(minutes) % 60:02d} 未达 15:00，"
            "源端当日未写完（不写库）"
        )
    if int(df["qvix"].notna().sum()) == 0:
        raise SOURCE_INCOMPLETE(f"{label} 的 qvix 列清洗后全部为空，不写库")
    return df


_QVIX_MIN_FILES = {
    "index_option_50etf_min_qvix": "vix50.csv",
    "index_option_300etf_min_qvix": "vix300.csv",
    "index_option_500etf_min_qvix": "vix500.csv",
    "index_option_100etf_min_qvix": "vix100.csv",
    "index_option_50index_min_qvix": "vix50index.csv",
    "index_option_300index_min_qvix": "vixindex.csv",
    "index_option_1000index_min_qvix": "vixindex1000.csv",
    "index_option_cyb_min_qvix": "vixcyb.csv",
    "index_option_kcb_min_qvix": "vixkcb.csv",
}


def fetch_qvix_min(func_name: str) -> pd.DataFrame:
    """optbbs 分时波指统一取数：9 张表共用同一冻结/日期/时刻/结构判定。"""
    fname = _QVIX_MIN_FILES[func_name]
    url = f"http://1.optbbs.com/d/csv/d/{fname}"
    r = requests.get(url, timeout=ALT_HTTP_TIMEOUT)
    r.raise_for_status()
    return evaluate_vix100(r.headers, r.content, label=fname)


def fetch_index_option_100etf_min_qvix() -> pd.DataFrame:
    """兼容入口：qvix_100etf_min（vix100.csv）。"""
    return fetch_qvix_min("index_option_100etf_min_qvix")


# ============================================================
# 五、qvix 日频表（optbbs k.csv 全量文件；REQ-20261208-02 起冻结预检）
# ------------------------------------------------------------
# akshare 的 `index_option_*_qvix` 内部读取 k.csv（87 列全量文件），但
# `__get_optbbs_daily()` 只返回 DataFrame、不保留响应头，解析后无法判定冻结。
# 故在此做 **HEAD 预检**：只取 Last-Modified 判冻结，解析仍交 akshare 负责；
# 不复制 87 列切片、不设 15:00 时刻门槛、不做行数/日期允许集校验。
# ============================================================
QVIX_DAILY_URL = "http://1.optbbs.com/d/csv/d/k.csv"

_QVIX_DAILY_FUNCS = (
    "index_option_50etf_qvix",
    "index_option_300etf_qvix",
    "index_option_500etf_qvix",
    "index_option_100etf_qvix",
    "index_option_50index_qvix",
    "index_option_300index_qvix",
    "index_option_1000index_qvix",
    "index_option_cyb_qvix",
    "index_option_kcb_qvix",
)

# HEAD 预检结果进程级缓存：None=未预检；("ok"|"frozen"|"incomplete"|"unavailable", 文案)
#   · 9 张日频表共用 1 次 HEAD（失败结果同样只取一次），不落盘、不跨进程；
#   · 测试通过 reset_qvix_daily_head_cache() 复位。
_qvix_daily_head_cache = None


def reset_qvix_daily_head_cache():
    """复位 k.csv HEAD 预检缓存（仅测试/诊断用；生产进程内不清）。"""
    global _qvix_daily_head_cache
    _qvix_daily_head_cache = None


def _qvix_daily_head_verdict():
    """k.csv HEAD 冻结预检（每进程只判定一次，含失败）。

    正常：Last-Modified 可解析且距今 ≤ 3 自然日 → ok（照常调 akshare）；
    冻结：可解析且 > 3 自然日 → frozen（SOURCE_FROZEN，不写库）；
    证据缺失：200 但缺头/坏头 → incomplete（SOURCE_INCOMPLETE，保守不写库）；
    预检不可用：连接/超时/非 2xx → unavailable（fail-open，由调用方提示）。
    """
    global _qvix_daily_head_cache
    if _qvix_daily_head_cache is not None:
        return _qvix_daily_head_cache

    try:
        r = requests.head(QVIX_DAILY_URL, timeout=ALT_HTTP_TIMEOUT, allow_redirects=True)
        r.raise_for_status()
    except requests.RequestException:
        verdict = ("unavailable", "")
    else:
        lm = _parse_http_date(r.headers.get("Last-Modified"))
        if lm is None:
            verdict = (
                "incomplete",
                "k.csv 缺少 Last-Modified 响应头，无法判定源端是否冻结（保守不写库）",
            )
        else:
            age_days = (datetime.now(UTC) - lm).total_seconds() / 86400.0
            if age_days > _FROZEN_AGE_DAYS:
                lm_bj = lm.astimezone(_TZ_CN)
                verdict = (
                    "frozen",
                    f"k.csv 源端冻结：Last-Modified={lm_bj:%Y-%m-%d %H:%M}（北京时间，"
                    f"距今 {age_days:.1f} 天 > {_FROZEN_AGE_DAYS:.0f} 天），"
                    "不写入日频刷新批次；见 alt/spec.py known_stale",
                )
            else:
                verdict = ("ok", "")
    _qvix_daily_head_cache = verdict
    return verdict


def fetch_qvix_daily(func_name: str) -> pd.DataFrame:
    """optbbs 日频波指取数：只做冻结预检，解析仍由 akshare 负责；不含时刻门槛。

    冻结（k.csv Last-Modified > 3 自然日）→ SOURCE_FROZEN，不写库；
    HEAD 200 但缺/坏 Last-Modified → SOURCE_INCOMPLETE，保守不写库；
    HEAD 请求失败 → fail-open 继续调 akshare，打一次 [提示]（新鲜度自检兜底）。
    """
    kind, msg = _qvix_daily_head_verdict()
    if kind == "frozen":
        raise SOURCE_FROZEN(msg)
    if kind == "incomplete":
        raise SOURCE_INCOMPLETE(msg)
    if kind == "unavailable":
        _warn_once("[提示] k.csv Last-Modified 预检不可用（依赖新鲜度自检）")
    import akshare as ak

    return getattr(ak, func_name)()


# ============================================================
# 六、分派表（ebs_lg + 9 张 qvix 分时表 + 9 张 qvix 日频表；其余一律 None）
# ============================================================
_OVERRIDES = {
    "stock_ebs_lg": fetch_stock_ebs_lg,
    "index_option_100etf_min_qvix": fetch_index_option_100etf_min_qvix,
    **{
        func: partial(fetch_qvix_min, func)
        for func in _QVIX_MIN_FILES
        if func != "index_option_100etf_min_qvix"
    },
    **{func: partial(fetch_qvix_daily, func) for func in _QVIX_DAILY_FUNCS},
}
