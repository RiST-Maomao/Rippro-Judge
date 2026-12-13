"""問題文（Markdown + $数式$）を HTML に変換する。数式はブラウザ側で KaTeX が描画する。"""
from __future__ import annotations

import re

from markdown_it import MarkdownIt
from markupsafe import Markup, escape

_md = MarkdownIt("commonmark", {"html": False}).enable("table")
_ABSOLUTE_URL = re.compile(r"^([a-z][a-z0-9+.-]*:|/|#)", re.I)


def _render_image(self, tokens, idx, options, env):
    """![説明](図1.png) のような相対パスの画像を、その問題の画像 URL に置き換える。"""
    token = tokens[idx]
    src = token.attrGet("src") or ""
    base = (env or {}).get("asset_base")
    if base and not _ABSOLUTE_URL.match(src):
        token.attrSet("src", base + src)
    token.attrSet("loading", "lazy")
    return self.image(tokens, idx, options, env)


_md.add_render_rule("image", _render_image)
_MATH = re.compile(r"\$\$.+?\$\$|\$[^$\n]+?\$", re.S)
_PLACEHOLDER = re.compile(r"MATHPLACEHOLDER(\d+)END")


def render_statement(text: str | None, asset_base: str | None = None) -> Markup:
    # $a_i$ の _ などが Markdown の強調として解釈されないよう、数式を一旦退避する。
    stash: list[str] = []

    def keep(m: re.Match) -> str:
        stash.append(m.group(0))
        return f"MATHPLACEHOLDER{len(stash) - 1}END"

    html = _md.render(_MATH.sub(keep, text or ""), {"asset_base": asset_base})
    html = _PLACEHOLDER.sub(lambda m: str(escape(stash[int(m.group(1))])), html)
    return Markup(html)
