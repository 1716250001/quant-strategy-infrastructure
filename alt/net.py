# -*- coding: utf-8 -*-
"""
alt/net.py — alt 取数网络层超时（requests + socket/urllib 双覆盖）
====================================================================
为什么需要（REQ-20261201-02，2026-12-01 qvix_50etf 卡死 3h15m）：
  akshare 的 `index_option_qvix` 实际是
  `pd.read_csv("http://1.optbbs.com/d/csv/d/k.csv", encoding="gbk")`，
  pandas 远程 CSV 走 **urllib.request.urlopen**，不经 requests 且无 timeout
  → 源站只 accept 不响应时 `fn()` 永久阻塞 → limiter 重试循环无法推进。
  故只 patch requests 无效，必须同时设置 socket 默认超时（覆盖 pandas/urllib）。

纪律：
  1. `patch_requests_timeout` **幂等**（模块级 `_patched` 标志，禁止层层包裹）；
     只做 `kw.setdefault("timeout", ...)`，不覆盖调用方显式指定的 timeout。
  2. `set_default_socket_timeout` 每次调用都按传入值设置（socket 设置天然幂等）。
  3. 本模块**无导入期副作用**；由各 CLI `main()` 在 parse_args 之后调用一次。
"""

import socket

from alt.config import ALT_HTTP_TIMEOUT

_patched = False
_patch_timeout = None


def patch_requests_timeout(timeout=None):
    """给所有 requests 调用补默认 timeout（幂等）。

    同时覆盖 `requests.sessions.Session.request` 与 `requests.api.request`，
    与 `alt/us_backfill.py` 原实现一致；区别是只在首次调用时包装一次。
    """
    global _patched, _patch_timeout
    if _patched:
        return
    import requests

    t = float(timeout if timeout is not None else ALT_HTTP_TIMEOUT)

    _orig_session_request = requests.sessions.Session.request

    def sess_req(self, *a, **kw):
        kw.setdefault("timeout", t)
        return _orig_session_request(self, *a, **kw)

    requests.sessions.Session.request = sess_req

    _orig_api_request = requests.api.request

    def api_req(*a, **kw):
        kw.setdefault("timeout", t)
        return _orig_api_request(*a, **kw)

    requests.api.request = api_req
    _patched = True
    _patch_timeout = t


def set_default_socket_timeout(timeout=None):
    """设置 socket 默认超时（覆盖 pandas/urllib 路径，qvix 故障的真正通道）。"""
    t = float(timeout if timeout is not None else ALT_HTTP_TIMEOUT)
    socket.setdefaulttimeout(t)
    return t


def init_network_timeouts(timeout=None):
    """requests + socket/urllib 双覆盖，各 CLI 入口调用一次。"""
    t = float(timeout if timeout is not None else ALT_HTTP_TIMEOUT)
    patch_requests_timeout(t)
    set_default_socket_timeout(t)
    return t
