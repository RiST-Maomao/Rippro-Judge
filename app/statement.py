"""問題文（Markdown + $数式$）を HTML に変換する。数式はブラウザ側で KaTeX が描画する。"""
from __future__ import annotations

import re

from markdown_it import MarkdownIt
from markupsafe import Markup, escape

_md = MarkdownIt("commonmark", {"html": False}).enable("table")
_MATH = re.compile(r"\$\$.+?\$\$|\$[^$\n]+?\$", re.S)
_PLACEHOLDER = re.compile(r"MATHPLACEHOLDER(\d+)END")


def render_statement(text: str | None) -> Markup:
    # $a_i$ の _ などが Markdown の強調として解釈されないよう、数式を一旦退避する。
    stash: list[str] = []

    def keep(m: re.Match) -> str:
        stash.append(m.group(0))
        return f"MATHPLACEHOLDER{len(stash) - 1}END"

    html = _md.render(_MATH.sub(keep, text or ""))
    html = _PLACEHOLDER.sub(lambda m: str(escape(stash[int(m.group(1))])), html)
    return Markup(html)
