"""出力の比較（ジャッジを動かさずに確かめられる部分）。"""
from app.judge.checker import floats_match, outputs_match


def test_exact_ignores_trailing_spaces_and_blank_lines():
    assert outputs_match(b"1 2 \n3\n\n", b"1 2\n3")
    assert not outputs_match(b"1  2\n", b"1 2\n")


def test_float_absolute_and_relative_error():
    assert floats_match(b"0.3333333\n", b"0.333333333333\n", 1e-6)
    assert not floats_match(b"0.3333\n", b"0.333333333333\n", 1e-6)
    # 大きい値は相対誤差で見る
    assert floats_match(b"1000000000.5\n", b"1000000000.0\n", 1e-6)
    # 区切り方の違い（空白・改行）は気にしない、個数は一致が必要
    assert floats_match(b"1.0 2.0\n", b"1\n2\n", 1e-6)
    assert not floats_match(b"1.0\n", b"1 2\n", 1e-6)


def test_float_compares_words_exactly():
    assert floats_match(b"Yes 0.5000001\n", b"Yes 0.5\n", 1e-6)
    assert not floats_match(b"yes 0.5\n", b"Yes 0.5\n", 1e-6)
    assert not floats_match(b"nan\n", b"0.5\n", 1e-6)
    assert not floats_match(b"inf\n", b"1e300\n", 1e-6)
