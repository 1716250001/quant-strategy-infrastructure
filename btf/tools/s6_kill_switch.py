# -*- coding: utf-8 -*-
"""S6 Phase2-A 独立 kill switch 本地状态机（kill_switch.v1；REQ-20261220-01 B7-A）。

定位：本地状态机（默认 DISABLED；不 arm 即不动；不接券商、不生成真实订单、无网络）。
    DISABLED -> ARMED      arm（前置 = 治理校验 passed=true；否则 rc=1 零写入）
    ARMED -> TRIGGERED     trigger 手动（--reason 必填）/ sync 自动（读 run 产物）
    ARMED|TRIGGERED -> HALTED   halt（--reason 必填）
    TRIGGERED|HALTED -> DISABLED reset（人工复位；--reason 必填）
    status 只读（不创建/不写任何文件）

状态文件：`<state-dir>/state.json`（schema `kill_switch.v1`）；审计：`<state-dir>/audit.jsonl`
（append-only；`seq` 递增；同 as_of 同命令重复执行 = no-op，文件逐字节不变）。
`--state-dir` 缺省 `工作区/回测产物/derived/s6_kill_switch/`；`--as-of` 缺省取运行当日 ISO
（测试须显式传入）。评估语义复用 `s6_monitor.build_monitor`，治理校验复用
`s6_governance.evaluate_governance`（不重复实现比较/阈值逻辑）。

CLI：
    python tools/s6_kill_switch.py [--state-dir <dir>] [--thresholds <path>]
                                   [--as-of YYYY-MM-DD] <command> [options]
    command: status | arm | trigger --reason <text> [--source manual|auto]
             | sync --run <run_dir> | halt --reason <text> | reset --reason <text>
退出码：0 成功 / 1 治理未通过、非法转移、数据错或写出错 / 2 用法或配置错。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

_TOOLS_DIR = Path(__file__).resolve().parent
_BTF_ROOT = _TOOLS_DIR.parent
for _path_text in (str(_BTF_ROOT), str(_TOOLS_DIR)):
    if _path_text not in sys.path:
        sys.path.insert(0, _path_text)

from btf.config.thresholds import load_thresholds
from btf.config.validation import ConfigError

import s6_governance
import s6_monitor

#: 状态载荷版本
SCHEMA_VERSION = "kill_switch.v1"
#: 合法状态集合
STATES = ("DISABLED", "ARMED", "TRIGGERED", "HALTED")
#: 熔断模拟状态中的停机态
_BREAKER_HALT_STATES = ("SOFT_HALT", "HARD_HALT")
#: 工作区根（tools → 仓根 btf → 代码 → 量化策略）
_WORKSPACE_ROOT = Path(__file__).resolve().parents[3]
#: 默认状态目录
_DEFAULT_STATE_DIR = _WORKSPACE_ROOT / "回测产物" / "derived" / "s6_kill_switch"


class KillSwitchStateError(ValueError):
    """state.json / audit.jsonl 坏 JSON 或字段非法（CLI rc=2）。"""


def _state_file(state_dir: Path) -> Path:
    return state_dir / "state.json"


def _audit_file(state_dir: Path) -> Path:
    return state_dir / "audit.jsonl"


def _write_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return path


def _load_state(path: Path) -> dict[str, Any] | None:
    """读取并校验 state.json；不存在 → None（DISABLED）；坏 JSON/字段 → rc=2 异常。"""
    if not path.is_file():
        return None
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise KillSwitchStateError(f"state.json 读取/解析失败：{path}（{exc}）") from None
    if not isinstance(obj, dict):
        raise KillSwitchStateError(f"state.json 顶层不是对象：{path}")
    if obj.get("schema_version") != SCHEMA_VERSION:
        raise KillSwitchStateError(f"state.json schema_version 须为 {SCHEMA_VERSION!r}")
    if obj.get("state") not in STATES:
        raise KillSwitchStateError(f"state.json state 非法：{obj.get('state')!r}")
    for field in ("reason", "source", "as_of", "seq"):
        if field not in obj:
            raise KillSwitchStateError(f"state.json 缺少字段 {field!r}")
    seq = obj.get("seq")
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
        raise KillSwitchStateError("state.json seq 须为非负整数")
    if not isinstance(obj.get("as_of"), str):
        raise KillSwitchStateError("state.json as_of 须为字符串")
    if not isinstance(obj.get("reason"), str) or not isinstance(obj.get("source"), str):
        raise KillSwitchStateError("state.json reason/source 须为字符串")
    run_id = obj.get("run_id")
    if run_id is not None and not isinstance(run_id, str):
        raise KillSwitchStateError("state.json run_id 须为字符串或 null")
    return obj


def _load_audit(path: Path) -> int:
    """读取 audit.jsonl 并返回最大 seq（不存在 → 0；坏 JSON/非对象 → rc=2 异常）。"""
    max_seq = 0
    if not path.is_file():
        return max_seq
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise KillSwitchStateError(f"audit.jsonl 读取失败：{path}（{exc}）") from None
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise KillSwitchStateError(f"{path}:{lineno} JSON 解析失败（{exc}）") from None
        if not isinstance(obj, dict):
            raise KillSwitchStateError(f"{path}:{lineno} 行不是 JSON 对象")
        seq = obj.get("seq")
        if isinstance(seq, int) and not isinstance(seq, bool) and seq > max_seq:
            max_seq = seq
    return max_seq


def _apply_transition(
    state_dir: Path,
    from_state: str,
    to_state: str,
    *,
    as_of: str,
    reason: str,
    source: str,
    run_id: str | None,
    state_obj: dict[str, Any] | None,
    max_seq: int,
) -> dict[str, Any]:
    """落盘一次状态转移：写 state.json + 追加 audit.jsonl 一行。"""
    state_seq = int(state_obj.get("seq", 0)) if state_obj is not None else 0
    seq = max(max_seq, state_seq) + 1
    audit_event: dict[str, Any] = {
        "seq": seq,
        "as_of": as_of,
        "from": from_state,
        "to": to_state,
        "source": source,
        "reason": reason,
    }
    if run_id is not None:
        audit_event["run_id"] = run_id
    new_state = {
        "schema_version": SCHEMA_VERSION,
        "state": to_state,
        "run_id": run_id,
        "reason": reason,
        "source": source,
        "as_of": as_of,
        "seq": seq,
    }
    state_dir.mkdir(parents=True, exist_ok=True)
    _write_json(_state_file(state_dir), new_state)
    with _audit_file(state_dir).open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(audit_event, ensure_ascii=False, sort_keys=True) + "\n")
    return new_state


def _first_trigger_key(monitor: dict[str, Any]) -> str | None:
    """熔断模拟是否触发；触发则返回首个触发键（用于 auto:<key>），否则 None。"""
    breaker = monitor["circuit_breaker_simulation"]
    triggered = breaker.get("triggered") or {}
    state_reached = breaker.get("state_reached")
    first = breaker.get("first_trigger") or {}
    if not (
        any(bool(flag) for flag in triggered.values()) or state_reached in _BREAKER_HALT_STATES
    ):
        return None
    if first:
        return str(next(iter(first)))
    for key, flag in triggered.items():
        if flag:
            return str(key)
    return "hard_halt" if state_reached == "HARD_HALT" else "soft_halt"


def _require_reason(text: str | None) -> str | None:
    if text is None:
        return None
    reason = str(text).strip()
    return reason or None


def _parse_as_of(value: str | None) -> str:
    if value is None:
        return date.today().isoformat()
    return s6_governance.normalize_as_of(value)


def _commit(
    state_dir: Path,
    audit_path: Path,
    current: str,
    to_state: str,
    *,
    as_of: str,
    reason: str,
    source: str,
    run_id: str | None,
    state_obj: dict[str, Any] | None,
) -> int:
    try:
        max_seq = _load_audit(audit_path)
        _apply_transition(
            state_dir,
            current,
            to_state,
            as_of=as_of,
            reason=reason,
            source=source,
            run_id=run_id,
            state_obj=state_obj,
            max_seq=max_seq,
        )
    except KillSwitchStateError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"[error] 写出失败：{exc}", file=sys.stderr)
        return 1
    print(f"state={to_state}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "S6 Phase2-A 独立 kill switch 本地状态机（默认 DISABLED；不接券商、不下单；"
            "rc 0 成功 / 1 治理未通过、非法转移、数据或写出错 / 2 用法或配置错）"
        )
    )
    parser.add_argument(
        "--state-dir",
        dest="state_dir",
        help="状态目录（默认 工作区/回测产物/derived/s6_kill_switch）",
    )
    parser.add_argument(
        "--thresholds", help="阈值配置路径（白名单：btf/btf/config/thresholds*.json）"
    )
    parser.add_argument("--as-of", dest="as_of", help="YYYY-MM-DD（缺省取运行当日 ISO）")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="只读打印当前状态（不写任何文件）")
    sub.add_parser("arm", help="DISABLED -> ARMED（前置：治理校验通过）")
    p_trigger = sub.add_parser("trigger", help="ARMED -> TRIGGERED（手动）")
    p_trigger.add_argument("--reason", help="触发原因（必填非空）")
    p_trigger.add_argument("--source", choices=("manual", "auto"), default="manual")
    p_sync = sub.add_parser("sync", help="ARMED 时按 run 产物自动评估并触发")
    p_sync.add_argument("--run", required=True, help="run 目录（含 manifest.json 等产物）")
    p_halt = sub.add_parser("halt", help="ARMED|TRIGGERED -> HALTED")
    p_halt.add_argument("--reason", help="停机原因（必填非空）")
    p_reset = sub.add_parser("reset", help="TRIGGERED|HALTED -> DISABLED（人工复位）")
    p_reset.add_argument("--reason", help="复位原因（必填非空）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        as_of = _parse_as_of(args.as_of)
    except ValueError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    state_dir = Path(args.state_dir) if args.state_dir else _DEFAULT_STATE_DIR
    state_path = _state_file(state_dir)
    audit_path = _audit_file(state_dir)
    try:
        state_obj = _load_state(state_path)
    except KillSwitchStateError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    current = state_obj["state"] if state_obj is not None else "DISABLED"
    command = args.command

    if command == "status":
        print(f"state={current}")
        summary = (
            state_obj
            if state_obj is not None
            else {"schema_version": SCHEMA_VERSION, "state": "DISABLED"}
        )
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
        return 0

    if command == "arm":
        try:
            thresholds = load_thresholds(args.thresholds, as_of=as_of)
        except ConfigError as exc:
            print(f"[error] {exc}", file=sys.stderr)
            return 2
        governance = s6_governance.evaluate_governance(thresholds)
        if not governance["passed"]:
            print(
                f"[error] governance violations={len(governance['violations'])}",
                file=sys.stderr,
            )
            return 1
        if current == "ARMED":
            print("state=ARMED (no-op)")
            return 0
        if current != "DISABLED":
            print(f"[error] 非法转移：{current} -> ARMED", file=sys.stderr)
            return 1
        return _commit(
            state_dir,
            audit_path,
            current,
            "ARMED",
            as_of=as_of,
            reason="arm",
            source="manual",
            run_id=None,
            state_obj=state_obj,
        )

    if command == "trigger":
        reason = _require_reason(args.reason)
        if reason is None:
            print("[error] --reason 必填非空", file=sys.stderr)
            return 1
        if current == "TRIGGERED":
            print("state=TRIGGERED (no-op)")
            return 0
        if current != "ARMED":
            print(f"[error] 非法转移：{current} -> TRIGGERED", file=sys.stderr)
            return 1
        return _commit(
            state_dir,
            audit_path,
            current,
            "TRIGGERED",
            as_of=as_of,
            reason=reason,
            source=args.source or "manual",
            run_id=None,
            state_obj=state_obj,
        )

    if command == "sync":
        try:
            thresholds = load_thresholds(args.thresholds, as_of=as_of)
        except ConfigError as exc:
            print(f"[error] {exc}", file=sys.stderr)
            return 2
        try:
            monitor = s6_monitor.build_monitor(Path(args.run), thresholds, as_of=as_of)
        except s6_monitor.MonitorDataError as exc:
            print(f"[error] {exc}", file=sys.stderr)
            return 1
        if current != "ARMED":
            print(f"state={current} (unchanged)")
            return 0
        key = _first_trigger_key(monitor)
        if key is None:
            print("state=ARMED (unchanged)")
            return 0
        run_id = monitor["run"]["run_id"]
        return _commit(
            state_dir,
            audit_path,
            current,
            "TRIGGERED",
            as_of=as_of,
            reason=f"auto:{key}",
            source="auto",
            run_id=run_id,
            state_obj=state_obj,
        )

    if command == "halt":
        reason = _require_reason(args.reason)
        if reason is None:
            print("[error] --reason 必填非空", file=sys.stderr)
            return 1
        if current == "HALTED":
            print("state=HALTED (no-op)")
            return 0
        if current not in ("ARMED", "TRIGGERED"):
            print(f"[error] 非法转移：{current} -> HALTED", file=sys.stderr)
            return 1
        run_id = state_obj.get("run_id") if state_obj is not None else None
        return _commit(
            state_dir,
            audit_path,
            current,
            "HALTED",
            as_of=as_of,
            reason=reason,
            source="manual",
            run_id=run_id,
            state_obj=state_obj,
        )

    if command == "reset":
        reason = _require_reason(args.reason)
        if reason is None:
            print("[error] --reason 必填非空", file=sys.stderr)
            return 1
        if current == "DISABLED":
            print("state=DISABLED (no-op)")
            return 0
        if current not in ("TRIGGERED", "HALTED"):
            print(f"[error] 非法转移：{current} -> DISABLED", file=sys.stderr)
            return 1
        return _commit(
            state_dir,
            audit_path,
            current,
            "DISABLED",
            as_of=as_of,
            reason=reason,
            source="manual",
            run_id=None,
            state_obj=state_obj,
        )

    print(f"[error] 未知命令：{command!r}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
