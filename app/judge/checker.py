"""出力の判定。

- exact   … 完全一致（行末の空白と末尾の空行の違いは無視）
- float   … 空白区切りで値を比べ、数値は絶対誤差か相対誤差が許容値以下なら一致とみなす
- special … 作問者が書いた判定プログラム（testlib の checker と同じ形式）で判定する
            `checker 入力 提出者の出力 登録した出力` を実行し、終了コード 0 なら AC、1/2 なら WA。
            出力は登録しなくてもよい（そのときは、空のファイルを渡す）。
- interactive … 提出プログラムと対話しながら判定するプログラムを作問者が書く（interactive.py）
"""
from __future__ import annotations

import hashlib
import io
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path

from .. import config

EXACT, FLOAT, SPECIAL, INTERACTIVE = "exact", "float", "special", "interactive"
JUDGE_MODES = {
    EXACT: "完全一致",
    FLOAT: "誤差許容（小数）",
    SPECIAL: "特別ジャッジ（判定プログラム）",
    INTERACTIVE: "インタラクティブ（対話する判定プログラム）",
}

CHECKER_TIME_LIMIT_SEC = 10
CHECKER_MEMORY_MB = 1024
CHECKER_COMPILE_TIMEOUT_SEC = 120  # testlib.h は重いので長めに取る


@dataclass(frozen=True)
class JudgeSpec:
    mode: str = EXACT
    tolerance: float = 1e-6
    checker_source: str = ""  # 判定プログラム（special / interactive）

    @classmethod
    def of(cls, problem) -> JudgeSpec:
        source = problem.interactor_source if problem.judge_mode == INTERACTIVE else problem.checker_source
        return cls(problem.judge_mode or EXACT, problem.float_tolerance or 0.0, source or "")

    @property
    def uses_program(self) -> bool:
        return self.mode in (SPECIAL, INTERACTIVE)


class CheckerError(Exception):
    """判定プログラムのコンパイル失敗や異常終了（作問者側の問題なので IE にする）。"""


# 提出の出力は MAX_OUTPUT_MB まで大きくなる。全部の行や値をリストにすると、その 10 倍以上のメモリを使って
# サーバーごと落ちることがあるので、どちらの比べ方でも先頭から 1 つずつ取り出す。

# ---------- 完全一致 ----------

def _lines(data: bytes) -> Iterator[str]:
    """行末の空白を除いた行（改行は LF・CRLF・CR のどれでもよい）。"""
    return (line.rstrip() for line in io.TextIOWrapper(io.BytesIO(data), encoding="utf-8", errors="replace"))


def outputs_match(actual: bytes, expected: bytes) -> bool:
    # 短いほうの足りない行は空とみなすので、末尾の空行の違いは無視される
    return all(a == e for a, e in zip_longest(_lines(actual), _lines(expected), fillvalue=""))


# ---------- 誤差許容 ----------

_NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")


def _tokens(data: bytes) -> Iterator[str]:
    return (m[0] for m in re.finditer(r"\S+", data.decode("utf-8", errors="replace")))


def floats_match(actual: bytes, expected: bytes, tolerance: float) -> bool:
    """空白区切りのトークンを順に比べる。両方が数値なら |a-b| <= tol または |a-b| <= tol*|b| で一致。"""
    for a, e in zip_longest(_tokens(actual), _tokens(expected), fillvalue=""):  # 個数が違えば、空と比べて不一致になる
        if a == e:
            continue
        if not (_NUMBER.fullmatch(a) and _NUMBER.fullmatch(e)):
            return False
        x, y = float(a), float(e)
        if not (math.isfinite(x) and math.isfinite(y)):
            return False
        diff = abs(x - y)
        if diff > tolerance and diff > tolerance * abs(y):
            return False
    return True


# ---------- 特別ジャッジ ----------

_cache_lock = threading.Lock()
_cache_dir: Path | None = None


def _checker_cache_dir() -> Path:
    global _cache_dir
    if _cache_dir is None:
        _cache_dir = Path(tempfile.mkdtemp(prefix="rippro-checkers-"))  # root だけが書ける
        os.chmod(_cache_dir, 0o700)
    return _cache_dir


def checker_compile_cmd() -> tuple[str, ...]:
    include = []
    for d in (config.TESTLIB_DIR, config.PCH_INCLUDE_DIR):
        if d:
            include += ["-I", d]
    return (config.CXX, *config.CXX_FLAGS, *include, "-o", "checker", "checker.cpp")


def compile_checker(source: str) -> Path:
    """判定プログラムをコンパイルして実行ファイルのパスを返す（ソースが同じなら使い回す）。"""
    from .sandbox import Workspace, compile_in  # 循環 import を避ける

    if not source.strip():
        raise CheckerError("判定プログラムが登録されていません。")
    digest = hashlib.sha256(source.encode()).hexdigest()
    with _cache_lock:
        binary = _checker_cache_dir() / digest
        if binary.exists():
            return binary
        with Workspace() as ws:
            ws.write_source("checker.cpp", source)
            ok, message = compile_in(ws, checker_compile_cmd(), timeout_sec=CHECKER_COMPILE_TIMEOUT_SEC)
            if not ok:
                raise CheckerError("判定プログラムのコンパイルに失敗しました。\n" + message)
            shutil.copyfile(ws.build / "checker", binary)
        os.chmod(binary, 0o700)
        return binary


def run_checker(ws, binary: Path, input_data: bytes, output: bytes, answer: bytes) -> tuple[bool, str]:
    """判定プログラムを実行して (AC か, 判定プログラムのメッセージ) を返す。"""
    from .sandbox import run_limited, sandbox_dir

    check_dir = sandbox_dir(ws.root / "check")
    try:
        # testlib は登録した出力（3 つ目のファイル）も必ず開くので、無くても空のファイルを置く
        files = {"input.txt": input_data, "output.txt": output, "answer.txt": answer}
        for name, data in files.items():
            (check_dir / name).write_bytes(data)
            os.chmod(check_dir / name, 0o644)
        shutil.copyfile(binary, check_dir / "checker")
        os.chmod(check_dir / "checker", 0o755)
        msg_path = ws.io / "checker.txt"
        with open(msg_path, "wb") as msg:
            res = run_limited(
                ("./checker", *files),
                cwd=check_dir,
                result_dir=ws.io,
                stdin=subprocess.DEVNULL,
                stdout=msg,
                stderr=subprocess.STDOUT,
                cpu_limit_sec=CHECKER_TIME_LIMIT_SEC,
                wall_limit_sec=CHECKER_TIME_LIMIT_SEC * 3,
                memory_mb=CHECKER_MEMORY_MB,
            )
        message = msg_path.read_bytes()[:2000].decode("utf-8", errors="replace").strip()
    finally:
        shutil.rmtree(check_dir, ignore_errors=True)
    if res.wall_timeout or res.cpu_sec > CHECKER_TIME_LIMIT_SEC:
        raise CheckerError("判定プログラムが時間内に終わりませんでした。")
    if res.signal is None and res.exit_code == 0:
        return True, message
    if res.signal is None and res.exit_code in (1, 2):  # testlib の WA / PE
        return False, message
    raise CheckerError(f"判定プログラムが異常終了しました（終了コード {res.exit_code}, シグナル {res.signal}）。\n{message}")


def rejected_samples(source: str, samples: Iterable[tuple[str, bytes, bytes]]) -> list[tuple[str, str]]:
    """サンプル (名前, 入力, 出力) のうち、出力が判定プログラムで不正解になるものの (名前, メッセージ) を返す。

    サンプルの出力は正解のはずなので、不正解になるなら出力か判定プログラムのどちらかが間違っている。
    """
    from .sandbox import Workspace

    binary = compile_checker(source)
    rejected = []
    with Workspace() as ws:
        for name, input_data, output in samples:
            try:
                ok, message = run_checker(ws, binary, input_data, output, output)
            except CheckerError as e:
                raise CheckerError(f"サンプル {name} を判定できませんでした。{e}") from e
            if not ok:
                rejected.append((name, message))
    return rejected


class Judge:
    """1 回のジャッジ（またはコードテスト）の間、判定方法を保持する。"""

    def __init__(self, spec: JudgeSpec) -> None:
        self.spec = spec
        self._binary: Path | None = None
        if spec.uses_program:
            self._binary = compile_checker(spec.checker_source)

    def run(
        self, ws, lang, input_data: bytes, expected: bytes, time_limit_ms: int, memory_mb: int,
        *, record=False, stop=None,
    ):
        """プログラムを 1 ケース実行して判定する。status が AC / WA / TLE / MLE / RE の ExecResult を返す。

        record なら、インタラクティブ問題のやりとりを記録する。stop が True を返したら中断し、STOPPED を返す。
        """
        from .interactive import interact
        from .sandbox import execute

        if self.spec.mode == INTERACTIVE:
            return interact(
                ws, lang, self._binary, input_data, expected, time_limit_ms, memory_mb, record=record, stop=stop,
            )
        res = execute(ws, lang, input_data, time_limit_ms, memory_mb, stop=stop)
        if res.status == "OK":
            ok, res.message = self.accepts(ws, input_data, res.output, expected)
            res.status = "AC" if ok else "WA"
        return res

    def accepts(self, ws, input_data: bytes, output: bytes, expected: bytes) -> tuple[bool, str]:
        """(AC か, 判定プログラムのメッセージ) を返す。特別ジャッジ以外では、メッセージは空。"""
        if self.spec.mode == SPECIAL:
            return run_checker(ws, self._binary, input_data, output, expected)
        if self.spec.mode == FLOAT:
            return floats_match(output, expected, self.spec.tolerance), ""
        return outputs_match(output, expected), ""
