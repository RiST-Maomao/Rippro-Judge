import re
from pathlib import Path

from app.judge.checker import outputs_match
from app.statement import render_statement, split_sections
from app.timeutil import fmt_elapsed, parse_jst_input


def test_outputs_match_ignores_trailing_whitespace():
    assert outputs_match(b"1 2\n3\n", b"1 2\n3")
    assert outputs_match(b"1 2  \r\n3\r\n\r\n", b"1 2\n3\n")
    assert not outputs_match(b"1 2\n3\n", b"1  2\n3\n")
    assert not outputs_match(b"12\n", b"1\n2\n")


def test_statement_keeps_math():
    html = str(render_statement("$a_i$ と $b_i$ の和\n\n**太字** <script>"))
    assert "$a_i$" in html and "$b_i$" in html
    assert "<strong>太字</strong>" in html
    assert "<script>" not in html


def test_statement_details():
    html = str(render_statement(
        "前\n:::details $S$ の**部分列**とは\n- `ab`\n\n:::details 内側 <b>\n中\n:::\n外側\n:::\n後"
    ))
    assert "<summary>$S$ の<strong>部分列</strong>とは</summary>" in html and "<li><code>ab</code></li>" in html
    assert html.count("<details>") == html.count("</details>") == 2  # 入れ子
    assert "<b>" not in html
    assert html.index("外側") < html.rindex("</details>") < html.index("後")
    # 閉じ忘れても末尾までを中身にする。リストの中ならリストの終わりまで
    assert str(render_statement(":::details\n中")).split() == "<details> <summary>詳細</summary> <p>中</p> </details>".split()
    html = str(render_statement("- 項目\n  :::details x\n  中\n\n外"))
    assert html.index("</details>") < html.index("外")
    # 似ているだけのものは普通の文
    assert "<details>" not in str(render_statement("::: note\n:::\n\n    :::details コード"))


def test_statement_image_width():
    def render(text):
        return str(render_statement(text, "/a/"))

    assert '<img src="/a/%E5%9B%B31.png" alt="$N$ の図" width="300" loading="lazy"' in render("左 ![$N$ の図](図1.png =300x) 右")
    assert render("| ![a](a.png =80x) | ![b](b.png =90x) |\n|-|-|").count("width=") == 2
    assert "width" not in render("![a](a.png)")
    # 似ているだけのものは普通の文
    for text in ("`![a](a.png =300x)`", "![a](a.png =300)", "![a](a.png =x)", "![a](javascript:x =300x)"):
        assert "<img" not in render(text), text


def test_statement_math_in_code_block():
    assert '<div class="math-block">$N$\n$A_1$ $A_2$</div>' in str(render_statement("```\n$N$\n$A_1$ $A_2$\n```"))
    assert "<pre><code" in str(render_statement("```text\n$N$\n```"))  # 言語名を付けるとそのまま
    assert "<pre><code>A_1" in str(render_statement("```\nA_1\n```"))


def test_split_sections():
    text = "配点\n\n## 問題文\n\n本文\n\n## 制約\n\n- $N$\n\n```\n# 入力\n```\n\n### 部分点\n\n30\n\n## 入力\n\n形式\n\n## 出力\n\n答え"
    assert split_sections(text) == {
        "statement": "配点\n\n本文", "constraints": "- $N$\n\n```\n# 入力\n```\n\n### 部分点\n\n30",
        "input_format": "形式", "output_format": "答え",
    }
    for text in ("", "見出しなし", "## 問題文\n\nだけ", "## 入力\n\na\n\n## 入力\n\nb"):
        assert split_sections(text) is None


def test_time_helpers():
    assert fmt_elapsed(65) == "01:05"
    assert fmt_elapsed(3725) == "1:02:05"
    dt = parse_jst_input("2026-04-10T13:00")
    assert (dt.hour, dt.minute) == (4, 0)  # JST 13:00 = UTC 04:00
    assert parse_jst_input("") is None


def test_colors_are_defined_only_as_variables():
    """直接書いた色はダークモードで変わらないので、style.css の先頭の変数だけで決める（色の付いた背景に置く白などは除く）。"""
    css = (Path(__file__).parents[1] / "app/static/style.css").read_text(encoding="utf-8")
    light, dark, rules = re.match(r"(.*?:root \{.*?\n\})(.*?:root\[data-theme=dark\] \{.*?\n\})(.*)", css, re.S).groups()
    defined = set(re.findall(r"(--[\w-]+):", light))
    assert set(re.findall(r"(--[\w-]+):", dark)) <= defined
    assert set(re.findall(r"var\((--[\w-]+)\)", rules)) <= defined
    assert set(re.findall(r"#[0-9a-fA-F]{3,8}\b", rules)) <= {"#fff", "#6941c6", "#2563eb"}  # 後の 2 つは白い文字を置く判定の背景
