# -*- coding: utf-8 -*-
"""U3-C：`UnlockLoader` + `StrategyContext.unlock_schedule` 测试（REQ-20261223-05）。

- l1 离线（C-1～C-6、C-8）：`tmp_path` 夹具（pyarrow）或桩 store，不触主库、不触网；
- l2 真实只读（C-7，`@pytest.mark.l2` + skipif）：研究缓存
  `数据/研究缓存/s2_external/restricted_release_2010_2025_raw.parquet`（sha 锚点
  `76bd7c76…f96561`；27,570 行 / 5,331 码 / 2010-01-04~2025-12-31）。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from btf.data.tables_meta import EXTRA_TABLES_ALLOWED, TABLES
from btf.data.unlock import (
    UNLOCK_CACHE_DEFAULT_SHA256,
    UNLOCK_CODE_RULES,
    UNLOCK_FIELDS,
    UnlockDataError,
    UnlockEvent,
    UnlockLoader,
)
from btf.data.version import DataVersionFingerprint, TableFingerprint
from btf.domain.types import TradingDate
from btf.runtime.component_assembler import ComponentAssembler
from btf.strategy.context import StrategyContext

_CACHE_COLUMNS = (
    "股票代码",
    "解禁时间",
    "解禁数量",
    "实际解禁数量",
    "占解禁前流通市值比例",
    "限售股类型",
)
_FORBIDDEN_POST_FIELDS = (
    "实际解禁市值",
    "解禁前20日涨跌幅",
    "解禁后20日涨跌幅",
    "解禁前一交易日收盘价",
)

_REPO_ROOT = Path(__file__).resolve().parents[4]
REAL_CACHE = (
    _REPO_ROOT / "数据" / "研究缓存" / "s2_external" / "restricted_release_2010_2025_raw.parquet"
)
requires_unlock_cache = pytest.mark.skipif(
    not REAL_CACHE.is_file(), reason=f"解禁研究缓存不可用: {REAL_CACHE}"
)

_SOURCE_PATH = Path(__file__).resolve().parents[2] / "btf" / "data" / "unlock.py"
_PACKAGE_ROOT = Path(__file__).resolve().parents[2] / "btf"


def _row(
    code,
    day,
    release=100.0,
    actual=90.0,
    ratio=1.5,
    share_type="首发原股东限售股份",
):
    return {
        "股票代码": code,
        "解禁时间": day,
        "解禁数量": release,
        "实际解禁数量": actual,
        "占解禁前流通市值比例": ratio,
        "限售股类型": share_type,
    }


def _table(rows, columns=_CACHE_COLUMNS):
    return pa.table({c: [r.get(c) for r in rows] for c in columns})


def _write_cache(path: Path, rows, columns=_CACHE_COLUMNS) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(_table(rows, columns), path)
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


class _FakeStore:
    """桩 store：外部缓存投影读 + trade_cal 读（零真实文件）。"""

    def __init__(self, table=None, cal=None):
        self.table = table
        self.cal = cal
        self.ext_calls: list[tuple[str, tuple[str, ...] | None]] = []
        self.file_calls: list[tuple[str, int | None, tuple[str, ...] | None]] = []

    def read_external_table(self, path, *, columns=None):
        self.ext_calls.append((str(path), tuple(columns) if columns is not None else None))
        if self.table is None:
            raise FileNotFoundError(str(path))
        if columns is None:
            return self.table
        missing = [c for c in columns if c not in self.table.column_names]
        if missing:
            raise KeyError(f"field not found: {missing}")
        return self.table.select(list(columns))

    def read_file(self, table_name, *, year=None, columns=None):
        self.file_calls.append((table_name, year, tuple(columns) if columns is not None else None))
        if table_name != "trade_cal" or self.cal is None:
            return None
        if columns is not None:
            missing = [c for c in columns if c not in self.cal.column_names]
            if missing:
                raise KeyError(f"field not found: {missing}")
            return self.cal.select(list(columns))
        return self.cal


def _make_cal(days: list[tuple[str, int]], exchange: str = "SSE"):
    return pa.table(
        {
            "exchange": [exchange] * len(days),
            "cal_date": [d for d, _ in days],
            "is_open": [o for _, o in days],
        }
    )


def _loader_no_preflight(rows, *, tmp_path: Path | None = None, cal=None, sha=None):
    """不落盘的 loader（桩 store）；__call__ 直接整表装载。"""
    path = Path("fake_unlock_cache.parquet")
    store = _FakeStore(_table(rows), cal)
    return UnlockLoader(path, expected_sha256=sha, store=store), store


# ============================================================
# C-1：常量 / 字段隔离
# ============================================================
@pytest.mark.l1
def test_c1_constants_and_field_isolation():
    assert UNLOCK_FIELDS == (
        "unlock_date",
        "release_shares",
        "actual_unlock_shares",
        "release_ratio_float_mv",
        "limit_share_type",
    )
    assert len(UNLOCK_FIELDS) == 5
    assert UnlockEvent._fields == UNLOCK_FIELDS
    assert len(UNLOCK_CODE_RULES) == 4
    assert len(UNLOCK_CACHE_DEFAULT_SHA256) == 64
    src = _SOURCE_PATH.read_text(encoding="utf-8")
    for forbidden in _FORBIDDEN_POST_FIELDS:
        assert forbidden not in src, forbidden
        assert forbidden not in UNLOCK_FIELDS
    assert "share_float" not in src
    # 缓存锚点仍是默认（未漂移）
    assert (
        UNLOCK_CACHE_DEFAULT_SHA256
        == "76bd7c76e426614934a6cfd6bea228dd6190192b7d827dc855cb461c30f96561"
    )


# ============================================================
# C-2：代码映射正负向
# ============================================================
@pytest.mark.l1
def test_c2_code_mapping_positive_and_negative():
    positives = [
        ("600000", "SH"),
        ("603976", "SH"),
        ("605001", "SH"),
        ("688001", "SH"),
        ("000001", "SZ"),
        ("200001", "SZ"),
        ("300114", "SZ"),
        ("301001", "SZ"),
        ("833994", "BJ"),
        ("920001", "BJ"),
        ("430001", "BJ"),
        ("870001", "BJ"),
    ]
    rows = [_row(code, "2025-01-02") for code, _ in positives]
    loader, _ = _loader_no_preflight(rows)
    for code, suffix in positives:
        events = loader(f"{code}.{suffix}")
        assert len(events) == 1, code
        assert events[0].unlock_date.to_ymd() == "20250102"
    # 后缀与规则不一致 → UnlockDataError
    for bad_sym in ("600000.SZ", "000001.SH", "833994.SH", "600000.BJ"):
        with pytest.raises(UnlockDataError, match="后缀"):
            loader(bad_sym)
    # 非 6 位 / 含字母 / 未知首字符 → UnlockDataError
    for bad_code in ("12345", "60000A", "100001", "900001"):
        bad_loader, _ = _loader_no_preflight([_row(bad_code, "2025-01-02")])
        with pytest.raises(UnlockDataError):
            bad_loader("000001.SZ")
    # 非法 symbol 形态
    for bad_sym in ("", "   ", "000001", "000001.sz", "000001.XX", "000001.SZ.X"):
        with pytest.raises(UnlockDataError):
            loader(bad_sym)


# ============================================================
# C-3：窗口与排序 / 缺失
# ============================================================
@pytest.mark.l1
def test_c3_window_ordering_and_missing():
    cal = pa.concat_tables(
        [
            _make_cal(
                [
                    ("20250102", 1),
                    ("20250103", 1),
                    ("20250104", 0),
                    ("20250105", 0),
                    ("20250106", 1),
                    ("20250107", 1),
                    ("20250108", 1),
                    ("20250109", 1),
                    ("20250110", 1),
                    ("20250113", 1),
                ],
                exchange="SSE",
            ),
            # 干扰交易所：开市日不同
            _make_cal(
                [("20250102", 1), ("20250106", 0), ("20250107", 0), ("20250111", 1)],
                exchange="SZSE",
            ),
        ]
    )
    # 故意乱序 + 同日两行（稳定序保持）
    rows = [
        _row("000001", "2025-01-13"),
        _row("000001", "2025-01-10", share_type=None),
        _row("000001", "2025-01-02"),
        _row("000001", "2025-01-06", release=float("nan"), actual=None),
        _row("000001", "2025-01-03", ratio=float("nan")),
        _row("000001", "2025-01-06", release=5.0, share_type="首发一般股份"),
    ]
    loader, _ = _loader_no_preflight(rows, cal=cal)
    events = loader("000001.SZ")
    assert [ev.unlock_date.to_ymd() for ev in events] == [
        "20250102",
        "20250103",
        "20250106",
        "20250106",
        "20250110",
        "20250113",
    ]
    by_day = {}
    for ev in events:
        by_day.setdefault(ev.unlock_date.to_ymd(), []).append(ev)
    # 缺失字段保留事件：limit_share_type None；NaN → None；None 保持
    assert by_day["20250110"][0].limit_share_type is None
    first_06 = by_day["20250106"][0]
    assert first_06.release_shares is None  # NaN → None
    assert first_06.actual_unlock_shares is None
    assert by_day["20250103"][0].release_ratio_float_mv is None
    assert by_day["20250106"][1].release_shares == 5.0
    assert by_day["20250106"][1].limit_share_type == "首发一般股份"

    # window：(end, horizon_end] 升序；horizon_end = 第 h 个 SSE 开市日
    win = loader.window("000001.SZ", "20250102", 3)
    assert [ev.unlock_date.to_ymd() for ev in win] == [
        "20250103",
        "20250106",
        "20250106",
    ]
    win1 = loader.window("000001.SZ", "20250103", 1)
    assert [ev.unlock_date.to_ymd() for ev in win1] == ["20250106", "20250106"]
    # 空窗口 → ()
    assert loader.window("000001.SZ", "20250107", 1) == ()
    # 无该码 → ()（仍可正常 window → 空）
    assert loader("000000.SZ") == ()
    assert loader.window("000000.SZ", "20250102", 2) == ()
    # 非法参数
    for bad_h in (0, -1, 121, True, False, 1.5, "3"):
        with pytest.raises(ValueError):
            loader.window("000001.SZ", "20250102", bad_h)
    with pytest.raises(UnlockDataError):
        loader.window("000001.SZ", "2025-01-02", 1)
    # 日历不足（超过末端）→ UnlockDataError
    with pytest.raises(UnlockDataError, match="日历不足"):
        loader.window("000001.SZ", "20250113", 1)


# ============================================================
# C-4：fail-loud 全列（preflight / 解析 / ctx）
# ============================================================
@pytest.mark.l1
def test_c4_preflight_file_missing_empty_sha_and_missing_column(tmp_path):
    missing_path = tmp_path / "missing.parquet"
    loader = UnlockLoader(missing_path)
    with pytest.raises(UnlockDataError, match="缺失") as exc:
        loader.preflight()
    assert str(missing_path) in str(exc.value)

    empty_path = tmp_path / "empty.parquet"
    empty_path.write_bytes(b"")
    with pytest.raises(UnlockDataError, match="为空") as exc:
        UnlockLoader(empty_path).preflight()
    assert str(empty_path) in str(exc.value)

    path = tmp_path / "cache.parquet"
    sha = _write_cache(path, [_row("000001", "2025-01-02")])
    # sha 格式非法
    with pytest.raises(UnlockDataError, match="格式非法") as exc:
        UnlockLoader(path, expected_sha256="xyz").preflight()
    assert str(path) in str(exc.value)
    # sha 漂移
    with pytest.raises(UnlockDataError, match="漂移") as exc:
        UnlockLoader(path, expected_sha256="0" * 64).preflight()
    assert str(path) in str(exc.value)
    # 正常通过
    UnlockLoader(path, expected_sha256=sha).preflight()

    # 缺列（6 源列任一）
    for col in _CACHE_COLUMNS:
        cols = tuple(c for c in _CACHE_COLUMNS if c != col)
        bad_path = tmp_path / f"miss_{_CACHE_COLUMNS.index(col)}.parquet"
        bad_sha = _write_cache(bad_path, [_row("000001", "2025-01-02")], cols)
        store = _FakeStore(_table([_row("000001", "2025-01-02")], cols))
        with pytest.raises(UnlockDataError, match="缺列") as exc:
            UnlockLoader(bad_path, expected_sha256=bad_sha, store=store).preflight()
        assert str(bad_path) in str(exc.value)


@pytest.mark.l1
def test_c4_parse_fail_loud():
    # 非法日期（格式 / 日历日）
    for bad_day in ("2025-1-2", "20250102", "2025/01/02", "2025-13-40"):
        loader, _ = _loader_no_preflight([_row("000001", bad_day)])
        with pytest.raises(UnlockDataError, match="解禁时间"):
            loader("000001.SZ")
    # 非有限数值（±inf）
    for bad_val in (float("inf"), float("-inf")):
        loader, _ = _loader_no_preflight([_row("000001", "2025-01-02", release=bad_val)])
        with pytest.raises(UnlockDataError, match="非有限"):
            loader("000001.SZ")
        loader2, _ = _loader_no_preflight([_row("000001", "2025-01-02", ratio=bad_val)])
        with pytest.raises(UnlockDataError, match="非有限"):
            loader2("000001.SZ")
    # 不可转 float
    loader3, _ = _loader_no_preflight([_row("000001", "2025-01-02", actual="abc")])
    with pytest.raises(UnlockDataError, match="float"):
        loader3("000001.SZ")


@pytest.mark.l1
def test_c4_ctx_no_loader_and_param_validation():
    def make(loader):
        ctx = StrategyContext(
            now=lambda: D1,
            portfolio=None,
            data={},
            states={},
            history_loader=lambda s: [],
            on_submit_target=lambda t: None,
            on_submit_order=lambda o: None,
            start=D1,
            end=D2,
            unlock_loader=loader,
        )
        ctx._set_phase("close")
        return ctx

    with pytest.raises(RuntimeError, match="unlock_loader"):
        make(None).unlock_schedule("000001.SZ", D1)
    rec = _WinRecorder()
    ctx = make(rec)
    for bad_h in (0, -1, 121, True):
        with pytest.raises(ValueError):
            ctx.unlock_schedule("000001.SZ", D1, bad_h)
    with pytest.raises(ValueError):
        ctx.unlock_schedule("", D1)
    assert rec.calls == []


# ============================================================
# C-5：零 IO / 缓存 / 不 import
# ============================================================
@pytest.mark.l1
def test_c5_zero_io_cache_and_no_forbidden_imports(tmp_path):
    path = tmp_path / "cache.parquet"
    rows = [_row("000001", "2025-01-02"), _row("000002", "2025-01-03")]
    sha = _write_cache(path, rows)
    store = _FakeStore(_table(rows))
    loader = UnlockLoader(path, expected_sha256=sha, store=store)
    # 构造零 IO
    assert loader.load_count == 0
    assert store.ext_calls == []
    assert loader._file_loaded is False
    # preflight：读一次（6 源列投影）；不计入 load_count
    loader.preflight()
    assert loader.load_count == 0
    assert len(store.ext_calls) == 1
    assert store.ext_calls[0][1] == _CACHE_COLUMNS
    # 首次 __call__：整表装载一次 → load_count==1
    ev1 = loader("000001.SZ")
    assert len(ev1) == 1
    assert loader.load_count == 1
    calls_after_first = len(store.ext_calls)
    assert calls_after_first == 2
    # 二次 / 多 symbol：命中内存缓存不增长
    assert loader("000001.SZ") == ev1
    assert loader("000002.SZ")[0].unlock_date.to_ymd() == "20250103"
    assert loader.load_count == 1
    assert len(store.ext_calls) == calls_after_first

    src = _SOURCE_PATH.read_text(encoding="utf-8")
    for forbidden in ("pyarrow.parquet", "parquet_reader", "pandas", "scipy"):
        assert forbidden not in src, forbidden


@pytest.mark.l1
def test_c4_runtime_unlock_loader_assembly(tmp_path, monkeypatch):
    """runtime 装配契约（§3.4.6）：未声明→None；env 覆盖；校验→ConfigError；
    preflight 失败→UnlockDataError 透传；生效值回写 config。"""
    from btf.config.validation import ConfigError
    from btf.runtime._runtime import BTFRuntime

    monkeypatch.delenv("BTFTOOL_UNLOCK_CACHE_PATH", raising=False)
    monkeypatch.delenv("BTFTOOL_UNLOCK_CACHE_SHA256", raising=False)

    def rt(config):
        r = BTFRuntime.__new__(BTFRuntime)
        r.config = config
        r.unlock_loader = None
        r._unlock_loader_resolved = False
        return r

    # 未声明且无 env 覆盖 → None（零读盘）
    assert rt({})._ensure_unlock_loader() is None
    assert rt({"data": {}})._ensure_unlock_loader() is None

    path = tmp_path / "cache.parquet"
    rows = [_row("000001", "2025-01-02")]
    sha = _write_cache(path, rows)

    # 声明合法 → UnlockLoader；preflight 通过；生效值留在 config
    declared = {"data": {"unlock_cache": {"path": str(path), "sha256": sha}}}
    r = rt(declared)
    loader = r._ensure_unlock_loader()
    assert isinstance(loader, UnlockLoader)
    assert loader.cache_path == path
    assert loader.expected_sha256 == sha
    assert r.config["data"]["unlock_cache"] == {
        "path": str(path),
        "sha256": sha,
    }
    assert loader.load_count == 0

    # env 覆盖（无 config 声明亦可）：生效值写回 config
    monkeypatch.setenv("BTFTOOL_UNLOCK_CACHE_PATH", str(path))
    monkeypatch.setenv("BTFTOOL_UNLOCK_CACHE_SHA256", sha)
    r_env = rt({})
    loader_env = r_env._ensure_unlock_loader()
    assert isinstance(loader_env, UnlockLoader)
    assert r_env.config["data"]["unlock_cache"] == {
        "path": str(path),
        "sha256": sha,
    }

    # 非法声明 → ConfigError（文案含 data.unlock_cache）
    for bad in (
        {"data": {"unlock_cache": "not-a-dict"}},
        {"data": {"unlock_cache": {"path": "", "sha256": sha}}},
        {"data": {"unlock_cache": {"path": str(path), "sha256": "XYZ"}}},
        {"data": {"unlock_cache": {"path": str(path)}}},
    ):
        monkeypatch.delenv("BTFTOOL_UNLOCK_CACHE_PATH", raising=False)
        monkeypatch.delenv("BTFTOOL_UNLOCK_CACHE_SHA256", raising=False)
        with pytest.raises(ConfigError, match=r"data\.unlock_cache"):
            rt(bad)._ensure_unlock_loader()

    # preflight 失败（文件缺失）→ UnlockDataError 透传（fail-closed）
    with pytest.raises(UnlockDataError):
        rt(
            {
                "data": {
                    "unlock_cache": {
                        "path": str(tmp_path / "missing.parquet"),
                        "sha256": sha,
                    }
                }
            }
        )._ensure_unlock_loader()


# ============================================================
# C-6：ctx `unlock_schedule` 未来窗口例外
# ============================================================
D1 = TradingDate.from_ymd("20250102")
D2 = TradingDate.from_ymd("20250103")
D_FUTURE = TradingDate.from_ymd("20250630")


class _WinRecorder:
    def __init__(self, events=()):
        self.events = list(events)
        self.calls = []

    def window(self, symbol, end_ymd, horizon):
        self.calls.append((symbol, end_ymd, horizon))
        return list(self.events)


@pytest.mark.l1
def test_c6_ctx_unlock_schedule_future_window_exception():
    ev = UnlockEvent(
        unlock_date=TradingDate.from_ymd("20250630"),
        release_shares=100.0,
        actual_unlock_shares=None,
        release_ratio_float_mv=1.5,
        limit_share_type="首发原股东限售股份",
    )
    rec = _WinRecorder([ev])

    def make(now, phase, tail=D2):
        ctx = StrategyContext(
            now=(lambda: now),
            portfolio=None,
            data={},
            states={},
            history_loader=lambda s: [],
            on_submit_target=lambda t: None,
            on_submit_order=lambda o: None,
            start=D1,
            end=tail,
            unlock_loader=rec,
        )
        ctx._set_phase(phase)
        return ctx

    # on_open / now=None（init 期）/ end > run.end 均不拒（不调用 _guard_*）
    out_open = make(D1, "open").unlock_schedule("000001.SZ", D1)
    out_close = make(D1, "close").unlock_schedule("000001.SZ", D1)
    out_future = make(None, "close", tail=D2).unlock_schedule("000001.SZ", D_FUTURE)
    expected = [
        (
            TradingDate.from_ymd("20250630"),
            {
                "release_shares": 100.0,
                "actual_unlock_shares": None,
                "release_ratio_float_mv": 1.5,
                "limit_share_type": "首发原股东限售股份",
            },
        )
    ]
    assert out_open == expected
    assert out_close == expected
    assert out_future == expected
    assert set(out_open[0][1]) == {
        "release_shares",
        "actual_unlock_shares",
        "release_ratio_float_mv",
        "limit_share_type",
    }
    assert rec.calls == [
        ("000001.SZ", "20250102", 60),
        ("000001.SZ", "20250102", 60),
        ("000001.SZ", "20250630", 60),
    ]
    # 显式 horizon + symbol strip
    rec2 = _WinRecorder([])
    ctx2 = StrategyContext(
        now=lambda: D1,
        portfolio=None,
        data={},
        states={},
        history_loader=lambda s: [],
        on_submit_target=lambda t: None,
        on_submit_order=lambda o: None,
        start=D1,
        end=D2,
        unlock_loader=rec2,
    )
    ctx2._set_phase("open")
    assert ctx2.unlock_schedule(" 000001.SZ ", D1, 30) == []
    assert rec2.calls == [("000001.SZ", "20250102", 30)]


# ============================================================
# C-8：契约 / 指纹 / 披露
# ============================================================
@pytest.mark.l1
def test_c8_extra_tables_schema_and_fingerprint():
    assert len(EXTRA_TABLES_ALLOWED) == 12
    assert "unlock_cache" not in EXTRA_TABLES_ALLOWED
    assert all("unlock" not in t for t in EXTRA_TABLES_ALLOWED)
    assert len(TABLES) == 27
    schema = json.loads(
        (_PACKAGE_ROOT / "schemas" / "backtest.v1.json").read_text(encoding="utf-8")
    )
    data_props = schema["properties"]["data"]["properties"]
    assert "unlock_cache" in data_props
    node = data_props["unlock_cache"]
    assert node["required"] == ["path", "sha256"]
    assert node["additionalProperties"] is False
    assert node["properties"]["sha256"]["pattern"] == "^[0-9a-f]{64}$"
    enum = data_props["extra_tables"]["items"]["enum"]
    assert len(enum) == 12
    assert set(enum) == set(EXTRA_TABLES_ALLOWED)
    assert "margin_detail" in enum

    # 无 external_sources ⟺ 旧 digest（固定夹具手算 sha256）
    tf = TableFingerprint(
        table="daily",
        row_count=3,
        date_min="20240102",
        date_max="20240105",
        sample_hash="deadbeef",
    )
    fp_old = DataVersionFingerprint(tables={"daily": tf})
    h = hashlib.sha256()
    h.update(b"daily")
    h.update(b"3")
    h.update(b"20240102")
    h.update(b"20240105")
    h.update(b"deadbeef")
    assert fp_old.digest == f"sha256:{h.hexdigest()[:16]}"
    assert fp_old.external_sources == {}
    # 有 external_sources → digest 变化且确定性
    sha = UNLOCK_CACHE_DEFAULT_SHA256
    fp_new = DataVersionFingerprint(
        tables={"daily": tf}, external_sources={"unlock_cache": f"sha256:{sha}"}
    )
    fp_new2 = DataVersionFingerprint(
        tables={"daily": tf}, external_sources={"unlock_cache": f"sha256:{sha}"}
    )
    assert fp_new.digest == fp_new2.digest
    assert fp_new.digest != fp_old.digest

    # compute_data_version：声明时 info["external_sources"] 披露；未声明无该键
    from types import SimpleNamespace

    def rt(cfg):
        return SimpleNamespace(
            instruments={"000001.SZ": None},
            config=cfg,
            feed=SimpleNamespace(root=None),
        )

    base_cfg = {}
    declared = {"data": {"unlock_cache": {"path": "D:/some/where/cache.parquet", "sha256": sha}}}
    period = {"start": "2024-01-02", "end": "2024-01-05"}
    info_base = ComponentAssembler(rt(base_cfg)).compute_data_version(period)
    info_decl = ComponentAssembler(rt(declared)).compute_data_version(period)
    assert "external_sources" not in info_base
    assert info_decl["external_sources"] == {
        "unlock_cache": {"path": "D:/some/where/cache.parquet", "sha256": sha}
    }
    assert info_decl["content_hash"] != info_base["content_hash"]


# ============================================================
# C-7：真实缓存只读 parity（l2 + skipif）
# ============================================================
def _map_code(code: str) -> str:
    if code.startswith("920"):
        return "BJ"
    if code.startswith("6"):
        return "SH"
    if code[0] in "023":
        return "SZ"
    if code[0] in "48":
        return "BJ"
    raise AssertionError(code)


@pytest.mark.l2
@requires_unlock_cache
def test_c7_real_cache_readonly_parity():
    loader = UnlockLoader(REAL_CACHE)
    loader.preflight()  # 默认锚点 sha 校验通过
    assert loader.load_count == 0

    source = pq.read_table(REAL_CACHE, columns=list(_CACHE_COLUMNS))
    codes_col = source.column("股票代码").to_pylist()
    dates_col = source.column("解禁时间").to_pylist()
    rel_col = source.column("解禁数量").to_pylist()
    act_col = source.column("实际解禁数量").to_pylist()
    ratio_col = source.column("占解禁前流通市值比例").to_pylist()
    type_col = source.column("限售股类型").to_pylist()
    # 锚点：27,570 行 / 5,331 码（动态从源文件核对，不硬编码于 loader）
    assert source.num_rows == 27_570
    assert len({str(c).strip() for c in codes_col}) == 5_331

    symbols = ["002106.SZ", "603976.SH", "002024.SZ", "300114.SZ"]
    # 含 限售股类型 缺失的动态样本
    missing_idx = next(i for i, v in enumerate(type_col) if v is None)
    missing_sym = (
        f"{str(codes_col[missing_idx]).strip()}.{_map_code(str(codes_col[missing_idx]).strip())}"
    )
    if missing_sym not in symbols:
        symbols.append(missing_sym)

    for sym in symbols:
        code = sym.split(".")[0]
        expected = []
        for i in range(source.num_rows):
            if str(codes_col[i]).strip() != code:
                continue
            expected.append(
                (
                    str(dates_col[i]),
                    rel_col[i],
                    act_col[i],
                    ratio_col[i],
                    type_col[i],
                )
            )
        expected.sort(key=lambda item: item[0])
        events = loader(sym)
        assert len(events) == len(expected), sym
        for ev, (day, rel, act, ratio, typ) in zip(events, expected, strict=True):
            assert ev.unlock_date.to_ymd() == day.replace("-", "")
            for got, raw in (
                (ev.release_shares, rel),
                (ev.actual_unlock_shares, act),
                (ev.release_ratio_float_mv, ratio),
            ):
                if raw is None:
                    assert got is None
                else:
                    assert got == pytest.approx(float(raw), rel=1e-12)
            if typ is None:
                assert ev.limit_share_type is None
            else:
                assert ev.limit_share_type == str(typ).strip()

    # 明确锚点样本：002106.SZ @2010-01-04；603976.SH @2018-08-22/@2020-08-24；
    # 002024.SZ @2024-12-14（周末合法保留）；300114 不 fail-loud 且返回事件
    d_106 = {ev.unlock_date.to_ymd() for ev in loader("002106.SZ")}
    assert "20100104" in d_106
    d_976 = {ev.unlock_date.to_ymd() for ev in loader("603976.SH")}
    assert {"20180822", "20200824"} <= d_976
    d_024 = [ev.unlock_date.to_ymd() for ev in loader("002024.SZ")]
    assert "20241214" in d_024  # 周末事件保留
    assert len(loader("300114.SZ")) >= 1  # 不在 stock_basic 仍可映射
    # 缺失限售股类型样本保留事件（None）
    assert any(ev.limit_share_type is None for ev in loader(missing_sym))
    # 整表只装载一次
    assert loader.load_count == 1
