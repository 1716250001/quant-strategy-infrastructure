# -*- coding: utf-8 -*-
"""tests/test_alt_timeout.py — REQ-20261201-02 alt 取数超时（G1/G2/G3，离线）

覆盖：
  G1  limiter.call 看门狗：fn 挂 60s，watchdog=1s 内返回失败；daemon 不阻塞进程退出
  G2  requests + socket/urllib 双覆盖（qvix 实际路径为 pandas/urllib）
  G3  --deadline-min 总预算：表间/日期级停机、action="deadline" 哨兵、main rc=1

全程离线：G2 用本地 stall server，禁止访问真实站点。
"""

import socket
import subprocess
import sys
import textwrap
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
import requests

import alt.net as net
import alt.update as alt_update
from alt.rate import AltRateLimiter

ROOT = Path(__file__).resolve().parents[1]  # 代码/

# 模块导入时的“干净”原函数：供每个用例前后复位，避免跨用例污染
_ORIG_SESSION_REQUEST = requests.sessions.Session.request
_ORIG_API_REQUEST = requests.api.request
_ORIG_SOCKET_TIMEOUT = socket.getdefaulttimeout()


def _restore_net():
    net._patched = False
    net._patch_timeout = None
    requests.sessions.Session.request = _ORIG_SESSION_REQUEST
    requests.api.request = _ORIG_API_REQUEST
    socket.setdefaulttimeout(_ORIG_SOCKET_TIMEOUT)


@pytest.fixture(autouse=True)
def _reset_net_state():
    _restore_net()
    yield
    _restore_net()


# ============================================================
# G1：看门狗
# ============================================================
def test_watchdog_call_returns_failure(monkeypatch):
    lim = AltRateLimiter(verbose=False, watchdog_timeout=1)
    monkeypatch.setattr(lim, "wait", lambda url: 0.0)

    t0 = time.monotonic()
    res, ok, err = lim.call(lambda: time.sleep(60), "")
    elapsed = time.monotonic() - t0

    assert res is None and ok is False
    assert "timeout" in err.lower()
    assert elapsed <= 3, f"看门狗未按时返回：{elapsed:.1f}s"
    assert lim.stats["timeouts"] == 1 and lim.stats["fail"] == 1


def test_watchdog_daemon_does_not_block_process_exit():
    """子进程同场景：call() 返回后进程可正常退出（daemon 线程不 join）。"""
    script = textwrap.dedent(
        """
        import time
        from alt.rate import AltRateLimiter

        lim = AltRateLimiter(verbose=False, watchdog_timeout=1)
        lim.wait = lambda url: 0.0
        res, ok, err = lim.call(lambda: time.sleep(60), "")
        print("exit", ok, "timeout" in err.lower())
        """
    )
    t0 = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )
    elapsed = time.monotonic() - t0
    assert proc.returncode == 0, f"rc={proc.returncode} stderr={proc.stderr[-500:]}"
    assert "exit False True" in proc.stdout
    assert elapsed <= 15


# ============================================================
# G2：requests + socket/urllib 双通道
# ============================================================
class _SentinelError(Exception):
    pass


def test_requests_timeout_injected_and_idempotent():
    seen = {}

    def recorder(self, method, url, **kw):
        seen["timeout"] = kw.get("timeout")
        raise _SentinelError("stop-before-network")

    # 先在未 patch 的原函数位置装记录器（不产生网络连接），再 init
    requests.sessions.Session.request = recorder
    net.init_network_timeouts()

    with pytest.raises(_SentinelError):
        requests.get("http://127.0.0.1:1/k.csv")
    assert seen["timeout"] == 25  # ALT_HTTP_TIMEOUT 缺省

    wrapped = requests.sessions.Session.request
    net.init_network_timeouts()
    assert requests.sessions.Session.request is wrapped  # 幂等：不层层包裹
    assert net._patched is True


def _start_stall_server():
    """本地 stall server：listen 后 accept 但不响应（模拟 1.optbbs.com 卡死）。"""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    accepted = []

    def _accept():
        try:
            conn, _ = srv.accept()
            accepted.append(conn)  # 只 accept，不 send
        except OSError:
            pass

    threading.Thread(target=_accept, daemon=True).start()
    return srv, accepted


def test_socket_timeout_covers_pandas_urllib():
    """qvix 实际路径：pandas 远程 CSV（urllib）在 socket 默认超时下抛 TimeoutError。"""
    srv, accepted = _start_stall_server()
    port = srv.getsockname()[1]
    try:
        net.init_network_timeouts(timeout=1)
        t0 = time.monotonic()
        with pytest.raises(TimeoutError):
            pd.read_csv(f"http://127.0.0.1:{port}/k.csv")
        assert time.monotonic() - t0 <= 5
    finally:
        srv.close()
        for conn in accepted:
            conn.close()


# ============================================================
# G3：--deadline-min 总预算
# ============================================================
def _install_deadline_fakes(monkeypatch, specs, sleep_sec=1.2, calls=None):
    """故障注入：2 张真实表 + 固定 single 计划 + 慢 run_spec（不发请求不落盘）。"""

    def fake_plan(*args, **kwargs):
        return {"action": "single", "dates": [], "lookback_dates": [], "reason": "test"}

    def fake_run_spec(sp, limiter, ckpt, **kwargs):
        if calls is not None:
            calls.append(sp.name)
        time.sleep(sleep_sec)
        return {
            "table": sp.name,
            "requests": 1,
            "rows": 1,
            "added": 1,
            "ok": True,
            "errors": [],
            "warnings": [],
            "pending_dates": [],
        }

    monkeypatch.setattr(alt_update.sp_mod, "ALL_SPECS", list(specs))
    monkeypatch.setattr(alt_update, "is_initialized", lambda sp, ckpt: True)
    monkeypatch.setattr(alt_update, "plan_one", fake_plan)
    monkeypatch.setattr(alt_update, "run_spec", fake_run_spec)
    monkeypatch.setattr(alt_update, "save_state", lambda state: None)
    monkeypatch.setattr(alt_update, "ensure_alt_dirs", lambda: None)
    monkeypatch.setattr(alt_update, "freshness_report", lambda *a, **k: [])
    monkeypatch.setattr(alt_update, "latest_trade_date", lambda verbose=False: "20261201")
    monkeypatch.setattr(alt_update, "load_state", lambda: {})
    monkeypatch.setattr(alt_update, "AltCheckpoint", lambda dry_run=False: SimpleNamespace())

    import alt.audit as audit

    monkeypatch.setattr(audit, "isolation_guard", lambda **kwargs: nullcontext())


def test_run_deadline_stops_and_marks_sentinel(monkeypatch, capsys):
    sp1 = alt_update.sp_mod.get("qvix_50etf")
    sp2 = alt_update.sp_mod.get("qvix_300etf")
    calls = []
    _install_deadline_fakes(monkeypatch, [sp1, sp2], sleep_sec=1.2, calls=calls)

    results = alt_update.run(deadline_min=0.01, verbose=False)
    out = capsys.readouterr().out

    # 第二表未执行；run_spec 只调用 1 次
    assert calls == [sp1.name]
    # 独立哨兵（不是 skip）
    sentinels = [r for r in results if r.get("action") == "deadline"]
    assert len(sentinels) == 1
    assert sentinels[0]["unexecuted"] == [sp2.name]
    assert not any(r.get("table") == sp2.name for r in results)
    assert not any(
        r.get("table") == sp2.name and r.get("action") == "skip" for r in results
    )
    assert "总预算耗尽" in out


def test_main_deadline_returns_1(monkeypatch, capsys):
    sp1 = alt_update.sp_mod.get("qvix_50etf")
    sp2 = alt_update.sp_mod.get("qvix_300etf")
    _install_deadline_fakes(monkeypatch, [sp1, sp2], sleep_sec=1.2)

    rc = alt_update.main(["--deadline-min", "0.01"])
    captured = capsys.readouterr()

    assert rc == 1
    combined = captured.out + captured.err
    assert "未执行" in combined and sp2.name in combined


def test_update_by_year_deadline_hit_at_date_level(monkeypatch):
    """R2：日期级检查——一张积压多日的表不得跑穿预算。"""
    sp = alt_update.sp_mod.get("qvix_50etf")
    calls = []

    def fake_run_spec(sp_, limiter, ckpt, **kwargs):
        calls.append(kwargs.get("target_date"))
        time.sleep(0.7)
        return {
            "table": sp_.name,
            "requests": 1,
            "rows": 1,
            "added": 1,
            "ok": True,
            "errors": [],
            "warnings": [],
            "pending_dates": [],
        }

    monkeypatch.setattr(alt_update, "run_spec", fake_run_spec)
    dates = ["20261127", "20261128", "20261201"]
    agg = alt_update.update_by_year(
        sp,
        None,
        object(),
        dates,
        [],
        dry_run=False,
        deadline=alt_update._Deadline(0.01),
    )

    assert agg["deadline_hit"] is True
    assert agg["ok"] is False
    assert agg["unexecuted_dates"] == ["20261128", "20261201"]
    assert any("[DEADLINE]" in e for e in agg["errors"])
    assert calls == ["20261127"]
