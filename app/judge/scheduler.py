"""CPU を使う処理（ジャッジ・コードテスト・構文チェック）を 1 つずつ実行するためのロック。

Render 無料プランは CPU が 0.1 個分しかないため同時に実行せず順番に処理する。
提出のジャッジ（high）を、コードテストや構文チェック（low）より優先する。
"""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager


class PriorityLock:
    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._busy = False
        self._high_waiting = 0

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
        deadline = time.monotonic() + timeout
        acquired = False
        with self._cond:
            while self._busy or self._high_waiting:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(remaining)
            else:
                self._busy = True
                acquired = True
        try:
            yield acquired
        finally:
            if acquired:
                self._release()

    def _release(self) -> None:
        with self._cond:
            self._busy = False
            self._cond.notify_all()


cpu_lock = PriorityLock()
