# -*- coding: utf-8 -*-
"""
alt/rate.py — akshare 专用限流与风控退避
==========================================
与 tushare 的 300 次/分配额制**本质不同**：
  - tushare：明确配额，可规划、可并发打满
  - akshare：上游是公开网站，无标称限额但有**累积式风控**，
             实测探测本身会加重封锁 → 必须低频、串行、失败即长静默

核心设计：
  1. **按域名档位**独立限流（乐咕 30/分、push2his 8/分 ...）
  2. **预约式**令牌：锁内计算时刻、锁外 sleep（线程安全）
  3. **失败二分**：ConnectionError 判定为"被拦"→ 长静默；
                 其他错误 → 短退避重试
  4. **被拦后全局静默**：一旦触发，整个进程暂停请求，避免越探越糟
"""

import threading
import time

from alt.config import (
    ALT_BACKOFF_STEPS,
    ALT_MAX_RETRY,
    ALT_SILENCE_ON_BLOCK,
    ALT_TIMEOUT_ATTEMPTS,
    ALT_WATCHDOG_TIMEOUT,
    host_tier,
    rate_for_url,
)

# 瞬态错误的短退避秒数（RE1-1b）：第 n 次重试等待 n × 本值（2s / 4s）
TRANSIENT_BACKOFF_SEC = 2.0

# 判定为"被风控拦截"的异常特征
#
# ⚠ §113 RE1-1（D1）修复：原表含**裸数字** "429" / "503" / "504"，而判别是
#   全串子串匹配 ⇒ `JSONDecodeError: Expecting ',' delimiter: line 1 column 429
#   (char 428)` 里的**报错位置数字**撞上 "429"，被误判为"被风控"，
#   触发 30s 静默 ×3 后整只标的作废（§111 R-1 首跑 S1 19/20 的真因）。
#   现起一律**带上下文**匹配，禁止再把裸数字放回本表。
_BLOCK_SIGNS = (
    "ConnectionError",
    "RemoteDisconnected",
    "Connection aborted",
    "ConnectionResetError",
    "Max retries exceeded",
    "SSLError",
    # HTTP 层限流（实测乐咕在约 20 次/分时返回 429）——必须带上下文
    "HTTP 429",
    "429 Too Many Requests",
    "status code 429",
    "status_code=429",
    "HTTP 503",
    "Service Unavailable",
    "status code 503",
    "status_code=503",
    "HTTP 504",
    "Gateway Time-out",
    "status code 504",
    "status_code=504",
    "Too Many Requests",
    # 被拦后站点返回 HTML 错误页 → JSON 解析失败（**空响应**特征）
    "Expecting value: line 1 column 1",
)

# 判定为"瞬态（可重试）"的特征 —— §113 RE1-1b
#   与"被风控"分开：这类是 JSON **截断/残缺**，源站偶发抖动所致，
#   短退避（2s/4s）重试即可，**不得进 30s 长静默**（长静默会放大损失）。
_TRANSIENT_SIGNS = (
    "Expecting ',' delimiter",
    "Expecting property name",
    "Unterminated string",
    "Invalid control character",
)

# 判定为"接口/解析问题"（非风控）的特征
_PARSE_SIGNS = (
    "AttributeError",
    "KeyError",
    "IndexError",
    "ValueError",
    "TypeError",
)


def is_transient_error(exc) -> bool:
    """是否属于"瞬态可重试"（JSON 截断类）——§113 RE1-1b/1c"""
    s = f"{type(exc).__name__}: {exc}"
    return any(k.lower() in s.lower() for k in _TRANSIENT_SIGNS)


def is_timeout_error(exc) -> bool:
    """是否属于超时类（REQ-20261201-02）。

    按异常**类型**判定，不依赖 _BLOCK_SIGNS/_TRANSIENT_SIGNS 字符串表：
    `TimeoutError` / 类型名含 Timeout（requests 的 ReadTimeout/ConnectTimeout 等）
    / 文本含 timed out 或 timeout（urllib 包装后的 URLError 等）。
    """
    if isinstance(exc, TimeoutError):
        return True
    if "timeout" in type(exc).__name__.lower():
        return True
    s = str(exc).lower()
    return "timed out" in s or "timeout" in s


def is_block_error(exc) -> bool:
    """是否属于"被上游拦截"（而非接口本身出错）

    覆盖两类：
      1. 连接层：ConnectionError / RemoteDisconnected / SSLError
      2. 应用层：HTTP 429/503/504，以及被拦后返回 HTML 导致的空 JSON

    ⚠ RE1-1c 判别顺序：**先排除瞬态**（JSON 截断类返回 False），再判 block。
       否则报错文本里的位置数字（如 column 429）会假阳性。
    """
    if is_transient_error(exc):
        return False
    s = f"{type(exc).__name__}: {exc}"
    return any(k.lower() in s.lower() for k in _BLOCK_SIGNS)


class AltRateLimiter:
    """akshare 专用限流器（按域名档位 + 被拦静默）"""

    def __init__(self, dry_run=False, verbose=True, watchdog_timeout=None):
        self.dry_run = dry_run
        self.verbose = verbose
        self.watchdog_timeout = float(
            watchdog_timeout if watchdog_timeout is not None else ALT_WATCHDOG_TIMEOUT
        )
        self._lock = threading.RLock()
        self._next_at = {}  # tier -> 下次可发请求的时刻
        self._blocked_until = 0.0  # 全局静默截止（被拦后设置）
        self.stats = {
            "requests": 0,
            "success": 0,
            "fail": 0,
            "blocked": 0,
            "retries": 0,
            "timeouts": 0,
            "silence_seconds": 0.0,
            "by_tier": {},
        }

    # ---------- 静默管理 ----------
    @property
    def blocked(self) -> bool:
        return time.time() < self._blocked_until

    def _remaining_silence(self) -> float:
        return max(0.0, self._blocked_until - time.time())

    def enter_silence(self, seconds=None, reason=""):
        """进入静默：整进程暂停发请求（避免加重封锁）"""
        sec = float(seconds if seconds is not None else ALT_SILENCE_ON_BLOCK)
        with self._lock:
            self._blocked_until = max(self._blocked_until, time.time() + sec)
            self.stats["blocked"] += 1
            self.stats["silence_seconds"] += sec
        if self.verbose:
            print(
                f"    [静默] 触发风控保护，暂停 {sec:.0f}s{'（' + reason + '）' if reason else ''}"
            )

    # ---------- 预约式限流 ----------
    def wait(self, url):
        """按 URL 所属域名档位预约并等待到允许时刻。

        返回实际等待秒数。
        """
        tier = host_tier(url)
        per_min = rate_for_url(url)
        interval = 60.0 / max(per_min, 1)

        # 静默期先等完
        sil = self._remaining_silence()
        if sil > 0:
            time.sleep(sil)

        with self._lock:
            now = time.time()
            slot = max(now, self._next_at.get(tier, 0.0))
            self._next_at[tier] = slot + interval
            self.stats["by_tier"].setdefault(tier, {"requests": 0, "interval": interval})
            self.stats["by_tier"][tier]["requests"] += 1

        delta = slot - time.time()
        if delta > 0:
            time.sleep(delta)
            return delta
        return 0.0

    # ---------- 调用包装 ----------
    def _call_with_watchdog(self, fn):
        """daemon 线程 + join(timeout) 执行 fn（REQ-20261201-02）。

        为什么不用 signal（Windows 无）与 ThreadPoolExecutor（退出仍 join 挂起线程）；
        daemon 线程超时后按**有界泄漏**处理，不阻塞解释器退出。
        """
        box = {}

        def _target():
            try:
                box["result"] = fn()
            except Exception as exc:  # 原样带回主线程重抛
                box["error"] = exc

        th = threading.Thread(target=_target, name="alt-fetch-watchdog", daemon=True)
        th.start()
        th.join(self.watchdog_timeout)
        if th.is_alive():
            raise TimeoutError(
                f"watchdog {self.watchdog_timeout:.1f}s 未返回（后台线程已放弃，daemon 不阻塞退出）"
            )
        if "error" in box:
            raise box["error"]
        return box.get("result")

    def call(self, fn, url, *args, dry_run_note="", **kwargs):
        """执行一次 akshare 调用，带限流 + 重试 + 风控静默。

        参数:
            fn:   无参可调用（建议用 lambda 包好 akshare 调用）
            url:  该调用对应的上游 URL（用于判定域名档位；可为 ""）
        返回:
            (result, ok, error_str)
            ok=False 时 result 为 None，error_str 为原因
        """
        self.stats["requests"] += 1

        for attempt in range(1, ALT_MAX_RETRY + 1):
            self.wait(url)  # 限流等待（原赋值 wait_s 未被使用，保留调用本身）
            try:
                result = self._call_with_watchdog(fn)
                self.stats["success"] += 1
                return result, True, ""
            except Exception as e:
                # REQ-20261201-02：Timeout 分支先于 block/transient。
                # 超时最多 2 次尝试（1 次重试）；耗尽即失败并计入 stats["timeouts"]。
                if is_timeout_error(e):
                    if attempt < ALT_TIMEOUT_ATTEMPTS:
                        self.stats["retries"] += 1
                        continue
                    self.stats["fail"] += 1
                    self.stats["timeouts"] += 1
                    return None, False, f"{type(e).__name__}: {str(e)[:160]}"

                blocked = is_block_error(e)
                transient = is_transient_error(e)

                if blocked:
                    # 被上游拦截：长静默，不做密集重试
                    step = ALT_BACKOFF_STEPS[min(attempt - 1, len(ALT_BACKOFF_STEPS) - 1)]
                    self.enter_silence(step, reason=f"{type(e).__name__}")
                    if attempt >= ALT_MAX_RETRY:
                        self.stats["fail"] += 1
                        return None, False, f"{type(e).__name__}: {str(e)[:120]}"
                    self.stats["retries"] += 1
                    continue

                # §113 RE1-1b：瞬态（JSON 截断类）→ 短退避重试，**不进长静默**
                if transient and attempt < ALT_MAX_RETRY:
                    self.stats["retries"] += 1
                    time.sleep(TRANSIENT_BACKOFF_SEC * attempt)  # 2s / 4s
                    continue

                # 非风控、非瞬态（解析/参数问题）→ 立即失败
                self.stats["fail"] += 1
                return None, False, f"{type(e).__name__}: {str(e)[:160]}"

        self.stats["fail"] += 1
        return None, False, "重试耗尽"

    def status_str(self) -> str:
        s = self.stats
        tiers = " ".join(f"{k}:{v['requests']}" for k, v in s["by_tier"].items())
        return (
            f"请求 {s['requests']} | 成功 {s['success']} | 失败 {s['fail']} | "
            f"被拦 {s['blocked']} | 重试 {s['retries']} | 超时 {s['timeouts']} | "
            f"静默 {s['silence_seconds']:.0f}s | 档位[{tiers}]"
        )
