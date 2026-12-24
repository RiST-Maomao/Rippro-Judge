"""問題文（Markdown + $数式$）を HTML に変換する。数式はブラウザ側で KaTeX が描画する。

標準の Markdown に加えて、次の書き方ができる。
- 「:::details タイトル」から「:::」まで … クリックで開く折りたたみ
- 言語名を付けないコードブロックの中の $数式$ … 枠の中に数式を描画する（入力形式を書くため）
- ![説明](図1.png =400x) … 幅を px で指定した画像
"""
from __future__ import annotations

import re

from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock
from markdown_it.rules_inline import StateInline
from markupsafe import Markup, escape

# 問題文の項目（Problem の列名 → 問題ページの見出し）。この順に表示する。
STATEMENT_SECTIONS = {
    "statement": "問題文",
    "constraints": "制約",
    "input_format": "入力",
    "output_format": "出力",
}

_md = MarkdownIt("commonmark", {"html": False}).enable("table")
_ABSOLUTE_URL = re.compile(r"^([a-z][a-z0-9+.-]*:|/|#)", re.I)
_MATH = re.compile(r"\$\$.+?\$\$|\$[^$\n]+?\$", re.S)
_PLACEHOLDER = re.compile(r"MATHPLACEHOLDER(\d+)END")
_DETAILS_OPEN = re.compile(r":::\s*details(?:\s+(.*))?")
_SIZED_IMAGE = re.compile(r"!\[([^\[\]]*)\]\(([^\s()]+) +=(\d{1,4})x\)")  # problem_form.js の IMAGE_SYNTAX と揃える


def _render_image(self, tokens, idx, options, env):
    """![説明](図1.png) のような相対パスの画像を、その問題の画像 URL に置き換える。"""
    token = tokens[idx]
    src = token.attrGet("src") or ""
    base = (env or {}).get("asset_base")
    if base and not _ABSOLUTE_URL.match(src):
        token.attrSet("src", base + src)
    token.attrSet("loading", "lazy")
    return self.image(tokens, idx, options, env)


def _render_fence(self, tokens, idx, options, env):
    """数式の入った（言語名の無い）コードブロック。KaTeX は <pre> の中を描画しないので <div> にする。"""
    token = tokens[idx]
    if token.info.strip() or not _PLACEHOLDER.search(token.content):
        return self.fence(tokens, idx, options, env)
    return f'<div class="math-block">{escape(token.content.rstrip())}</div>\n'


def _details_rule(state: StateBlock, start_line: int, end_line: int, silent: bool) -> bool:
    """:::details タイトル 〜 ::: を <details> にする。入れ子にでき、閉じ忘れたら末尾までを中身にする。"""

    def line(n: int) -> str:
        return state.src[state.bMarks[n] + state.tShift[n]:state.eMarks[n]].strip()

    opening = _DETAILS_OPEN.fullmatch(line(start_line))
    if opening is None or state.is_code_block(start_line):
        return False
    if silent:
        return True

    depth, body_end, next_line = 1, end_line, end_line
    for n in range(start_line + 1, end_line):
        text = line(n)
        if text and state.sCount[n] < state.blkIndent:  # リストの中で始まり、閉じる前にリストが終わった
            body_end = next_line = n
            break
        if _DETAILS_OPEN.fullmatch(text):
            depth += 1
        elif text == ":::":
            depth -= 1
            if depth == 0:
                body_end, next_line = n, n + 1
                break

    parent_type, line_max = state.parentType, state.lineMax
    state.parentType, state.lineMax = "container", body_end
    state.push("details_open", "details", 1).map = [start_line, next_line]
    state.push("summary_open", "summary", 1)
    title = state.push("inline", "", 0)
    title.content, title.map, title.children = opening[1] or "詳細", [start_line, start_line + 1], []
    state.push("summary_close", "summary", -1)
    state.md.block.tokenize(state, start_line + 1, body_end)
    state.push("details_close", "details", -1)
    state.parentType, state.lineMax = parent_type, line_max
    state.line = next_line
    return True


def _sized_image_rule(state: StateInline, silent: bool) -> bool:
    """![説明](図1.png =400x) を、幅を指定した画像にする。"""
    m = _SIZED_IMAGE.match(state.src, state.pos, state.posMax)
    if m is None or not state.md.validateLink(m[2]):
        return False
    if not silent:
        token = state.push("image", "img", 0)
        token.attrs = {"src": state.md.normalizeLink(m[2]), "alt": "", "width": m[3]}
        token.content, token.children = m[1], []
        state.md.inline.parse(m[1], state.md, state.env, token.children)
    state.pos = m.end()
    return True


_md.add_render_rule("image", _render_image)
_md.add_render_rule("fence", _render_fence)
_md.inline.ruler.before("image", "sized_image", _sized_image_rule)
_md.block.ruler.before(
    "fence", "details", _details_rule, {"alt": ["paragraph", "reference", "blockquote", "list"]}
)


def render_statement(text: str | None, asset_base: str | None = None) -> Markup:
    # $a_i$ の _ などが Markdown の強調として解釈されないよう、数式を一旦退避する。
    stash: list[str] = []

    def keep(m: re.Match) -> str:
        stash.append(m.group(0))
        return f"MATHPLACEHOLDER{len(stash) - 1}END"

    html = _md.render(_MATH.sub(keep, text or ""), {"asset_base": asset_base})
    html = _PLACEHOLDER.sub(lambda m: str(escape(stash[int(m.group(1))])), html)
    return Markup(html)


_SECTION_OF_HEADING = {title: key for key, title in STATEMENT_SECTIONS.items()} | {
    "制約条件": "constraints", "入力形式": "input_format", "出力形式": "output_format",
}


def split_sections(text: str) -> dict[str, str] | None:
    """「## 制約」などの見出しを付けて 1 つの欄に書かれた問題文を、項目ごとに分ける。

    制約・入力・出力の見出しが無いか、同じ見出しが 2 回あれば None（分けない）。
    それ以外の見出し（「## 部分点」など）は、直前の項目の続きとして残す。
    """
    lines = text.split("\n")
    tokens = _md.parse(text)
    cuts = [  # (見出しの行, 本文の開始行, 項目)
        (*token.map, _SECTION_OF_HEADING[tokens[i + 1].content.strip()])
        for i, token in enumerate(tokens)
        if token.type == "heading_open" and token.level == 0
        and tokens[i + 1].content.strip() in _SECTION_OF_HEADING
    ]
    found = [key for *_, key in cuts]
    if len(set(found)) != len(found) or not set(found) - {"statement"}:
        return None
    sections = dict.fromkeys(STATEMENT_SECTIONS, "")
    sections["statement"] = "\n".join(lines[:cuts[0][0]]).strip("\n")  # 最初の見出しより前
    for (_, start, key), end in zip(cuts, [cut[0] for cut in cuts[1:]] + [len(lines)]):
        body = "\n".join(lines[start:end]).strip("\n")
        sections[key] = "\n\n".join(filter(None, [sections[key], body]))
    return sections
