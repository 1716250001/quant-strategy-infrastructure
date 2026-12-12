# -*- coding: utf-8 -*-
"""tests/test_alt_ebs_lg_key.py — ebs_lg 判重键改 date（REQ-20261210-04；全离线）

覆盖 03-路线图 §六 T1–T9：

  T1  spec 契约：ebs_lg subset=["date"] + assert_unique_key/drop_empty_rows/
      core_metric_cols；其余表四字段零变化（subset="*" 37→36，三个 True/date 计数 9→10）
  T2  跨批同日值冲突（0.06 → 0.07）→ 落盘 1 行且为新值；added=0、changed=True
  T3  批内同日两行（模拟源端重复）→ normalize 后 1 行（keep="last"）+ warning
  T4  库内 3 行含均线值 + 新批无 peSpreadAverage → 历史均线逐位保留、仅新日期 NaN
  T5  新批同日核心两列全 NaN、库内有值 → 不覆盖、不新增、文件逐位不变
  T6  人为构造落盘后同日两行 → ok=False、errors 含同日重复 + 日期；不 mark_done
  T7  audit --dup-date --only ebs_lg：干净 rc=0 静默 / 构造重复 rc=1 报出日期
  T8  audit --dupes --only ebs_lg 构造同日值冲突 → 只报「提示」、rc=0（不作闸门）
  T9  源端键近似改名 peSpreadAvg → SOURCE_INCOMPLETE、零写入（P0-3b）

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
import alt.sources as sources
from alt import spec as sp_mod
from alt.io import normalize, save


@pytest.fixture(autouse=True)
def _reset_warn_once():
    """一次性告警是模块级状态，逐用例复位，避免跨用例/跨文件污染。"""
    sources._pending_warnings.clear()
    sources._seen_warnings.clear()
    yield
    sources._pending_warnings.clear()
    sources._seen_warnings.clear()


@pytest.fixture
def alt_tmp(tmp_path, monkeypatch):
    """把 alt 写入授权区指向 tmp（否则 assert_writable 拒绝 tmp 路径）。"""
    monkeypatch.setattr(alt_config, "ALLOWED_WRITE_ROOTS", (str(tmp_path),))
    return tmp_path


def _batch(rows) -> pd.DataFrame:
    """落盘形态批次：rows = [(date, 沪深300指数, 股债利差, 股债利差均线), ...]"""
    return pd.DataFrame(
        {
            "date": [r[0] for r in rows],
            "沪深300指数": [r[1] for r in rows],
            "股债利差": [r[2] for r in rows],
            "股债利差均线": [r[3] for r in rows],
        }
    )


def _seed(root, name, rows):
    d = os.path.join(str(root), name)
    os.makedirs(d, exist_ok=True)
    pd.DataFrame(rows).to_parquet(os.path.join(d, f"{name}.parquet"), index=False)


# ============================================================
# T1 spec 契约
# ============================================================
def test_t1_spec_contract_ebs_lg():
    assert len(sp_mod.ALL_SPECS) == 102
    sp = sp_mod.get("ebs_lg")
    assert sp.subset == ["date"]
    assert sp.assert_unique_key is True
    assert sp.drop_empty_rows is True
    assert sp.core_metric_cols == ["沪深300指数", "股债利差"]
    assert sp.dup_keep == "last"  # 跨批覆盖仍由 merge_append keep="last" 决定

    assert sum(1 for s in sp_mod.ALL_SPECS if s.subset == "*") == 36  # 37 → 36
    assert sum(1 for s in sp_mod.ALL_SPECS if s.subset == ["date"]) == 10  # 9 → 10
    assert sum(1 for s in sp_mod.ALL_SPECS if s.assert_unique_key) == 10
    assert sum(1 for s in sp_mod.ALL_SPECS if s.drop_empty_rows) == 10

    # 其余 P0 单序列表四字段零变化（本单只改 ebs_lg）
    for name in ("buffett_lg", "congestion_lg", "all_pb_lg", "ttm_lyr_lg"):
        other = sp_mod.get(name)
        assert other.subset == "*", name
        assert other.dup_keep == "last", name
        assert other.drop_empty_rows is False, name
        assert other.assert_unique_key is False, name
        assert other.core_metric_cols == [], name


# ============================================================
# T2 跨批同日值冲突 → 新值
# ============================================================
def test_t2_cross_batch_same_day_new_value_wins(alt_tmp):
    sp = sp_mod.get("ebs_lg")
    st1 = save(_batch([("20261204", 4005.79, 0.06, 0.055)]), sp, dest_dir=str(alt_tmp))
    assert st1["ok"] is True and st1["added"] == 1

    st2 = save(_batch([("20261204", 4010.0, 0.07, 0.056)]), sp, dest_dir=str(alt_tmp))
    assert st2["ok"] is True
    assert st2["added"] == 0 and st2["changed"] is True
    assert any("值修正已落盘" in w for w in st2["warnings"]), st2["warnings"]

    df = pd.read_parquet(st2["path"])
    assert len(df) == 1
    assert float(df.iloc[0]["股债利差"]) == 0.07


# ============================================================
# T3 批内同日两行 → keep="last" 折叠为 1 行
# ============================================================
def test_t3_batch_dup_folded_keep_last():
    sp = sp_mod.get("ebs_lg")
    raw = pd.DataFrame(
        {
            "日期": ["2026-12-04", "2026-12-04"],
            "沪深300指数": [4000.0, 4000.0],
            "股债利差": [0.061, 0.063],
            "股债利差均线": [None, None],
        }
    )
    norm, warns = normalize(raw, sp)
    assert len(norm) == 1
    assert norm["date"].tolist() == ["20261204"]
    assert float(norm.iloc[0]["股债利差"]) == 0.063
    assert any("本批数据去重" in w for w in warns), warns


# ============================================================
# T4 均线保值（P0-2）：库内历史值 ≥ 新批无 peSpreadAverage
# ============================================================
def test_t4_missing_average_column_keeps_history(alt_tmp, monkeypatch):
    sp = sp_mod.get("ebs_lg")
    history = {"20261201": 0.0480, "20261202": 0.0481, "20261203": 0.0482}
    _batch([(d, 3990.0, 0.05, v) for d, v in history.items()]).to_parquet(
        os.path.join(str(alt_tmp), "ebs_lg.parquet"), index=False
    )
    # _load_existing_avg 走真实读路径（读 tmp 里的"库内"文件），不触真实数据目录
    monkeypatch.setattr(sources, "alt_table_dir", lambda name: str(alt_tmp))

    payload = {
        "data": [
            {"date": "2026-12-01", "close": 3990.0, "peSpread": 0.050},
            {"date": "2026-12-02", "close": 3995.0, "peSpread": 0.052},
            {"date": "2026-12-03", "close": 4000.1, "peSpread": 0.061},
            {"date": "2026-12-08", "close": 4010.0, "peSpread": 0.070},
        ]
    }
    raw = sources.parse_legulegu_ebs(payload)  # history_avg=None → 真实回填
    norm, _ = normalize(raw, sp)
    st = save(norm, sp, dest_dir=str(alt_tmp))
    assert st["ok"] is True and st["added"] == 1

    df = pd.read_parquet(st["path"]).set_index("date")
    assert len(df) == 4
    for d, v in history.items():
        assert float(df.loc[d, "股债利差均线"]) == v, d
    assert pd.isna(df.loc["20261208", "股债利差均线"])


# ============================================================
# T5 核心两列全空 → 不覆盖、不新增（P0-3a）
# ============================================================
def test_t5_all_core_empty_batch_not_overwrite(alt_tmp):
    sp = sp_mod.get("ebs_lg")
    p = os.path.join(str(alt_tmp), "ebs_lg.parquet")
    _batch([("20261204", 4005.79, 0.063, 0.0616)]).to_parquet(p, index=False)
    before = pd.read_parquet(p)

    st = save(_batch([("20261204", None, None, None)]), sp, dest_dir=str(alt_tmp))
    assert st["ok"] is True
    assert st["rows"] == 0 and st["added"] == 0 and st["changed"] is False
    assert any("丢弃" in w for w in st["warnings"]), st["warnings"]
    assert any("全部为空行" in w for w in st["warnings"]), st["warnings"]

    after = pd.read_parquet(p)
    pd.testing.assert_frame_equal(after, before)


# ============================================================
# T6 主闸门：落盘后同日两行 → ok=False，且 run_spec 不 mark_done
# ============================================================
def test_t6_assert_unique_key_fails_and_no_mark_done(alt_tmp, monkeypatch):
    sp = sp_mod.get("ebs_lg")
    target = os.path.join(str(alt_tmp), "ebs_lg.parquet")
    monkeypatch.setattr(io_mod, "table_path", lambda *a, **k: target)

    def fake_merge_append(path, new_df, subset, sort_by=None, keep="last"):
        # 人为构造"落盘后同日两行"（模拟闸门失效的下游效果）
        _batch([("20261204", 4005.79, 0.063, None), ("20261204", 4010.0, 0.070, None)]).to_parquet(
            path, index=False
        )
        return True, 2

    monkeypatch.setattr(io_mod, "merge_append", fake_merge_append)

    raw = pd.DataFrame(
        {
            "日期": ["2026-12-04"],
            "沪深300指数": [4005.79],
            "股债利差": [0.063],
            "股债利差均线": [None],
        }
    )
    monkeypatch.setattr(backfill_mod._sources, "get_fetcher", lambda func: lambda **kw: raw)
    limiter = type("L", (), {"call": staticmethod(lambda fn, url: (fn(), True, ""))})()
    marked = []
    ckpt = type(
        "C",
        (),
        {
            "is_done": staticmethod(lambda *a, **k: False),
            "mark_done": staticmethod(lambda *a, **k: marked.append(a)),
        },
    )()

    res = backfill_mod.run_spec(sp, limiter, ckpt, verbose=False)
    assert res["ok"] is False
    assert any("同日重复" in e and "20261204" in e for e in res["errors"]), res["errors"]
    assert marked == [], "唯一性断言失败不得记断点"


# ============================================================
# T7 audit --dup-date
# ============================================================
def test_t7_audit_dup_date_ebs_lg(tmp_path, monkeypatch, capsys):
    root = tmp_path / "alt_data"
    root.mkdir()
    monkeypatch.setattr(audit_mod, "ALT_DATA_DIR", str(root))
    monkeypatch.setattr(alt_reader, "ALT_DATA_DIR", str(root))

    _seed(
        root,
        "ebs_lg",
        [{"date": "20261204", "沪深300指数": 4005.79, "股债利差": 0.063, "股债利差均线": 0.06}],
    )
    rc = audit_mod.main(["--dup-date", "--only", "ebs_lg"])
    assert rc == 0
    assert capsys.readouterr().out.strip() == ""  # 干净表：完全静默

    _seed(
        root,
        "ebs_lg",
        [
            {"date": "20261204", "沪深300指数": 4005.79, "股债利差": 0.063, "股债利差均线": 0.06},
            {"date": "20261204", "沪深300指数": 4010.0, "股债利差": 0.070, "股债利差均线": 0.06},
        ],
    )
    rc2 = audit_mod.main(["--dup-date", "--only", "ebs_lg"])
    out = capsys.readouterr().out
    assert rc2 == 1
    assert "20261204" in out and "2 行" in out


# ============================================================
# T8 audit --dupes：只报「提示」、rc=0（语义记录，不作闸门）
# ============================================================
def test_t8_audit_dupes_is_advisory_only(tmp_path, monkeypatch, capsys):
    root = tmp_path / "alt_data"
    root.mkdir()
    monkeypatch.setattr(audit_mod, "ALT_DATA_DIR", str(root))
    monkeypatch.setattr(alt_reader, "ALT_DATA_DIR", str(root))
    _seed(
        root,
        "ebs_lg",
        [
            {"date": "20261204", "沪深300指数": 4005.79, "股债利差": 0.063, "股债利差均线": 0.06},
            {"date": "20261204", "沪深300指数": 4010.0, "股债利差": 0.070, "股债利差均线": 0.06},
        ],
    )
    rc = audit_mod.main(["--dupes", "--only", "ebs_lg"])
    out = capsys.readouterr().out
    assert rc == 0  # --dupes 路径恒 rc=0，不能当同日唯一闸门
    assert "提示" in out and "主键重复" in out


# ============================================================
# T9 源端键近似改名 → SOURCE_INCOMPLETE（P0-3b fail-closed）
# ============================================================
def test_t9_renamed_avg_key_fail_closed(alt_tmp):
    payload = {
        "data": [{"date": "2026-12-04", "close": 4005.79, "peSpread": 0.063, "peSpreadAvg": 0.062}]
    }
    with pytest.raises(sources.SOURCE_INCOMPLETE) as ei:
        sources.parse_legulegu_ebs(payload, history_avg={})
    msg = str(ei.value)
    assert "peSpreadAvg" in msg and "待人工裁定" in msg and "不写库" in msg
    assert sources.drain_warnings() == []  # 不得退回删除分支/告警映射
    assert not os.path.exists(os.path.join(str(alt_tmp), "ebs_lg.parquet"))
