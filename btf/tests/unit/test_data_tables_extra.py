# -*- coding: utf-8 -*-
"""REQ-20261213-02：btf 指纹表集扩展（`index_weight` 条件纳入 + `data.extra_tables`）。

纯离线（桩 runtime + 临时目录 parquet 桩；**不读** `D:\\全量数据`）：

| # | 断言 |
|---|---|
| T1 | 纯股票 explicit 表集与改动前**逐字相等**（硬编码快照） |
| T2 | ETF explicit 含 `fund_daily`/`fund_basic`、不含 `index_weight` |
| T3 | `source=index` ⇒ 纳入 `index_weight`；缺省/`run.universe` 缺省 ⇒ 不纳入 |
| T4 | **负向**：explicit 含 `000300.SH` ⇒ 含 `index_daily`、**不含** `index_weight` |
| T5 | `extra_tables:[index_daily]` 生效、排序稳定、无重复；与 benchmark 并存仍单例 |
| T6 | **负向**：非白名单表（runtime 路径）⇒ `ConfigError`（文案含白名单） |
| T7 | Schema 路径：白名单通过、非白名单/重复项拒（`validate` 真源） |
| T8 | **声明即契约**：缺文件 / 零行 / 内存 Feed ⇒ `ConfigError` |
| T9 | `EXTRA_TABLES_ALLOWED` 与 Schema `enum` **双向同源**（防两处漂移） |
| T10 | `anchor_date` 水位：`min(daily, index_daily)`；`index_weight` **不入**水位 |
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from btf.config.paths import PACKAGE_ROOT
from btf.config.validation import ConfigError, validate
from btf.data.tables_meta import EXTRA_TABLES_ALLOWED
from btf.runtime.component_assembler import _PRICE_TABLES, ComponentAssembler, _price_anchor

STOCK = "600519.SH"
ETF = "510300.SH"
INDEX = "000300.SH"


class _Feed:
    """最小 Feed 桩：`root=None` 即内存 Feed（无文件主库）。"""

    def __init__(self, root: Path | None = None) -> None:
        self.root = root


def _rt(symbols: list[str], config: dict, root: Path | None = None) -> SimpleNamespace:
    """最小 runtime 桩（`data_tables()` 只用到 instruments/config/feed 三成员）。"""
    return SimpleNamespace(instruments={s: None for s in symbols}, config=config, feed=_Feed(root))


def _write(table: str, root: Path, rows: int, *, year: int = 2024) -> Path:
    """按 by_year 布局写一个 parquet 桩（`rows=0` 即零行表）。"""
    import pyarrow as pa
    import pyarrow.parquet as pq

    folder = root / table
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{year}.parquet"
    pq.write_table(
        pa.table(
            {
                "trade_date": pa.array([f"{year}0102"] * rows, type=pa.string()),
                "ts_code": pa.array([INDEX] * rows, type=pa.string()),
            }
        ),
        path,
    )
    return path


def _write_single(table: str, root: Path, rows: int) -> Path:
    """按 SINGLE 布局写一个 parquet 桩（`{table}/{table}.parquet`）。"""
    import pyarrow as pa
    import pyarrow.parquet as pq

    folder = root / table
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{table}.parquet"
    pq.write_table(
        pa.table({"index_code": pa.array(["801010.SI"] * rows, type=pa.string())}),
        path,
    )
    return path


class _AssemblerRT:
    """`compute_data_version` 所需的最小 runtime 桩（含 `_data_tables`）。"""

    def __init__(self, symbols: list[str], config: dict, root: Path | None) -> None:
        self.instruments = {s: None for s in symbols}
        self.config = config
        self.feed = _Feed(root)
        self.data_fingerprint_seconds = 0.0

    def _data_tables(self) -> list[str]:
        return ComponentAssembler(self).data_tables()


# ─────────────────────────────────────────────────────────────
# T1/T2：既有表集逐字不变（纯股票 / ETF）
# ─────────────────────────────────────────────────────────────
class TestExistingTableSetsUnchanged:
    def test_t1_stock_explicit_verbatim(self):
        """纯股票 explicit 表集与 HEAD 逐字相等（改动前实测快照）。"""
        assert ComponentAssembler(_rt([STOCK], {})).data_tables() == [
            "adj_factor",
            "daily",
            "etf_limit",
            "stk_limit",
            "stock_basic",
            "suspend_d",
        ]

    def test_t2_etf_explicit_verbatim(self):
        """ETF explicit：`fund_daily`/`fund_basic` 在位、无 `daily`/`index_weight`。"""
        tables = ComponentAssembler(_rt([ETF], {})).data_tables()
        assert tables == [
            "adj_factor",
            "etf_limit",
            "fund_basic",
            "fund_daily",
            "stk_limit",
            "stock_basic",
            "suspend_d",
        ]
        assert "index_weight" not in tables


# ─────────────────────────────────────────────────────────────
# T3/T4：`index_weight` 的纳入对象是**宇宙来源**，不是标的类型
# ─────────────────────────────────────────────────────────────
class TestIndexWeightCondition:
    def test_t3_source_index_includes_index_weight(self):
        """`source=index`（hs300）+ benchmark ⇒ 含 `index_weight`（OBS-18 靶心）。"""
        cfg = {
            "run": {"universe": {"source": "index", "index": "hs300"}},
            "report": {"benchmark": INDEX},
        }
        tables = ComponentAssembler(_rt([STOCK, "000001.SZ"], cfg)).data_tables()
        assert "index_weight" in tables
        assert "index_daily" in tables

    @pytest.mark.parametrize("cfg", [{}, {"run": {}}, {"run": {"universe": {}}}])
    def test_t3b_missing_universe_defaults_explicit(self, cfg):
        """`run.universe` 缺省 ⇒ 与 resolver 同缺省 explicit（**不**纳入）。"""
        assert "index_weight" not in ComponentAssembler(_rt([STOCK], cfg)).data_tables()

    def test_t4_explicit_index_code_not_included(self):
        """**负向**：explicit 含指数码 ⇒ 含 `index_daily`、**不含** `index_weight`。

        这类 run 只把指数当交易标的读价（OBS-20261212-23 已禁的绕法），
        **从不读** `index_weight`——纳入即无谓改写其指纹。
        """
        cfg = {
            "run": {"universe": {"source": "explicit", "symbols": [INDEX]}},
            "report": {"benchmark": INDEX},
        }
        tables = ComponentAssembler(_rt([INDEX], cfg)).data_tables()
        assert "index_daily" in tables
        assert "index_weight" not in tables
        # 实测口径：单指数码宇宙的价格表集只有 index_daily（无 daily）
        assert tables == [
            "adj_factor",
            "etf_limit",
            "index_daily",
            "stk_limit",
            "stock_basic",
            "suspend_d",
        ]


# ─────────────────────────────────────────────────────────────
# T5：`data.extra_tables` 生效 / 去重 / 排序
# ─────────────────────────────────────────────────────────────
class TestExtraTablesDeclared:
    def test_t5_declared_table_merged_sorted_unique(self, tmp_path):
        _write("index_daily", tmp_path, 3)
        cfg = {"data": {"extra_tables": ["index_daily"]}}
        tables = ComponentAssembler(_rt([STOCK], cfg, tmp_path)).data_tables()
        assert tables == [
            "adj_factor",
            "daily",
            "etf_limit",
            "index_daily",
            "stk_limit",
            "stock_basic",
            "suspend_d",
        ]
        assert tables == sorted(tables)
        assert len(tables) == len(set(tables))

    def test_t5b_benchmark_plus_declared_single(self, tmp_path):
        """`report.benchmark` 已纳入 `index_daily` 时重复声明 ⇒ 幂等单例。"""
        _write("index_daily", tmp_path, 3)
        cfg = {"data": {"extra_tables": ["index_daily"]}, "report": {"benchmark": INDEX}}
        tables = ComponentAssembler(_rt([STOCK], cfg, tmp_path)).data_tables()
        assert tables.count("index_daily") == 1


# ─────────────────────────────────────────────────────────────
# T6/T7：白名单双路径（runtime 常量 / Schema enum）
# ─────────────────────────────────────────────────────────────
class TestWhitelistRejected:
    def test_t6_unknown_table_rejected_runtime(self):
        # REQ-20261217-02：moneyflow 已进白名单（9 表）；改用仍未入白名单的 new_share
        cfg = {"data": {"extra_tables": ["new_share"]}}
        with pytest.raises(ConfigError) as exc:
            ComponentAssembler(_rt([STOCK], cfg)).data_tables()
        text = str(exc.value)
        assert "new_share" in text
        assert "白名单" in text
        for name in sorted(EXTRA_TABLES_ALLOWED):
            assert name in text

    def test_t6b_base_table_rejected_runtime(self):
        """基础表（白名单外）一律拒——声明不能绕过既有表集分支。"""
        cfg = {"data": {"extra_tables": ["daily"]}}
        with pytest.raises(ConfigError) as exc:
            ComponentAssembler(_rt([STOCK], cfg)).data_tables()
        assert "不在白名单" in str(exc.value)
        assert "基础表无需声明" in str(exc.value)

    def test_t6c_non_string_rejected_runtime(self):
        cfg = {"data": {"extra_tables": ["index_daily", 3]}}
        with pytest.raises(ConfigError, match="字符串数组"):
            ComponentAssembler(_rt([STOCK], cfg)).data_tables()


MINIMAL = """\
schema_version: "backtest.v1"
run:
  strategy: "tests.fixtures.buyhold:ConfigBuyHold"
  period: {start: "2015-01-05", end: "2015-01-09"}
data:
  feed: "memory"
"""


def _minimal_cfg() -> dict:
    from btf.config.loader import load_config

    return load_config(MINIMAL)


class TestSchemaPath:
    """`bt config-check` 与 `bt run` 双路径同源（Schema enum ↔ Python 常量）。"""

    def test_t7_unknown_rejected_by_schema(self):
        cfg = _minimal_cfg()
        cfg["data"]["extra_tables"] = ["new_share"]
        with pytest.raises(ConfigError) as exc:
            validate(cfg)
        assert "extra_tables" in str(exc.value)

    @pytest.mark.parametrize("name", sorted(EXTRA_TABLES_ALLOWED))
    def test_t7b_whitelisted_passes_schema(self, name):
        cfg = _minimal_cfg()
        cfg["data"]["extra_tables"] = [name]
        validate(cfg)

    def test_t7c_duplicate_rejected_by_schema(self):
        """`uniqueItems`：重复声明即拒（否则同一表在两处口径下易被误读）。"""
        cfg = _minimal_cfg()
        cfg["data"]["extra_tables"] = ["index_daily", "index_daily"]
        with pytest.raises(ConfigError) as exc:
            validate(cfg)
        assert "extra_tables" in str(exc.value)


# ─────────────────────────────────────────────────────────────
# T8：声明即契约（缺文件 / 零行 / 内存 Feed 一律拒）
# ─────────────────────────────────────────────────────────────
class TestDeclaredIsContract:
    def test_t8_missing_file_rejected(self, tmp_path):
        cfg = {"data": {"extra_tables": ["index_daily"]}}
        with pytest.raises(ConfigError) as exc:
            ComponentAssembler(_rt([STOCK], cfg, tmp_path)).data_tables()
        text = str(exc.value)
        assert "index_daily" in text
        assert "不存在或零行" in text
        assert str(tmp_path) in text

    def test_t8b_zero_rows_rejected(self, tmp_path):
        _write("index_daily", tmp_path, 0)
        cfg = {"data": {"extra_tables": ["index_daily"]}}
        with pytest.raises(ConfigError) as exc:
            ComponentAssembler(_rt([STOCK], cfg, tmp_path)).data_tables()
        assert "不存在或零行" in str(exc.value)

    def test_t8c_memory_feed_rejected(self):
        cfg = {"data": {"extra_tables": ["index_daily"]}}
        with pytest.raises(ConfigError, match="内存 Feed"):
            ComponentAssembler(_rt([STOCK], cfg, None)).data_tables()

    def test_t8d_memory_feed_real_path_rejected(self):
        """**R1-1**：内存 Feed + 声明 ⇒ `compute_data_version()` 真实路径即拒。

        旧实现该函数在 `root is None` 时**早退**返回 in-memory 字典，
        `data_tables()`（唯一守卫入口）永不被调用 ⇒ `bt run`（`feed: memory`）
        会静默忽略声明。修复后在早退前复用 `_declared_extra_tables()` 守卫。
        """
        cfg = {"data": {"extra_tables": ["index_daily"]}}
        with pytest.raises(ConfigError, match="内存 Feed 无文件主库"):
            ComponentAssembler(_rt([STOCK], cfg, None)).compute_data_version(
                {"start": "2024-01-02", "end": "2024-01-05"}
            )


# ─────────────────────────────────────────────────────────────
# T9：白名单单一真源（常量 ↔ Schema enum）
# ─────────────────────────────────────────────────────────────
class TestWhitelistSingleSource:
    def test_t9_schema_enum_equals_constant_both_ways(self):
        schema = json.loads(
            (PACKAGE_ROOT / "schemas" / "backtest.v1.json").read_text(encoding="utf-8")
        )
        node = schema["properties"]["data"]["properties"]["extra_tables"]
        assert node["type"] == "array"
        assert node["uniqueItems"] is True
        assert set(node["items"]["enum"]) == set(EXTRA_TABLES_ALLOWED)


# ─────────────────────────────────────────────────────────────
# T10：`anchor_date` 水位（A3：维持 `_PRICE_TABLES`，只披露不改成员）
# ─────────────────────────────────────────────────────────────
class TestAnchorDate:
    def test_t10_anchor_takes_min_of_price_tables(self, tmp_path):
        """声明 `index_daily` ⇒ 水位取 `min(daily, index_daily)`（滞后计入）。"""
        _write("index_daily", tmp_path, 2)
        cfg = {"data": {"extra_tables": ["index_daily"]}}
        tables = ComponentAssembler(_rt([STOCK], cfg, tmp_path)).data_tables()
        assert "index_daily" in tables
        detail = {
            "daily": {"date_max": "20241231"},
            "index_daily": {"date_max": "20241129"},
            "index_weight": {"date_max": "20240101"},
        }
        assert _price_anchor(detail, "20250101") == "20241129"

    def test_t10b_index_weight_never_in_watermark(self):
        """`index_weight` 是成分快照、不是行情——永**不入**水位集合。"""
        assert "index_weight" not in _PRICE_TABLES
        detail = {
            "daily": {"date_max": "20241231"},
            "index_weight": {"date_max": "20240101"},
        }
        assert _price_anchor(detail, "") == "20241231"

    def test_t10c_undeclared_anchor_unchanged(self):
        assert _price_anchor({"daily": {"date_max": "20241231"}}, "20250101") == "20241231"


# ─────────────────────────────────────────────────────────────
# T11/T12/T13：REQ-20261216-01 新 5 表（白名单 / SINGLE 布局 / 指纹 / fast 档修复）
# ─────────────────────────────────────────────────────────────
NEW_TABLES = (
    "daily_basic",
    "fina_indicator",
    "income",
    "index_member_hist",
    "index_classify",
)


class TestReq20261216NewTables:
    def test_t11_new_tables_whitelisted_and_declared(self, tmp_path):
        for name in NEW_TABLES:
            assert name in EXTRA_TABLES_ALLOWED
        _write("income", tmp_path, 2, year=2024)
        _write("daily_basic", tmp_path, 2, year=2024)
        _write("fina_indicator", tmp_path, 2, year=2024)
        _write_single("index_member_hist", tmp_path, 2)
        _write_single("index_classify", tmp_path, 2)
        cfg = {"data": {"extra_tables": list(NEW_TABLES)}}
        tables = ComponentAssembler(_rt([STOCK], cfg, tmp_path)).data_tables()
        for name in NEW_TABLES:
            assert name in tables
        # 新表永不入水位（`_PRICE_TABLES` 不改）
        for name in NEW_TABLES:
            assert name not in _PRICE_TABLES
        detail = {
            "daily": {"date_max": "20241231"},
            "income": {"date_max": "20200101"},
            "daily_basic": {"date_max": "20200101"},
            "index_member_hist": {"date_max": "20200101"},
        }
        assert _price_anchor(detail, "20250101") == "20241231"

    def test_t12_compute_data_version_meta_includes_new_tables(self, tmp_path):
        _write("daily", tmp_path, 2, year=2024)
        _write("income", tmp_path, 2, year=2024)
        _write("daily_basic", tmp_path, 2, year=2024)
        _write("fina_indicator", tmp_path, 2, year=2024)
        _write_single("index_member_hist", tmp_path, 2)
        _write_single("index_classify", tmp_path, 2)
        cfg = {"data": {"extra_tables": list(NEW_TABLES)}}
        rt = _AssemblerRT([STOCK], cfg, tmp_path)
        info = ComponentAssembler(rt).compute_data_version(
            {"start": "2024-01-02", "end": "2024-01-05"}
        )
        assert info["mode"] == "meta"
        detail = info["tables_detail"]
        for name in NEW_TABLES:
            assert name in info["tables"]
            assert detail[name]["row_count"] == 2
        # 水位只取 _PRICE_TABLES（daily）——新表不参与
        assert info["anchor_date"] == "20240102"
        # 未声明 extra_tables 的既有纯股票表集逐字不变（T1/T2 守卫）
        assert ComponentAssembler(_rt([STOCK], {})).data_tables() == [
            "adj_factor",
            "daily",
            "etf_limit",
            "stk_limit",
            "stock_basic",
            "suspend_d",
        ]

    def test_t13_version_fast_static_table_content_sensitive(self, tmp_path):
        import pyarrow as pa
        import pyarrow.parquet as pq
        from btf.data.version import compute

        folder = tmp_path / "index_classify"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "index_classify.parquet"
        pq.write_table(
            pa.table(
                {
                    "index_code": ["801010.SI", "801020.SI"],
                    "industry_name": ["银行", "化工"],
                }
            ),
            path,
        )
        fp1 = compute(["index_classify"], tmp_path, mode="fast")
        pq.write_table(
            pa.table(
                {
                    "index_code": ["801010.SI", "801020.SI"],
                    "industry_name": ["银行", "煤炭"],
                }
            ),
            path,
        )
        fp2 = compute(["index_classify"], tmp_path, mode="fast")
        assert fp1.tables["index_classify"].sample_hash != fp2.tables["index_classify"].sample_hash
        fp3 = compute(["index_classify"], tmp_path, mode="fast")
        assert fp3.tables["index_classify"].sample_hash == fp2.tables["index_classify"].sample_hash


# ─────────────────────────────────────────────────────────────
# REQ-20261222-01：新 2 表（top_list / stk_holdertrade）白名单/指纹切面（U9）
# ─────────────────────────────────────────────────────────────
NEW_TABLES_20261222 = (
    "top_list",
    "stk_holdertrade",
)


class TestReq20261222NewTables:
    def test_t14_new_tables_whitelisted_and_declared(self, tmp_path):
        """两新表 ∈ 白名单；声明后 `data_tables()` 含之；不入 `_PRICE_TABLES` 水位。"""
        for name in NEW_TABLES_20261222:
            assert name in EXTRA_TABLES_ALLOWED
        _write("top_list", tmp_path, 2, year=2024)
        _write("stk_holdertrade", tmp_path, 2, year=2024)
        cfg = {"data": {"extra_tables": list(NEW_TABLES_20261222)}}
        tables = ComponentAssembler(_rt([STOCK], cfg, tmp_path)).data_tables()
        for name in NEW_TABLES_20261222:
            assert name in tables
            assert name not in _PRICE_TABLES
        # 水位仍只取 _PRICE_TABLES（daily）；新表不参与
        detail = {
            "daily": {"date_max": "20241231"},
            "top_list": {"date_max": "20240101"},
            "stk_holdertrade": {"date_max": "20240101"},
        }
        assert _price_anchor(detail, "20250101") == "20241231"
