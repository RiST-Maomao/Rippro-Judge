import io
import zipfile

from app.judge.checker import outputs_match
from app.statement import render_statement
from app.testcase_upload import classify, collect
from app.timeutil import fmt_elapsed, parse_jst_input


def test_outputs_match_ignores_trailing_whitespace():
    assert outputs_match(b"1 2\n3\n", b"1 2\n3")
    assert outputs_match(b"1 2  \r\n3\r\n\r\n", b"1 2\n3\n")
    assert not outputs_match(b"1 2\n3\n", b"1  2\n3\n")
    assert not outputs_match(b"12\n", b"1\n2\n")


def test_classify():
    assert classify("input1.txt") == ("in", "1")
    assert classify("output_12.txt") == ("out", "12")
    assert classify("sample.in") == ("in", "sample")
    assert classify("x/sample.ans") == ("out", "sample")
    assert classify("in/01.txt") == ("in", "01")
    assert classify("out/01.txt") == ("out", "01")
    assert classify("readme.md") is None


def test_collect_with_zip_and_missing_pair():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("in/a.txt", "1\n")
        zf.writestr("out/a.txt", "2\n")
        zf.writestr("in/b.txt", "3\n")
    pairs, warnings = collect([("cases.zip", buf.getvalue()), ("input1.txt", b"x"), ("output1.txt", b"y")])
    assert pairs == {"a": (b"1\n", b"2\n"), "1": (b"x", b"y")}
    assert any("b" in w for w in warnings)


def test_statement_keeps_math():
    html = str(render_statement("$a_i$ と $b_i$ の和\n\n**太字** <script>"))
    assert "$a_i$" in html and "$b_i$" in html
    assert "<strong>太字</strong>" in html
    assert "<script>" not in html


def test_time_helpers():
    assert fmt_elapsed(65) == "01:05"
    assert fmt_elapsed(3725) == "1:02:05"
    dt = parse_jst_input("2026-04-10T13:00")
    assert (dt.hour, dt.minute) == (4, 0)  # JST 13:00 = UTC 04:00
    assert parse_jst_input("") is None
