# -*- coding: utf-8 -*-
"""
tools/factor_library.py — 因子库（全收益基准 + 风格因子）

用途
----
为公募基金风格/α分析提供标准化因子集。所有因子均为本地可得，无需外部API。

因子集
------
【规模基准·全收益版】（P1-1 修复：价格指数少算分红，须用全收益）
    H00300.CSI        沪深300全收益
    H00905.CSI        中证500全收益
    H00852.CSI        中证1000全收益
    932000CNY010.CSI  中证2000全收益
    399606.SZ         创业板R（全收益）
    自建微盘月频        custom_index/micro_monthly.parquet

【风格因子】
    000919.CSI   300价值
    000918.CSI   300成长
    000803.CSI   300波动（低波）
    H00922.CSI   中证红利全收益
    930855.CSI   CS质量成长
    H20260.CSI   300动量全收益（2013-11起）

关键结论（2026-09-16 实测）
-------------------------
1. 全收益化效果：α下降 1.52pct（非正交口径）
2. **对称正交化会抹掉该效果**（仅降0.07pct）→ 已弃用对称正交化
3. 最终方案：**非正交多元回归**（OLS共线性下α仍无偏，β可解释）
4. 风格分类用**相关系数法**（不受共线性影响）

用法
----
    from tools.research.factor_library import load_factors
    F, meta = load_factors()            # 全收益规模基准
    F2, meta2 = load_factors(style=True)  # + 风格因子
"""

import argparse
import os

import numpy as np
import pandas as pd

import config
from common import reader

DEFAULT_DATA = config.MARKET_DATA_DIR

SIZE_FULL = {
    "沪深300R": "H00300.CSI",
    "中证500R": "H00905.CSI",
    "中证1000R": "H00852.CSI",
    "中证2000R": "932000CNY010.CSI",
    "创业板R": "399606.SZ",
}
STYLE = {
    "价值": "000919.CSI",
    "成长": "000918.CSI",
    "低波": "000803.CSI",
    "红利R": "H00922.CSI",
    "质量": "930855.CSI",
    "动量R": "H20260.CSI",
}


def _load_index(code, data_dir):
    """读指数日线收益率序列。

    index_daily 已迁移为按年分区，不能再按 {code}.parquet 定位文件
    （旧写法会静默返回 None，导致因子库整体为空）。
    """
    d = reader.read_code("index_daily", code, columns=["trade_date", "close"], root=data_dir)
    if d is None or d.empty:
        return None
    d = d.dropna()
    d["trade_date"] = d["trade_date"].astype(str)
    s = d.sort_values("trade_date").set_index("trade_date")["close"].pct_change().dropna()
    return s[s.abs() < 0.25]


def _load_micro(data_dir):
    p = os.path.join(data_dir, "custom_index", "micro_monthly.parquet")
    if not os.path.exists(p):
        return None
    d = pd.read_parquet(p)
    d["trade_date"] = d["trade_date"].astype(str)
    s = d.set_index("trade_date")["ret"]
    return s[s.abs() < 0.25]


def load_factors(
    style=False, data_dir=DEFAULT_DATA, *, min_valid: int = 0, dropna: bool = False
):
    """返回 (因子DataFrame, 元信息dict)。

    合并口径（默认 outer join）
    --------------------------
    各因子 index 不同（含自建微盘），默认按并集 outer 拼接并保留 NaN，
    索引升序（sort_index），由调用方自行决定 dropna 口径。
      - min_valid=k：保留「至少有 k 个非缺失因子」的行（默认 0 = 保留全部并集行）
      - dropna=True：等价 min_valid=len(columns)，仅保留整行无缺的行（旧行为）
      - dropna=True 与 min_valid 同传且 min_valid 既非 0 也非列数 → ValueError
      - min_valid 越界（<0 或 >列数）→ ValueError（按运行期实际列数校验）

    坏行规则不变：_load_index/_load_micro 逐列剔除 abs(ret)>=0.25 的坏值；
    在 outer 面板中表现为「该日该列为 NaN、日期行保留」，仅当整行无缺口径
    （dropna=True）时该行才消失。

    数据侧提示（不修数据）
    --------------------------------
    数据侧口径（2026-12-17 起，Q1-A 维持 v1）：自建微盘（custom_index/micro_monthly.parquet）缺每月首个交易日（月首无行，不补零），尾部随日更更新；月首该列为 NaN（旧口径会整行丢弃这些日期）。
    """
    out, meta = {}, {}
    for k, c in SIZE_FULL.items():
        s = _load_index(c, data_dir)
        if s is not None:
            out[k] = s
            meta[k] = {"code": c, "type": "规模-全收益"}
    m = _load_micro(data_dir)
    if m is not None:
        out["微盘"] = m
        meta["微盘"] = {"code": "self-built", "type": "规模-自建月频"}
    if style:
        for k, c in STYLE.items():
            s = _load_index(c, data_dir)
            if s is not None:
                out[k] = s
                meta[k] = {"code": c, "type": "风格"}
    f = pd.DataFrame(out)
    if f.empty:
        return f, meta
    f = f.sort_index()
    ncol = len(f.columns)
    if dropna and min_valid not in (0, ncol):
        raise ValueError(f"dropna=True 与 min_valid={min_valid} 冲突：应取 0 或 {ncol}")
    if not 0 <= min_valid <= ncol:
        raise ValueError(f"min_valid 需在 [0, {ncol}]，当前 {min_valid}")
    k = ncol if dropna else min_valid
    if k:
        f = f[f.notna().sum(axis=1) >= k]
    return f, meta


def regress(fund_ret, factors, orth=False, *, min_valid: int = 0, dropna: bool = True):
    """非正交多元回归（推荐）。orth=True 时用对称正交化（不推荐，见文档）。

    样本口径（OBS-20261217-06；与 load_factors 同语义/同校验）：
    - 默认 dropna=True, min_valid=0：对传入因子列 complete-case
      （pd.concat(..., join="inner").dropna()），与旧行为逐位一致；传入含「微盘」列
      的面板会丢弃微盘缺失日（缺月首日，月首无行）。
    - dropna=False：按并集 outer 拼接；min_valid=k（0..列数）仅保留「至少 k 个
      非缺失因子」的行，min_valid=0 保留并集全行。估计（lstsq）在过滤后面板的
      非缺失行上完成；n 为过滤后保留行数（min_valid=0 时即并集行数）。
    - 校验：dropna=True 且 min_valid not in (0, 列数) → ValueError；
      min_valid 不在 [0, 列数] → ValueError。
    - 行数 < 250 → None。
    """
    fc = list(factors.columns)
    ncol = len(fc)
    if dropna and min_valid not in (0, ncol):
        raise ValueError(f"dropna=True 与 min_valid={min_valid} 冲突：应取 0 或 {ncol}")
    if not 0 <= min_valid <= ncol:
        raise ValueError(f"min_valid 需在 [0, {ncol}]，当前 {min_valid}")
    if orth:
        x = factors.values
        mu, sd = x.mean(0), x.std(0)
        xs = (x - mu) / sd
        c = np.corrcoef(xs.T)
        w, v = np.linalg.eigh(c)
        w = np.maximum(w, 1e-10)
        factors = pd.DataFrame(
            xs @ (v @ np.diag(w**-0.5) @ v.T), index=factors.index, columns=factors.columns
        )
    if dropna:
        j = pd.concat([fund_ret.rename("f"), factors], axis=1, join="inner").dropna()
    else:
        j = pd.concat([fund_ret.rename("f"), factors], axis=1, join="outer")
        if min_valid:
            j = j[j[fc].notna().sum(axis=1) >= min_valid]
    if len(j) < 250:
        return None
    n_retained = len(j)
    jf = j.dropna()
    if len(jf) < 250:
        return None
    x = np.column_stack([np.ones(len(jf))] + [jf[c].values for c in fc])
    y = jf["f"].values
    cf, *_ = np.linalg.lstsq(x, y, rcond=None)
    resid = y - x @ cf
    n, k = x.shape
    s2 = resid @ resid / (n - k)
    se = np.sqrt(s2 * np.linalg.inv(x.T @ x)[0, 0])
    return {
        "alpha_comp": (1 + cf[0]) ** 245 - 1,  # 复利年化（主口径）
        "alpha_lin": cf[0] * 245,  # 线性年化（对照）
        "t": cf[0] / se,
        "r2": 1 - np.var(resid) / np.var(y),
        "n": n_retained,
        "betas": {c: cf[1 + i] for i, c in enumerate(fc)},
        "cors": {c: float(j["f"].corr(j[c])) for c in fc},
    }


def main(argv=None):
    """CLI 入口：打印因子矩阵概览、因子清单与相关矩阵。

    argv: 参数列表（None 则取 sys.argv[1:]），便于从统一入口 main.py 调用。
          --style   是否含风格因子（默认含）
          --matrix  是否打印完整相关矩阵（默认打印）
    """
    ap = argparse.ArgumentParser(description="因子库（全收益基准 + 风格因子）")
    ap.add_argument("--style", action="store_true", default=True, help="含风格因子（默认含）")
    ap.add_argument("--no-style", dest="style", action="store_false")
    ap.add_argument(
        "--no-matrix",
        dest="matrix",
        action="store_false",
        default=True,
        help="不打印相关矩阵，只看清单",
    )
    ap.add_argument(
        "--dropna", action="store_true", help="旧口径：仅保留全列无缺的行（等价 --min-valid <列数>）"
    )
    ap.add_argument(
        "--min-valid",
        type=int,
        default=0,
        help="保留至少 N 个非缺失因子的行（默认 0 = 保留全部并集行）",
    )
    a = ap.parse_args(argv)

    try:
        f, meta = load_factors(style=a.style, min_valid=a.min_valid, dropna=a.dropna)
    except ValueError as e:
        ap.error(str(e))
    if f is None or getattr(f, "empty", True):
        print("[WARN] 因子矩阵为空，请先准备基准指数与微盘指数数据")
        return None
    print(f"因子矩阵: {f.shape} | {f.index[0]} → {f.index[-1]}")
    for k, v in meta.items():
        print(f"  {k:<10} {v['code']:<18} {v['type']}")
    miss = " ".join(f"{k}={int(v)}" for k, v in f.isna().sum().items())
    print(f"每列缺失数: {miss}")
    print(f"完整行数: {int(f.dropna().shape[0])} | 总行数: {len(f)}")
    print("[提示] 微盘（自建月频）缺每月首个交易日（月首无行）；旧口径（整行无缺）请加 --dropna")
    if a.matrix:
        print("\n相关矩阵:")
        print(f.corr().round(3).to_string())
    return f


if __name__ == "__main__":
    main()
