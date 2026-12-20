# -*- coding: utf-8 -*-
"""S6 Phase2-A 阈值治理校验工具（governance.v1；REQ-20261220-01 B7-A）。

只读、opt-in 的治理校验入口（不改 `thresholds.v1.json`、不改 `s6_monitor.py` 行为）：
    - 阈值加载复用 `btf.config.thresholds.load_thresholds`（白名单与 fail-loud 一致）；
    - 逐规则校验治理字段：
        APPROVER_UNSIGNED  approver 为空或含占位词（待确认/待签认/待定/pending/tbd）
        EXPIRY_MISSING     expiry 为 null（不得无限期生效）
        EXPIRY_PASSED      expiry < as_of（规则已过期）
    - 任一违规 ⇒ passed=false / CLI rc=1（fail-loud），阻断 s6_live_monitor 的 paper
      模式与 s6_kill_switch 的 arm；dry_run/replay 不被阻断；
    - 确定性：as_of 为唯一时间锚（缺省取运行当日 ISO，测试须显式传入）；输出无墙钟；
    - 仅 stdlib + btf；缺省不落盘（仅显式 --out 才写）。

CLI：
    python tools/s6_governance.py [--thresholds <path>] [--as-of YYYY-MM-DD] [--json]
                                  [--out <json>]
退出码：0 通过（无违规）/ 1 存在违规（fail-loud）/ 2 用法或阈值配置错。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

_BTF_ROOT = Path(__file__).resolve().parents[1]
if str(_BTF_ROOT) not in sys.path:
    sys.path.insert(0, str(_BTF_ROOT))

from btf.config.thresholds import ThresholdsConfig, load_thresholds
from btf.config.validation import ConfigError

#: 治理载荷版本
SCHEMA_VERSION = "governance.v1"
#: approver 占位词（小写化后子串匹配）
PLACEHOLDER_TOKENS = ("待确认", "待签认", "待定", "pending", "tbd")
#: 违规码全集（violation_counts 恒含 3 键）
VIOLATION_CODES = ("APPROVER_UNSIGNED", "EXPIRY_MISSING", "EXPIRY_PASSED")


def normalize_as_of(value: str) -> str:
    """`--as-of` 校验收敛为 YYYY-MM-DD（格式非法 → ValueError）。"""
    text = str(value).strip()
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        raise ValueError(f"--as-of 须为 YYYY-MM-DD，得 {value!r}")
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"--as-of 非法日期 {value!r}") from None
    return parsed.isoformat()


def is_approver_unsigned(approver: str) -> bool:
    """approver 为空/空白或含占位词 ⇒ 未签认。"""
    text = str(approver or "").strip()
    if not text:
        return True
    low = text.lower()
    return any(token in low for token in PLACEHOLDER_TOKENS)


def evaluate_governance(thresholds: ThresholdsConfig) -> dict[str, Any]:
    """纯函数：按 thresholds.v1 规则产出 governance.v1 载荷（不读写文件）。"""
    violations: list[dict[str, str]] = []
    for rule in sorted(thresholds.rules, key=lambda item: item.id):
        if is_approver_unsigned(rule.approver):
            violations.append(
                {
                    "rule_id": rule.id,
                    "code": "APPROVER_UNSIGNED",
                    "detail": f"approver 未签认（空或占位）：{rule.approver!r}",
                }
            )
        if rule.expiry is None:
            violations.append(
                {
                    "rule_id": rule.id,
                    "code": "EXPIRY_MISSING",
                    "detail": "expiry 缺失（null；不得无限期生效）",
                }
            )
        elif rule.expired or rule.expiry < thresholds.as_of:
            violations.append(
                {
                    "rule_id": rule.id,
                    "code": "EXPIRY_PASSED",
                    "detail": f"expiry={rule.expiry} 早于 as_of={thresholds.as_of}",
                }
            )
    violations.sort(key=lambda item: (item["rule_id"], item["code"]))
    counts = {code: 0 for code in VIOLATION_CODES}
    for item in violations:
        counts[item["code"]] += 1
    return {
        "schema_version": SCHEMA_VERSION,
        "as_of": thresholds.as_of,
        "thresholds_source": thresholds.source,
        "thresholds_file_sha256": thresholds.file_sha256,
        "file_version": thresholds.file_version,
        "rules_total": len(thresholds.rules),
        "violations": violations,
        "violation_counts": counts,
        "passed": len(violations) == 0,
    }


def write_governance(payload: dict[str, Any], path: Path) -> Path:
    """确定性写出 governance JSON（键排序、无墙钟、LF 结尾）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "S6 Phase2-A 阈值治理校验（opt-in；只读 thresholds.v1；"
            "rc 0 通过 / 1 存在违规 / 2 用法或配置错）"
        )
    )
    parser.add_argument(
        "--thresholds", help="阈值配置路径（白名单：btf/btf/config/thresholds*.json）"
    )
    parser.add_argument("--as-of", dest="as_of", help="YYYY-MM-DD（缺省取运行当日 ISO）")
    parser.add_argument("--json", action="store_true", help="向 stdout 输出完整 governance JSON")
    parser.add_argument("--out", help="输出 JSON 文件路径（缺省不落盘）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        as_of = normalize_as_of(args.as_of) if args.as_of is not None else date.today().isoformat()
    except ValueError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    try:
        thresholds = load_thresholds(args.thresholds, as_of=as_of)
    except ConfigError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    payload = evaluate_governance(thresholds)
    if args.out:
        try:
            write_governance(payload, Path(args.out))
        except OSError as exc:
            print(f"[error] 写出失败：{exc}", file=sys.stderr)
            return 1
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2))
    else:
        summary = {
            "passed": payload["passed"],
            "violation_counts": payload["violation_counts"],
            "violations": len(payload["violations"]),
        }
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
        print(f"[{'ok' if payload['passed'] else 'fail'}] governance passed={payload['passed']}")
    return 0 if payload["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
