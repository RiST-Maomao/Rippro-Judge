"""アップロードされたテストケースファイルを入力・出力の組に分ける。

対応する名前の付け方（zip の中でも可）:
  input1.txt  / output1.txt    → ケース名 "1"
  sample.in   / sample.out (.ans)
  in/01.txt   / out/01.txt     （AtCoder 形式のディレクトリ）
"""
from __future__ import annotations

import io
import re
import zipfile
from pathlib import PurePosixPath

MAX_TOTAL_BYTES = 200 * 1024 * 1024

_INPUT_RE = re.compile(r"input[_-]?(.+)\.txt", re.I)
_OUTPUT_RE = re.compile(r"output[_-]?(.+)\.txt", re.I)


def classify(path: str) -> tuple[str, str] | None:
    """('in' | 'out', ケース名) を返す。判別できなければ None。"""
    p = PurePosixPath(path.replace("\\", "/"))
    base = p.name
    if m := _INPUT_RE.fullmatch(base):
        return "in", m.group(1)
    if m := _OUTPUT_RE.fullmatch(base):
        return "out", m.group(1)
    suffix = p.suffix.lower()
    if suffix == ".in":
        return "in", p.stem
    if suffix in (".out", ".ans"):
        return "out", p.stem
    parent = p.parent.name.lower()
    if parent in ("in", "input", "inputs"):
        return "in", p.stem
    if parent in ("out", "output", "outputs"):
        return "out", p.stem
    return None


def collect(
    files: list[tuple[str, bytes]], *, output_optional: bool = False,
) -> tuple[dict[str, tuple[bytes, bytes]], list[str]]:
    """(ファイル名, 中身) のリストから {ケース名: (入力, 出力)} と警告メッセージを作る。

    output_optional なら、出力ファイルの無いケースも空の出力で登録する（インタラクティブ問題用）。
    """
    entries: list[tuple[str, bytes]] = []
    for filename, data in files:
        if filename.lower().endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                total = 0
                for info in zf.infolist():
                    if info.is_dir() or "__MACOSX" in info.filename:
                        continue
                    total += info.file_size
                    if total > MAX_TOTAL_BYTES:
                        raise ValueError("zip の展開後サイズが大きすぎます")
                    entries.append((info.filename, zf.read(info)))
        else:
            entries.append((filename, data))

    inputs: dict[str, bytes] = {}
    outputs: dict[str, bytes] = {}
    warnings: list[str] = []
    for name, data in entries:
        kind = classify(name)
        if kind is None:
            warnings.append(f"入力か出力か判別できないため無視しました: {name}")
            continue
        (inputs if kind[0] == "in" else outputs)[kind[1]] = data

    pairs: dict[str, tuple[bytes, bytes]] = {}
    for key in sorted(set(inputs) | set(outputs)):
        if key in inputs and (key in outputs or output_optional):
            pairs[key] = (inputs[key], outputs.get(key, b""))
        else:
            missing = "出力" if key in inputs else "入力"
            warnings.append(f"ケース {key} の{missing}ファイルがありません")
    return pairs, warnings
