# -*- coding: utf-8 -*-
"""REQ-20261216-02 U1–U11：factor_library.load_factors 合并口径 / manager_profile 测试。

fixture 全部写 tmp_path；真实只读用例（U10）标 @pytest.mark.slow。
不写 D:\\全量数据。
"""

import inspect
import os

import numpy as np
import pandas as pd
import pytest

from common import reader
from tools.research import factor_library as fl
from tools.research import manager_profile as mp

# ============================================================
# fixture 辅助
# ============================================================
A_CODE = "H00300.CSI"  # 沪深300R
B_CODE = "H00905.CSI"  # 中证500R
STYLE_CODE = "000919.CSI"  # 价值

D0, D1, D2, D3, D4 = "20200102", "20200103", "20200106", "20200107", "20200108"


@pytest.fixture(autouse=True)
def _clear_reader_cache():
    reader.clear_cache()
    yield
    reader.clear_cache()


def _write_index_daily(root, index_data):
    """index_data: {code: [(trade_date, close), ...]} → <root>/index_daily/<year>.parquet。"""
    d = os.path.join(root, "index_daily")
    os.makedirs(d, exist_ok=True)
    by_year = {}
    for code, pts in index_data.items():
        for dt, close in pts:
            by_year.setdefault(str(dt)[:4], []).append(
                {"ts_code": code, "trade_date": str(dt), "close": float(close)}
            )
    for year, rows in by_year.items():
        pd.DataFrame(rows, columns=["ts_code", "trade_date", "close"]).to_parquet(
            os.path.join(d, f"{year}.parquet"), index=False
        )


def _write_micro(root, points):
    """points: [(trade_date, ret), ...] → <root>/custom_index/micro_monthly.parquet。"""
    d = os.path.join(root, "custom_index")
    os.makedirs(d, exist_ok=True)
    df = pd.DataFrame(
        [{"trade_date": str(dt), "ret": float(r), "n": 100, "nav": 1.0} for dt, r in points],
        columns=["trade_date", "ret", "n", "nav"],
    )
    df.to_parquet(os.path.join(d, "micro_monthly.parquet"), index=False)


def _base_fixture(root, with_style=False):
    """3 列 outer 夹具（A: D1/D2/D3，B: D2/D3/D4，微盘: D1/D3）。

    收益行：A → D1,D2,D3；B → D2,D3,D4；微盘 → D1,D3
      D1: A + 微盘     = 2 列
      D2: A + B        = 2 列
      D3: A + B + 微盘 = 3 列（唯一完整行）
      D4: B            = 1 列
    """
    idx = {
        A_CODE: [(D0, 100), (D1, 101), (D2, 102), (D3, 103)],
        B_CODE: [(D1, 200), (D2, 201), (D3, 202), (D4, 203)],
    }
    if with_style:
        idx[STYLE_CODE] = [(D0, 300), (D1, 301), (D2, 302), (D3, 303), (D4, 304)]
    _write_index_daily(root, idx)
    _write_micro(root, [(D1, 0.01), (D3, 0.02)])


def _bind_root(monkeypatch, root):
    """让 factor_library.main 走 fixture 目录（data_dir 为默认参数，只能包一层）。"""
    orig = fl.load_factors

    def _patched(style=False, **kw):
        return orig(style=style, data_dir=root, **kw)

    monkeypatch.setattr(fl, "load_factors", _patched)


# ============================================================
# U1：默认 outer join
# ============================================================
def test_u1_default_outer(tmp_path):
    root = str(tmp_path)
    _base_fixture(root)
    f, meta = fl.load_factors(data_dir=root)
    assert list(f.columns) == ["沪深300R", "中证500R", "微盘"]
    assert list(f.index) == [D1, D2, D3, D4]
    assert f.index.is_monotonic_increasing
    assert f.index.is_unique
    assert meta["微盘"]["code"] == "self-built"
    assert pd.notna(f.loc[D1, "沪深300R"]) and pd.isna(f.loc[D1, "中证500R"])
    assert pd.isna(f.loc[D2, "微盘"]) and pd.notna(f.loc[D2, "沪深300R"])
    assert f.loc[D4].notna().sum() == 1


# ============================================================
# U2：dropna=True 逐位等价旧实现
# ============================================================
def test_u2_dropna_equals_old_impl(tmp_path):
    root = str(tmp_path)
    _base_fixture(root)
    old = pd.DataFrame(
        {
            "沪深300R": fl._load_index(A_CODE, root),
            "中证500R": fl._load_index(B_CODE, root),
            "微盘": fl._load_micro(root),
        }
    ).dropna()
    assert list(old.index) == [D3]
    fd, _ = fl.load_factors(data_dir=root, dropna=True)
    pd.testing.assert_frame_equal(fd, old, check_exact=True)
    f3, _ = fl.load_factors(data_dir=root, min_valid=3)
    pd.testing.assert_frame_equal(fd, f3, check_exact=True)


# ============================================================
# U3：min_valid ∈ {0,1,2,3}
# ============================================================
def test_u3_min_valid(tmp_path):
    root = str(tmp_path)
    _base_fixture(root)
    f, _ = fl.load_factors(data_dir=root)
    expect_rows = {0: 4, 1: 4, 2: 3, 3: 1}
    for k, nrows in expect_rows.items():
        fk, _ = fl.load_factors(data_dir=root, min_valid=k)
        assert len(fk) == nrows
        pd.testing.assert_frame_equal(fk, f[f.notna().sum(axis=1) >= k], check_exact=True)
    f3, _ = fl.load_factors(data_dir=root, min_valid=3)
    assert list(f3.index) == [D3]
    # min_valid=3 与 dropna=True 逐位相等
    fd, _ = fl.load_factors(data_dir=root, dropna=True)
    pd.testing.assert_frame_equal(f3, fd, check_exact=True)


# ============================================================
# U4：参数校验
# ============================================================
def test_u4_args_validation(tmp_path):
    root = str(tmp_path)
    _base_fixture(root)
    with pytest.raises(ValueError):
        fl.load_factors(data_dir=root, min_valid=-1)
    with pytest.raises(ValueError):
        fl.load_factors(data_dir=root, min_valid=99)
    with pytest.raises(ValueError):
        fl.load_factors(data_dir=root, dropna=True, min_valid=1)
    # dropna=True 与 min_valid=列数（3）不冲突
    fd, _ = fl.load_factors(data_dir=root, dropna=True, min_valid=3)
    assert list(fd.index) == [D3]


# ============================================================
# U5：坏行表示（|ret|>=25% 该格 NaN、日期行保留）
# ============================================================
def test_u5_bad_row_is_nan_cell(tmp_path):
    root = str(tmp_path)
    _write_index_daily(
        root,
        {
            # D1 相对 D0 +30%（坏值被剔除 → D1 该格 NaN）；D2 起恢复正常
            A_CODE: [(D0, 100), (D1, 130), (D2, 131), (D3, 132)],
            B_CODE: [(D0, 200), (D1, 202), (D2, 204), (D3, 206)],
        },
    )
    # 微盘 D1 -30% 坏值被剔除
    _write_micro(root, [(D1, -0.30), (D2, 0.01), (D3, 0.02)])

    f, _ = fl.load_factors(data_dir=root)
    assert list(f.index) == [D1, D2, D3]  # 日期行保留
    assert pd.isna(f.loc[D1, "沪深300R"])  # 不是 0.30
    assert pd.isna(f.loc[D1, "微盘"])  # 不是 -0.30
    assert pd.notna(f.loc[D1, "中证500R"])  # 其他列不受影响
    assert pd.notna(f.loc[D2, "沪深300R"])
    assert f.loc[D2, "沪深300R"] == pytest.approx(131 / 130 - 1)

    fd, _ = fl.load_factors(data_dir=root, dropna=True)
    assert list(fd.index) == [D2, D3]  # 整行无缺口径下 D1 消失
    f2, _ = fl.load_factors(data_dir=root, min_valid=2)
    assert list(f2.index) == [D2, D3]

    # _load_index 逐列 abs(ret)<0.25 规则不变
    s = fl._load_index(A_CODE, root)
    assert D1 not in s.index
    assert (s.abs() < 0.25).all()


# ============================================================
# U6：空 / 缺文件不崩，按实际列数校验
# ============================================================
def test_u6_empty_and_missing_files(tmp_path):
    missing_root = str(tmp_path / "nonexistent")
    f, meta = fl.load_factors(data_dir=missing_root)
    assert f.empty and meta == {}

    empty_root = str(tmp_path / "empty")
    os.makedirs(os.path.join(empty_root, "index_daily"), exist_ok=True)
    f, meta = fl.load_factors(data_dir=empty_root, style=True)
    assert f.empty and meta == {}

    # 缺微盘：仅 A + B 两列
    root_nomicro = str(tmp_path / "nomicro")
    _write_index_daily(
        root_nomicro,
        {
            A_CODE: [(D0, 100), (D1, 101), (D2, 102), (D3, 103)],
            B_CODE: [(D1, 200), (D2, 201), (D3, 202), (D4, 203)],
        },
    )
    f2, _ = fl.load_factors(data_dir=root_nomicro)
    assert list(f2.columns) == ["沪深300R", "中证500R"]
    f2d, _ = fl.load_factors(data_dir=root_nomicro, min_valid=2)
    assert list(f2d.index) == [D2, D3]
    with pytest.raises(ValueError):
        fl.load_factors(data_dir=root_nomicro, min_valid=3)  # 按实际 2 列校验
    with pytest.raises(ValueError):
        fl.load_factors(data_dir=root_nomicro, dropna=True, min_valid=1)

    # 缺某指数：A + 微盘 两列
    root_one = str(tmp_path / "oneidx")
    _write_index_daily(root_one, {A_CODE: [(D0, 100), (D1, 101), (D2, 102), (D3, 103)]})
    _write_micro(root_one, [(D1, 0.01), (D3, 0.02)])
    f3, _ = fl.load_factors(data_dir=root_one)
    assert list(f3.columns) == ["沪深300R", "微盘"]
    f3d, _ = fl.load_factors(data_dir=root_one, min_valid=2)
    assert list(f3d.index) == [D1, D3]


# ============================================================
# U7：manager_profile.load_factor_panel + analyze
# ============================================================
def test_u7_manager_profile_panel_and_analyze(tmp_path, monkeypatch, capsys):
    root = str(tmp_path)
    dates = pd.bdate_range("2020-01-01", periods=320)
    sdates = [d.strftime("%Y%m%d") for d in dates]
    rng = np.random.default_rng(11)
    r_a = pd.Series(rng.normal(0.0003, 0.01, len(sdates) - 1), index=sdates[1:])
    r_b = pd.Series(rng.normal(0.0002, 0.012, len(sdates) - 1), index=sdates[1:])

    def _close(r):
        out = [100.0]
        for x in r:
            out.append(out[-1] * (1 + x))
        return out

    # 指数 A 中段缺 5 日（与微盘缺失日不重叠，检验逐因子样本 ≠ complete-case）
    a_miss = set(range(50, 55))
    _write_index_daily(
        root,
        {
            A_CODE: [(sdates[i], c) for i, c in enumerate(_close(r_a)) if i not in a_miss],
            B_CODE: list(zip(sdates, _close(r_b), strict=False)),
        },
    )
    # 每月首个交易日微盘缺失（复现数据侧形态）
    seen = set()
    skipped = 0
    micro = []
    for i, d in enumerate(dates[1:], start=1):
        key = (d.year, d.month)
        if key not in seen:
            seen.add(key)
            skipped += 1
            continue
        micro.append((sdates[i], float(rng.normal(0.0005, 0.01))))
    _write_micro(root, micro)

    monkeypatch.setattr(mp, "DATA", root)
    f, meta = mp.load_factor_panel()
    assert list(f.columns) == ["沪深300R", "中证500R", "微盘(自建)"]
    assert meta["微盘(自建)"] == "custom_index/micro_monthly"
    assert len(f) == len(sdates) - 1  # outer 面板：不 dropna
    assert int(f["微盘(自建)"].isna().sum()) == skipped
    assert f.index.is_monotonic_increasing and f.index.is_unique

    ret = 0.5 * r_a + 0.3 * r_b + pd.Series(rng.normal(0, 0.005, len(sdates) - 1), index=sdates[1:])
    a = mp.analyze(ret, f)
    assert a is not None
    assert a["n_panel"] == len(f)
    assert a["n"] == int(f.notna().all(axis=1).sum())
    assert a["n_dropped"] == a["n_panel"] - a["n"] == skipped + len(a_miss)
    assert a["nan_cols"] == ["沪深300R", "微盘(自建)"]  # 按 factors 列序
    assert a["n_by_factor"]["沪深300R"] == len(f) - len(a_miss)
    assert a["n_by_factor"]["微盘(自建)"] == int(f["微盘(自建)"].notna().sum())
    assert set(a) >= {
        "n",
        "cors",
        "single",
        "betas",
        "r2_multi",
        "begin",
        "end",
        "n_panel",
        "n_dropped",
        "nan_cols",
        "n_by_factor",
    }
    # cors/single 按逐因子有效样本（月首日仍参与单因子/相关）
    pair = pd.concat([ret.rename("f"), f["微盘(自建)"]], axis=1).dropna()
    assert a["n_by_factor"]["微盘(自建)"] > a["n"]
    assert a["cors"]["微盘(自建)"] == pytest.approx(pair["f"].corr(pair["微盘(自建)"]))
    slope = np.polyfit(pair["微盘(自建)"].values, pair["f"].values, 1)
    assert a["single"]["微盘(自建)"]["beta"] == pytest.approx(float(slope[0]))

    # 无缺失面板：n == n_panel
    a2 = mp.analyze(ret, pd.DataFrame({"完整因子": ret * 0.5}))
    assert a2 is not None and a2["n"] == a2["n_panel"] == len(f)
    assert a2["n_dropped"] == 0 and a2["nan_cols"] == []

    # profile() 主链（monkeypatch load_nav/declared_benchmark，不读生产库）
    monkeypatch.setattr(mp, "load_nav", lambda c: (ret, "000001"))
    monkeypatch.setattr(mp, "declared_benchmark", lambda c: ("", "测试基金"))
    res = mp.profile(code="000001", min_days=250)
    out = capsys.readouterr().out
    assert res and len(res) == 1
    r = res[0]
    assert set(r) >= {
        "code",
        "name",
        "cors",
        "single",
        "betas",
        "r2_multi",
        "n",
        "begin",
        "end",
        "dom",
    }
    assert r["dom"] in r["cors"]
    assert f"因缺失剔除 {skipped + len(a_miss)} 行" in out
    assert "微盘(自建)" in out


# ============================================================
# U8：CLI 输出（capsys，fixture）
# ============================================================
def test_u8_cli_output(tmp_path, monkeypatch, capsys):
    root = str(tmp_path)
    _base_fixture(root)
    _bind_root(monkeypatch, root)

    f, _ = fl.load_factors(style=False)
    fl.main(["--no-style", "--no-matrix"])
    out = capsys.readouterr().out
    assert "每列缺失数" in out
    assert "完整行数: 1 | 总行数: 4" in out
    for k, v in f.isna().sum().items():
        assert f"{k}={int(v)}" in out
    assert "微盘" in out and "缺每月首个交易日" in out
    assert "相关矩阵" not in out

    # 矩阵/相关矩阵默认仍打印
    fl.main(["--no-style"])
    out = capsys.readouterr().out
    assert "相关矩阵" in out

    # --dropna ≡ --min-valid 3（ncol=3）
    fd = fl.main(["--no-style", "--no-matrix", "--dropna"])
    out = capsys.readouterr().out
    assert "因子矩阵: (1, 3)" in out
    assert "总行数: 1" in out
    fm = fl.main(["--no-style", "--no-matrix", "--min-valid", "3"])
    capsys.readouterr()
    pd.testing.assert_frame_equal(fd, fm, check_exact=True)

    # --min-valid 2 实际保留 3 行
    f2 = fl.main(["--no-style", "--no-matrix", "--min-valid", "2"])
    out = capsys.readouterr().out
    assert len(f2) == 3
    assert "总行数: 3" in out

    # 冲突/越界 → argparse rc=2
    with pytest.raises(SystemExit) as ei:
        fl.main(["--no-style", "--dropna", "--min-valid", "1"])
    assert ei.value.code == 2
    capsys.readouterr()
    with pytest.raises(SystemExit) as ei:
        fl.main(["--no-style", "--min-valid", "99"])
    assert ei.value.code == 2
    capsys.readouterr()


def test_u8_style_flag_unchanged(tmp_path, monkeypatch, capsys):
    root = str(tmp_path)
    _base_fixture(root, with_style=True)
    _bind_root(monkeypatch, root)

    f_all, _ = fl.load_factors(style=True)
    assert list(f_all.columns) == ["沪深300R", "中证500R", "微盘", "价值"]
    f_nostyle, _ = fl.load_factors(style=False)
    assert list(f_nostyle.columns) == ["沪深300R", "中证500R", "微盘"]

    fl.main(["--no-style", "--no-matrix"])
    out = capsys.readouterr().out
    assert "价值" not in out
    fl.main(["--no-matrix"])
    out = capsys.readouterr().out
    assert "价值" in out


def test_u8_cli_passthrough(monkeypatch):
    """CLI 三跳：parser → research_cmds.cmd_factor_lib → factor_library.main。"""
    from cli.parser import build_parser

    calls = []
    monkeypatch.setattr(fl, "main", lambda argv=None: calls.append(list(argv or [])))
    p = build_parser()
    a = p.parse_args(["factor-lib", "--no-style", "--no-matrix", "--dropna", "--min-valid", "3"])
    a.func(a)
    assert calls[-1] == ["--no-style", "--no-matrix", "--dropna", "--min-valid", "3"]
    a = p.parse_args(["factor-lib"])
    a.func(a)
    assert calls[-1] == []  # 默认不追加两参（不覆盖库内默认）


# ============================================================
# U9：兼容符号（赤潮 analyze_b21.py 依赖）
# ============================================================
def test_u9_compat_symbols():
    from tools.research.factor_library import DEFAULT_DATA, SIZE_FULL, STYLE, _load_index

    assert list(inspect.signature(_load_index).parameters) == ["code", "data_dir"]
    assert isinstance(DEFAULT_DATA, str) and DEFAULT_DATA
    assert len(SIZE_FULL) == 5 and len(STYLE) == 6
    assert callable(_load_index)


# ============================================================
# U11：regress() complete-case（已知保留边界，行为不改）
# ============================================================
def test_u11_regress_complete_case():
    idx = [f"2020{i:04d}" for i in range(300)]
    rng = np.random.default_rng(7)
    f1 = pd.Series(rng.normal(0, 0.01, 300), index=idx)
    f2 = pd.Series(rng.normal(0, 0.01, 300), index=idx)
    micro = pd.Series(0.5 * f1.values + rng.normal(0, 0.005, 300), index=idx)
    micro.iloc[::15] = np.nan  # 20 个缺失日
    fund = 0.6 * f1 + 0.3 * f2 + pd.Series(rng.normal(0, 0.005, 300), index=idx)

    res_all = fl.regress(fund, pd.DataFrame({"f1": f1, "f2": f2, "微盘": micro}))
    res_no_micro = fl.regress(fund, pd.DataFrame({"f1": f1, "f2": f2}))
    assert res_all is not None and res_no_micro is not None
    # 含微盘列 → complete-case 丢 20 个缺失日；剔除微盘列后保留全部
    assert res_all["n"] == 280
    assert res_no_micro["n"] == 300
    assert set(res_all) >= {"alpha_comp", "alpha_lin", "t", "r2", "n", "betas", "cors"}
    assert set(res_all["betas"]) == {"f1", "f2", "微盘"}
    assert set(res_all["cors"]) == {"f1", "f2", "微盘"}

    # 含微盘 + 样本不足 250 → None
    micro_short = micro.iloc[:265].copy()
    micro_short.iloc[::12] = np.nan  # 23 个缺失 → 242 < 250
    res_short = fl.regress(
        fund.iloc[:265],
        pd.DataFrame({"f1": f1.iloc[:265], "f2": f2.iloc[:265], "微盘": micro_short}),
    )
    assert res_short is None


# ============================================================
# OBS-20261217-06：regress() min_valid / dropna（与 load_factors 同语义/同校验）
# ============================================================
def _u11_panel():
    idx = [f"2020{i:04d}" for i in range(300)]
    rng = np.random.default_rng(7)
    f1 = pd.Series(rng.normal(0, 0.01, 300), index=idx)
    f2 = pd.Series(rng.normal(0, 0.01, 300), index=idx)
    micro = pd.Series(0.5 * f1.values + rng.normal(0, 0.005, 300), index=idx)
    micro.iloc[::15] = np.nan  # 20 个缺失日
    fund = 0.6 * f1 + 0.3 * f2 + pd.Series(rng.normal(0, 0.005, 300), index=idx)
    return fund, pd.DataFrame({"f1": f1, "f2": f2, "微盘": micro})


def _old_regress(fund_ret, factors):
    j = pd.concat([fund_ret.rename("f"), factors], axis=1, join="inner").dropna()
    if len(j) < 250:
        return None
    fc = list(factors.columns)
    x = np.column_stack([np.ones(len(j))] + [j[c].values for c in fc])
    y = j["f"].values
    cf, *_ = np.linalg.lstsq(x, y, rcond=None)
    resid = y - x @ cf
    n, k = x.shape
    s2 = resid @ resid / (n - k)
    se = np.sqrt(s2 * np.linalg.inv(x.T @ x)[0, 0])
    return {
        "alpha_comp": (1 + cf[0]) ** 245 - 1,
        "alpha_lin": cf[0] * 245,
        "t": cf[0] / se,
        "r2": 1 - np.var(resid) / np.var(y),
        "n": len(j),
        "betas": {c: cf[1 + i] for i, c in enumerate(fc)},
        "cors": {c: float(j["f"].corr(j[c])) for c in fc},
    }


def test_obs06_regress_default_bitwise_equals_old():
    fund, factors = _u11_panel()
    old = _old_regress(fund, factors)
    new_default = fl.regress(fund, factors)
    assert new_default == old  # 逐位一致
    assert new_default["n"] == 280
    assert fl.regress(fund, factors, min_valid=3) == old  # dropna=True 允许 min_valid=列数
    sig = inspect.signature(fl.regress)
    assert sig.parameters["min_valid"].default == 0
    assert sig.parameters["min_valid"].kind is inspect.Parameter.KEYWORD_ONLY
    assert sig.parameters["dropna"].default is True
    assert sig.parameters["dropna"].kind is inspect.Parameter.KEYWORD_ONLY


def test_obs06_regress_dropna_false_keeps_union_rows():
    fund, factors = _u11_panel()
    # outer 并集 300 行（微盘 20 个缺失日仍计入 n）
    res = fl.regress(fund, factors, dropna=False, min_valid=0)
    assert res is not None and res["n"] == 300
    res2 = fl.regress(fund, factors, dropna=False, min_valid=2)
    assert res2 is not None and res2["n"] == 300
    # 估计算子只依赖非缺失行：与默认 complete-case 结果一致
    res_def = fl.regress(fund, factors)
    assert res["alpha_comp"] == pytest.approx(res_def["alpha_comp"])
    assert res["t"] == pytest.approx(res_def["t"])
    assert res["r2"] == pytest.approx(res_def["r2"])
    assert res["betas"] == pytest.approx(res_def["betas"])
    # fund 独有日期进入并集全行
    fund_extra = fund.copy()
    fund_extra.loc["20991231"] = 0.001
    res3 = fl.regress(fund_extra, factors, dropna=False, min_valid=0)
    assert res3 is not None and res3["n"] == 301


def test_obs06_regress_dropna_false_min_valid_filters_rows():
    idx = [f"2020{i:04d}" for i in range(300)]
    rng = np.random.default_rng(13)
    f1 = pd.Series(rng.normal(0, 0.01, 300), index=idx)
    f2 = pd.Series(rng.normal(0, 0.01, 300), index=idx)
    f3 = pd.Series(rng.normal(0, 0.01, 300), index=idx)
    f2.iloc[280:] = np.nan
    f3.iloc[280:] = np.nan  # 末 20 行仅 f1 非缺失（1 个因子）
    fund = 0.6 * f1 + 0.3 * f2 + pd.Series(rng.normal(0, 0.005, 300), index=idx)
    factors = pd.DataFrame({"f1": f1, "f2": f2, "f3": f3})
    r0 = fl.regress(fund, factors, dropna=False, min_valid=0)
    r2 = fl.regress(fund, factors, dropna=False, min_valid=2)
    assert r0 is not None and r0["n"] == 300
    assert r2 is not None and r2["n"] == 280  # 仅 1 个因子的 20 行被过滤


def test_obs06_regress_args_validation():
    fund, factors = _u11_panel()
    with pytest.raises(ValueError):
        fl.regress(fund, factors, min_valid=-1)
    with pytest.raises(ValueError):
        fl.regress(fund, factors, min_valid=4)
    with pytest.raises(ValueError):
        fl.regress(fund, factors, min_valid=99)
    with pytest.raises(ValueError):
        fl.regress(fund, factors, min_valid=1)  # dropna=True 冲突（ncol=3）
    with pytest.raises(ValueError):
        fl.regress(fund, factors, min_valid=2)  # dropna=True 冲突（ncol=3）
    # dropna=True + min_valid=3 合法
    assert fl.regress(fund, factors, min_valid=3) is not None


# ============================================================
# U10：真实只读 slow（T1/T2/T3/T5 快照锚点）
# ============================================================
RUN_DIR = r"D:\量化策略\回测产物\runs\20261216_123300_a4244e"


def _snapshot_dates():
    p = os.path.join(RUN_DIR, "snapshots.jsonl")
    if not os.path.exists(p):
        pytest.skip(f"快照文件不存在: {p}")
    snap = pd.read_json(p, lines=True)
    return sorted(set(snap["date"].astype(str)))


@pytest.mark.slow
def test_u10_real_outer_snapshot_anchor():
    f, _ = fl.load_factors(style=True)
    assert f.shape[1] == 12
    assert f.index.is_monotonic_increasing and f.index.is_unique
    assert list(f.columns)[:6] == [
        "沪深300R",
        "中证500R",
        "中证1000R",
        "中证2000R",
        "创业板R",
        "微盘",
    ]
    assert "20160201" in f.index and "20261130" in f.index
    others = [c for c in f.columns if c != "微盘"]
    assert len(others) == 11
    assert pd.isna(f.loc["20160201", "微盘"])  # 月首无行（Q1-A）
    assert np.isfinite(float(f.loc["20261130", "微盘"]))  # 2026-12-18 微盘补数后锚点
    for d in ("20160201", "20261130"):
        assert np.isfinite(f.loc[d, others].astype(float).values).all()

    snap = _snapshot_dates()
    assert len(snap) == 2629
    assert len(set(f.index) & set(snap)) == 2629  # 旧口径仅 2458
    assert (
        int(f["微盘"].reindex(snap).isna().sum()) == 130
    )  # 2026-12-18 补数后锚点：月首无行 130 日

    # 信息性锚点（随数据日更可能漂移，仅下限校验）
    assert f.shape[0] >= 5332
    assert int(f.dropna().shape[0]) >= 2477


@pytest.mark.slow
def test_u10_real_dropna_and_min_valid():
    root = fl.DEFAULT_DATA
    out = {}
    for k, c in fl.SIZE_FULL.items():
        s = fl._load_index(c, root)
        if s is not None:
            out[k] = s
    m = fl._load_micro(root)
    if m is not None:
        out["微盘"] = m
    for k, c in fl.STYLE.items():
        s = fl._load_index(c, root)
        if s is not None:
            out[k] = s
    old = pd.DataFrame(out).dropna()

    fd, _ = fl.load_factors(style=True, dropna=True)
    pd.testing.assert_frame_equal(fd, old, check_exact=True)
    assert int(fd.shape[0]) >= 2477  # 信息性
    snap = _snapshot_dates()
    assert len(set(fd.index) & set(snap)) == 2499  # 2026-12-18 微盘补数后锚点

    f12, _ = fl.load_factors(style=True, min_valid=len(old.columns))
    pd.testing.assert_frame_equal(fd, f12, check_exact=True)

    f, _ = fl.load_factors(style=True)
    for k in (0, 6, 11, 12):
        fk, _ = fl.load_factors(style=True, min_valid=k)
        pd.testing.assert_frame_equal(fk, f[f.notna().sum(axis=1) >= k], check_exact=True)
    with pytest.raises(ValueError):
        fl.load_factors(style=True, min_valid=-1)
    with pytest.raises(ValueError):
        fl.load_factors(style=True, min_valid=99)
    with pytest.raises(ValueError):
        fl.load_factors(style=True, dropna=True, min_valid=1)


@pytest.mark.slow
def test_u10_real_manager_profile_cli(capsys):
    res = mp.main(["--code", "004685", "--json"])
    capsys.readouterr()
    assert res and len(res) >= 1
    for k in ("code", "name", "n", "dom", "r2_multi"):
        assert k in res[0]
