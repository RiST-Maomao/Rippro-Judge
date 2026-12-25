"""問題のコピー（JSON）と、テストケースのダウンロード（zip）。

大きいテストケースがいくつもあってもサーバーのメモリが足りなくならないように、DB から 1 件ずつ読み込みながら送る。
"""
from __future__ import annotations

import json
import re
from base64 import b64encode
from collections.abc import Iterator
from zipfile import ZIP_DEFLATED, ZipFile

from sqlalchemy import select
from sqlalchemy.orm import undefer_group

from .db import SessionLocal
from .judge.worker import natural_key
from .models import ProblemAsset, Testcase

# 問題の JSON の先頭に付ける印。problem_form.js は、これで貼り付けた文字が問題かどうかを見分ける
FORMAT = "rippro-judge-problem"


def _stored(model: type[Testcase] | type[ProblemAsset], problem_id: int) -> Iterator:
    """問題のケースか画像を、名前の順に 1 件ずつ DB から読み込む。"""
    with SessionLocal() as db:
        rows = db.execute(select(model.id, model.name).where(model.problem_id == problem_id)).all()
        for row in sorted(rows, key=lambda row: natural_key(row.name)):
            # 送っている間に削除されたものは飛ばす
            if item := db.get(model, row.id, options=[undefer_group("data")]):
                yield item


def _content(data: bytes) -> str | dict[str, str]:
    """JSON に入れる、ケースの入力か出力。文字として読めなければ base64 にする。"""
    try:
        return data.decode()
    except UnicodeDecodeError:
        return {"base64": b64encode(data).decode()}


def problem_json(problem_id: int, values: dict) -> Iterator[str]:
    """問題をまるごと 1 つの JSON にする（values は設定・問題文・模範解答）。

    作成画面に貼り付けると、problem_form.js の fillProblem が各欄に入れる。
    """
    images = (
        {"name": image.name, "type": image.content_type, "base64": b64encode(image.data).decode()}
        for image in _stored(ProblemAsset, problem_id)
    )
    cases = (
        {
            "name": case.name, "is_sample": case.is_sample,
            "input": _content(case.input_data), "output": _content(case.output_data), "note": case.note,
        }
        for case in _stored(Testcase, problem_id)
    )
    yield json.dumps({"format": FORMAT, **values}, ensure_ascii=False, indent=1).removesuffix("\n}")
    for key, items in (("images", images), ("testcases", cases)):
        yield f',\n "{key}": ['
        for i, item in enumerate(items):
            yield ("," if i else "") + "\n  " + json.dumps(item, ensure_ascii=False)
        yield "\n ]"
    yield "\n}\n"


class _Chunks:
    """ZipFile の書き込み先。書かれたものをためておき、少しずつ取り出して送れるようにする。"""

    def __init__(self) -> None:
        self._data = bytearray()

    def write(self, data: bytes) -> int:
        self._data += data
        return len(data)

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        data = bytes(self._data)
        self._data.clear()
        return data


def testcases_zip(problem_id: int) -> Iterator[bytes]:
    """サンプルとテストケースを、in/<テスト名>.txt と out/<テスト名>.txt に分けた zip にする。

    そのまま作問画面の「まとめて追加」で読み込める。登録していない出力は入れない。
    """
    chunks = _Chunks()
    # 圧縮を強くしても数字の列は数 % しか小さくならず、何倍も時間がかかる
    with ZipFile(chunks, "w", ZIP_DEFLATED, compresslevel=1) as archive:
        for case in _stored(Testcase, problem_id):
            name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", case.file_name)  # ファイル名に使えない文字
            archive.writestr(f"in/{name}", case.input_data)
            if case.output_data:
                archive.writestr(f"out/{name}", case.output_data)
            yield chunks.take()
    yield chunks.take()  # zip の最後にある目次
