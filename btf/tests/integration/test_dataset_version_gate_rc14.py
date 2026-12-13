# -*- coding: utf-8 -*-
"""L2 集成：RC-14（2026-10-05）数据版本门禁（`data.dataset.version` 复活）。

- **声明键归位**：`data.dataset.{version,expected_hash,anchor_date}`（schema 现
  可达；原实现读顶层 `data.anchor_date/expected_hash`——在
  `additionalProperties: false` 下**永远无法合法传入** ⇒ 死键）。
- **门禁**（fail-closed）：声明哈希 ⇒ 装配期实算并严格比对；声明水位 ⇒
  实算水位 ≥ 声明；内存 Feed 声明任何版本键 ⇒ 拒（无法校验）。
- **opt-in 零成本**：未声明 ⇒ 不计算、不披露、行为逐位不变。
"""

from __future__ import annotations

import pytest
from btf import registry
from btf.config.paths import MARKET_DATA_DIR
from btf.config.validation import ConfigError
from btf.domain.contracts import CONTRACT_VERSION

from tests.fixtures.scenarios import t_plus1_scenario

pytestmark = [pytest.mark.l2]

ROOT = MARKET_DATA_DIR
requires_mainlib = pytest.mark.skipif(not (ROOT / "daily").is_dir(), reason=f"主库不可用: {ROOT}")

MEM_FEED = "rc14_gate_mem_feed"


# ─────────────────────────────────────────────────────────────
# 一、声明键归位（单元）
# ─────────────────────────────────────────────────────────────
class TestCollectDataVersionLocation:
    def test_reads_dataset_block(self):
        from btf.experiment.manifest import collect_data_version

        dv = collect_data_version(
            {
                "data": {
                    "feed": "tushare_parquet",
                    "dataset": {"anchor_date": "2024-12-31", "expected_hash": "sha256:abc"},
                }
            }
        )
        assert dv["anchor_date"] == "2024-12-31"
        assert dv["content_hash"] == "sha256:abc"

    def test_top_level_fallback_kept(self):
        """兼容旧位（历史产物 / 直调）：顶层仍可读，`dataset.*` 优先。"""
        from btf.experiment.manifest import collect_data_version

        dv = collect_data_version({"data": {"feed": "memory", "expected_hash": "sha256:old"}})
        assert dv["content_hash"] == "sha256:old"
        dv2 = collect_data_version(
            {
                "data": {
                    "feed": "memory",
                    "expected_hash": "sha256:old",
                    "dataset": {"expected_hash": "sha256:new"},
                }
            }
        )
        assert dv2["content_hash"] == "sha256:new"


# ─────────────────────────────────────────────────────────────
# 二、门禁（内存 Feed：声明即拒）
# ─────────────────────────────────────────────────────────────
@pytest.fixture(scope="module")
def mem_feed():
    feed = t_plus1_scenario().feed

    def factory(**_params):
        return feed

    factory.contract_version = CONTRACT_VERSION
    if MEM_FEED not in registry.available(registry.DATA_FEED):
        registry.register(registry.DATA_FEED, MEM_FEED, factory)
    return feed


def _mem_cfg(**dataset) -> dict:
    cfg = {
        "schema_version": "backtest.v1",
        "run": {
            "strategy": "tests.fixtures.buyhold:ConfigBuyHold",
            "params": {"symbol": "000001.SZ", "weight": 0.9},
            "universe": {"source": "explicit", "symbols": ["000001.SZ"]},
            "period": {"start": "2015-01-05", "end": "2015-01-09"},
            "initial_cash": 1_000_000,
        },
        "data": {"feed": MEM_FEED},
        "risk": {"rules": [], "allow_empty_chain": True},
    }
    if dataset:
        cfg["data"]["dataset"] = dataset
    return cfg


class TestMemoryFeedDeclaredRejected:
    def test_declared_on_memory_feed_rejected(self, mem_feed):
        """内存 Feed 无文件指纹 ⇒ 声明版本键即拒（拒绝静默放行）。"""
        from btf.runtime import BTFRuntime

        with pytest.raises(ConfigError, match="内存 Feed"):
            BTFRuntime().load_config(_mem_cfg(version="sha256:whatever")).build()

    def test_undeclared_memory_feed_unchanged(self, mem_feed):
        """opt-in 零成本：未声明 ⇒ 不计算、不披露（行为逐位不变）。"""
        from btf.runtime import BTFRuntime

        rt = BTFRuntime().load_config(_mem_cfg()).build()
        assert not any("数据版本门禁" in n for n in rt.assembly_notes)
        assert rt.run(persist=False).n_days == 5


# ─────────────────────────────────────────────────────────────
# 三、门禁（文件 Feed：一致性 / 水位）
# ─────────────────────────────────────────────────────────────
def _lib_cfg(dataset: dict | None = None) -> dict:
    cfg = {
        "schema_version": "backtest.v1",
        "run": {
            "strategy": "tests.fixtures.buyhold:ConfigBuyHold",
            "params": {"symbol": "000001.SZ", "weight": 0.9},
            "universe": {"source": "explicit", "symbols": ["000001.SZ"]},
            "period": {"start": "2024-01-02", "end": "2024-01-05"},
            "initial_cash": 1_000_000,
        },
        "data": {"feed": "tushare_parquet"},
        "risk": {"rules": [], "allow_empty_chain": True},
    }
    if dataset:
        cfg["data"]["dataset"] = dataset
    return cfg


def _probe_hash() -> str:
    """先不带声明 build 一次 → 取实算 content_hash（门禁的真值来源）。"""
    from btf.runtime import BTFRuntime

    rt = BTFRuntime().load_config(_lib_cfg()).build()
    return str(rt._compute_data_version(rt.config["run"]["period"])["content_hash"])


@requires_mainlib
class TestFileFeedGate:
    def test_hash_match_passes_with_disclosure(self):
        """声明真值 ⇒ 通过 + 装配披露（声明 vs 实算 + 档位）。"""
        from btf.runtime import BTFRuntime

        truth = _probe_hash()
        rt = BTFRuntime().load_config(_lib_cfg({"version": truth})).build()
        joined = " | ".join(rt.assembly_notes)
        assert "数据版本门禁通过" in joined
        assert truth in joined and "档位" in joined

    def test_fingerprint_version_is_v2(self):
        """G3/D6：缺省 meta 档输出 fingerprint_version=2（不含 mtime 口径）。"""
        from btf.runtime import BTFRuntime

        rt = BTFRuntime().load_config(_lib_cfg()).build()
        info = rt._compute_data_version(rt.config["run"]["period"])
        assert info["mode"] == "meta"
        assert info["fingerprint_version"] == 2
        assert all(t["fingerprint_version"] == 2 for t in info["tables_detail"].values())

    def test_manifest_records_mode_and_version(self):
        """manifest.data_version 记录 mode 与 fingerprint_version（旧产物缺键可读）。"""
        from btf.experiment.manifest import collect_data_version

        dv = collect_data_version({"data": {"feed": "tushare_parquet", "fingerprint_mode": "meta"}})
        assert dv["mode"] == "meta"
        assert dv["fingerprint_version"] == 2

    def test_hash_mismatch_rejected(self):
        """声明错哈希 ⇒ ConfigError（拒绝静默换数）。"""
        from btf.runtime import BTFRuntime

        with pytest.raises(ConfigError, match="数据版本门禁未通过"):
            BTFRuntime().load_config(_lib_cfg({"version": "sha256:deadbeef"})).build()

    def test_version_and_expected_hash_conflict_rejected(self):
        """version 与 expected_hash 同时声明且不一致 ⇒ 自相矛盾即拒。"""
        from btf.runtime import BTFRuntime

        with pytest.raises(ConfigError, match="自相矛盾"):
            BTFRuntime().load_config(
                _lib_cfg({"version": "sha256:aaa", "expected_hash": "sha256:bbb"})
            ).build()

    def test_anchor_beyond_period_end_clamped_passes(self):
        """**P16 ③（19 号 §165）**：声明水位超区间末 ⇒ 夹取后必须通过。

        『跑 2016 却声明 2026-09-18』的历史配置（17 个 L2 run）旧实现会被
        夹取后的实际水位误判为滞后；新口径**双向夹取**后两端同值 ⇒ 通过。
        """
        from btf.runtime import BTFRuntime

        rt = BTFRuntime().load_config(_lib_cfg({"anchor_date": "2099-12-31"})).build()
        joined = " | ".join(rt.assembly_notes)
        assert "数据版本门禁通过" in joined
        assert "夹取" in joined

    def test_anchor_within_watermark_passes(self):
        """声明水位 ≤ 实算 ⇒ 通过（数据已更新到声明水位之上）。"""
        from btf.runtime import BTFRuntime

        rt = BTFRuntime().load_config(_lib_cfg({"anchor_date": "2020-01-01"})).build()
        assert any("数据版本门禁通过" in n for n in rt.assembly_notes)


#: ETF（510300.SH）——`daily_table_of` 映射到 `fund_daily`（MM-7 判据）
ETF = "510300.SH"


def _etf_cfg(dataset: dict | None = None) -> dict:
    cfg = _lib_cfg(dataset)
    # P17 / §163 C-2：ETF 宇宙必须走 mixed（tushare_parquet 仅 daily，
    # 装配期已 fail-closed；本测试验证的是 ETF 表集与门禁同源）。
    cfg["data"]["feed"] = "mixed"
    cfg["run"]["params"]["symbol"] = ETF
    cfg["run"]["universe"] = {"source": "explicit", "symbols": [ETF]}
    return cfg


@requires_mainlib
class TestGateTableSetMatchesActualUse:
    """MM-7 顺序订正：门禁算哈希的表集必须 = **实际用表**（不是 ``daily``）。

    缺陷（实测发现）：`_guard_dataset_version` 原在 `_resolve_instruments`
    之前调用，`_data_tables()` 因宇宙为空退化为字面 `{"daily"}`；ETF 宇宙
    实际读 `fund_daily` ⇒ 门禁实算哈希与 `bt dataset freeze`/manifest 的
    指纹**不同源**，「把冻结值钉进配置」必然报不匹配（冻结不可用）。
    纯股票宇宙两套表集恰好重合，故历史上从未暴露。
    """

    def test_gate_accepts_freeze_fingerprint_for_etf(self):
        from btf.runtime import BTFRuntime

        frozen = BTFRuntime().load_config(_etf_cfg()).build().dataset_fingerprint()
        assert "fund_daily" in frozen["tables"], frozen["tables"]
        assert "daily" not in frozen["tables"], f"ETF 宇宙的表集含 daily：{frozen['tables']}"
        rt = (
            BTFRuntime()
            .load_config(
                _etf_cfg(
                    {
                        # 冻结清单里的 fast/meta 值——门禁须接受"同源实算"的结果
                        "expected_hash": frozen["content_hash"],
                        "anchor_date": "2024-01-01",
                    }
                )
            )
            .build()
        )
        assert any("数据版本门禁通过" in n for n in rt.assembly_notes)


# ─────────────────────────────────────────────────────────────
# 四、REQ-20261213-02（OBS-20261212-18）：source=index ⇒ index_weight 入表集
# ─────────────────────────────────────────────────────────────
def _index_cfg() -> dict:
    """`source=index`（hs300）配置——门槛/冻结/manifest 须**同一表集**。"""
    return {
        "schema_version": "backtest.v1",
        "run": {
            "strategy": "tests.fixtures.monthly_equal:MonthlyEqualWeight",
            "params": {},
            "universe": {"source": "index", "index": "hs300"},
            "period": {"start": "2019-01-01", "end": "2019-06-30"},
            "initial_cash": 1_000_000.0,
        },
        "data": {"feed": "tushare_parquet", "feed_params": {"root": str(ROOT)}},
        "risk": {"rules": [], "allow_empty_chain": True},
        "execution": {"handler": "next_open", "cost_model": "zero", "rebalancer": "full"},
    }


@requires_mainlib
class TestIndexUniverseCoversIndexWeight:
    """T11：`source=index` 的表集含 `index_weight`，且门禁 ≡ 冻结清单同源。

    缺口（OBS-20261212-18）：成分宇宙的持仓由 `index_weight` 月末快照决定，
    旧实现表集永不含该表 ⇒ 两次权重快照不同的 run 可能共享同一 `data_version`。
    """

    def test_t11_gate_and_freeze_same_table_set(self):
        from btf.runtime import BTFRuntime

        rt = BTFRuntime().load_config(_index_cfg()).build()
        gate_tables = rt._data_tables()
        frozen = rt.dataset_fingerprint()
        assert "index_weight" in gate_tables, gate_tables
        assert gate_tables == frozen["tables"], (gate_tables, frozen["tables"])
        assert "index_weight" in frozen["tables"]
