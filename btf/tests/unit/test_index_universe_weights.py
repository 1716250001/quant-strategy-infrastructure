# -*- coding: utf-8 -*-
"""L1：指数权重投影（REQ-20261212-01；全离线，`tmp_path` 造 index_weight）。

T1 键语义（首月无键 / 中间月缺快照键仍在 / 末月键在）
T2 归一化（`|Σ-1| ≤ 1e-9` + 与夹具原始行独立复算逐键一致）
T3 过滤 null / 0 / 负值（dropped 计数、只含正值码）
T4 主键重复 ⇒ fail-loud（消息含指数码 / 成分码 / 日期）
T5 确定性（乱序行、重复调用、新实例；键与码升序）
T6 `weights.keys() ⊆ {m | codes[m] 非空}`
T7 单次读盘（spy `YearTableStore.read_file` 恰 1 次，列含 weight）
T8 镜像缺 weight 列 ⇒ RuntimeError（含「缺列」「weight」）
T9 meta 七字段（rows=5 / dropped=2 / valid_rows=3；raw_sum == 原始值之和）
T10 快照全 null ⇒ 该月无键 + WARN；meta valid_rows=0、raw_sum=0
T11 非法 `trade_date` fail-loud（`"2018 131"` / `"20180230"` / 长度或非数字）⇒
    `RuntimeError`（含 index_code/con_code/trade_date/原因）；合法 8 位日期正常通过
    （REQ-20261215-04，`TestTradeDateGuard`）
"""

from __future__ import annotations

import logging
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from btf.data.core import YearTableStore
from btf.data.index_universe import IndexUniverseProvider

pytestmark = [pytest.mark.l1]

IDX = "000300.SH"
OTHER = "000905.SH"

#: 基础夹具：20160129 / 20160229 / 20160429（**缺 201603**——中间月无当月快照）
BASE_ROWS = [
    (IDX, "000001.SZ", "20160129", 10.0),
    (IDX, "000002.SZ", "20160129", 30.0),
    (IDX, "000003.SZ", "20160129", 60.0),
    (IDX, "000002.SZ", "20160229", 20.0),
    (IDX, "000003.SZ", "20160229", 30.0),
    (IDX, "000004.SZ", "20160229", 50.0),
    (IDX, "000001.SZ", "20160429", 40.0),
    (IDX, "000003.SZ", "20160429", 60.0),
]

_COLS = ("index_code", "con_code", "trade_date", "weight")


def _write(
    root: Path,
    rows: list[tuple[str, str, str, float | None]],
    *,
    columns: tuple[str, ...] = _COLS,
) -> None:
    d = root / "index_weight"
    d.mkdir(parents=True, exist_ok=True)
    data = {
        "index_code": pa.array([r[0] for r in rows], type=pa.large_string()),
        "con_code": pa.array([r[1] for r in rows], type=pa.large_string()),
        "trade_date": pa.array([r[2] for r in rows], type=pa.large_string()),
        "weight": pa.array([r[3] for r in rows], type=pa.float64()),
    }
    pq.write_table(pa.table({c: data[c] for c in columns}), d / "index_weight.parquet")


def _recompute(
    rows: list[tuple[str, str, str, float | None]], index_code: str, snapshot: str
) -> dict[str, float]:
    """直读夹具原始行独立复算（**禁自证**：不 import provider 内部状态）。"""
    raw = {
        con: w
        for ic, con, day, w in rows
        if ic == index_code and day == snapshot and w is not None and w > 0
    }
    total = 0.0
    for con in sorted(raw):
        total += float(raw[con])
    return {con: float(raw[con]) / total for con in sorted(raw)}


class TestKeySemantics:
    def test_t1_month_keys_and_missing_months(self, tmp_path):
        """T1：201601 无键；201603/201604 键在且 snapshot=20160229；201605 在。"""
        _write(tmp_path, BASE_ROWS)
        weights, meta = IndexUniverseProvider(tmp_path).monthly_weights(IDX, "20160101", "20160531")
        assert set(weights) == {"201602", "201603", "201604", "201605"}
        by_month = {row["month"]: row for row in meta}
        assert by_month["201601"]["snapshot"] == "-"
        assert by_month["201601"]["rows"] == 0
        assert by_month["201603"]["snapshot"] == "20160229"
        assert by_month["201604"]["snapshot"] == "20160229"
        assert by_month["201602"]["snapshot"] == "20160129"
        assert by_month["201605"]["snapshot"] == "20160429"
        assert len(meta) == 5  # 逐月一条（含无键月）

    def test_t6_keys_subset_of_nonempty_codes(self, tmp_path):
        """T6：weights 键集 ⊆ 名单非空月（空列表月不得出现 weights 键）。"""
        _write(tmp_path, BASE_ROWS)
        provider = IndexUniverseProvider(tmp_path)
        weights, _ = provider.monthly_weights(IDX, "20160101", "20160531")
        codes = provider.monthly_codes(IDX, "20160101", "20160531")
        assert set(weights) <= {m for m, c in codes.items() if c}
        assert codes["201601"] == [] and "201601" not in weights


class TestNormalization:
    def test_t2_normalized_matches_independent_recompute(self, tmp_path):
        """T2：每键 |Σ-1| ≤ 1e-9，且逐键逐码 == 独立复算（非自证）。"""
        _write(tmp_path, BASE_ROWS)
        weights, _ = IndexUniverseProvider(tmp_path).monthly_weights(IDX, "20160101", "20160531")
        for month, got in weights.items():
            total = 0.0
            for con in sorted(got):
                total += got[con]
            assert abs(total - 1.0) <= 1e-9, month
            chosen = {
                "201602": "20160129",
                "201603": "20160229",
                "201604": "20160229",
                "201605": "20160429",
            }[month]
            assert got == _recompute(BASE_ROWS, IDX, chosen), month


class TestFiltering:
    def test_t3_null_zero_negative_dropped(self, tmp_path):
        """T3：null / 0 / 负值剔除；归一后只含正值码；dropped=3。"""
        rows = [
            (OTHER, "000001.SZ", "20160129", 10.0),
            (OTHER, "000002.SZ", "20160129", None),
            (OTHER, "000003.SZ", "20160129", 0.0),
            (OTHER, "000004.SZ", "20160129", -5.0),
            (OTHER, "000005.SZ", "20160129", 40.0),
        ]
        _write(tmp_path, rows)
        weights, meta = IndexUniverseProvider(tmp_path).monthly_weights(
            OTHER, "20160201", "20160229"
        )
        assert set(weights["201602"]) == {"000001.SZ", "000005.SZ"}
        assert weights["201602"]["000001.SZ"] == pytest.approx(0.2)
        assert weights["201602"]["000005.SZ"] == pytest.approx(0.8)
        row = meta[0]
        assert row["month"] == "201602"
        assert row["valid_rows"] == 2
        assert row["dropped"] == 3
        assert row["raw_sum"] == 50.0

    def test_t10_all_null_month_has_no_key_and_warns(self, tmp_path, caplog):
        """T10：快照全 null ⇒ 无键 + WARN；meta valid_rows=0、raw_sum=0。"""
        rows = [
            (IDX, "000001.SZ", "20160129", None),
            (IDX, "000002.SZ", "20160129", None),
        ]
        _write(tmp_path, rows)
        with caplog.at_level(logging.WARNING, logger="btf.data.index_universe"):
            weights, meta = IndexUniverseProvider(tmp_path).monthly_weights(
                IDX, "20160201", "20160229"
            )
        assert "201602" not in weights
        row = meta[0]
        assert row["snapshot"] == "20160129"
        assert row["rows"] == 2
        assert row["valid_rows"] == 0
        assert row["raw_sum"] == 0.0
        assert row["dropped"] == 2
        warned = " ".join(r.getMessage() for r in caplog.records)
        assert "valid_rows=0" in warned and "201602" in warned


class TestFailLoud:
    def test_t4_duplicate_primary_key_raises(self, tmp_path):
        """T4：同 (index_code, con_code, trade_date) 多行 ⇒ 抛错（含三元信息）。"""
        rows = [
            (IDX, "000001.SZ", "20160129", 10.0),
            (IDX, "000001.SZ", "20160129", 12.0),
        ]
        _write(tmp_path, rows)
        provider = IndexUniverseProvider(tmp_path)
        with pytest.raises(RuntimeError) as ei:
            provider.monthly_weights(IDX, "20160201", "20160229")
        msg = str(ei.value)
        assert IDX in msg and "000001.SZ" in msg and "20160129" in msg
        assert "主键重复" in msg

    def test_t8_mirror_without_weight_column_raises(self, tmp_path):
        """T8：镜像仅 3 列 ⇒ RuntimeError（含「缺列」「weight」）。"""
        _write(tmp_path, [(IDX, "000001.SZ", "20160129", 10.0)])
        # 重写为 3 列（模拟未含 weight 的镜像语料）
        d = tmp_path / "index_weight" / "index_weight.parquet"
        t = pq.read_table(d).drop_columns(["weight"])
        pq.write_table(t, d)
        provider = IndexUniverseProvider(tmp_path)
        with pytest.raises(RuntimeError) as ei:
            provider.monthly_weights(IDX, "20160201", "20160229")
        msg = str(ei.value)
        assert "缺列" in msg and "weight" in msg
        assert "镜像需含 weight" in msg


class TestDeterminism:
    def test_t5_shuffled_rows_and_repeat_calls_equal(self, tmp_path):
        """T5：乱序写盘 / 同实例两次 / 新实例 ⇒ 逐键逐值完全相等；键码升序。"""
        _write(tmp_path, BASE_ROWS)
        shuffled = tmp_path / "shuffled"
        _write(shuffled, list(reversed(BASE_ROWS)))
        provider = IndexUniverseProvider(tmp_path)
        first, _ = provider.monthly_weights(IDX, "20160101", "20160531")
        second, _ = provider.monthly_weights(IDX, "20160101", "20160531")
        fresh, _ = IndexUniverseProvider(shuffled).monthly_weights(IDX, "20160101", "20160531")
        assert first == second == fresh
        assert list(first) == sorted(first)
        for month, per_code in first.items():
            assert list(per_code) == sorted(per_code), month


class TestSingleRead:
    def test_t7_read_file_called_once_with_weight(self, tmp_path, monkeypatch):
        """T7：名单 + 权重共用同一次读盘（`read_file` 恰 1 次；列含 weight）。"""
        _write(tmp_path, BASE_ROWS)
        calls: list[tuple[str, tuple[str, ...]]] = []
        original = YearTableStore.read_file

        def _spy(self, table, *, year=None, columns=None):
            calls.append((table, tuple(columns or ())))
            return original(self, table, year=year, columns=columns)

        monkeypatch.setattr(YearTableStore, "read_file", _spy)
        provider = IndexUniverseProvider(tmp_path)
        provider.monthly_codes(IDX, "20160101", "20160531")
        provider.monthly_weights(IDX, "20160101", "20160531")
        assert len(calls) == 1
        assert calls[0][0] == "index_weight"
        assert "weight" in calls[0][1]


class TestMetaFields:
    def test_t9_meta_seven_fields(self, tmp_path):
        """T9：meta 七字段逐项断言（rows=5 / dropped=2 / valid_rows=3）。"""
        rows = [
            (IDX, "000001.SZ", "20160129", 10.0),
            (IDX, "000002.SZ", "20160129", 20.0),
            (IDX, "000003.SZ", "20160129", 30.0),
            (IDX, "000004.SZ", "20160129", None),
            (IDX, "000005.SZ", "20160129", 0.0),
        ]
        _write(tmp_path, rows)
        _, meta = IndexUniverseProvider(tmp_path).monthly_weights(IDX, "20160201", "20160229")
        row = meta[0]
        assert set(row) == {
            "month",
            "snapshot",
            "rows",
            "valid_rows",
            "raw_sum",
            "codes_rows",
            "dropped",
        }
        assert row["month"] == "201602"
        assert row["snapshot"] == "20160129"
        assert row["rows"] == 5
        assert row["valid_rows"] == 3
        assert row["raw_sum"] == 60.0  # 原始值之和（**非**归一值；也不与 100 硬比）
        assert row["codes_rows"] == 5
        assert row["dropped"] == 2


class TestTradeDateGuard:
    """T11：`trade_date` 合法性 fail-loud（REQ-20261215-04；全离线 `tmp_path`）。"""

    def test_malformed_space_date_raises(self, tmp_path):
        """畸形日期 "2018 131"（空格分隔）⇒ RuntimeError（含三元信息与原因）。"""
        rows = [("000989.SH", "600006.SH", "2018 131", 0.151)]
        _write(tmp_path, rows)
        provider = IndexUniverseProvider(tmp_path)
        with pytest.raises(RuntimeError, match="trade_date") as ei:
            provider.snapshots("000989.SH")
        msg = str(ei.value)
        assert "index_code=000989.SH" in msg
        assert "con_code=600006.SH" in msg
        assert "2018 131" in msg
        assert "非法" in msg and "YYYYMMDD" in msg

    def test_invalid_calendar_date_raises(self, tmp_path):
        """8 位数字但非法日历日 "20180230" ⇒ RuntimeError（不静默跳过/规范化）。"""
        rows = [
            (IDX, "000001.SZ", "20160129", 10.0),
            (IDX, "000002.SZ", "20180230", 15.0),
        ]
        _write(tmp_path, rows)
        provider = IndexUniverseProvider(tmp_path)
        with pytest.raises(RuntimeError, match="trade_date") as ei:
            provider.monthly_weights(IDX, "20160201", "20180331")
        msg = str(ei.value)
        assert f"index_code={IDX}" in msg
        assert "con_code=000002.SZ" in msg
        assert "20180230" in msg

    def test_bad_length_or_non_digit_date_raises(self, tmp_path):
        """长度≠8 / 非纯数字 `trade_date` ⇒ RuntimeError（逐值 fail-loud）。"""
        for i, bad in enumerate(["2016012", "201601291", "2016-01-29", "abcdefgh"]):
            root = tmp_path / f"case{i}"
            _write(root, [(IDX, "000001.SZ", bad, 10.0)])
            provider = IndexUniverseProvider(root)
            with pytest.raises(RuntimeError, match="trade_date") as ei:
                provider.codes_before(IDX, "20160201")
            msg = str(ei.value)
            assert f"index_code={IDX}" in msg and "con_code=000001.SZ" in msg and bad in msg

    def test_valid_ymd_passes(self, tmp_path):
        """合法 8 位日历日期正常通过：snapshots / codes_before / monthly_weights 不抛错。"""
        _write(tmp_path, BASE_ROWS)
        provider = IndexUniverseProvider(tmp_path)
        assert provider.snapshots(IDX) == ["20160129", "20160229", "20160429"]
        assert provider.codes_before(IDX, "20160301") == ["000002.SZ", "000003.SZ", "000004.SZ"]
        weights, meta = provider.monthly_weights(IDX, "20160201", "20160531")
        assert set(weights) == {"201602", "201603", "201604", "201605"}
        assert [row["snapshot"] for row in meta] == [
            "20160129",
            "20160229",
            "20160229",
            "20160429",
        ]
