# -*- coding: utf-8 -*-
"""D2-NF1 守卫测试：`index_member_all` 仅当前快照（禁止作历史行业/成员源）。

断言：
  - `btf/btf` 源码除 `selfcheck.py` 的 `"index_member_all": "not_wired"` 外零引用/消费；
  - `IndustryLoader` 仍只读 `index_member_hist` + `index_classify`（CF6/CF2 口径不变）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = [pytest.mark.l1]

BTF_ROOT = Path(__file__).resolve().parents[2]
BTF_PKG = BTF_ROOT / "btf"


def test_index_member_all_not_consumed_in_btf():
    hits: list[tuple[str, int, str]] = []
    for py in sorted(BTF_PKG.rglob("*.py")):
        text = py.read_text(encoding="utf-8")
        if "index_member_all" not in text:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            if "index_member_all" in line:
                hits.append((py.relative_to(BTF_PKG).as_posix(), lineno, line.strip()))
    assert hits, "selfcheck not_wired 守卫缺失（预期 analytics/selfcheck.py 保留登记）"
    assert all(h[0] == "analytics/selfcheck.py" for h in hits), hits
    assert any('"index_member_all": "not_wired"' in h[2] for h in hits), hits


def test_industry_loader_reads_hist_and_classify_only():
    from btf.data import industry

    assert industry._HIST_TABLE == "index_member_hist"
    assert industry._CLASSIFY_TABLE == "index_classify"
    src = (BTF_PKG / "data" / "industry.py").read_text(encoding="utf-8")
    assert "index_member_all" not in src
