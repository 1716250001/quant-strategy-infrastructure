# -*- coding: utf-8 -*-
"""tools/research/validate_factor_value.py — factor_value 只读校验 CLI（REQ-20261221-01）。

用法（cwd=代码根）:
  python -m tools.research.validate_factor_value --factor NAME [--version VER] \\
      [--root DIR] [--market-root DIR] [--json]

退出码：0 校验通过 / 1 校验失败 / 2 用法或输入环境错误。
`--version` 缺省取 registry `default_version`（此时 factor 必须已注册）；
显式 `--version` 须匹配 `^<factor>\\.v\\d+$`（不支持 latest）。
"""

import argparse
import json
import re
import sys

import config
from common.factor_value import FactorValueValidationEnvError, validate_factor_value


def _build_parser():
    parser = argparse.ArgumentParser(
        description="只读校验 factor_value 版本产物（manifest↔磁盘↔契约 15 项）"
    )
    parser.add_argument("--factor", required=True, help="因子名（须匹配 ^[a-z][a-z0-9_]*$）")
    parser.add_argument(
        "--version",
        default=None,
        help="因子版本（缺省取 registry default_version；不支持 latest）",
    )
    parser.add_argument(
        "--root", default=None, help="factor_value 根（默认 config.FACTOR_VALUE_DIR）"
    )
    parser.add_argument("--market-root", default=None, help="主库根（默认 config.MARKET_DATA_DIR）")
    parser.add_argument("--json", action="store_true", help="stdout 仅输出 JSON 结果")
    return parser


def main(argv=None):
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2

    name = args.factor
    if not re.fullmatch(config.FACTOR_NAME_PATTERN, name):
        print(
            f"[validate_factor_value] 非法 --factor: {name!r}"
            f"（须匹配 {config.FACTOR_NAME_PATTERN}）",
            file=sys.stderr,
        )
        return 2

    version = args.version
    if version is None:
        entry = config.FACTOR_REGISTRY.get(name)
        if entry is None:
            registered = ", ".join(sorted(config.FACTOR_REGISTRY))
            print(
                f"[validate_factor_value] 未知因子 {name!r} 且未给 --version"
                f"（已注册因子: {registered}）",
                file=sys.stderr,
            )
            return 2
        version = entry["default_version"]
    else:
        pattern = re.compile(config.FACTOR_VERSION_TEMPLATE.format(factor_name=re.escape(name)))
        if not pattern.fullmatch(version):
            print(
                f"[validate_factor_value] 非法 --version: {version!r}"
                f"（须匹配 ^{name}\\.v\\d+$，不支持 latest）",
                file=sys.stderr,
            )
            return 2

    try:
        result = validate_factor_value(name, version, root=args.root, market_root=args.market_root)
    except FactorValueValidationEnvError as exc:
        print(f"[validate_factor_value] 输入环境错误: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        status = "ok" if result["ok"] else "fail"
        print(
            f"[{status}] {result['factor_name']}/{result['factor_version']} "
            f"rows={result['rows']} partitions={result['partitions']} "
            f"sha_ok={result['sha_ok']} rule={result['available_at_rule']}"
        )
        for check in result["checks"]:
            mark = "ok" if check["ok"] else "fail"
            print(f"  [{mark}] {check['id']}: {check['detail']}")

    if not result["ok"]:
        for err in result["errors"]:
            print(f"[validate_factor_value] {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
