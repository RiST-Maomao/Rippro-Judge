"""問題文の画像の扱い（形式の判定とファイル名の整理）。"""
from __future__ import annotations

from pathlib import PurePosixPath

# SVG はスクリプトを埋め込めるため受け付けない
_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


def detect_image_type(data: bytes) -> str | None:
    """ファイルの先頭のバイト列から画像形式を判定する。対応外なら None。"""
    for sig, content_type in _SIGNATURES:
        if data.startswith(sig):
            return content_type
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def sanitize_asset_name(filename: str) -> str:
    """パスを取り除き、空白を _ にしたファイル名（Markdown で参照しやすくする）。"""
    name = PurePosixPath(filename.replace("\\", "/")).name.strip()
    name = "_".join(name.split())
    if name.startswith("."):
        return ""
    return name[:200]
