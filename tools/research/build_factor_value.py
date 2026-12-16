# -*- coding: utf-8 -*-
"""tools/research/build_factor_value.py — factor_value 构建 CLI（REQ-20261215-01 薄封装）。

用法（cwd=代码根）:
  python -m tools.research.build_factor_value --factor roe_yearly \\
      --version roe_yearly.v1 [--rebuild] [--as-of YYYYMMDD] \\
      [--market-root ...] [--out-root ...]

仅支持 roe_yearly（其他因子非零退出并报错）；stdout 打印 JSON 摘要；成功 rc=0。
"""

import argparse
import json
import sys

from common.factor_value import (
    ROE_FACTOR_NAME,
    ROE_FACTOR_VERSION_DEFAULT,
    build_roe_yearly,
)


def main(argv=None):
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="构建 factor_value（最小实现：roe_yearly）")
    parser.add_argument("--factor", required=True, help="因子名（仅支持 roe_yearly）")
    parser.add_argument(
        "--version",
        default=ROE_FACTOR_VERSION_DEFAULT,
        help=f"因子版本（默认 {ROE_FACTOR_VERSION_DEFAULT}）",
    )
    parser.add_argument("--rebuild", action="store_true", help="显式全量重建（忽略源表签名判定）")
    parser.add_argument("--as-of", default=None, help="构建 as_of（YYYYMMDD；默认构建当日）")
    parser.add_argument("--market-root", default=None, help="主库根（默认 config.MARKET_DATA_DIR）")
    parser.add_argument(
        "--out-root", default=None, help="factor_value 根（默认 config.FACTOR_VALUE_DIR）"
    )
    args = parser.parse_args(argv)

    if args.factor != ROE_FACTOR_NAME:
        print(
            f"[build_factor_value] 不支持的因子: {args.factor!r}（当前仅支持 {ROE_FACTOR_NAME}）",
            file=sys.stderr,
        )
        return 2
    try:
        summary = build_roe_yearly(
            version=args.version,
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
