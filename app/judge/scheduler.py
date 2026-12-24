"""CPU を使う処理（ジャッジ・コードテスト・構文チェック）を 1 つずつ実行するためのロック。

Render 無料プランは CPU が 0.1 個分しかないため同時に実行せず順番に処理する。
提出のジャッジ（high）を、コードテストや構文チェック（low）より優先する。
結果が決まった提出の残りのケース（idle）は、ほかに待っている処理が無いときだけ実行する。
"""
from __future__ import annotations

import threading
from contextlib import contextmanager


class PriorityLock:
    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._busy = False
        self._high_waiting = 0
        self._low_waiting = 0

    @contextmanager
    def high(self):
        with self._cond:
            self._high_waiting += 1
            while self._busy:
                self._cond.wait()
            self._high_waiting -= 1
            self._busy = True
        try:
            yield
        finally:
            self._release()

    @contextmanager
    def low(self, timeout: float):
        """取れたら True、timeout 秒待っても取れなければ False を yield する。"""
        def is_free() -> bool:
            return not self._busy and self._high_waiting == 0

        with self._cond:
            if timeout > 0 and not is_free():
                self._low_waiting += 1
                self._cond.wait_for(is_free, timeout)
                self._low_waiting -= 1
            acquired = is_free()
            if acquired:
                self._busy = True
        try:
            yield acquired
        finally:
            if acquired:
                self._release()

    @contextmanager
    def idle(self):
        """ほかに待っている処理が無くなるまで待ってから取る。

        「ほかの処理が待ち始めたか」を返す関数を yield する。True になったら、中断して譲ること。
        """
        with self._cond:
            while self._busy or self._high_waiting or self._low_waiting:
                self._cond.wait()
            self._busy = True
        try:
            yield lambda: self._high_waiting + self._low_waiting > 0
        finally:
            self._release()

    def _release(self) -> None:
        with self._cond:
            self._busy = False
            self._cond.notify_all()


cpu_lock = PriorityLock()
