# -*- coding: utf-8 -*-
"""`python -m risk_model` 入口（D1/B3-A）：转发到 `risk_model.cli.main()`。"""

from __future__ import annotations

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
