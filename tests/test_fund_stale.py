# -*- coding: utf-8 -*-
"""REQ-20261208-01 T4：tools/research/fund_stale.py 清理口径单测。

覆盖：反证扫描/删除、stale + evidence 同删、stale_late + late evidence 同删、
probe_rows==0 未登记 fail-loud、二次幂等、四表计数与 source_empty_count 同步、
fund_share list 形态 evidence、备份文件生成。
所有用例 monkeypatch KG_PATH 至 tmp 路径，不读写真实 known_gaps.json。
"""

import json

import pytest

import tools.research.fund_stale as fund_stale


def _write_kg(tmp_path, payload):
    p = tmp_path / "known_gaps.json"
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def _use_tmp_kg(monkeypatch, path):
    monkeypatch.setattr(fund_stale, "KG_PATH", str(path))


def _det(**tables):
    """构造 detect() 形态入参：_det(fund_adj={"stale": [...], "stale_late": [...]})。"""
    out = []
    for t in fund_stale.TABLES:
        v = tables.get(t) or {}
        out.append(
            {
                "table": t,
                "stale": list(v.get("stale") or []),
                "stale_late": list(v.get("stale_late") or []),
                "evidence": list(v.get("evidence") or []),
            }
        )
    return out


def _tbl(reg, ev=None, count=None, late=None, late_ev=None):
    entry = {
        "source_empty": list(reg),
        "source_empty_evidence": (
            ev if ev is not None else {c: {"probe_rows": 0} for c in reg}
        ),
        "source_late_start": list(late or []),
    }
    if late_ev is not None:
        entry["source_late_start_evidence"] = late_ev
    if count is not None:
        entry["source_empty_count"] = count
    return entry


def _adj_with_outlier():
    """fund_adj：注册 3 只 + 1 条反证（159001.SZ, probe_rows=1）+ 2 只晚起点。"""
    return _tbl(
        ["150008.SZ", "150009.SZ", "160422.SZ"],
        ev={
            "150008.SZ": {"probe_rows": 0, "probe_date": "2026-10-29"},
            "150009.SZ": {"probe_rows": 0, "probe_date": "2026-10-29"},
            "160422.SZ": {"probe_rows": 0, "probe_date": "2026-10-29"},
            "159001.SZ": {
                "probe_rows": 1,
                "probe_date": "20261122",
                "note": "该码 20160104 源端有 1 行，不登记，转补拉",
            },
        },
        count=3,
        late=["160621.SZ", "501201.SH"],
        late_ev={
            "160621.SZ": {"gap_days": 84},
            "501201.SH": {"gap_days": 871},
        },
    )


def test_scan_counter_evidence_only_probe_rows_gt_zero(monkeypatch, tmp_path):
    kg_path = _write_kg(
        tmp_path,
        {
            "_comment": "t",
            "fund_daily": _tbl(["000001.SZ"]),
            "fund_adj": _adj_with_outlier(),
        },
    )
    _use_tmp_kg(monkeypatch, kg_path)

    assert fund_stale.scan_counter_evidence(fund_stale._load_kg()) == {
        "fund_adj": [{"code": "159001.SZ", "probe_rows": 1}]
    }


def test_apply_removes_counter_stale_and_late(monkeypatch, tmp_path):
    kg_path = _write_kg(tmp_path, {"_comment": "t", "fund_adj": _adj_with_outlier()})
    _use_tmp_kg(monkeypatch, kg_path)
    before_bytes = kg_path.read_bytes()
    bak_dir = tmp_path / "bak"

    receipt = fund_stale.apply_fix(
        _det(fund_adj={"stale": ["150008.SZ"], "stale_late": ["160621.SZ"]}),
        backup_dir=str(bak_dir),
        verbose=False,
    )

    assert receipt["changed"] is True
    assert receipt["backup"] == str(bak_dir / "known_gaps.json")
    assert (bak_dir / "known_gaps.json").read_bytes() == before_bytes
    info = receipt["tables"]["fund_adj"]
    assert info["removed"] == ["150008.SZ"]
    assert (info["before"], info["after"]) == (3, 2)
    assert info["evidence_removed"] == ["159001.SZ"]
    assert info["late_removed"] == ["160621.SZ"]
    assert (info["late_before"], info["late_after"]) == (2, 1)

    kg = json.loads(kg_path.read_text(encoding="utf-8"))
    t = kg["fund_adj"]
    assert t["source_empty"] == ["150009.SZ", "160422.SZ"]
    assert set(t["source_empty_evidence"]) == {"150009.SZ", "160422.SZ"}
    assert t["source_empty_count"] == 2
    assert t["source_late_start"] == ["501201.SH"]
    assert set(t["source_late_start_evidence"]) == {"501201.SH"}


def test_probe_rows_zero_unregistered_fails_loud(monkeypatch, tmp_path):
    entry = _tbl(["150008.SZ"], ev={"150008.SZ": {"probe_rows": 0}})
    entry["source_empty_evidence"]["170001.SZ"] = {"probe_rows": 0}
    kg_path = _write_kg(tmp_path, {"_comment": "t", "fund_adj": entry})
    _use_tmp_kg(monkeypatch, kg_path)
    before_bytes = kg_path.read_bytes()
    bak_dir = tmp_path / "bak"

    with pytest.raises(AssertionError, match="probe_rows==0"):
        fund_stale.apply_fix(_det(), backup_dir=str(bak_dir), verbose=False)

    assert kg_path.read_bytes() == before_bytes
    assert not bak_dir.exists()


def test_second_run_is_idempotent(monkeypatch, tmp_path):
    kg_path = _write_kg(tmp_path, {"_comment": "t", "fund_adj": _adj_with_outlier()})
    _use_tmp_kg(monkeypatch, kg_path)
    bak_dir = tmp_path / "bak"

    first = fund_stale.apply_fix(
        _det(fund_adj={"stale": ["150008.SZ"], "stale_late": ["160621.SZ"]}),
        backup_dir=str(bak_dir),
        verbose=False,
    )
    assert first["changed"] is True

    second = fund_stale.apply_fix(_det(), backup_dir=str(bak_dir), verbose=False)
    assert second == {"changed": False, "backup": None, "tables": {}}


def test_four_table_counts_and_share_list_evidence(monkeypatch, tmp_path):
    share_ev = [
        {"ts_code": "510300.SH", "probe_rows": 0},
        {"ts_code": "510500.SH", "probe_rows": 0},
    ]
    kg_path = _write_kg(
        tmp_path,
        {
            "_comment": "t",
            "fund_daily": _tbl(["000001.SZ", "000002.SZ"]),
            "fund_nav": _tbl(["000003.SZ"]),
            "fund_adj": _tbl(["150008.SZ"], count=1),
            "fund_share": _tbl(["510300.SH", "510500.SH"], ev=share_ev, count=2),
        },
    )
    _use_tmp_kg(monkeypatch, kg_path)

    receipt = fund_stale.apply_fix(
        _det(
            fund_daily={"stale": ["000001.SZ"]},
            fund_nav={"stale": ["000003.SZ"]},
            fund_adj={"stale": ["150008.SZ"]},
            fund_share={"stale": ["510300.SH"]},
        ),
        backup_dir=str(tmp_path / "bak"),
        verbose=False,
    )

    assert receipt["changed"] is True
    kg = json.loads(kg_path.read_text(encoding="utf-8"))
    assert kg["fund_daily"]["source_empty"] == ["000002.SZ"]
    assert kg["fund_nav"]["source_empty"] == []
    assert kg["fund_adj"]["source_empty"] == []
    assert kg["fund_share"]["source_empty"] == ["510500.SH"]
    # count 键：不新增 fund_daily/fund_nav；已有键（fund_adj/fund_share）同步
    assert "source_empty_count" not in kg["fund_daily"]
    assert "source_empty_count" not in kg["fund_nav"]
    assert kg["fund_adj"]["source_empty_count"] == 0
    assert kg["fund_share"]["source_empty_count"] == 1
    # fund_share list 形态 evidence 同步删除
    assert [x["ts_code"] for x in kg["fund_share"]["source_empty_evidence"]] == ["510500.SH"]
