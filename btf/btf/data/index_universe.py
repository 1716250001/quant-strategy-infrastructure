# -*- coding: utf-8 -*-
"""指数成分宇宙：index_weight 月末快照机器复算（v0.5 V5-4；05 §9.4）。

PIT 口径（05 §9.4「月末快照机器复算」+ 09 §14.7 B2）：
    成分在查询日 d 可用 ⇔ 取**快照日 < d** 的最新一份（d 之前已发布的最后
    月末快照）。月末快照（如 20160129）在次月首个交易日（20160201）生效
    ——同月末当日不可用（快照当日收盘后才完整，不前视）。

别名表：常见指数短名 → index_code（run.universe.index 既可写别名也可写
index_code；未登记别名**显式报错**，不做模糊匹配）。

引擎接线（runtime `universe.source=index`）：instruments = 回测期间各月
成分的**并集**（静态超集——引擎宇宙为静态身份，逐月切换由策略消费
`rt.index_universe` 月度映射）。

权重投影（REQ-20261212-01）：
    名单与权重**同一次读盘**成对构建（`_rows` / `_weights_raw`），避免两次
    读盘取到不同快照导致名单/权重错配。`weight` 列单位为**百分数**（快照原始
    和≈100，如 000300.SH@20160129 Σ=100.002），故对外按「同快照内过滤 null 与
    ≤0 后 wᵢ/Σw」归一——归一化对单位不敏感；原始和只作披露（`raw_sum`），
    **不**与 100 硬比。键语义：某月存在权重键 ⇔ 该月 chosen 快照存在且有效
    权重 ≥1 条；首月早于首份快照 ⇒ 无键（PIT 正确行为，不填 `{}`、不前向填充）。

日期合法性 fail-loud（REQ-20261215-04）：
    `_load` 逐行校验 `trade_date` 须为 8 位数字且合法日历日期（YYYYMMDD）；非法即
    抛 `RuntimeError`（含 `index_code`/`con_code`/`trade_date`/原因），拒绝静默跳过/
    规范化/选错快照——`snapshots`/`codes_before`/`monthly_codes`/`monthly_weights`
    共用 `_load`，同受保护。
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

import pyarrow.compute as pc

from btf.config.paths import MARKET_DATA_DIR

logger = logging.getLogger(__name__)

#: 常见指数别名（登记制——未列出的指数直接写 index_code）
INDEX_ALIASES: dict[str, str] = {
    "hs300": "000300.SH",  # 沪深300
    "zz500": "000905.SH",  # 中证500
    "sz50": "000016.SH",  # 上证50
    "zz1000": "000852.SH",  # 中证1000
    "cyb": "399006.SZ",  # 创业板指
}


def resolve_index(name: str) -> str:
    """指数名 → index_code（别名优先；原样返回已是 index_code 者）。"""
    return INDEX_ALIASES.get(name, name)


def _is_valid_ymd(value: object) -> bool:
    """`trade_date` 合法性：8 位数字且为合法日历日期（YYYYMMDD）。"""
    if not isinstance(value, str) or len(value) != 8 or not value.isdigit():
        return False
    try:
        datetime.strptime(value, "%Y%m%d")
    except ValueError:
        return False
    return True


class IndexUniverseProvider:
    """index_weight → 月度成分（PIT：快照日 < 查询日）。"""

    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root else MARKET_DATA_DIR
        # EX-4 完全体：取数**只经 core**（原直呼 `pq.read_table`）
        from btf.data.core import YearTableStore

        self._store = YearTableStore(self.root)
        self._snapshots: dict[str, list[str]] = {}  # index_code → 升序快照日
        self._rows: dict[str, dict[str, list[str]]] = {}  # code → {日: [con]}
        #: 与 `_rows` **同一次读盘**成对构建：code → {日: {con: 原始权重}}
        self._weights_raw: dict[str, dict[str, dict[str, float | None]]] = {}

    # ── 载入（每指数一次）──
    def _load(self, index_code: str) -> None:
        if index_code in self._rows:
            return
        # C5（REQ-20261212-01）：镜像 index_weight 缺 weight 列 ⇒ 明确文案
        # （读 schema 零数据代价；镜像语料常见只有 3 列）
        names = self._store.schema_names("index_weight")
        if names and "weight" not in names:
            raise RuntimeError(
                f"index_weight 表缺列 weight（实存列={names}）：指数权重投影需读该列"
                f"——镜像需含 weight（--data-dir={self.root}）"
            )
        table = self._store.read_file(
            "index_weight", columns=["index_code", "con_code", "trade_date", "weight"]
        )
        if table is None:
            raise FileNotFoundError(
                f"index_weight 表缺失: {self.root / 'index_weight'}（指数成分宇宙 V5-4 的数据前提）"
            )
        table = table.filter(pc.equal(table.column("index_code"), index_code))
        rows: dict[str, list[str]] = {}
        weights: dict[str, dict[str, float | None]] = {}
        seen: set[tuple[str, str]] = set()
        for con, ymd, weight in zip(
            table.column("con_code").to_pylist(),
            table.column("trade_date").to_pylist(),
            table.column("weight").to_pylist(),
            strict=True,
        ):
            # REQ-20261215-04：日期合法性 fail-loud（畸形/非法日历日拒绝入表；
            # 不静默跳过/规范化/前向填充——否则会选错快照、污染整月宇宙与权重）
            if not _is_valid_ymd(ymd):
                raise RuntimeError(
                    f"index_weight trade_date 非法：index_code={index_code} "
                    f"con_code={con} trade_date={ymd!r}"
                    f"（须为 YYYYMMDD 合法日历日期；拒绝静默跳过/规范化/选错快照）"
                )
            # A6：同 (index_code, con_code, trade_date) 多行 ⇒ fail-loud
            # （静默累加会放大权重、静默 last-wins 会掩盖数据缺陷）
            if (con, ymd) in seen:
                raise RuntimeError(
                    f"index_weight 主键重复：index_code={index_code} con_code={con} "
                    f"trade_date={ymd}（同键多行，拒绝累加/覆盖——先修数据源）"
                )
            seen.add((con, ymd))
            rows.setdefault(ymd, []).append(con)
            weights.setdefault(ymd, {})[con] = weight
        for day in rows:
            rows[day].sort()  # 确定性：成分列表升序
        self._rows[index_code] = rows
        self._weights_raw[index_code] = weights
        self._snapshots[index_code] = sorted(rows)

    # ── 查询 ──
    def snapshots(self, index_code: str) -> list[str]:
        """全部快照日（升序）。"""
        self._load(index_code)
        return list(self._snapshots[index_code])

    def codes_before(self, index_code: str, ymd: str) -> list[str]:
        """查询日 ymd 可用的成分（最新**快照日 < ymd**；无 → 空=诚实无数据）。"""
        self._load(index_code)
        chosen: str | None = None
        for day in self._snapshots[index_code]:
            if day < ymd:
                chosen = day
            else:
                break
        return list(self._rows[index_code][chosen]) if chosen else []

    def monthly_codes(self, index_code: str, start_ymd: str, end_ymd: str) -> dict[str, list[str]]:
        """逐月宇宙：{YYYYMM: 成分列表}——月宇宙 = 该月首日**之前**的最新快照。

        PIT：月首日前已发布的最后月末快照（即上月末或更早）；无快照的月
        → 空列表（不前向填充——诚实无数据）。
        """
        out: dict[str, list[str]] = {}
        year, month = int(start_ymd[:4]), int(start_ymd[4:6])
        end_key = end_ymd[:6]
        while f"{year:04d}{month:02d}" <= end_key:
            key = f"{year:04d}{month:02d}"
            out[key] = self.codes_before(index_code, f"{key}01")
            month += 1
            if month > 12:
                year, month = year + 1, 1
        return out

    def union_codes(self, index_code: str, start_ymd: str, end_ymd: str) -> list[str]:
        """期间各月成分并集（引擎静态宇宙超集，升序）。"""
        monthly = self.monthly_codes(index_code, start_ymd, end_ymd)
        return sorted({code for codes in monthly.values() for code in codes})

    def monthly_weights(
        self, index_code: str, start_ymd: str, end_ymd: str
    ) -> tuple[dict[str, dict[str, float]], list[dict[str, object]]]:
        """逐月权重：`{YYYYMM: {ts_code: w/Σw}}` + 披露元数据行（REQ-20261212-01）。

        键存在 ⇔ 该月 chosen 快照存在且 valid_rows ≥ 1（缺失月不出键、不填 `{}`）。
        meta 行字段固定：month / snapshot / rows / valid_rows / raw_sum /
        codes_rows / dropped（无键月：snapshot="-"、其余计数为 0）。
        归一化：同快照过滤 `null` 与 `≤0` 后 `wᵢ/Σw`（代码升序累加，确定性）。
        名单一致性：weights 键集 = 该月名单 ∩ 有效权重（名单本身零变更）。
        """
        self._load(index_code)
        out: dict[str, dict[str, float]] = {}
        meta: list[dict[str, object]] = []
        year, month = int(start_ymd[:4]), int(start_ymd[4:6])
        end_key = end_ymd[:6]
        while f"{year:04d}{month:02d}" <= end_key:
            key = f"{year:04d}{month:02d}"
            chosen: str | None = None
            for day in self._snapshots[index_code]:
                if day < f"{key}01":
                    chosen = day
                else:
                    break
            if chosen is None:
                meta.append(
                    {
                        "month": key,
                        "snapshot": "-",
                        "rows": 0,
                        "valid_rows": 0,
                        "raw_sum": 0.0,
                        "codes_rows": 0,
                        "dropped": 0,
                    }
                )
            else:
                raw = self._weights_raw[index_code][chosen]
                codes = self._rows[index_code][chosen]
                codes_set = set(codes)
                valid = {
                    con: w for con, w in raw.items() if w is not None and w > 0 and con in codes_set
                }
                raw_sum = 0.0
                for con in sorted(valid):  # 求和顺序固定（浮点确定性）
                    raw_sum += float(valid[con])
                if valid:
                    out[key] = {con: float(valid[con]) / raw_sum for con in sorted(valid)}
                else:
                    logger.warning(
                        "index_weight %s %s: 快照 %s 全部权重为 null 或 ≤0（valid_rows=0）"
                        "——该月无权重键、不注入空 dict",
                        index_code,
                        key,
                        chosen,
                    )
                meta.append(
                    {
                        "month": key,
                        "snapshot": chosen,
                        "rows": len(raw),
                        "valid_rows": len(valid),
                        "raw_sum": raw_sum if valid else 0.0,
                        "codes_rows": len(codes),
                        "dropped": len(raw) - len(valid),
                    }
                )
            month += 1
            if month > 12:
                year, month = year + 1, 1
        return out, meta


__all__ = ["INDEX_ALIASES", "IndexUniverseProvider", "resolve_index"]
