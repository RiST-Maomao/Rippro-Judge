"""インタラクティブ問題の判定。

作問者の判定プログラム（インタラクタ）と提出プログラムを同時に動かし、標準入出力を互いにつなぐ:

    提出プログラムの標準出力     → 判定プログラムの標準入力
    判定プログラムの標準出力     → 提出プログラムの標準入力

判定プログラムは testlib の interactor と同じ形式で、`interactor 入力 出力 登録した出力` と実行する。
終了コード 0 なら AC、1・2 なら WA。提出プログラムが先に時間切れや異常終了になったら、TLE や RE にする。

どちらが先に終わるかは問題や提出によって違う。パイプの両端をこのプログラムでも開いておき、
相手が先に終わっただけで、もう片方が SIGPIPE で落ちて判定が変わることの無いようにしている。
"""
from __future__ import annotations

import contextlib
import os
import select
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .. import config
from .checker import CHECKER_TIME_LIMIT_SEC, CheckerError
from .sandbox import ExecResult, ProcessResult, run_limited, run_program, sandbox_dir, wall_limit_sec

DIALOG_LIMIT = 16 * 1024  # 記録するやりとりの大きさの上限
# 提出プログラムが大量に出力しても、読み取る判定プログラムがサーバーのメモリを使い切らないようにする
INTERACTOR_MEMORY_MB = 256
FLOOD_BYTES = 1024 * 1024  # 返事を待たずにこれだけ出力し続ける提出は、際限なく出力しているとみなす


class Dialog:
    """やりとりの記録。「>」は提出プログラムが出力した行、「<」は受け取った行。"""

    def __init__(self) -> None:
        self._parts: list[tuple[str, bytes]] = []
        self._size = 0

    def add(self, mark: str, data: bytes) -> None:
        if self._size < DIALOG_LIMIT:
            self._parts.append((mark, data[: DIALOG_LIMIT - self._size]))
        self._size += len(data)

    def text(self) -> str:
        blocks: list[tuple[str, bytes]] = []
        for mark, data in self._parts:  # 1 行が何回かに分けて届いても、1 行として見せる
            if blocks and blocks[-1][0] == mark:
                blocks[-1] = (mark, blocks[-1][1] + data)
            else:
                blocks.append((mark, data))
        lines = [f"{m} {line}" for m, data in blocks for line in data.decode("utf-8", "replace").splitlines()]
        return "\n".join(lines + ["...(省略)"] * (self._size > DIALOG_LIMIT))


def _new_pipe() -> tuple[int, int]:
    r, w = os.pipe()
    with contextlib.suppress(OSError):
        os.fchmod(r, 0o666)  # 別のユーザーで動く提出プログラムも、/dev/stdin や /dev/stdout として開き直せるようにする
    return r, w


def _pipe(mark: str, dialog: Dialog | None):
    """パイプの (書く側, 読む側)。dialog があれば、流れる内容を記録する。"""
    r, w = _new_pipe()
    if dialog is None:
        return open(w, "wb", 0), open(r, "rb", 0)
    r2, w2 = _new_pipe()

    def relay() -> None:
        with open(r, "rb", 0) as src, open(w2, "wb", 0) as dst:
            try:
                while data := src.read(65536):
                    dialog.add(mark, data)
                    dst.write(data)
            except BrokenPipeError:  # 受け取る側がもう終了している
                pass

    threading.Thread(target=relay, daemon=True).start()
    return open(w, "wb", 0), open(r2, "rb", 0)


def _discard(pipe, finished) -> None:
    """相手が先に終わったパイプを、書く側が終わるまで読み捨てる。"""
    poll = select.poll()
    poll.register(pipe, select.POLLIN)
    while not finished():
        if poll.poll(50) and not pipe.read(65536):
            return


def _floods(pipe) -> bool:
    """提出プログラムが、返事を待たずに大量に出力し続けているか。"""
    poll = select.poll()
    poll.register(pipe, select.POLLIN)
    size = 0
    while size < FLOOD_BYTES and poll.poll(1000):
        if not (data := pipe.read(65536)):  # 提出プログラムが終わった
            return False
        size += len(data)
    return size >= FLOOD_BYTES


def interact(
    ws, lang, binary: Path, input_data: bytes, answer: bytes, time_limit_ms: int, memory_mb: int,
    *, record=False, stop=None,
) -> ExecResult:
    """提出プログラムと判定プログラムを対話させて判定する（引数は checker.Judge.run を参照）。"""
    dialog = Dialog() if record else None
    prog_out, judge_in = _pipe(">", dialog)
    judge_out, prog_in = _pipe("<", dialog)
    decided, give_up, prog_done = threading.Event(), threading.Event(), threading.Event()
    work, io = ws.root / "interactor", ws.root / "interactor_io"
    interrupted = flooded = False

    def stop_program() -> bool:
        nonlocal interrupted
        if decided.is_set():
            return True
        interrupted = stop is not None and stop()
        return interrupted

    def run_interactor() -> ProcessResult:
        nonlocal flooded
        accepted = False
        try:
            with open(io / "message.txt", "wb") as message:
                res = run_limited(
                    ("./interactor", "input.txt", "output.txt", "answer.txt"),
                    cwd=work,
                    result_dir=io,
                    stdin=judge_in,
                    stdout=judge_out,
                    stderr=message,
                    cpu_limit_sec=CHECKER_TIME_LIMIT_SEC,
                    wall_limit_sec=wall_limit_sec(time_limit_ms) + CHECKER_TIME_LIMIT_SEC * 3,
                    memory_mb=INTERACTOR_MEMORY_MB,
                    user=config.INTERACTOR_USER,
                    stop=give_up.is_set,
                )
            accepted = res.exit_code == 0
            # 際限ない出力を読み続けて、メモリや時間を使い切った（testlib は読んだ文字を全て覚えておく）
            flooded = res.signal is not None and not give_up.is_set() and _floods(judge_in)
            return res
        finally:
            if not accepted:  # 正解ではないと決まった。提出プログラムの終わりは待たない
                decided.set()
            judge_out.close()  # 提出プログラムに入力の終わりを伝える
            if accepted:
                _discard(judge_in, prog_done.is_set)

    try:
        sandbox_dir(work, config.INTERACTOR_USER)
        io.mkdir(mode=0o700)
        for name, data in (("input.txt", input_data), ("answer.txt", answer)):
            (work / name).write_bytes(data)
            os.chmod(work / name, 0o644)
        shutil.copyfile(binary, work / "interactor")
        os.chmod(work / "interactor", 0o755)

        with ThreadPoolExecutor(max_workers=1) as pool:
            judging = pool.submit(run_interactor)
            finished = False  # 提出プログラムが最後まで動いたか、判定が決まって止めた
            try:
                res = run_program(
                    ws, lang, prog_in, prog_out, time_limit_ms, memory_mb,
                    close_after_start=(prog_out,), stop=stop_program,
                )
                finished = res.status == "OK" or (res.status == "STOPPED" and not interrupted)
            finally:
                if not finished:  # 時間切れや異常終了など。判定プログラムの終わりは待たない
                    give_up.set()
                prog_done.set()
                prog_out.close()
            _discard(prog_in, judging.done)
            verdict = judging.result()
        message = (io / "message.txt").read_bytes()[:2000].decode("utf-8", errors="replace").strip()
        if flooded:
            message = "出力が多すぎます"
    finally:
        for f in (prog_in, prog_out, judge_in, judge_out):
            f.close()
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(io, ignore_errors=True)

    res.message = message
    if dialog is not None:
        res.dialog = "\n".join(filter(None, [dialog.text(), message and f"判定: {message}"]))
    if not finished:
        return res
    if verdict.exit_code not in (0, 1, 2) and not flooded:
        raise CheckerError(
            f"判定プログラムが異常終了しました（終了コード {verdict.exit_code}, シグナル {verdict.signal}）。\n{message}"
        )
    res.status = "AC" if verdict.exit_code == 0 else "WA"
    return res
