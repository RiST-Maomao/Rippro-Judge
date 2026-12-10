"""出力の比較。行末の空白と末尾の空行の違いは無視する。"""
from __future__ import annotations


def _normalize(data: bytes) -> list[str]:
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    while lines and lines[-1] == "":
        lines.pop()
    return lines


def outputs_match(actual: bytes, expected: bytes) -> bool:
    return _normalize(actual) == _normalize(expected)
