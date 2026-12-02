"""Markdown 单元格转义与表格渲染（digest 和 industry 共用）。"""

from __future__ import annotations

import re
from html import escape
from typing import Any


def inline(value: Any) -> str:
    text = escape(" ".join(str(value).split()), quote=False)
    return re.sub(r"([\\`*_\[\]|~])", r"\\\1", text)


def table(headers, rows) -> str:
    return "\n".join("| " + " | ".join(inline(v) for v in row) + " |"
                     for row in (headers, ["---"] * len(headers), *rows))
