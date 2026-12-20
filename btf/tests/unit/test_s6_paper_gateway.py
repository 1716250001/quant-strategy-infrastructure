# -*- coding: utf-8 -*-
"""L1 单测：s6_paper_gateway 本地模拟网关/预检/对照/内部自对账（REQ-20261220-02 W4）。

覆盖 03 §5.3 契约与 §5.4 验收判据 W4-T1–W4-T5：
    - precheck：七项正/负向（现金/可用数量、T+1、整手、涨跌停、ST/停牌、单票集中度、
      总敞口）；多违规全码 + 固定顺序；strategy.max_weight 放宽不可绕过硬上限；
      min(0.15, 0.20) 生效；NO_REFERENCE_PRICE；阈值来自 thresholds（非硬编码）；
    - oms：五态（FILLED/PARTIALLY_FILLED/UNFILLED/REJECTED/CANCELLED）与 lifecycle；
      created_at<=as_of 过滤与默认 as_of 取末快照；rejections 优先；确定性；
      参考 run 预言 522（445/10/0/67/0）；
    - parity：P1–P7 全过 → rc0；篡改 metrics/OMS → rc1 且 diffs 指到该项；
      容差边界；输入结构错 rc2；参考 run 7/7；
    - reconcile：C1–C10 全过 → rc0；逐项篡改 → rc1；容差边界；参考 run 10/10；
    - 静态扫描：无网络/外部通道/墙钟词；仅 stdlib+btf；固定 disclaimer 逐字。
"""

from __future__ import annotations

import ast
import copy
import importlib.util
import json
from pathlib import Path

import pytest
from btf.config import thresholds as thr_mod

pytestmark = [pytest.mark.l1]

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
TOOL_PATH = TOOLS_DIR / "s6_paper_gateway.py"
README_PATH = TOOLS_DIR / "README.md"
DEFAULT_THRESHOLDS = Path(thr_mod.__file__).resolve().parent / "thresholds.v1.json"
WORKSPACE_ROOT = Path(__file__).resolve().parents[4]
REF_RUN = WORKSPACE_ROOT / "回测产物" / "runs" / "20261215_193520_9c9253"
AS_OF = "2026-12-20"
EXPECTED_DISCLAIMER = (
    "本地模拟网关/预检/对照/内部自对账：仅基于 btf run 产物与显式输入，"
    "不接券商、不下真实订单，不等同券商对账 R1–R9 口径。"
)


def _load_tool():
    spec = importlib.util.spec_from_file_location("btf_s6_paper_gateway_tool", TOOL_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


TOOL = _load_tool()


def _write_json(path: Path, payload: object) -> Path:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _call_json(argv: list[str], capsys) -> tuple[int, dict | None, str]:
    rc = TOOL.main(argv)
    captured = capsys.readouterr()
    payload = json.loads(captured.out) if captured.out.strip() else None
    return rc, payload, captured.err


# ── precheck 夹具 ───────────────────────────────────────────
def _pos(
    qty: int = 0,
    *,
    available_qty: int | None = None,
    today_buy_qty: int = 0,
    last_price: float | None = 10.0,
    prev_close: float | None = 10.0,
    is_st: bool = False,
    is_suspended: bool = False,
    **extra,
) -> dict:
    payload = {
        "qty": qty,
        "available_qty": qty if available_qty is None else available_qty,
        "today_buy_qty": today_buy_qty,
        "last_price": last_price,
        "prev_close": prev_close,
        "is_st": is_st,
        "is_suspended": is_suspended,
    }
    payload.update(extra)
    return payload


def _account(
    *,
    as_of: str = AS_OF,
    nav: float = 100000.0,
    cash: float = 100000.0,
    positions: dict | None = None,
    strategy: dict | None = None,
) -> dict:
    payload = {
        "schema_version": "paper_account.v1",
        "as_of": as_of,
        "nav": nav,
        "cash": cash,
        "positions": positions or {},
    }
    if strategy is not None:
        payload["strategy"] = strategy
    return payload


def _intent(
    order_id: str = "O1",
    symbol: str = "AAA.SZ",
    side: str = "buy",
    qty: int = 100,
    price: float | None = 10.0,
    order_type: str = "limit",
) -> dict:
    return {
        "order_id": order_id,
        "symbol": symbol,
        "side": side,
        "qty": qty,
        "price": price,
        "order_type": order_type,
    }


def _intents(*orders: dict) -> dict:
    return {"schema_version": "paper_intents.v1", "orders": list(orders)}


def _precheck_payload(
    tmp_path: Path, account: dict, intents: dict, capsys, *extra: str
) -> tuple[int, dict | None, str]:
    acc_path = _write_json(tmp_path / "account.json", account)
    int_path = _write_json(tmp_path / "intents.json", intents)
    argv = [
        "precheck",
        "--intents",
        str(int_path),
        "--account",
        str(acc_path),
        "--json",
        *extra,
    ]
    return _call_json(argv, capsys)


def _patch_config_dir(monkeypatch, tmp_path: Path) -> Path:
    (tmp_path / "thresholds.v1.json").write_text(
        DEFAULT_THRESHOLDS.read_text(encoding="utf-8"), encoding="utf-8"
    )
    monkeypatch.setattr(thr_mod, "_CONFIG_DIR", tmp_path)
    return tmp_path / "thresholds.v1.json"


# ═════════════════════════════════════════════════════════════
class TestPrecheckBasics:
    def test_pass_shape_and_disclaimer(self, tmp_path, capsys):
        rc, payload, err = _precheck_payload(tmp_path, _account(), _intents(_intent()), capsys)
        assert rc == 0 and err == ""
        assert set(payload) == {
            "schema_version",
            "as_of",
            "thresholds_meta",
            "orders",
            "summary",
            "disclaimer",
        }
        assert payload["schema_version"] == "pretrade_report.v1"
        assert payload["as_of"] == AS_OF
        assert payload["thresholds_meta"]["single_weight_hard_limit"] == pytest.approx(0.20)
        assert payload["thresholds_meta"]["gross_limit"] == pytest.approx(1.05)
        assert payload["disclaimer"] == EXPECTED_DISCLAIMER
        assert payload["summary"] == {"n_orders": 1, "n_accepted": 1, "n_rejected": 0}
        assert len(payload["orders"]) == 1
        row = payload["orders"][0]
        assert set(row) == {"order_id", "symbol", "side", "qty", "ref_price", "decision", "reasons"}
        assert row == {
            "order_id": "O1",
            "symbol": "AAA.SZ",
            "side": "buy",
            "qty": 100,
            "ref_price": 10.0,
            "decision": "ACCEPT",
            "reasons": [],
        }

    def test_orders_keep_input_order_and_summary(self, tmp_path, capsys):
        intents = _intents(
            _intent("O2", qty=300),
            _intent("O1", qty=150),
            _intent("O3", qty=100),
        )
        rc, payload, _ = _precheck_payload(tmp_path, _account(), intents, capsys)
        assert rc == 0
        assert [row["order_id"] for row in payload["orders"]] == ["O2", "O1", "O3"]
        assert payload["summary"] == {"n_orders": 3, "n_accepted": 2, "n_rejected": 1}
        assert payload["orders"][1]["decision"] == "REJECT"
        assert payload["orders"][1]["reasons"] == ["NOT_ROUND_LOT"]

    def test_reject_orders_still_rc0_and_ok_marker_without_json(self, tmp_path, capsys):
        acc_path = _write_json(tmp_path / "account.json", _account())
        int_path = _write_json(tmp_path / "intents.json", _intents(_intent("O1", qty=150)))
        rc = TOOL.main(["precheck", "--intents", str(int_path), "--account", str(acc_path)])
        assert rc == 0
        out = capsys.readouterr().out
        assert "[ok]" in out
        assert "n_rejected=1" in out

    def test_out_file_matches_json_and_deterministic(self, tmp_path, capsys):
        acc_path = _write_json(tmp_path / "account.json", _account())
        int_path = _write_json(tmp_path / "intents.json", _intents(_intent()))
        out1 = tmp_path / "r1.json"
        out2 = tmp_path / "r2.json"
        argv = ["precheck", "--intents", str(int_path), "--account", str(acc_path)]
        assert TOOL.main([*argv, "--json", "--out", str(out1)]) == 0
        first = capsys.readouterr().out
        assert TOOL.main([*argv, "--json", "--out", str(out2)]) == 0
        second = capsys.readouterr().out
        assert first == second
        assert out1.read_bytes() == out2.read_bytes()
        assert out1.read_text(encoding="utf-8") == first

    def test_as_of_default_and_override(self, tmp_path, capsys):
        rc, payload, _ = _precheck_payload(
            tmp_path, _account(as_of="2026-12-21"), _intents(), capsys
        )
        assert rc == 0
        assert payload["as_of"] == "2026-12-21"
        rc, payload2, _ = _precheck_payload(
            tmp_path, _account(), _intents(), capsys, "--as-of", "2026-12-22"
        )
        assert rc == 0
        assert payload2["as_of"] == "2026-12-22"

    def test_invalid_as_of_rc2(self, tmp_path, capsys):
        rc, payload, err = _precheck_payload(
            tmp_path, _account(), _intents(), capsys, "--as-of", "2026/12/20"
        )
        assert rc == 2 and payload is None
        assert "YYYY-MM-DD" in err

    def test_empty_orders_ok(self, tmp_path, capsys):
        rc, payload, _ = _precheck_payload(tmp_path, _account(), _intents(), capsys)
        assert rc == 0
        assert payload["orders"] == []
        assert payload["summary"] == {"n_orders": 0, "n_accepted": 0, "n_rejected": 0}


class TestPrecheckValidationErrors:
    @pytest.mark.parametrize(
        "case,mutate",
        [
            ("account_schema", lambda a, i: a.update(schema_version="paper_account.v2")),
            ("account_missing_nav", lambda a, i: a.pop("nav")),
            ("account_nav_zero", lambda a, i: a.update(nav=0)),
            ("account_bad_as_of", lambda a, i: a.update(as_of="2026/12/20")),
            ("account_positions_not_obj", lambda a, i: a.update(positions=[])),
            ("account_pos_qty_negative", lambda a, i: a.update(positions={"AAA.SZ": _pos(-1)})),
            ("account_pos_bad_st", lambda a, i: a.update(positions={"AAA.SZ": _pos(0, is_st=1)})),
            (
                "account_limits_bad",
                lambda a, i: a.update(positions={"AAA.SZ": _pos(0, limit_up="x")}),
            ),
            ("account_strategy_bad", lambda a, i: a.update(strategy={"max_weight": "x"})),
            ("intents_schema", lambda a, i: i.update(schema_version="paper_intents.v2")),
            ("intents_orders_not_list", lambda a, i: i.update(orders={})),
            ("order_side_short", lambda a, i: i["orders"][0].update(side="short")),
            ("order_side_margin", lambda a, i: i["orders"][0].update(side="margin_buy")),
            ("order_qty_zero", lambda a, i: i["orders"][0].update(qty=0)),
            ("order_qty_float", lambda a, i: i["orders"][0].update(qty=100.0)),
            ("order_price_str", lambda a, i: i["orders"][0].update(price="10")),
            ("order_type_bad", lambda a, i: i["orders"][0].update(order_type="stop")),
            ("order_id_empty", lambda a, i: i["orders"][0].update(order_id="")),
            ("order_symbol_missing", lambda a, i: i["orders"][0].pop("symbol")),
        ],
    )
    def test_structure_error_rc2(self, tmp_path, capsys, case, mutate):
        account = _account()
        intents = _intents(_intent())
        mutate(account, intents)
        rc, payload, err = _precheck_payload(tmp_path, account, intents, capsys)
        assert rc == 2, case
        assert payload is None
        assert captured_err_has_error(err)

    def test_missing_input_files_and_bad_json_rc2(self, tmp_path, capsys):
        acc_path = _write_json(tmp_path / "account.json", _account())
        rc = TOOL.main(
            ["precheck", "--intents", str(tmp_path / "nope.json"), "--account", str(acc_path)]
        )
        assert rc == 2
        captured = capsys.readouterr()
        assert captured.out == "" and "[error]" in captured.err
        bad = tmp_path / "bad.json"
        bad.write_text("{not-json", encoding="utf-8")
        rc = TOOL.main(["precheck", "--intents", str(bad), "--account", str(acc_path)])
        assert rc == 2
        captured = capsys.readouterr()
        assert captured.out == "" and "非法 JSON" in captured.err

    def test_thresholds_outside_whitelist_rc2(self, tmp_path, capsys):
        alt = _write_json(
            tmp_path / "thresholds_alt.json",
            json.loads(DEFAULT_THRESHOLDS.read_text(encoding="utf-8")),
        )
        rc, payload, err = _precheck_payload(
            tmp_path, _account(), _intents(), capsys, "--thresholds", str(alt)
        )
        assert rc == 2 and payload is None
        assert "白名单" in err


def captured_err_has_error(err: str) -> bool:
    return "[error]" in err


@pytest.mark.parametrize(
    "case,account,intents,expected_reasons",
    [
        # 1 现金 / 可用数量
        (
            "cash_insufficient",
            _account(nav=10000.0, cash=500.0),
            _intents(_intent(qty=100, price=10.0)),
            ["INSUFFICIENT_CASH"],
        ),
        (
            "cash_boundary_ok",
            _account(nav=10000.0, cash=1000.0),
            _intents(_intent(qty=100, price=10.0)),
            [],
        ),
        (
            "available_insufficient",
            _account(positions={"AAA.SZ": _pos(300, available_qty=100)}),
            _intents(_intent(side="sell", qty=200)),
            ["INSUFFICIENT_POSITION"],
        ),
        (
            "available_ok",
            _account(positions={"AAA.SZ": _pos(300, available_qty=200)}),
            _intents(_intent(side="sell", qty=200)),
            [],
        ),
        # 2 T+1 可卖
        (
            "t1_locked",
            _account(positions={"AAA.SZ": _pos(300, available_qty=300, today_buy_qty=200)}),
            _intents(_intent(side="sell", qty=200)),
            ["T1_LOCKED"],
        ),
        (
            "t1_ok",
            _account(positions={"AAA.SZ": _pos(300, available_qty=300, today_buy_qty=200)}),
            _intents(_intent(side="sell", qty=100)),
            [],
        ),
        # 3 100 股整数倍
        (
            "buy_not_round_lot",
            _account(),
            _intents(_intent(qty=150)),
            ["NOT_ROUND_LOT"],
        ),
        (
            "sell_not_round_lot_partial",
            _account(positions={"AAA.SZ": _pos(300)}),
            _intents(_intent(side="sell", qty=150)),
            ["NOT_ROUND_LOT"],
        ),
        (
            "sell_odd_lot_full_position_ok",
            _account(positions={"AAA.SZ": _pos(150)}),
            _intents(_intent(side="sell", qty=150)),
            [],
        ),
        # 4 涨跌停价（prev_close=10 → 上限 11.00 / 下限 9.00）
        (
            "price_above_limit_up",
            _account(
                nav=1000000.0,
                cash=1000000.0,
                positions={"AAA.SZ": _pos(0, prev_close=10.0)},
            ),
            _intents(_intent(qty=100, price=11.01)),
            ["PRICE_LIMIT"],
        ),
        (
            "price_equal_limit_up_ok",
            _account(
                nav=1000000.0,
                cash=1000000.0,
                positions={"AAA.SZ": _pos(0, prev_close=10.0)},
            ),
            _intents(_intent(qty=100, price=11.00)),
            [],
        ),
        (
            "price_below_limit_down",
            _account(
                nav=1000000.0,
                cash=1000000.0,
                positions={"AAA.SZ": _pos(0, prev_close=10.0)},
            ),
            _intents(_intent(qty=100, price=8.99)),
            ["PRICE_LIMIT"],
        ),
        # 5 ST / 停牌
        (
            "st_blocked",
            _account(positions={"AAA.SZ": _pos(0, is_st=True)}),
            _intents(_intent(qty=100)),
            ["ST_BLOCKED"],
        ),
        (
            "suspended_blocked",
            _account(positions={"AAA.SZ": _pos(0, is_suspended=True)}),
            _intents(_intent(qty=100)),
            ["SUSPENDED_BLOCKED"],
        ),
        (
            "st_and_suspended_order",
            _account(positions={"AAA.SZ": _pos(0, is_st=True, is_suspended=True)}),
            _intents(_intent(qty=100)),
            ["ST_BLOCKED", "SUSPENDED_BLOCKED"],
        ),
        # 6 单票集中度（hard=0.20）
        (
            "single_weight_over_hard_limit",
            _account(nav=100000.0, cash=100000.0),
            _intents(_intent(qty=2100, price=10.0)),
            ["SINGLE_WEIGHT_HARD_LIMIT"],
        ),
        (
            "single_weight_at_boundary_ok",
            _account(nav=100000.0, cash=100000.0),
            _intents(_intent(qty=2000, price=10.0)),
            [],
        ),
        # 7 总敞口（gross=1.05）
        (
            "gross_exposure_over_limit",
            _account(
                nav=100000.0,
                cash=50000.0,
                positions={"AAA.SZ": _pos(9000, last_price=10.0)},
            ),
            _intents(_intent("O2", symbol="BBB.SZ", qty=1600, price=10.0)),
            ["GROSS_EXPOSURE_LIMIT"],
        ),
        (
            "gross_exposure_at_boundary_ok",
            _account(
                nav=100000.0,
                cash=50000.0,
                positions={"AAA.SZ": _pos(9000, last_price=10.0)},
            ),
            _intents(_intent("O2", symbol="BBB.SZ", qty=1500, price=10.0)),
            [],
        ),
    ],
)
def test_precheck_seven_rules_matrix(tmp_path, capsys, case, account, intents, expected_reasons):
    rc, payload, err = _precheck_payload(tmp_path, account, intents, capsys)
    assert rc == 0, case
    assert err == ""
    row = payload["orders"][0]
    assert row["reasons"] == expected_reasons, case
    assert row["decision"] == ("REJECT" if expected_reasons else "ACCEPT")


class TestPrecheckRulesExtra:
    def test_strategy_relax_cannot_bypass_hard_limit(self, tmp_path, capsys):
        account = _account(nav=100000.0, cash=100000.0, strategy={"max_weight": 0.5})
        rc, payload, _ = _precheck_payload(
            tmp_path, account, _intents(_intent(qty=2100, price=10.0)), capsys
        )
        assert rc == 0
        assert payload["thresholds_meta"]["single_weight_hard_limit"] == pytest.approx(0.20)
        assert payload["orders"][0]["reasons"] == ["SINGLE_WEIGHT_HARD_LIMIT"]

    def test_strategy_tighter_min_effective(self, tmp_path, capsys):
        account = _account(nav=100000.0, cash=100000.0, strategy={"max_weight": 0.15})
        rc, payload, _ = _precheck_payload(
            tmp_path, account, _intents(_intent(qty=1600, price=10.0)), capsys
        )
        assert rc == 0
        assert payload["orders"][0]["reasons"] == ["SINGLE_WEIGHT_HARD_LIMIT"]
        rc, payload, _ = _precheck_payload(
            tmp_path, account, _intents(_intent(qty=1500, price=10.0)), capsys
        )
        assert rc == 0
        assert payload["orders"][0]["reasons"] == []

    def test_existing_position_counts_toward_single_weight(self, tmp_path, capsys):
        account = _account(
            nav=100000.0,
            cash=100000.0,
            positions={"AAA.SZ": _pos(1000, last_price=10.0)},
        )
        rc, payload, _ = _precheck_payload(
            tmp_path, account, _intents(_intent(qty=1100, price=10.0)), capsys
        )
        assert rc == 0
        assert payload["orders"][0]["reasons"] == ["SINGLE_WEIGHT_HARD_LIMIT"]

    def test_price_limit_explicit_bounds_override(self, tmp_path, capsys):
        account = _account(
            nav=1000000.0,
            cash=1000000.0,
            positions={"AAA.SZ": _pos(0, limit_up=12.0, limit_down=9.0)},
        )
        rc, payload, _ = _precheck_payload(
            tmp_path, account, _intents(_intent(qty=100, price=11.5)), capsys
        )
        assert rc == 0
        assert payload["orders"][0]["reasons"] == []
        rc, payload, _ = _precheck_payload(
            tmp_path, account, _intents(_intent(qty=100, price=8.5)), capsys
        )
        assert rc == 0
        assert payload["orders"][0]["reasons"] == ["PRICE_LIMIT"]

    def test_price_limit_rounding_half_up(self, tmp_path, capsys):
        # prev_close=10.05 → 上限 11.055 → 11.06；下限 9.045 → 9.05
        account = _account(
            nav=1000000.0,
            cash=1000000.0,
            positions={"AAA.SZ": _pos(0, prev_close=10.05)},
        )
        rc, payload, _ = _precheck_payload(
            tmp_path, account, _intents(_intent(qty=100, price=11.06)), capsys
        )
        assert rc == 0
        assert payload["orders"][0]["reasons"] == []
        rc, payload, _ = _precheck_payload(
            tmp_path, account, _intents(_intent(qty=100, price=11.07)), capsys
        )
        assert rc == 0
        assert payload["orders"][0]["reasons"] == ["PRICE_LIMIT"]
        rc, payload, _ = _precheck_payload(
            tmp_path, account, _intents(_intent(qty=100, price=9.05)), capsys
        )
        assert rc == 0
        assert payload["orders"][0]["reasons"] == []
        rc, payload, _ = _precheck_payload(
            tmp_path, account, _intents(_intent(qty=100, price=9.04)), capsys
        )
        assert rc == 0
        assert payload["orders"][0]["reasons"] == ["PRICE_LIMIT"]

    def test_price_limit_skipped_without_prev_close_and_limits(self, tmp_path, capsys):
        account = _account(
            nav=1000000.0,
            cash=1000000.0,
            positions={"AAA.SZ": _pos(0, last_price=10.0, prev_close=None)},
        )
        rc, payload, _ = _precheck_payload(
            tmp_path, account, _intents(_intent(qty=100, price=50.0)), capsys
        )
        assert rc == 0
        assert payload["orders"][0]["reasons"] == []

    def test_no_reference_price(self, tmp_path, capsys):
        rc, payload, _ = _precheck_payload(
            tmp_path,
            _account(),
            _intents(_intent("O1", symbol="NOPE.SZ", price=None, order_type="market")),
            capsys,
        )
        assert rc == 0
        row = payload["orders"][0]
        assert row["decision"] == "REJECT"
        assert row["reasons"] == ["NO_REFERENCE_PRICE"]
        assert row["ref_price"] is None
        assert payload["summary"] == {"n_orders": 1, "n_accepted": 0, "n_rejected": 1}

    def test_market_order_uses_last_price(self, tmp_path, capsys):
        account = _account(positions={"AAA.SZ": _pos(100, last_price=10.5)})
        rc, payload, _ = _precheck_payload(
            tmp_path,
            account,
            _intents(_intent(side="sell", qty=100, price=None, order_type="market")),
            capsys,
        )
        assert rc == 0
        row = payload["orders"][0]
        assert row["ref_price"] == pytest.approx(10.5)
        assert row["decision"] == "ACCEPT"

    def test_multi_violation_sell_fixed_order(self, tmp_path, capsys):
        account = _account(
            nav=100000.0,
            cash=100000.0,
            positions={
                "AAA.SZ": _pos(
                    50,
                    available_qty=10,
                    today_buy_qty=40,
                    last_price=10.0,
                    prev_close=10.0,
                    is_st=True,
                    is_suspended=True,
                )
            },
        )
        rc, payload, _ = _precheck_payload(
            tmp_path, account, _intents(_intent(side="sell", qty=150, price=11.5)), capsys
        )
        assert rc == 0
        assert payload["orders"][0]["reasons"] == [
            "INSUFFICIENT_POSITION",
            "T1_LOCKED",
            "NOT_ROUND_LOT",
            "PRICE_LIMIT",
            "ST_BLOCKED",
            "SUSPENDED_BLOCKED",
        ]

    def test_multi_violation_buy_fixed_order(self, tmp_path, capsys):
        account = _account(
            nav=10000.0,
            cash=100.0,
            positions={"AAA.SZ": _pos(9000, last_price=10.0)},
        )
        rc, payload, _ = _precheck_payload(
            tmp_path,
            account,
            _intents(_intent("O1", symbol="BBB.SZ", qty=150, price=100.0)),
            capsys,
        )
        assert rc == 0
        assert payload["orders"][0]["reasons"] == [
            "INSUFFICIENT_CASH",
            "NOT_ROUND_LOT",
            "SINGLE_WEIGHT_HARD_LIMIT",
            "GROSS_EXPOSURE_LIMIT",
        ]


class TestPrecheckThresholdsFromConfig:
    def test_single_weight_and_gross_limits_read_from_thresholds(
        self, tmp_path, monkeypatch, capsys
    ):
        _patch_config_dir(monkeypatch, tmp_path)
        payload = json.loads(DEFAULT_THRESHOLDS.read_text(encoding="utf-8"))
        for rule in payload["rules"]:
            if rule["id"] == "L5_single_weight_p1":
                rule["threshold"] = 0.15
            if rule["id"] == "L5_gross_p1":
                rule["threshold"] = 0.30
        alt = _write_json(tmp_path / "thresholds_alt.json", payload)
        account = _account(
            nav=100000.0,
            cash=100000.0,
            positions={"AAA.SZ": _pos(2500, last_price=10.0)},
        )
        # 单票：1600*10/100000=0.16 > 0.15（若硬编码 0.20 则会 ACCEPT）
        rc, out, _ = _precheck_payload(
            tmp_path,
            _account(nav=100000.0, cash=100000.0),
            _intents(_intent(qty=1600, price=10.0)),
            capsys,
            "--thresholds",
            str(alt),
        )
        assert rc == 0
        assert out["thresholds_meta"]["single_weight_hard_limit"] == pytest.approx(0.15)
        assert out["thresholds_meta"]["gross_limit"] == pytest.approx(0.30)
        assert out["orders"][0]["reasons"] == ["SINGLE_WEIGHT_HARD_LIMIT"]
        # 总敞口：(25000 + 8000)/100000=0.33 > 0.30；单票 800*10/100000=0.08 不触发
        rc, out, _ = _precheck_payload(
            tmp_path,
            account,
            _intents(_intent("O2", symbol="BBB.SZ", qty=800, price=10.0)),
            capsys,
            "--thresholds",
            str(alt),
        )
        assert rc == 0
        assert out["orders"][0]["reasons"] == ["GROSS_EXPOSURE_LIMIT"]
        # 对照默认（0.20 / 1.05）同样订单均 ACCEPT → 证明阈值来自配置
        rc, out_default, _ = _precheck_payload(
            tmp_path,
            _account(
                nav=100000.0,
                cash=100000.0,
                positions={"AAA.SZ": _pos(2500, last_price=10.0)},
            ),
            _intents(_intent("O2", symbol="BBB.SZ", qty=800, price=10.0)),
            capsys,
        )
        assert rc == 0
        assert out_default["orders"][0]["reasons"] == []


# ── run / oms / parity / reconcile 夹具 ──────────────────────
def _run_order(
    order_id: str = "O1",
    created_at: str = "20261221",
    symbol: str = "AAA.SZ",
    side: str = "buy",
    qty: int = 100,
    order_type: str = "market",
) -> dict:
    return {
        "order_id": order_id,
        "created_at": created_at,
        "symbol": symbol,
        "side": side,
        "qty": qty,
        "order_type": order_type,
        "limit_price": None,
        "tag": None,
        "tif": "day",
    }


def _fill(
    fill_id: str,
    order_id: str,
    qty: int,
    *,
    price: float = 10.0,
    fill_date: str = "20261222",
    fee_total: float = 0.0,
) -> dict:
    return {
        "fill_id": fill_id,
        "order_id": order_id,
        "symbol": "AAA.SZ",
        "side": "buy",
        "qty": qty,
        "price": price,
        "ref_price": price,
        "fee": {
            "commission": fee_total,
            "stamp_duty": 0.0,
            "transfer_fee": 0.0,
            "total": fee_total,
        },
        "fill_date": fill_date,
        "fill_timing": "open",
    }


def _rejection(
    order_id: str, code: str = "insufficient_cash", created_at: str = "20261221"
) -> dict:
    return {
        "code": code,
        "message": "synthetic",
        "order": _run_order(order_id, created_at=created_at),
    }


def _snap(
    date_str: str,
    total_value: float,
    cash: float,
    market_value: float,
    positions_qty: dict | None = None,
) -> dict:
    return {
        "date": date_str,
        "total_value": total_value,
        "cash": cash,
        "market_value": market_value,
        "positions_qty": positions_qty if positions_qty is not None else {},
    }


def _write_run_files(
    root: Path,
    *,
    run_id: str = "synth_w4_run_0001",
    orders: list[dict] | None = None,
    fills: list[dict] | None = None,
    rejections: list[dict] | None = None,
    snapshots: list[dict] | None = None,
    metrics: dict | None = None,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    orders = orders if orders is not None else [_run_order("O1")]
    fills = fills if fills is not None else []
    rejections = rejections if rejections is not None else []
    snapshots = snapshots if snapshots is not None else [_snap("20261221", 100000.0, 100000.0, 0.0)]
    if metrics is None:
        last_total = snapshots[-1]["total_value"] if snapshots else 0.0
        metrics = {
            "final_nav": last_total,
            "n_fills": float(len(fills)),
            "total_fees": sum(float(f["fee"]["total"]) for f in fills),
        }
    events = [
        {"seq": i + 1, "kind": "order_submitted", "payload": {"order": order}}
        for i, order in enumerate(orders)
    ]
    (root / "manifest.json").write_text(json.dumps({"run_id": run_id}), encoding="utf-8")
    (root / "events.jsonl").write_text(
        "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events), encoding="utf-8"
    )
    (root / "fills.jsonl").write_text(
        "".join(json.dumps(f, ensure_ascii=False) + "\n" for f in fills), encoding="utf-8"
    )
    (root / "rejections.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rejections), encoding="utf-8"
    )
    (root / "snapshots.jsonl").write_text(
        "".join(json.dumps(s, ensure_ascii=False) + "\n" for s in snapshots), encoding="utf-8"
    )
    (root / "metrics.json").write_text(
        json.dumps({"contract_version": "runresult.v1", "metrics": metrics}), encoding="utf-8"
    )
    return root


def _baseline_run(root: Path, **overrides) -> Path:
    kwargs = {
        "orders": [
            _run_order("O1", "20261221", "AAA.SZ", "buy", 100),
            _run_order("O2", "20261221", "AAA.SZ", "buy", 100),
            _run_order("O3", "20261222", "AAA.SZ", "sell", 100),
        ],
        "fills": [_fill("F1", "O1", 100, fee_total=5.0)],
        "rejections": [_rejection("O3", "insufficient_position", created_at="20261222")],
        "snapshots": [
            _snap("20261221", 100000.0, 100000.0, 0.0),
            _snap("20261222", 100000.0, 99000.0, 1000.0, {"AAA.SZ": 100}),
        ],
    }
    kwargs.update(overrides)
    return _write_run_files(root, **kwargs)


def _build_oms(run_dir: Path, oms_path: Path, capsys, *extra: str) -> Path:
    rc = TOOL.main(["oms", "--run", str(run_dir), "--out", str(oms_path), *extra])
    assert rc == 0
    capsys.readouterr()
    return oms_path


# ═════════════════════════════════════════════════════════════
class TestOms:
    def _five_state_run(self, root: Path) -> Path:
        orders = [
            _run_order("O1", "20261220", "AAA.SZ", "buy", 100),
            _run_order("O2", "2026-12-20", "AAA.SZ", "buy", 100),
            _run_order("O3", "20261221", "AAA.SZ", "buy", 100),
            _run_order("O4", "20261221", "AAA.SZ", "buy", 100),
            _run_order("O5", "20261221", "AAA.SZ", "buy", 100),
            _run_order("O6", "20261221", "AAA.SZ", "buy", 100),
        ]
        fills = [
            _fill("F2", "O1", 40, fill_date="20261221"),
            _fill("F1", "O1", 60, fill_date="20261222"),
            _fill("F3", "O2", 40, fill_date="20261221"),
        ]
        rejections = [_rejection("O4", "insufficient_cash", created_at="20261221")]
        snapshots = [
            _snap("20261221", 100000.0, 100000.0, 0.0),
            _snap("20261222", 100000.0, 99000.0, 1000.0, {"AAA.SZ": 100}),
        ]
        return _write_run_files(
            root, orders=orders, fills=fills, rejections=rejections, snapshots=snapshots
        )

    def _cancels(self, tmp_path: Path) -> Path:
        return _write_json(
            tmp_path / "cancels.json",
            {
                "schema_version": "paper_cancels.v1",
                "cancels": [
                    {"order_id": "O5", "cancel_at": "2026-12-21"},
                    {"order_id": "O6", "cancel_at": "2026-12-25"},
                ],
            },
        )

    def test_five_states_and_lifecycle(self, tmp_path, capsys):
        run_dir = self._five_state_run(tmp_path / "run")
        cancels = self._cancels(tmp_path)
        oms_path = tmp_path / "oms.json"
        rc, payload, err = _call_json(
            [
                "oms",
                "--run",
                str(run_dir),
                "--cancels",
                str(cancels),
                "--as-of",
                "2026-12-21",
                "--out",
                str(oms_path),
                "--json",
            ],
            capsys,
        )
        assert rc == 0 and err == ""
        assert set(payload) == {
            "schema_version",
            "as_of",
            "run_id",
            "orders",
            "summary",
            "disclaimer",
        }
        assert payload["schema_version"] == "paper_oms.v1"
        assert payload["as_of"] == "2026-12-21"
        assert payload["run_id"] == "synth_w4_run_0001"
        assert payload["disclaimer"] == EXPECTED_DISCLAIMER
        orders = payload["orders"]
        assert [o["order_id"] for o in orders] == ["O1", "O2", "O3", "O4", "O5", "O6"]
        for order in orders:
            assert set(order) == {
                "order_id",
                "symbol",
                "side",
                "qty",
                "order_type",
                "created_at",
                "state",
                "filled_qty",
                "fills",
                "reject_code",
                "cancel_at",
                "lifecycle",
            }
        by_id = {o["order_id"]: o for o in orders}
        assert by_id["O1"]["state"] == "FILLED"
        assert by_id["O1"]["filled_qty"] == 100
        assert by_id["O1"]["created_at"] == "2026-12-20"
        assert by_id["O1"]["lifecycle"] == ["SUBMITTED", "ACKED", "FILLED"]
        assert [f["fill_id"] for f in by_id["O1"]["fills"]] == ["F2", "F1"]
        assert set(by_id["O1"]["fills"][0]) == {"fill_id", "qty", "price", "fill_date"}
        assert by_id["O2"]["state"] == "PARTIALLY_FILLED"
        assert by_id["O2"]["filled_qty"] == 40
        assert by_id["O2"]["lifecycle"] == ["SUBMITTED", "ACKED", "PARTIALLY_FILLED"]
        assert by_id["O3"]["state"] == "UNFILLED"
        assert by_id["O3"]["filled_qty"] == 0
        assert by_id["O3"]["lifecycle"] == ["SUBMITTED", "ACKED", "UNFILLED"]
        assert by_id["O4"]["state"] == "REJECTED"
        assert by_id["O4"]["reject_code"] == "insufficient_cash"
        assert by_id["O4"]["lifecycle"] == ["SUBMITTED", "REJECTED"]
        assert by_id["O4"]["filled_qty"] == 0
        assert by_id["O5"]["state"] == "CANCELLED"
        assert by_id["O5"]["cancel_at"] == "2026-12-21"
        assert by_id["O5"]["lifecycle"] == ["SUBMITTED", "ACKED", "CANCELLED"]
        assert by_id["O6"]["state"] == "UNFILLED"
        assert by_id["O6"]["cancel_at"] is None
        summary = {
            "n_orders": 6,
            "n_filled": 1,
            "n_partially_filled": 1,
            "n_unfilled": 2,
            "n_rejected": 1,
            "n_cancelled": 1,
        }
        assert payload["summary"] == summary
        assert (
            oms_path.read_text(encoding="utf-8")
            == json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2, default=float)
            + "\n"
        )

    def test_rejected_priority_over_fills_and_cancel(self, tmp_path, capsys):
        run_dir = _write_run_files(
            tmp_path / "run",
            orders=[_run_order("O1", "20261221", "AAA.SZ", "buy", 100)],
            fills=[_fill("F1", "O1", 50)],
            rejections=[_rejection("O1", "limit_down", created_at="20261221")],
            snapshots=[_snap("20261221", 100000.0, 100000.0, 0.0)],
        )
        cancels = _write_json(
            tmp_path / "cancels.json",
            {
                "schema_version": "paper_cancels.v1",
                "cancels": [{"order_id": "O1", "cancel_at": "2026-12-21"}],
            },
        )
        rc, payload, _ = _call_json(
            [
                "oms",
                "--run",
                str(run_dir),
                "--cancels",
                str(cancels),
                "--as-of",
                "2026-12-21",
                "--json",
            ],
            capsys,
        )
        assert rc == 0
        order = payload["orders"][0]
        assert order["state"] == "REJECTED"
        assert order["reject_code"] == "limit_down"
        assert order["filled_qty"] == 50
        assert order["lifecycle"] == ["SUBMITTED", "REJECTED"]

    def test_as_of_filter_default_and_override(self, tmp_path, capsys):
        run_dir = _write_run_files(
            tmp_path / "run",
            orders=[
                _run_order("O1", "20261221", "AAA.SZ", "buy", 100),
                _run_order("O2", "20261222", "AAA.SZ", "buy", 100),
            ],
            snapshots=[_snap("20261221", 100000.0, 100000.0, 0.0)],
        )
        rc, payload, _ = _call_json(["oms", "--run", str(run_dir), "--json"], capsys)
        assert rc == 0
        assert payload["as_of"] == "2026-12-21"
        assert [o["order_id"] for o in payload["orders"]] == ["O1"]
        rc, payload2, _ = _call_json(
            ["oms", "--run", str(run_dir), "--as-of", "2026-12-22", "--json"], capsys
        )
        assert rc == 0
        assert payload2["as_of"] == "2026-12-22"
        assert [o["order_id"] for o in payload2["orders"]] == ["O1", "O2"]

    def test_determinism_two_json_runs_identical(self, tmp_path, capsys):
        run_dir = self._five_state_run(tmp_path / "run")
        cancels = self._cancels(tmp_path)
        argv = ["oms", "--run", str(run_dir), "--cancels", str(cancels), "--as-of", "2026-12-21"]
        rc1, p1, _ = _call_json([*argv, "--json"], capsys)
        rc2, p2, _ = _call_json([*argv, "--json"], capsys)
        assert rc1 == rc2 == 0
        assert json.dumps(p1, sort_keys=True) == json.dumps(p2, sort_keys=True)
        first = json.dumps(p1, ensure_ascii=False, sort_keys=True, indent=2, default=float) + "\n"
        assert '"generated_at"' not in first
        assert "now" not in first.lower().replace("known", "")

    def test_non_json_ok_marker(self, tmp_path, capsys):
        run_dir = _write_run_files(tmp_path / "run")
        rc = TOOL.main(["oms", "--run", str(run_dir)])
        assert rc == 0
        out = capsys.readouterr().out
        assert "[ok]" in out
        assert "n_orders=1" in out

    def test_oms_usage_errors_rc2(self, tmp_path, capsys):
        run_dir = _write_run_files(tmp_path / "run")
        rc, payload, err = _call_json(
            ["oms", "--run", str(run_dir), "--as-of", "20261221", "--json"], capsys
        )
        assert rc == 2 and payload is None
        assert "YYYY-MM-DD" in err
        bad_cancels = _write_json(
            tmp_path / "cancels_bad.json",
            {
                "schema_version": "paper_cancels.v1",
                "cancels": [{"order_id": "O1", "cancel_at": "2026/12/21"}],
            },
        )
        rc, payload, err = _call_json(
            ["oms", "--run", str(run_dir), "--cancels", str(bad_cancels), "--json"], capsys
        )
        assert rc == 2 and payload is None
        assert "[error]" in err
        rc, payload, err = _call_json(
            ["oms", "--run", str(run_dir), "--cancels", str(tmp_path / "nope.json"), "--json"],
            capsys,
        )
        assert rc == 2 and payload is None
        wrong_schema = _write_json(
            tmp_path / "cancels_wrong.json", {"schema_version": "paper_cancels.v2", "cancels": []}
        )
        rc, payload, _ = _call_json(
            ["oms", "--run", str(run_dir), "--cancels", str(wrong_schema), "--json"], capsys
        )
        assert rc == 2 and payload is None

    def test_oms_run_data_errors_rc1(self, tmp_path, capsys):
        empty = tmp_path / "empty_run"
        empty.mkdir()
        rc, payload, err = _call_json(["oms", "--run", str(empty), "--json"], capsys)
        assert rc == 1 and payload is None
        assert "manifest.json" in err
        no_snap = _write_run_files(tmp_path / "run_nosnap", orders=[], fills=[], snapshots=[])
        rc, payload, err = _call_json(["oms", "--run", str(no_snap), "--json"], capsys)
        assert rc == 1 and payload is None
        assert "as_of" in err
        bad_line = _write_run_files(tmp_path / "run_badline")
        (bad_line / "events.jsonl").write_text("{broken\n", encoding="utf-8")
        rc, payload, _ = _call_json(["oms", "--run", str(bad_line), "--json"], capsys)
        assert rc == 1 and payload is None

    def test_reference_run_prediction(self, tmp_path, capsys):
        if not REF_RUN.exists():
            pytest.skip("参考 run 不在工作区")
        rc, payload, err = _call_json(["oms", "--run", str(REF_RUN), "--json"], capsys)
        assert rc == 0 and err == ""
        assert payload["as_of"] == "2026-11-30"
        assert payload["run_id"] == "20261215_193520_9c9253"
        assert payload["summary"] == {
            "n_orders": 522,
            "n_filled": 445,
            "n_partially_filled": 10,
            "n_unfilled": 0,
            "n_rejected": 67,
            "n_cancelled": 0,
        }


# ═════════════════════════════════════════════════════════════
class TestParity:
    def _prepared(self, tmp_path, capsys, run_kwargs: dict | None = None):
        run_dir = _baseline_run(tmp_path / "run", **(run_kwargs or {}))
        oms_path = _build_oms(run_dir, tmp_path / "oms.json", capsys)
        return run_dir, oms_path

    def test_all_pass_shape_and_summary(self, tmp_path, capsys):
        run_dir, oms_path = self._prepared(tmp_path, capsys)
        rc, payload, err = _call_json(
            ["parity", "--run", str(run_dir), "--oms", str(oms_path), "--json"], capsys
        )
        assert rc == 0 and err == ""
        assert set(payload) == {
            "schema_version",
            "as_of",
            "run_id",
            "oms_file",
            "checks",
            "summary",
            "disclaimer",
        }
        assert payload["schema_version"] == "parity_report.v1"
        assert payload["as_of"] == "2026-12-22"
        assert payload["run_id"] == "synth_w4_run_0001"
        assert payload["oms_file"] == str(oms_path)
        assert payload["disclaimer"] == EXPECTED_DISCLAIMER
        assert [c["id"] for c in payload["checks"]] == [
            "P1_ORDERS_SET",
            "P2_FILLS",
            "P3_STATE_MACHINE",
            "P4_METRICS_FILLS",
            "P5_METRICS_NAV",
            "P6_SNAPSHOTS",
            "P7_REJECTIONS",
        ]
        for check in payload["checks"]:
            assert set(check) == {"id", "passed", "n_diff", "diffs"}
            assert check["passed"] is True
            assert check["n_diff"] == 0
            assert check["diffs"] == []
        assert payload["summary"] == {"n_checks": 7, "n_failed": 0, "passed": True}

    def test_tamper_oms_filled_qty_flags_p2(self, tmp_path, capsys):
        run_dir, oms_path = self._prepared(tmp_path, capsys)
        oms = json.loads(oms_path.read_text(encoding="utf-8"))
        for order in oms["orders"]:
            if order["order_id"] == "O1":
                order["filled_qty"] = 50
        tampered = _write_json(tmp_path / "oms_tampered.json", oms)
        out = tmp_path / "parity_out.json"
        rc, payload, _ = _call_json(
            [
                "parity",
                "--run",
                str(run_dir),
                "--oms",
                str(tampered),
                "--out",
                str(out),
                "--json",
            ],
            capsys,
        )
        assert rc == 1
        assert payload["summary"]["passed"] is False
        assert payload["summary"]["n_failed"] >= 1
        p2 = next(c for c in payload["checks"] if c["id"] == "P2_FILLS")
        assert p2["passed"] is False
        assert p2["n_diff"] >= 1
        assert any(d["order_id"] == "O1" for d in p2["diffs"])
        assert any(d.get("issue") == "filled_qty_mismatch" for d in p2["diffs"])
        assert out.exists() and json.loads(out.read_text(encoding="utf-8")) == payload

    def test_tamper_oms_state_flags_p3(self, tmp_path, capsys):
        run_dir, oms_path = self._prepared(tmp_path, capsys)
        oms = json.loads(oms_path.read_text(encoding="utf-8"))
        for order in oms["orders"]:
            if order["order_id"] == "O2":
                order["state"] = "UNFILLED"
                order["filled_qty"] = 30
        tampered = _write_json(tmp_path / "oms_state.json", oms)
        rc, payload, _ = _call_json(
            ["parity", "--run", str(run_dir), "--oms", str(tampered), "--json"], capsys
        )
        assert rc == 1
        p3 = next(c for c in payload["checks"] if c["id"] == "P3_STATE_MACHINE")
        assert p3["passed"] is False
        assert any(d["order_id"] == "O2" for d in p3["diffs"])

    def test_tamper_oms_orders_flags_p1(self, tmp_path, capsys):
        run_dir, oms_path = self._prepared(tmp_path, capsys)
        oms = json.loads(oms_path.read_text(encoding="utf-8"))
        oms["orders"] = [o for o in oms["orders"] if o["order_id"] != "O2"]
        tampered = _write_json(tmp_path / "oms_missing.json", oms)
        rc, payload, _ = _call_json(
            ["parity", "--run", str(run_dir), "--oms", str(tampered), "--json"], capsys
        )
        assert rc == 1
        p1 = next(c for c in payload["checks"] if c["id"] == "P1_ORDERS_SET")
        assert p1["passed"] is False
        assert any(d.get("issue") == "missing_in_oms" for d in p1["diffs"])

    def test_tamper_metrics_final_nav_flags_p5(self, tmp_path, capsys):
        _run_dir, oms_path = self._prepared(tmp_path, capsys)
        bad_run = _baseline_run(tmp_path / "bad_nav")
        metrics = json.loads((bad_run / "metrics.json").read_text(encoding="utf-8"))
        metrics["metrics"]["final_nav"] = 100005.0
        (bad_run / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
        rc, payload, _ = _call_json(
            ["parity", "--run", str(bad_run), "--oms", str(oms_path), "--json"], capsys
        )
        assert rc == 1
        p5 = next(c for c in payload["checks"] if c["id"] == "P5_METRICS_NAV")
        assert p5["passed"] is False
        assert p5["diffs"][0]["issue"] == "final_nav_mismatch"

    def test_tamper_metrics_n_fills_flags_p4(self, tmp_path, capsys):
        _run_dir, oms_path = self._prepared(tmp_path, capsys)
        bad_run = _baseline_run(tmp_path / "bad_nfills")
        metrics = json.loads((bad_run / "metrics.json").read_text(encoding="utf-8"))
        metrics["metrics"]["n_fills"] = 2.0
        (bad_run / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
        rc, payload, _ = _call_json(
            ["parity", "--run", str(bad_run), "--oms", str(oms_path), "--json"], capsys
        )
        assert rc == 1
        p4 = next(c for c in payload["checks"] if c["id"] == "P4_METRICS_FILLS")
        assert p4["passed"] is False
        assert p4["diffs"][0]["issue"] == "n_fills_mismatch"

    def test_tamper_snapshot_first_row_flags_p6(self, tmp_path, capsys):
        _run_dir, oms_path = self._prepared(tmp_path, capsys)
        bad_snaps = [
            _snap("20261221", 100005.0, 100000.0, 0.0),
            _snap("20261222", 100000.0, 99000.0, 1000.0, {"AAA.SZ": 100}),
        ]
        bad_run = _baseline_run(tmp_path / "bad_snap", snapshots=bad_snaps)
        rc, payload, _ = _call_json(
            ["parity", "--run", str(bad_run), "--oms", str(oms_path), "--json"], capsys
        )
        assert rc == 1
        p6 = next(c for c in payload["checks"] if c["id"] == "P6_SNAPSHOTS")
        assert p6["passed"] is False
        assert any(d.get("issue") == "total_value_ne_cash_plus_market_value" for d in p6["diffs"])
        p5 = next(c for c in payload["checks"] if c["id"] == "P5_METRICS_NAV")
        assert p5["passed"] is True

    def test_p7_rejection_violations(self, tmp_path, capsys):
        run_dir = _write_run_files(
            tmp_path / "run_p7",
            orders=[_run_order("O1", "20261221", "AAA.SZ", "buy", 100)],
            fills=[_fill("F1", "O1", 100, fee_total=5.0)],
            rejections=[
                _rejection("OX", "insufficient_cash", created_at="20261221"),
                _rejection("O1", "limit_down", created_at="20261221"),
            ],
            snapshots=[_snap("20261221", 100000.0, 100000.0, 0.0)],
        )
        oms_path = _build_oms(run_dir, tmp_path / "oms_p7.json", capsys)
        rc, payload, _ = _call_json(
            ["parity", "--run", str(run_dir), "--oms", str(oms_path), "--json"], capsys
        )
        assert rc == 1
        p7 = next(c for c in payload["checks"] if c["id"] == "P7_REJECTIONS")
        assert p7["passed"] is False
        issues = {(d["order_id"], d["issue"]) for d in p7["diffs"]}
        assert ("OX", "rejection_order_not_in_orders") in issues
        assert ("O1", "rejection_order_in_fills") in issues

    def test_p5_tolerance_boundary(self, tmp_path, capsys):
        _run_dir, oms_path = self._prepared(tmp_path, capsys)
        # b=100000.0 → 容差 1e-6*100000=0.1；0.05 内通过，0.2 超出失败
        within = _baseline_run(tmp_path / "within")
        metrics = json.loads((within / "metrics.json").read_text(encoding="utf-8"))
        metrics["metrics"]["final_nav"] = 100000.05
        (within / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
        rc, payload, _ = _call_json(
            ["parity", "--run", str(within), "--oms", str(oms_path), "--json"], capsys
        )
        assert rc == 0
        assert payload["summary"]["passed"] is True
        beyond = _baseline_run(tmp_path / "beyond")
        metrics = json.loads((beyond / "metrics.json").read_text(encoding="utf-8"))
        metrics["metrics"]["final_nav"] = 100000.2
        (beyond / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
        rc, payload, _ = _call_json(
            ["parity", "--run", str(beyond), "--oms", str(oms_path), "--json"], capsys
        )
        assert rc == 1
        p5 = next(c for c in payload["checks"] if c["id"] == "P5_METRICS_NAV")
        assert p5["passed"] is False

    def test_p6_tolerance_boundary(self, tmp_path, capsys):
        _run_dir, oms_path = self._prepared(tmp_path, capsys)
        # 首行 total_value=100000.05 vs cash+mv=100000.0（b=100000 → 容差 0.1）→ 通过
        snaps_within = [
            _snap("20261221", 100000.05, 100000.0, 0.0),
            _snap("20261222", 100000.0, 99000.0, 1000.0, {"AAA.SZ": 100}),
        ]
        within = _baseline_run(tmp_path / "snap_within", snapshots=snaps_within)
        rc, payload, _ = _call_json(
            ["parity", "--run", str(within), "--oms", str(oms_path), "--json"], capsys
        )
        assert rc == 0
        assert payload["summary"]["passed"] is True
        snaps_beyond = [
            _snap("20261221", 100000.2, 100000.0, 0.0),
            _snap("20261222", 100000.0, 99000.0, 1000.0, {"AAA.SZ": 100}),
        ]
        beyond = _baseline_run(tmp_path / "snap_beyond", snapshots=snaps_beyond)
        rc, payload, _ = _call_json(
            ["parity", "--run", str(beyond), "--oms", str(oms_path), "--json"], capsys
        )
        assert rc == 1
        assert any(not c["passed"] for c in payload["checks"])

    def test_parity_usage_errors_rc2(self, tmp_path, capsys):
        run_dir, oms_path = self._prepared(tmp_path, capsys)
        rc, payload, err = _call_json(
            ["parity", "--run", str(run_dir), "--oms", str(tmp_path / "nope.json"), "--json"],
            capsys,
        )
        assert rc == 2 and payload is None
        assert "[error]" in err
        bad_json = tmp_path / "bad.json"
        bad_json.write_text("{x", encoding="utf-8")
        rc, payload, _ = _call_json(
            ["parity", "--run", str(run_dir), "--oms", str(bad_json), "--json"], capsys
        )
        assert rc == 2 and payload is None
        oms = json.loads(oms_path.read_text(encoding="utf-8"))
        oms["schema_version"] = "paper_oms.v2"
        wrong_schema = _write_json(tmp_path / "oms_wrong_schema.json", oms)
        rc, payload, _ = _call_json(
            ["parity", "--run", str(run_dir), "--oms", str(wrong_schema), "--json"], capsys
        )
        assert rc == 2 and payload is None
        oms2 = json.loads(oms_path.read_text(encoding="utf-8"))
        del oms2["orders"][0]["filled_qty"]
        missing_field = _write_json(tmp_path / "oms_missing_field.json", oms2)
        rc, payload, _ = _call_json(
            ["parity", "--run", str(run_dir), "--oms", str(missing_field), "--json"], capsys
        )
        assert rc == 2 and payload is None

    def test_parity_run_missing_is_rc1(self, tmp_path, capsys):
        _run_dir, oms_path = self._prepared(tmp_path, capsys)
        rc, payload, err = _call_json(
            ["parity", "--run", str(tmp_path / "missing_run"), "--oms", str(oms_path), "--json"],
            capsys,
        )
        assert rc == 1 and payload is None
        assert "[error]" in err

    def test_reference_run_parity_all_pass(self, tmp_path, capsys):
        if not REF_RUN.exists():
            pytest.skip("参考 run 不在工作区")
        oms_path = tmp_path / "ref_oms.json"
        rc = TOOL.main(["oms", "--run", str(REF_RUN), "--out", str(oms_path)])
        assert rc == 0
        capsys.readouterr()
        rc, payload, _ = _call_json(
            ["parity", "--run", str(REF_RUN), "--oms", str(oms_path), "--json"], capsys
        )
        assert rc == 0
        assert payload["summary"] == {"n_checks": 7, "n_failed": 0, "passed": True}


# ═════════════════════════════════════════════════════════════
class TestReconcile:
    def test_baseline_all_pass_shape(self, tmp_path, capsys):
        run_dir = _baseline_run(tmp_path / "run")
        rc, payload, err = _call_json(["reconcile", "--run", str(run_dir), "--json"], capsys)
        assert rc == 0 and err == ""
        assert set(payload) == {
            "schema_version",
            "run_id",
            "checks",
            "summary",
            "disclaimer",
        }
        assert payload["schema_version"] == "local_reconcile.v1"
        assert payload["run_id"] == "synth_w4_run_0001"
        assert [c["id"] for c in payload["checks"]] == [
            "C1_ORDER_UNIQUE",
            "C2_FILL_ORDER_EXISTS",
            "C3_FILL_QTY_LE_ORDER",
            "C4_N_FILLS",
            "C5_FILL_DATES_IN_RANGE",
            "C6_SNAPSHOT_DATES_ASC",
            "C7_SNAPSHOT_VALUE_EQ",
            "C8_FINAL_NAV_EQ",
            "C9_POSITIONS_NONNEG",
            "C10_TOTAL_FEES",
        ]
        for check in payload["checks"]:
            assert check["passed"] is True and check["n_diff"] == 0 and check["diffs"] == []
        assert payload["summary"] == {"n_checks": 10, "n_failed": 0, "passed": True}
        assert payload["disclaimer"] == EXPECTED_DISCLAIMER

    def test_non_json_ok_marker(self, tmp_path, capsys):
        run_dir = _baseline_run(tmp_path / "run")
        rc = TOOL.main(["reconcile", "--run", str(run_dir)])
        assert rc == 0
        out = capsys.readouterr().out
        assert "[ok]" in out and "n_failed=0" in out

    def test_c1_duplicate_order_id(self, tmp_path, capsys):
        run_dir = _baseline_run(
            tmp_path / "run_c1",
            orders=[
                _run_order("O1", "20261221", "AAA.SZ", "buy", 100),
                _run_order("O1", "20261221", "AAA.SZ", "buy", 100),
            ],
        )
        rc, payload, _ = _call_json(["reconcile", "--run", str(run_dir), "--json"], capsys)
        assert rc == 1
        check = next(c for c in payload["checks"] if c["id"] == "C1_ORDER_UNIQUE")
        assert check["passed"] is False
        assert check["diffs"][0]["order_id"] == "O1"

    def test_c2_fill_order_missing(self, tmp_path, capsys):
        run_dir = _baseline_run(
            tmp_path / "run_c2",
            fills=[_fill("F1", "O1", 100, fee_total=5.0), _fill("F2", "O99", 10)],
            metrics={"final_nav": 100000.0, "n_fills": 2.0, "total_fees": 5.0},
        )
        rc, payload, _ = _call_json(["reconcile", "--run", str(run_dir), "--json"], capsys)
        assert rc == 1
        check = next(c for c in payload["checks"] if c["id"] == "C2_FILL_ORDER_EXISTS")
        assert check["passed"] is False
        assert check["diffs"][0]["order_id"] == "O99"

    def test_c3_fill_qty_exceeds_order(self, tmp_path, capsys):
        run_dir = _baseline_run(
            tmp_path / "run_c3",
            fills=[_fill("F1", "O1", 100, fee_total=5.0), _fill("F2", "O1", 10)],
            metrics={"final_nav": 100000.0, "n_fills": 2.0, "total_fees": 5.0},
        )
        rc, payload, _ = _call_json(["reconcile", "--run", str(run_dir), "--json"], capsys)
        assert rc == 1
        check = next(c for c in payload["checks"] if c["id"] == "C3_FILL_QTY_LE_ORDER")
        assert check["passed"] is False
        assert check["diffs"][0]["order_id"] == "O1"
        assert check["diffs"][0]["issue"] == "fill_qty_exceeds_order"

    def test_c4_n_fills_mismatch(self, tmp_path, capsys):
        run_dir = _baseline_run(
            tmp_path / "run_c4",
            metrics={"final_nav": 100000.0, "n_fills": 2.0, "total_fees": 5.0},
        )
        rc, payload, _ = _call_json(["reconcile", "--run", str(run_dir), "--json"], capsys)
        assert rc == 1
        check = next(c for c in payload["checks"] if c["id"] == "C4_N_FILLS")
        assert check["passed"] is False
        assert check["diffs"][0]["issue"] == "n_fills_mismatch"

    def test_c5_fill_date_out_of_range(self, tmp_path, capsys):
        run_dir = _baseline_run(
            tmp_path / "run_c5",
            fills=[_fill("F1", "O1", 100, fill_date="20261225", fee_total=5.0)],
        )
        rc, payload, _ = _call_json(["reconcile", "--run", str(run_dir), "--json"], capsys)
        assert rc == 1
        check = next(c for c in payload["checks"] if c["id"] == "C5_FILL_DATES_IN_RANGE")
        assert check["passed"] is False
        assert check["diffs"][0]["issue"] == "fill_date_out_of_range"

    def test_c6_snapshot_dates_not_ascending(self, tmp_path, capsys):
        run_dir = _baseline_run(
            tmp_path / "run_c6",
            snapshots=[
                _snap("20261222", 100000.0, 99000.0, 1000.0, {"AAA.SZ": 100}),
                _snap("20261221", 100000.0, 100000.0, 0.0),
            ],
        )
        rc, payload, _ = _call_json(["reconcile", "--run", str(run_dir), "--json"], capsys)
        assert rc == 1
        check = next(c for c in payload["checks"] if c["id"] == "C6_SNAPSHOT_DATES_ASC")
        assert check["passed"] is False
        assert check["diffs"][0]["issue"] == "date_not_strictly_ascending"

    def test_c7_snapshot_value_mismatch(self, tmp_path, capsys):
        run_dir = _baseline_run(
            tmp_path / "run_c7",
            snapshots=[
                _snap("20261221", 100005.0, 100000.0, 0.0),
                _snap("20261222", 100000.0, 99000.0, 1000.0, {"AAA.SZ": 100}),
            ],
        )
        rc, payload, _ = _call_json(["reconcile", "--run", str(run_dir), "--json"], capsys)
        assert rc == 1
        check = next(c for c in payload["checks"] if c["id"] == "C7_SNAPSHOT_VALUE_EQ")
        assert check["passed"] is False
        assert check["diffs"][0]["issue"] == "total_value_ne_cash_plus_market_value"

    def test_c8_final_nav_mismatch(self, tmp_path, capsys):
        run_dir = _baseline_run(
            tmp_path / "run_c8",
            metrics={"final_nav": 100005.0, "n_fills": 1.0, "total_fees": 5.0},
        )
        rc, payload, _ = _call_json(["reconcile", "--run", str(run_dir), "--json"], capsys)
        assert rc == 1
        check = next(c for c in payload["checks"] if c["id"] == "C8_FINAL_NAV_EQ")
        assert check["passed"] is False
        assert check["diffs"][0]["issue"] == "final_nav_mismatch"

    def test_c9_negative_position(self, tmp_path, capsys):
        run_dir = _baseline_run(
            tmp_path / "run_c9",
            snapshots=[
                _snap("20261221", 100000.0, 100000.0, 0.0),
                _snap("20261222", 100000.0, 99000.0, 1000.0, {"AAA.SZ": -5}),
            ],
        )
        rc, payload, _ = _call_json(["reconcile", "--run", str(run_dir), "--json"], capsys)
        assert rc == 1
        check = next(c for c in payload["checks"] if c["id"] == "C9_POSITIONS_NONNEG")
        assert check["passed"] is False
        assert check["diffs"][0]["issue"] == "negative_position"

    def test_c10_total_fees_mismatch(self, tmp_path, capsys):
        run_dir = _baseline_run(
            tmp_path / "run_c10",
            metrics={"final_nav": 100000.0, "n_fills": 1.0, "total_fees": 6.0},
        )
        rc, payload, _ = _call_json(["reconcile", "--run", str(run_dir), "--json"], capsys)
        assert rc == 1
        check = next(c for c in payload["checks"] if c["id"] == "C10_TOTAL_FEES")
        assert check["passed"] is False
        assert check["diffs"][0]["issue"] == "total_fees_mismatch"

    def test_c8_and_c10_tolerance_boundary(self, tmp_path, capsys):
        # 容差 1e-6*max(1,|b|)：C8 b=100000 → 0.1；C10 b=5 → 5e-6
        within = _baseline_run(
            tmp_path / "run_within",
            metrics={"final_nav": 100000.05, "n_fills": 1.0, "total_fees": 5.000001},
        )
        rc, payload, _ = _call_json(["reconcile", "--run", str(within), "--json"], capsys)
        assert rc == 0
        assert payload["summary"]["passed"] is True
        beyond = _baseline_run(
            tmp_path / "run_beyond",
            metrics={"final_nav": 100000.2, "n_fills": 1.0, "total_fees": 5.001},
        )
        rc, payload, _ = _call_json(["reconcile", "--run", str(beyond), "--json"], capsys)
        assert rc == 1
        failed = {c["id"] for c in payload["checks"] if not c["passed"]}
        assert failed == {"C8_FINAL_NAV_EQ", "C10_TOTAL_FEES"}

    def test_determinism_two_json_runs_identical(self, tmp_path, capsys):
        run_dir = _baseline_run(tmp_path / "run")
        rc1, p1, _ = _call_json(["reconcile", "--run", str(run_dir), "--json"], capsys)
        rc2, p2, _ = _call_json(["reconcile", "--run", str(run_dir), "--json"], capsys)
        assert rc1 == rc2 == 0
        assert json.dumps(p1, sort_keys=True) == json.dumps(p2, sort_keys=True)

    def test_reconcile_run_missing_rc1(self, tmp_path, capsys):
        rc, payload, err = _call_json(
            ["reconcile", "--run", str(tmp_path / "missing"), "--json"], capsys
        )
        assert rc == 1 and payload is None
        assert "[error]" in err

    def test_reference_run_reconcile_all_pass(self, tmp_path, capsys):
        if not REF_RUN.exists():
            pytest.skip("参考 run 不在工作区")
        rc, payload, err = _call_json(["reconcile", "--run", str(REF_RUN), "--json"], capsys)
        assert rc == 0 and err == ""
        assert payload["summary"] == {"n_checks": 10, "n_failed": 0, "passed": True}
        assert all(c["passed"] for c in payload["checks"])


# ═════════════════════════════════════════════════════════════
class TestStaticGuardsAndScope:
    FORBIDDEN_TOKENS = (
        "pan" + "das",
        "sci" + "py",
        "pya" + "rrow",
        "requests",
        "httpx",
        "urllib",
        "socket",
        "sub" + "process",
        "http" + "://",
        "https" + "://",
        "time." + "time",
        "datetime." + "now",
        "date." + "today",
        "100ms",
        "live",
        "实盘",
    )

    def test_disclaimer_constant_exact(self):
        assert TOOL.DISCLAIMER == EXPECTED_DISCLAIMER

    def test_tool_source_no_forbidden_tokens(self):
        text = TOOL_PATH.read_text(encoding="utf-8").lower()
        for token in self.FORBIDDEN_TOKENS:
            assert token.lower() not in text, f"工具源码含禁用词 {token!r}"

    def test_tool_imports_only_stdlib_and_btf(self):
        tree = ast.parse(TOOL_PATH.read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                assert node.module is not None
                imported.add(node.module.split(".")[0])
        assert imported <= {
            "__future__",
            "argparse",
            "json",
            "sys",
            "collections",
            "datetime",
            "decimal",
            "pathlib",
            "typing",
            "btf",
        }

    def test_tool_does_not_claim_external_capabilities(self):
        text = TOOL_PATH.read_text(encoding="utf-8")
        # 禁词表外再核：无外部交易通道/两融/做空/20% 板块规则实现
        for token in ("place_order", "submit_order", "create_order", "margin", "short_sell"):
            assert token not in text.lower(), f"工具源码含禁用词 {token!r}"

    def test_readme_lists_paper_gateway_entry(self):
        text = README_PATH.read_text(encoding="utf-8")
        assert "s6_paper_gateway.py" in text
        assert "precheck" in text and "oms" in text and "parity" in text and "reconcile" in text

    def test_all_payloads_carry_disclaimer(self, tmp_path, capsys):
        rc, payload, _ = _precheck_payload(tmp_path, _account(), _intents(_intent()), capsys)
        assert rc == 0 and payload["disclaimer"] == EXPECTED_DISCLAIMER
        run_dir = _baseline_run(tmp_path / "run")
        rc, oms_payload, _ = _call_json(["oms", "--run", str(run_dir), "--json"], capsys)
        assert rc == 0 and oms_payload["disclaimer"] == EXPECTED_DISCLAIMER
        oms_path = _write_json(tmp_path / "oms.json", oms_payload)
        rc, par_payload, _ = _call_json(
            ["parity", "--run", str(run_dir), "--oms", str(oms_path), "--json"], capsys
        )
        assert rc == 0 and par_payload["disclaimer"] == EXPECTED_DISCLAIMER
        rc, rec_payload, _ = _call_json(["reconcile", "--run", str(run_dir), "--json"], capsys)
        assert rc == 0 and rec_payload["disclaimer"] == EXPECTED_DISCLAIMER
        assert copy.deepcopy(EXPECTED_DISCLAIMER) == TOOL.DISCLAIMER
