# -*- coding: utf-8 -*-
"""#12 三分区间守卫（独立工具；split_guard.v1；REQ-20261220-02 W2/C4）。

独立工具、人工/流程调用：**非自动全链路强制**（不接入 log_experiment.py、不改
selfcheck、不改 check_data_assertions.py）。仅标准库（零 btf 依赖）；无网络；
无墙钟（as_of 必须由输入提供，输出不含运行时刻）；缺省不落盘（仅显式
--audit / --append-history / --out 才写）。

契约（03 §3.3）：
    C1 机读三分配置 split_guard.v1.json（dev/val/future_holdout 起止 + 引用 S4
       预注册 sha256；只读配置，不修改冻结预注册 JSON）
    C2 配置加载 fail-loud：缺失/非法 JSON/schema_version 不符/未知顶层键/缺必需键/
       prereg_ref 缺字段或 sha 非 64 位小写 hex/segments 键集合非恰为三段/日期
       非法/end<start/越出 total_range/段重叠/consumed_gap 非法或与段重叠/
       配置文件不可读 → rc=2（stderr 报错，stdout 不含 [ok]）
    C3 记录（split_guard_record.v1）与报告（split_guard_report.v1）校验：
       range 与对应段配置完全一致否则 rc=1 DISCLOSURE_MISMATCH；
       future_holdout + tune/select → rc=1 PARAM_ON_HOLDOUT；
       final_oos_once：未传 --history → rc=2；历史已有 → rc=1
       FINAL_OOS_ALREADY_CONSUMED；通过且传 --append-history → 追加一行（UTF-8 LF）；
       --prereg 给定时校验文件 sha256，不一致 → rc=1 PREREG_SHA_MISMATCH
    C4 审计（--audit，append-only、去重幂等）：事件 seq/event/code/subject_id/
       segment/purpose/as_of；去重键 (as_of, subject_id, event, code)；
       无新事件不触碰文件
    C5 CLI 与退出码：0 通过 / 1 校验拒绝 / 2 用法或配置/结构错；--json 输出完整
       split_guard_result.v1（确定性：json.dumps(... ensure_ascii=False,
       sort_keys=True, indent=2)）；stdout 摘要 + [ok]/[fail]；stderr 仅错误。

CLI：
    python tools/check_split_guard.py [--config PATH] [--check-config]
        [--check-record PATH] [--check-report PATH] [--history PATH]
        [--append-history PATH] [--audit PATH] [--prereg PATH]
        [--as-of YYYY-MM-DD] [--json] [--out PATH]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any

SCHEMA_CONFIG = "split_guard.v1"
SCHEMA_RECORD = "split_guard_record.v1"
SCHEMA_REPORT = "split_guard_report.v1"
SCHEMA_RESULT = "split_guard_result.v1"

#: 三分段键集合（必须恰好为这三项）
SEGMENT_NAMES = ("dev", "val", "future_holdout")
#: 记录 purpose 合法值
PURPOSES = ("tune", "select", "report_only", "final_oos_once")
#: 保留集禁止的调参类 purpose
HOLDOUT_PURPOSES = ("tune", "select")

#: 拒绝码（rc=1）
CODE_DISCLOSURE = "DISCLOSURE_MISMATCH"
CODE_PARAM_ON_HOLDOUT = "PARAM_ON_HOLDOUT"
CODE_FINAL_OOS_CONSUMED = "FINAL_OOS_ALREADY_CONSUMED"
CODE_PREREG_SHA = "PREREG_SHA_MISMATCH"
#: 拒绝码固定输出顺序
CODE_ORDER = (
    CODE_DISCLOSURE,
    CODE_PARAM_ON_HOLDOUT,
    CODE_FINAL_OOS_CONSUMED,
    CODE_PREREG_SHA,
)

#: 配置顶层允许键（未知顶层键 → fail-loud）
CONFIG_TOP_KEYS = frozenset(
    {"schema_version", "prereg_ref", "consumed_gap", "total_range", "segments"}
)
CONFIG_REQUIRED_KEYS = ("schema_version", "prereg_ref", "total_range", "segments")
RECORD_REQUIRED_KEYS = ("schema_version", "record_id", "segment", "purpose", "range", "as_of")
REPORT_REQUIRED_KEYS = ("schema_version", "report_id", "segments", "as_of")

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "split_guard.v1.json"


class UsageError(Exception):
    """用法/配置/结构错（rc=2）；stderr 报错，stdout 不含 [ok]。"""


# ── 通用读写与日期 ────────────────────────────────────────────
def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _parse_date(value: Any, field: str) -> date:
    """严格 YYYY-MM-DD 且为合法日历日期。"""
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise UsageError(f"{field} 须为 YYYY-MM-DD，得 {value!r}")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise UsageError(f"{field} 非法日历日期 {value!r}") from None


def _read_json_file(path: Path, label: str) -> tuple[Any, bytes]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise UsageError(f"{label} 不可读：{exc}") from None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UsageError(f"{label} 非法 JSON：{exc}") from None
    return data, raw


def _read_json_object(path: Path, label: str) -> dict[str, Any]:
    data, _raw = _read_json_file(path, label)
    if not isinstance(data, dict):
        raise UsageError(f"{label}顶层须为 JSON object")
    return data


def _parse_range(value: Any, label: str) -> dict[str, date]:
    if not isinstance(value, dict):
        raise UsageError(f"{label} 须为 {{start,end}} object")
    start = _parse_date(value.get("start"), f"{label}.start")
    end = _parse_date(value.get("end"), f"{label}.end")
    return {"start": start, "end": end}


def _range_json(rng: dict[str, date]) -> dict[str, str]:
    return {"start": rng["start"].isoformat(), "end": rng["end"].isoformat()}


# ── C1/C2 配置加载 fail-loud ────────────────────────────────
def validate_config_data(data: Any) -> dict[str, Any]:
    """逐条校验三分配置（任一违反 → UsageError → rc=2）。"""
    if not isinstance(data, dict):
        raise UsageError("配置顶层须为 JSON object")
    unknown = sorted(set(data) - CONFIG_TOP_KEYS)
    if unknown:
        raise UsageError(f"配置含未知顶层键：{unknown}")
    for key in CONFIG_REQUIRED_KEYS:
        if key not in data:
            raise UsageError(f"配置缺少必需键：{key}")
    if data["schema_version"] != SCHEMA_CONFIG:
        raise UsageError(
            f"配置 schema_version 须为 {SCHEMA_CONFIG!r}，得 {data['schema_version']!r}"
        )

    prereg = data["prereg_ref"]
    if not isinstance(prereg, dict):
        raise UsageError("配置 prereg_ref 须为 JSON object")
    if not isinstance(prereg.get("path"), str) or not prereg["path"].strip():
        raise UsageError("配置 prereg_ref.path 缺失或非法（须非空字符串）")
    if not isinstance(prereg.get("sha256"), str):
        raise UsageError("配置 prereg_ref.sha256 缺失或非法（须 64 位小写 hex）")
    if not _SHA256_RE.match(prereg["sha256"]):
        raise UsageError(f"配置 prereg_ref.sha256 须为 64 位小写 hex，得 {prereg['sha256']!r}")

    total = _parse_range(data["total_range"], "total_range")
    if total["end"] < total["start"]:
        raise UsageError("配置 total_range.end 早于 total_range.start")

    segments_raw = data["segments"]
    if not isinstance(segments_raw, dict):
        raise UsageError("配置 segments 须为 JSON object")
    names = set(segments_raw)
    expected_names = set(SEGMENT_NAMES)
    if names != expected_names:
        missing = sorted(expected_names - names)
        extra = sorted(names - expected_names)
        raise UsageError(
            f"配置 segments 键集合须恰为 {list(SEGMENT_NAMES)}；缺失={missing} 多余={extra}"
        )
    segments: dict[str, dict[str, date]] = {}
    for name in SEGMENT_NAMES:
        seg = _parse_range(segments_raw[name], f"segments.{name}")
        if seg["end"] < seg["start"]:
            raise UsageError(f"配置 segments.{name} 区间非法（end < start）")
        if seg["start"] < total["start"] or seg["end"] > total["end"]:
            raise UsageError(f"配置 segments.{name} 越出 total_range")
        segments[name] = seg
    if not segments["dev"]["end"] < segments["val"]["start"]:
        raise UsageError("配置 segments.dev 与 segments.val 重叠（须 dev.end < val.start）")
    if not segments["val"]["end"] < segments["future_holdout"]["start"]:
        raise UsageError(
            "配置 segments.val 与 segments.future_holdout 重叠（须 val.end < future_holdout.start）"
        )

    gap: dict[str, date] | None = None
    if "consumed_gap" in data and data["consumed_gap"] is not None:
        gap = _parse_range(data["consumed_gap"], "consumed_gap")
        if gap["end"] < gap["start"]:
            raise UsageError("配置 consumed_gap 区间非法（end < start）")
        for name in SEGMENT_NAMES:
            seg = segments[name]
            if not (gap["end"] < seg["start"] or gap["start"] > seg["end"]):
                raise UsageError(f"配置 consumed_gap 与 segments.{name} 重叠")

    return {
        "prereg_ref": {"path": prereg["path"], "sha256": prereg["sha256"]},
        "consumed_gap": gap,
        "total_range": total,
        "segments": segments,
    }


def load_config(path: Path) -> tuple[dict[str, Any], str]:
    """读入并校验配置；返回 (规范化配置, 配置文件 sha256)。"""
    data, raw = _read_json_file(path, f"配置文件 {path}")
    return validate_config_data(data), _sha256_bytes(raw)


# ── C3 记录 / 报告校验 ──────────────────────────────────────
def validate_record_schema(record: Any) -> dict[str, Any]:
    """记录结构校验（缺字段/非法值 → UsageError → rc=2）。"""
    if not isinstance(record, dict):
        raise UsageError("记录顶层须为 JSON object")
    for key in RECORD_REQUIRED_KEYS:
        if key not in record:
            raise UsageError(f"记录缺少必需字段：{key}")
    if record["schema_version"] != SCHEMA_RECORD:
        raise UsageError(
            f"记录 schema_version 须为 {SCHEMA_RECORD!r}，得 {record['schema_version']!r}"
        )
    if not isinstance(record["record_id"], str) or not record["record_id"].strip():
        raise UsageError("记录 record_id 须为非空字符串")
    segment = record["segment"]
    if not isinstance(segment, str) or segment not in SEGMENT_NAMES:
        raise UsageError(f"记录 segment 非法：{segment!r}（须 ∈ {list(SEGMENT_NAMES)}）")
    purpose = record["purpose"]
    if not isinstance(purpose, str) or purpose not in PURPOSES:
        raise UsageError(f"记录 purpose 非法：{purpose!r}（须 ∈ {list(PURPOSES)}）")
    rng = _parse_range(record["range"], "记录 range")
    as_of = _parse_date(record["as_of"], "记录 as_of").isoformat()
    return {
        "record_id": record["record_id"],
        "segment": segment,
        "purpose": purpose,
        "range": rng,
        "as_of": as_of,
    }


def validate_report_schema(report: Any) -> dict[str, Any]:
    """报告披露结构校验（缺字段/结构错 → UsageError → rc=2）。"""
    if not isinstance(report, dict):
        raise UsageError("报告顶层须为 JSON object")
    for key in REPORT_REQUIRED_KEYS:
        if key not in report:
            raise UsageError(f"报告缺少必需字段：{key}")
    if report["schema_version"] != SCHEMA_REPORT:
        raise UsageError(
            f"报告 schema_version 须为 {SCHEMA_REPORT!r}，得 {report['schema_version']!r}"
        )
    if not isinstance(report["report_id"], str) or not report["report_id"].strip():
        raise UsageError("报告 report_id 须为非空字符串")
    raw_segments = report["segments"]
    if not isinstance(raw_segments, dict):
        raise UsageError("报告 segments 须为 JSON object")
    segments: dict[str, dict[str, date]] = {}
    for name in SEGMENT_NAMES:
        if name not in raw_segments:
            raise UsageError(f"报告 segments 缺少 {name}")
        segments[name] = _parse_range(raw_segments[name], f"报告 segments.{name}")
    extra = sorted(set(raw_segments) - set(SEGMENT_NAMES))
    as_of = _parse_date(report["as_of"], "报告 as_of").isoformat()
    return {
        "report_id": report["report_id"],
        "segments": segments,
        "extra_segments": extra,
        "as_of": as_of,
    }


def _read_history(path: Path) -> list[dict[str, Any]]:
    """读取 final_oos_once 消费历史（不存在视为空；坏行 → rc=2）。"""
    if not path.exists():
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise UsageError(f"--history 不可读：{exc}") from None
    entries: list[dict[str, Any]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise UsageError(f"--history 第 {lineno} 行非法 JSON：{exc}") from None
        if not isinstance(item, dict):
            raise UsageError(f"--history 第 {lineno} 行须为 JSON object")
        entries.append(item)
    return entries


def append_history_line(path: Path, record_id: str, as_of: str) -> None:
    """向 --append-history 追加一行（append-only、UTF-8 LF）。"""
    entry = {"record_id": record_id, "as_of": as_of, "purpose": "final_oos_once"}
    line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        prefix = ""
        if path.exists():
            existing = path.read_bytes()
            if existing and not existing.endswith(b"\n"):
                prefix = "\n"
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(prefix + line)
    except OSError as exc:
        raise UsageError(f"--append-history 写入失败：{exc}") from None


# ── C4 审计（append-only、去重幂等） ─────────────────────────
_EVENT_PASS = "SPLIT_GUARD_PASS"
_EVENT_VIOLATION = "SPLIT_GUARD_VIOLATION"


def _read_audit(path: Path) -> tuple[int, set[tuple[Any, ...]]]:
    """读取审计 JSONL，返回 (最大 seq, 已有去重键集合)。"""
    if not path.exists():
        return 0, set()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise UsageError(f"--audit 不可读：{exc}") from None
    keys: set[tuple[Any, ...]] = set()
    max_seq = 0
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError as exc:
            raise UsageError(f"--audit 第 {lineno} 行非法 JSON：{exc}") from None
        if not isinstance(ev, dict):
            raise UsageError(f"--audit 第 {lineno} 行须为 JSON object")
        keys.add((ev.get("as_of"), ev.get("subject_id"), ev.get("event"), ev.get("code")))
        seq = ev.get("seq")
        if isinstance(seq, int) and not isinstance(seq, bool) and seq > max_seq:
            max_seq = seq
    return max_seq, keys


def append_audit_events(
    path: Path,
    as_of: str | None,
    subject_id: str,
    segment: str | None,
    purpose: str | None,
    passed: bool,
    codes: list[str],
) -> int:
    """按去重键 (as_of, subject_id, event, code) 追加新事件；无新事件不触碰文件。"""
    max_seq, keys = _read_audit(path)
    if passed:
        candidates: list[tuple[str, str | None]] = [(_EVENT_PASS, None)]
    else:
        candidates = [(_EVENT_VIOLATION, code) for code in codes]
    new_events: list[dict[str, Any]] = []
    seq = max_seq
    for event_name, code in candidates:
        key = (as_of, subject_id, event_name, code)
        if key in keys:
            continue
        keys.add(key)
        seq += 1
        new_events.append(
            {
                "seq": seq,
                "event": event_name,
                "code": code,
                "subject_id": subject_id,
                "segment": segment,
                "purpose": purpose,
                "as_of": as_of,
            }
        )
    if not new_events:
        return 0
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            for ev in new_events:
                handle.write(json.dumps(ev, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError as exc:
        raise UsageError(f"--audit 写入失败：{exc}") from None
    return len(new_events)


# ── 其它辅助 ────────────────────────────────────────────────
def _order_codes(codes: list[str]) -> list[str]:
    ordered: list[str] = []
    for code in CODE_ORDER:
        if code in codes and code not in ordered:
            ordered.append(code)
    return ordered


def _check_prereg(path: Path, expected_sha: str) -> dict[str, Any]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise UsageError(f"--prereg 不可读：{exc}") from None
    actual = _sha256_bytes(raw)
    return {
        "id": "prereg_sha",
        "passed": actual == expected_sha,
        "expected": expected_sha,
        "actual": actual,
    }


def _write_payload(path: Path, payload: dict[str, Any]) -> None:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    except OSError as exc:
        raise UsageError(f"--out 写出失败：{exc}") from None


# ── CLI ─────────────────────────────────────────────────────
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "#12 三分区间守卫（独立工具；人工/流程调用，非自动全链路强制；"
            "rc 0 通过 / 1 校验拒绝 / 2 用法或配置/结构错）"
        )
    )
    parser.add_argument("--config", help="机读三分配置路径（缺省=脚本同目录 split_guard.v1.json）")
    parser.add_argument(
        "--check-config", action="store_true", help="校验三分配置（无动作参数时的默认动作）"
    )
    parser.add_argument("--check-record", help="校验 split_guard_record.v1 记录 JSON")
    parser.add_argument("--check-report", help="校验 split_guard_report.v1 报告 JSON")
    parser.add_argument("--history", help="final_oos_once 消费历史 JSONL（--check-record 用）")
    parser.add_argument(
        "--append-history", help="final_oos_once 通过后追加消费历史行（append-only）"
    )
    parser.add_argument("--audit", help="审计 JSONL 路径（append-only、去重幂等）")
    parser.add_argument("--prereg", help="S4 预注册文件路径（给定则校验 sha256）")
    parser.add_argument(
        "--as-of",
        dest="as_of",
        help="YYYY-MM-DD（配置动作的 as_of 元数据；记录/报告以自身 as_of 字段为准）",
    )
    parser.add_argument(
        "--json", action="store_true", help="向 stdout 输出完整 split_guard_result.v1 JSON"
    )
    parser.add_argument("--out", help="写出 split_guard_result.v1 JSON 路径（缺省不落盘）")
    return parser


def _run(args: argparse.Namespace) -> int:
    selected: list[str] = []
    if args.check_config:
        selected.append("config")
    if args.check_record:
        selected.append("record")
    if args.check_report:
        selected.append("report")
    if len(selected) > 1:
        raise UsageError("--check-config / --check-record / --check-report 只能选择一个动作")
    action = selected[0] if selected else "config"
    cli_as_of = _parse_date(args.as_of, "--as-of").isoformat() if args.as_of is not None else None

    config_path = Path(args.config) if args.config else DEFAULT_CONFIG_PATH
    config, config_sha = load_config(config_path)

    checks: list[dict[str, Any]] = []
    codes: list[str] = []
    subject_id = "config"
    segment: str | None = None
    purpose: str | None = None
    as_of: str | None = cli_as_of
    history_path = Path(args.history) if args.history else None
    append_path = Path(args.append_history) if args.append_history else None
    history_record_id = ""
    history_as_of = ""

    if action == "record":
        record = validate_record_schema(_read_json_object(Path(args.check_record), "记录文件"))
        subject_id = record["record_id"]
        segment = record["segment"]
        purpose = record["purpose"]
        as_of = record["as_of"]
        checks.append({"id": "record_schema", "passed": True})
        expected = config["segments"][segment]
        range_match = (
            record["range"]["start"] == expected["start"]
            and record["range"]["end"] == expected["end"]
        )
        checks.append(
            {
                "id": "range_disclosure",
                "passed": range_match,
                "segment": segment,
                "expected": _range_json(expected),
                "actual": _range_json(record["range"]),
            }
        )
        if not range_match:
            codes.append(CODE_DISCLOSURE)
        holdout_block = segment == "future_holdout" and purpose in HOLDOUT_PURPOSES
        checks.append(
            {
                "id": "holdout_param_rule",
                "passed": not holdout_block,
                "segment": segment,
                "purpose": purpose,
            }
        )
        if holdout_block:
            codes.append(CODE_PARAM_ON_HOLDOUT)
        final_once_passed = True
        if purpose == "final_oos_once":
            if history_path is None:
                raise UsageError("purpose=final_oos_once 必须传 --history <jsonl>（防绕过）")
            entries = _read_history(history_path)
            if any(entry.get("purpose") == "final_oos_once" for entry in entries):
                final_once_passed = False
                codes.append(CODE_FINAL_OOS_CONSUMED)
        checks.append({"id": "final_oos_once", "passed": final_once_passed})
        history_record_id = record["record_id"]
        history_as_of = record["as_of"]
    elif action == "report":
        report = validate_report_schema(_read_json_object(Path(args.check_report), "报告文件"))
        subject_id = report["report_id"]
        as_of = report["as_of"]
        checks.append({"id": "report_schema", "passed": True})
        diffs: list[dict[str, Any]] = []
        for name in SEGMENT_NAMES:
            expected = config["segments"][name]
            actual = report["segments"][name]
            if expected["start"] != actual["start"] or expected["end"] != actual["end"]:
                diffs.append(
                    {
                        "segment": name,
                        "expected": _range_json(expected),
                        "actual": _range_json(actual),
                    }
                )
        for name in report["extra_segments"]:
            diffs.append({"segment": name, "expected": None, "actual": None})
        checks.append({"id": "segments_disclosure", "passed": not diffs, "diffs": diffs})
        if diffs:
            codes.append(CODE_DISCLOSURE)
    else:
        checks.append({"id": "config_load", "passed": True})

    if args.prereg:
        prereg_check = _check_prereg(Path(args.prereg), config["prereg_ref"]["sha256"])
        checks.append(prereg_check)
        if not prereg_check["passed"]:
            codes.append(CODE_PREREG_SHA)

    codes = _order_codes(codes)
    passed = not codes

    if action == "record" and passed and purpose == "final_oos_once" and append_path is not None:
        append_history_line(append_path, history_record_id, history_as_of)

    if args.audit:
        append_audit_events(Path(args.audit), as_of, subject_id, segment, purpose, passed, codes)

    payload = {
        "schema_version": SCHEMA_RESULT,
        "config_sha256": config_sha,
        "passed": passed,
        "codes": codes,
        "checks": checks,
        "as_of": as_of,
    }

    if args.out:
        _write_payload(Path(args.out), payload)

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2))
    else:
        summary = {"passed": passed, "codes": codes, "checks": len(checks)}
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
        print(f"[{'ok' if passed else 'fail'}] split_guard action={action} passed={passed}")
    return 0 if passed else 1


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return _run(args)
    except UsageError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
