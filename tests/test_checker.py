"""出力の比較（ジャッジを動かさずに確かめられる部分）。"""
import tracemalloc
from functools import partial

from app.judge.checker import floats_match, outputs_match


def test_exact_ignores_trailing_spaces_and_blank_lines():
    assert outputs_match(b"1 2 \n3\n\n", b"1 2\n3")
    assert not outputs_match(b"1  2\n", b"1 2\n")
    # 行が足りない・多い・途中に空行があるのは不正解
    assert not outputs_match(b"1\n", b"1\n2\n") and not outputs_match(b"1\n2\n", b"1\n") and not outputs_match(b"\n1\n", b"1\n")


def test_compares_without_building_lists():
    """出力は 64 MB まであり得るので、行や値を全部リストにはしない（サーバーのメモリが足りなくなる）。"""
    actual, expected = b"1\n" * 200_000, b"1\n" * 200_000 + b"\n"  # リストにすると、それぞれ 1.6 MB になる
    for match in (outputs_match, partial(floats_match, tolerance=1e-6)):
        tracemalloc.start()
        try:
            assert match(actual, expected)
            assert tracemalloc.get_traced_memory()[1] < 1_500_000
        finally:
            tracemalloc.stop()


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
