"""提出言語の定義。言語を増やすときはここに追加する。"""
from __future__ import annotations

from dataclasses import dataclass

from .. import config


@dataclass(frozen=True)
class Language:
    key: str
    label: str
    source_name: str
    compile_cmd: tuple[str, ...]  # 空ならコンパイルなし
    run_cmd: tuple[str, ...]


def _cpp() -> Language:
    include = ("-I", config.PCH_INCLUDE_DIR) if config.PCH_INCLUDE_DIR else ()
    return Language(
        key="cpp",
        label=config.CPP_LABEL,
        source_name="main.cpp",
        compile_cmd=(config.CXX, *config.CXX_FLAGS, *include, "-o", "main", "main.cpp"),
        run_cmd=("./main",),
    )


LANGUAGES: dict[str, Language] = {lang.key: lang for lang in (_cpp(),)}
DEFAULT_LANGUAGE = "cpp"
