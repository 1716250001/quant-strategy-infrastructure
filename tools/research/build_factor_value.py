# -*- coding: utf-8 -*-
"""tools/research/build_factor_value.py — factor_value 构建 CLI（REQ-20261215-01 薄封装）。

用法（cwd=代码根）:
  python -m tools.research.build_factor_value --factor roe_yearly|revenue_yoy \\
      [--version <factor>.v<k>] [--rebuild] [--as-of YYYYMMDD] \\
      [--market-root ...] [--out-root ...]

仅支持 roe_yearly / revenue_yoy（其他因子 rc=2 并报错）；stdout 打印 JSON 摘要；成功 rc=0。
"""

import argparse
import json
import sys

from common.factor_value import (
    REVENUE_YOY_FACTOR_NAME,
    REVENUE_YOY_FACTOR_VERSION_DEFAULT,
    ROE_FACTOR_NAME,
    ROE_FACTOR_VERSION_DEFAULT,
    build_revenue_yoy,
    build_roe_yearly,
)

_FACTORIES = {
    ROE_FACTOR_NAME: (build_roe_yearly, ROE_FACTOR_VERSION_DEFAULT),
    REVENUE_YOY_FACTOR_NAME: (build_revenue_yoy, REVENUE_YOY_FACTOR_VERSION_DEFAULT),
}


def main(argv=None):
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(
        description="构建 factor_value（roe_yearly / revenue_yoy）"
    )
    parser.add_argument(
        "--factor", required=True, help="因子名（支持 roe_yearly / revenue_yoy）"
    )
    parser.add_argument(
        "--version",
        default=None,
        help=(
            f"因子版本（默认按因子取 {ROE_FACTOR_VERSION_DEFAULT} / "
            f"{REVENUE_YOY_FACTOR_VERSION_DEFAULT}）"
        ),
    )
    parser.add_argument("--rebuild", action="store_true", help="显式全量重建（忽略源表签名判定）")
    parser.add_argument("--as-of", default=None, help="构建 as_of（YYYYMMDD；默认构建当日）")
    parser.add_argument("--market-root", default=None, help="主库根（默认 config.MARKET_DATA_DIR）")
    parser.add_argument(
        "--out-root", default=None, help="factor_value 根（默认 config.FACTOR_VALUE_DIR）"
    )
    args = parser.parse_args(argv)

    entry = _FACTORIES.get(args.factor)
    if entry is None:
        print(
            f"[build_factor_value] 不支持的因子: {args.factor!r}"
            f"（当前仅支持 {', '.join(_FACTORIES)}）",
            file=sys.stderr,
        )
        return 2
    builder, default_version = entry
    version = args.version if args.version is not None else default_version
    try:
        summary = builder(
            version=version,
            as_of=args.as_of,
            market_root=args.market_root,
            root=args.out_root,
            force=args.rebuild,
        )
    except Exception as exc:
        print(f"[build_factor_value] 构建失败: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
