# -*- coding: utf-8 -*-
"""tests/test_alt_qvix_dup.py — qvix 日频重复日期治理（REQ-20261210-01；全离线）

覆盖 03-路线图 §3.6 U1–U12：

  U1  spec 契约：9 张 subset=["date"] + dup_keep/drop_empty_rows/assert_unique_key；
      subset="*" 46→36（REQ-20261210-04 再减 1：ebs_lg 改键）；总表数仍 102
  U2  批内同日两行、值冲突、均非空（模拟 20261102）→ 落盘 1 行 = 首行；warnings 留痕
  U3  批内首行全空、次行有值 → 落盘 = 有值行（info_first）
  U4  既有有值行 + 新批同日全空（drop_empty_rows）→ 整批丢弃、不覆盖、不新增
  U5  写入后仍同日两行（人为构造）→ ok=False、errors 含同日重复
  U6  save 失败（ok=False）→ run_spec 不调用 ckpt.mark_done
  U7  audit --dup-date --only：值冲突重复日 → 报出两行数值、rc=1；干净表 rc=0 且静默
  U8  跨批同日修正值 → 文件取新值（merge_append keep="last" 不受 dup_keep 影响）
  U9  清理工具夹具（9 表 × 30 条）：dry-run 计划 30 条；--apply 后逐表减行 + 备份 + 回执
  U10 清理工具夹具篡改 1 个数值 → 校验失败、零写入、非零退出
  U11 其他表三字段默认值不变（ebs_lg 已按 REQ-20261210-04 改键，改用 congestion_lg）
  U12 整批全空 → ok=True / rows=0，不写盘、不进 QC 告警

全程离线：不触网、不读写真实 parquet；全部 tmp_path + 临时授权根。
"""

import os

import pandas as pd
import pytest

import alt.audit as audit_mod
import alt.backfill as backfill_mod
import alt.config as alt_config
import alt.io as io_mod
import alt.reader as alt_reader
from alt import spec as sp_mod
from alt.io import normalize, save
from tools.db import qvix_dup_clean as clean_mod

_ROWS20261102 = {
    "date": ["20261102", "20261102"],
    "open": [16.21, 16.71],
    "high": [17.48, 16.86],
    "low": [15.82, 15.81],
    "close": [15.92, 15.9],
}


@pytest.fixture
def alt_tmp(tmp_path, monkeypatch):
    """把 alt 写入授权区指向 tmp（否则 assert_writable 拒绝 tmp 路径）。"""
    monkeypatch.setattr(alt_config, "ALLOWED_WRITE_ROOTS", (str(tmp_path),))
    return tmp_path


def _table_file(root, name):
    return os.path.join(str(root), f"{name}.parquet")


# ============================================================
# U1 spec 契约
# ============================================================
def test_u1_spec_contract():
    assert len(sp_mod.ALL_SPECS) == 102
    assert len(sp_mod.QVIX_DAILY_NAMES) == 9
    for name in sp_mod.QVIX_DAILY_NAMES:
        sp = sp_mod.get(name)
        assert sp.subset == ["date"], name
        assert sp.dup_keep == "info_first", name
        assert sp.drop_empty_rows is True, name
        assert sp.assert_unique_key is True, name
        assert sp.layout == "single", name
    n_star = sum(1 for s in sp_mod.ALL_SPECS if s.subset == "*")
    assert n_star == 36  # 46 → 37（本单改 9 张）→ 36（REQ-20261210-04：ebs_lg 改键）


# ============================================================
# U2 批内同日两行、值冲突、均非空 → 保留首行
# ============================================================
def test_u2_batch_conflict_keeps_first_row(alt_tmp):
    sp = sp_mod.get("qvix_50etf")
    norm, warns = normalize(pd.DataFrame(_ROWS20261102), sp)
    assert len(norm) == 1
    assert float(norm.iloc[0]["open"]) == 16.21 and float(norm.iloc[0]["close"]) == 15.92
    assert any("20261102" in w and "16.71" in w and "15.9" in w for w in warns), warns

    st = save(norm, sp, dest_dir=str(alt_tmp))
    assert st["ok"] is True and st["errors"] == []
    df = pd.read_parquet(st["path"])
    assert len(df) == 1
    assert float(df.iloc[0]["open"]) == 16.21


# ============================================================
# U3 首行全空、次行有值 → 保留有值行
# ============================================================
def test_u3_batch_empty_first_keeps_value_row(alt_tmp):
    sp = sp_mod.get("qvix_50etf")
    raw = pd.DataFrame(
        {
            "date": ["20261019", "20261019"],
            "open": [float("nan"), 16.96],
            "high": [float("nan"), 17.05],
            "low": [float("nan"), 15.92],
            "close": [float("nan"), 16.11],
        }
    )
    norm, _warns = normalize(raw, sp)
    assert len(norm) == 1
    assert float(norm.iloc[0]["close"]) == 16.11

    st = save(norm, sp, dest_dir=str(alt_tmp))
    assert st["ok"] is True
    df = pd.read_parquet(st["path"])
    assert len(df) == 1 and float(df.iloc[0]["close"]) == 16.11


# ============================================================
# U4 既有有值行 + 新批同日全空 → 不覆盖、不新增
# ============================================================
def test_u4_all_empty_batch_never_overwrites(alt_tmp):
    sp = sp_mod.get("qvix_50etf")
    base = pd.DataFrame(
        {"date": ["20261118"], "open": [10.0], "high": [11.0], "low": [9.0], "close": [10.5]}
    )
    p = _table_file(alt_tmp, sp.name)
    base.to_parquet(p, index=False)

    empty = pd.DataFrame(
        {
            "date": ["20261119"],
            "open": [None],
            "high": [None],
            "low": [None],
            "close": [None],
        }
    )
    norm, _ = normalize(empty, sp)
    st = save(norm, sp, dest_dir=str(alt_tmp))
    assert st["ok"] is True
    assert st["rows"] == 0 and st["added"] == 0 and st["changed"] is False
    assert any("全空行" in w for w in st["warnings"]), st["warnings"]
    assert any("全部为空行" in w for w in st["warnings"]), st["warnings"]
    assert not any("[QC]" in w for w in st["warnings"])

    after = pd.read_parquet(p)
    assert len(after) == 1
    assert list(after["date"]) == ["20261118"]
    assert float(after.iloc[0]["close"]) == 10.5


# ============================================================
# U5 写入后仍同日两行（人为构造）→ ok=False + errors
# ============================================================
def test_u5_assert_unique_key_detects_dup(alt_tmp, monkeypatch):
    sp = sp_mod.get("qvix_50etf")

    def fake_merge_append(path, new_df, subset, sort_by=None, keep="last"):
        dup = pd.DataFrame(_ROWS20261102)
        dup.to_parquet(path, index=False)
        return True, 2

    monkeypatch.setattr(io_mod, "merge_append", fake_merge_append)
    batch = pd.DataFrame({k: v[:1] for k, v in _ROWS20261102.items()})
    st = save(batch, sp, dest_dir=str(alt_tmp))
    assert st["ok"] is False
    assert any("同日重复" in e and "20261102" in e for e in st["errors"]), st["errors"]


# ============================================================
# U6 save 失败 → run_spec 不 mark_done
# ============================================================
def test_u6_save_failure_does_not_mark_done(monkeypatch):
    sp = sp_mod.get("qvix_50etf")
    raw = pd.DataFrame(
        {"date": ["20261118"], "open": [1.0], "high": [2.0], "low": [0.5], "close": [1.5]}
    )
    monkeypatch.setattr(backfill_mod._sources, "get_fetcher", lambda func: lambda **kw: raw)
    limiter = type("L", (), {"call": staticmethod(lambda fn, url: (raw, True, ""))})()
    marked = []
    ckpt = type(
        "C",
        (),
        {
            "is_done": staticmethod(lambda *a, **k: False),
            "mark_done": staticmethod(lambda *a, **k: marked.append(a)),
        },
    )()
    monkeypatch.setattr(
        backfill_mod,
        "save",
        lambda *a, **k: {
            "ok": False,
            "rows": 1,
            "added": 0,
            "changed": False,
            "warnings": [],
            "errors": ["同日重复 2 行：20261102（2 行）"],
        },
    )
    res = backfill_mod.run_spec(sp, limiter, ckpt, verbose=False)
    assert res["ok"] is False
    assert marked == []


# ============================================================
# U7 audit --dup-date
# ============================================================
def _seed(root, name, rows):
    d = os.path.join(str(root), name)
    os.makedirs(d, exist_ok=True)
    pd.DataFrame(rows).to_parquet(os.path.join(d, f"{name}.parquet"), index=False)


def test_u7_audit_dup_date_rc_and_silent_clean(tmp_path, monkeypatch, capsys):
    root = tmp_path / "alt_data"
    root.mkdir()
    monkeypatch.setattr(audit_mod, "ALT_DATA_DIR", str(root))
    monkeypatch.setattr(alt_reader, "ALT_DATA_DIR", str(root))
    _seed(
        root,
        "qvix_50etf",
        [
            {"date": "20261102", "open": 16.21, "high": 17.48, "low": 15.82, "close": 15.92},
            {"date": "20261102", "open": 16.71, "high": 16.86, "low": 15.81, "close": 15.9},
            {"date": "20261118", "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5},
        ],
    )
    _seed(
        root,
        "qvix_300etf",
        [{"date": "20261118", "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5}],
    )

    rc = audit_mod.main(["--dup-date", "--only", "qvix_50etf"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "20261102" in out and "16.21" in out and "16.71" in out

    rc2 = audit_mod.main(["--dup-date", "--only", "qvix_300etf"])
    out2 = capsys.readouterr().out
    assert rc2 == 0
    assert out2.strip() == ""  # 干净表：完全静默


# ============================================================
# U8 跨批同日修正值仍生效（merge_append keep="last" 未被 dup_keep 影响）
# ============================================================
def test_u8_cross_batch_correction_wins(alt_tmp):
    sp = sp_mod.get("qvix_50etf")
    b1 = pd.DataFrame({k: v[:1] for k, v in _ROWS20261102.items()})
    st1 = save(b1, sp, dest_dir=str(alt_tmp))
    assert st1["ok"] is True and st1["added"] == 1

    b2 = pd.DataFrame(
        {"date": ["20261102"], "open": [16.5], "high": [17.6], "low": [15.9], "close": [16.0]}
    )
    st2 = save(b2, sp, dest_dir=str(alt_tmp))
    assert st2["ok"] is True
    assert st2["added"] == 0 and st2["changed"] is True
    assert any("值修正已落盘" in w for w in st2["warnings"]), st2["warnings"]
    df = pd.read_parquet(st2["path"])
    assert len(df) == 1 and float(df.iloc[0]["open"]) == 16.5


# ============================================================
# U9/U10 清理工具（夹具）
# ============================================================
def _make_clean_fixture(root) -> dict:
    """按白名单生成 9 表夹具：每表 2 条常规行 + 每个「表×日期」两行（删在前、留其后）。"""
    recs: dict = {}
    for table, date, keep, drop, _rule in clean_mod.EXPECTED:
        recs.setdefault(table, []).append((date, drop))
        recs.setdefault(table, []).append((date, keep))
    counts = {}
    for table, items in recs.items():
        data = [{"date": "20260101", "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5}]
        for date, vals in sorted(items, key=lambda x: x[0]):
            row = {"date": date}
            row.update(dict(zip(clean_mod.PRICE_COLS, vals, strict=True)))
            data.append(row)
        data.append({"date": "20261118", "open": 2.0, "high": 3.0, "low": 1.5, "close": 2.5})
        df = pd.DataFrame(data)
        d = os.path.join(str(root), table)
        os.makedirs(d, exist_ok=True)
        df.to_parquet(os.path.join(d, f"{table}.parquet"), index=False)
        counts[table] = len(df)
    return counts


def test_u9_clean_tool_dry_run_and_apply(tmp_path, monkeypatch, capsys):
    root = tmp_path / "alt_data"
    root.mkdir()
    before = _make_clean_fixture(root)
    monkeypatch.setattr(alt_config, "ALLOWED_WRITE_ROOTS", (str(tmp_path),))

    rc = clean_mod.run(root=str(root), apply=False)
    out = capsys.readouterr().out
    assert rc == 0
    assert "30 条全部命中" in out and "DRY-RUN" in out
    for table, n in before.items():
        assert len(pd.read_parquet(os.path.join(str(root), table, f"{table}.parquet"))) == n

    backup_root = tmp_path / "backup"
    receipt = tmp_path / "receipt.md"
    rc = clean_mod.run(
        root=str(root),
        apply=True,
        backup_root=str(backup_root),
        receipt=str(receipt),
        operator="pytest",
    )
    assert rc == 0
    per_table = {t: sum(1 for e in clean_mod.EXPECTED if e[0] == t) for t in before}
    for table, n in before.items():
        df = pd.read_parquet(os.path.join(str(root), table, f"{table}.parquet"))
        assert len(df) == n - per_table[table], table
        assert len(df) == df["date"].nunique(), table
    assert receipt.exists()
    text = receipt.read_text(encoding="utf-8")
    assert "被删行明细" in text and "| 30 |" in text
    bk = list(backup_root.glob("*-qvix日频重复行清理-备份前"))
    assert len(bk) == 1
    for table in before:
        assert (bk[0] / table / f"{table}.parquet").exists(), table


def test_u10_clean_tool_tamper_aborts_zero_write(tmp_path, monkeypatch, capsys):
    root = tmp_path / "alt_data"
    root.mkdir()
    _make_clean_fixture(root)
    monkeypatch.setattr(alt_config, "ALLOWED_WRITE_ROOTS", (str(tmp_path),))

    p = os.path.join(str(root), "qvix_50etf", "qvix_50etf.parquet")
    df = pd.read_parquet(p)
    mask = (df["date"] == "20261102") & (df["open"] == 16.71)
    assert int(mask.sum()) == 1
    df.loc[mask, "close"] = 16.91  # 篡改删除行 1 个数值
    df.to_parquet(p, index=False)

    shas = {
        table: clean_mod._sha256(os.path.join(str(root), table, f"{table}.parquet"))
        for table in {e[0] for e in clean_mod.EXPECTED}
    }
    backup_root = tmp_path / "backup"
    rc = clean_mod.run(
        root=str(root),
        apply=True,
        backup_root=str(backup_root),
        receipt=str(tmp_path / "receipt.md"),
    )
    out = capsys.readouterr().out
    assert rc == 2
    assert "ABORT" in out
    for table, sha in shas.items():
        assert clean_mod._sha256(os.path.join(str(root), table, f"{table}.parquet")) == sha
    assert not backup_root.exists()
    assert not (tmp_path / "receipt.md").exists()


# ============================================================
# U11 其他表默认值不变
# ============================================================
def test_u11_other_tables_keep_defaults():
    for name in ("buffett_lg", "congestion_lg", "qvix_50etf_min"):
        sp = sp_mod.get(name)
        assert sp.dup_keep == "last", name
        assert sp.drop_empty_rows is False, name
        assert sp.assert_unique_key is False, name
    # ebs_lg 已按 REQ-20261210-04 改键（subset=["date"] + 三字段非默认），
    # 其契约由 tests/test_alt_ebs_lg_key.py::test_t1_spec_contract_ebs_lg 断言
    assert sp_mod.get("buffett_lg").core_metric_cols == []


# ============================================================
# U12 整批全空 → ok=True/rows=0、不写盘、不进 QC 告警
# ============================================================
def test_u12_all_empty_batch_not_written(alt_tmp):
    sp = sp_mod.get("qvix_50etf")
    raw = pd.DataFrame(
        {
            "date": ["20261119"],
            "open": [None],
            "high": [None],
            "low": [None],
            "close": [None],
        }
    )
    norm, _ = normalize(raw, sp)
    st = save(norm, sp, dest_dir=str(alt_tmp))
    assert st["ok"] is True
    assert st["rows"] == 0 and st["added"] == 0 and st["changed"] is False
    assert not os.path.exists(_table_file(alt_tmp, sp.name))
    assert not any("[QC]" in w for w in st["warnings"])
    assert any("全部为空行" in w for w in st["warnings"])
