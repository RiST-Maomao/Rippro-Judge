"""提出コードのコンパイルと実行（Linux 専用）。

Render のようなマネージド環境では isolate / nsjail などの本格的なサンドボックスが
使えない（特権やcgroupが必要）ため、次の簡易的な対策で隔離する:

  - アプリ本体は root で動かし、提出コードは専用ユーザー（SANDBOX_USER）で実行する。
    → 別ユーザーからは /proc/<pid>/environ が読めないので DATABASE_URL 等を盗まれない。
  - 環境変数は空にして渡す。
  - rlimit で CPU 時間・メモリ・出力サイズ・プロセス数を制限する。
  - 壁時計時間の上限を超えたらプロセスグループごと SIGKILL する。
  - 実行後は SANDBOX_USER の全プロセスを kill する（バックグラウンドに残る子プロセス対策）。

ネットワークは遮断できない点に注意（README 参照）。
"""
from __future__ import annotations

import math
import os
import shutil
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .. import config

try:
    import pwd
    import resource
except ImportError:  # Windows ではジャッジは動かない（WSL / Docker を使う）
    pwd = None  # type: ignore[assignment]
    resource = None  # type: ignore[assignment]

MB = 1024 * 1024
SAFE_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": "/tmp"}
COMPILE_MESSAGE_LIMIT = 20000


@dataclass
class ProcessResult:
    exit_code: int | None
    signal: int | None
    cpu_sec: float
    wall_sec: float
    wall_timeout: bool


def _sandbox_ids() -> tuple[int, int] | None:
    if not config.SANDBOX_USER or pwd is None:
        return None
    if os.geteuid() != 0:
        raise RuntimeError("SANDBOX_USER を使うにはアプリを root で起動する必要があります")
    pw = pwd.getpwnam(config.SANDBOX_USER)
    return pw.pw_uid, pw.pw_gid


def _preexec(cpu_sec: int | None, as_bytes: int | None, fsize_bytes: int, ids):
    def fn():
        os.setsid()
        R = resource
        R.setrlimit(R.RLIMIT_CORE, (0, 0))
        R.setrlimit(R.RLIMIT_FSIZE, (fsize_bytes, fsize_bytes))
        if cpu_sec is not None:
            R.setrlimit(R.RLIMIT_CPU, (cpu_sec, cpu_sec + 1))
        if as_bytes is not None:
            R.setrlimit(R.RLIMIT_AS, (as_bytes, as_bytes))
            # 深い再帰に備えてスタックをメモリ上限まで広げる（可能な範囲で）
            try:
                R.setrlimit(R.RLIMIT_STACK, (as_bytes, as_bytes))
            except (ValueError, OSError):
                pass
        if ids is not None:
            uid, gid = ids
            os.setgroups([])
            os.setgid(gid)
            os.setuid(uid)
            R.setrlimit(R.RLIMIT_NPROC, (64, 64))

    return fn


def _kill_sandbox_processes(ids) -> None:
    """SANDBOX_USER として kill(-1) し、そのユーザーの残存プロセスを全て止める。"""
    if ids is None:
        return
    pid = os.fork()
    if pid == 0:  # 子プロセス: syscall のみ行って即終了する
        try:
            os.setgroups([])
            os.setgid(ids[1])
            os.setuid(ids[0])
            os.kill(-1, signal.SIGKILL)
        finally:
            os._exit(0)
    os.waitpid(pid, 0)


def run_limited(
    cmd: list[str] | tuple[str, ...],
    cwd: Path,
    stdin,
    stdout,
    stderr,
    cpu_limit_sec: float | None,
    wall_limit_sec: float,
    memory_mb: int | None,
) -> ProcessResult:
    if resource is None:
        raise RuntimeError("ジャッジは Linux 上でのみ動作します（WSL か Docker を使ってください）")
    ids = _sandbox_ids()
    preexec = _preexec(
        cpu_sec=math.ceil(cpu_limit_sec) + 1 if cpu_limit_sec is not None else None,
        as_bytes=memory_mb * MB if memory_mb is not None else None,
        fsize_bytes=config.MAX_OUTPUT_MB * MB,
        ids=ids,
    )
    start = time.monotonic()
    proc = subprocess.Popen(
        list(cmd),
        cwd=str(cwd),
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        env=SAFE_ENV,
        preexec_fn=preexec,
        close_fds=True,
    )
    wall_timeout = False
    while True:
        pid, status, usage = os.wait4(proc.pid, os.WNOHANG)
        if pid != 0:
            break
        if time.monotonic() - start > wall_limit_sec:
            wall_timeout = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            pid, status, usage = os.wait4(proc.pid, 0)
            break
        time.sleep(0.005)
    wall = time.monotonic() - start
    proc.returncode = os.waitstatus_to_exitcode(status)  # Popen に二重 wait させない
    _kill_sandbox_processes(ids)
    return ProcessResult(
        exit_code=os.WEXITSTATUS(status) if os.WIFEXITED(status) else None,
        signal=os.WTERMSIG(status) if os.WIFSIGNALED(status) else None,
        cpu_sec=usage.ru_utime + usage.ru_stime,
        wall_sec=wall,
        wall_timeout=wall_timeout,
    )


class Workspace:
    """1 提出ぶんの作業ディレクトリ。

    build/ … ソースと実行ファイル（SANDBOX_USER が書き込める）
    io/    … 入出力ファイル（親プロセスだけが触る。提出コードからは読めない）
    """

    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="judge-"))
        self.build = self.root / "build"
        self.io = self.root / "io"
        self.build.mkdir()
        self.io.mkdir(mode=0o700)
        os.chmod(self.root, 0o711)
        ids = _sandbox_ids()
        if ids is not None:
            os.chown(self.build, ids[0], ids[1])
        os.chmod(self.build, 0o700)

    def write_source(self, name: str, source: str) -> None:
        path = self.build / name
        path.write_text(source, encoding="utf-8")
        ids = _sandbox_ids()
        if ids is not None:
            os.chown(path, ids[0], ids[1])

    def cleanup(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def __enter__(self) -> Workspace:
        return self

    def __exit__(self, *exc) -> None:
        self.cleanup()


def compile_in(ws: Workspace, compile_cmd) -> tuple[bool, str]:
    """コンパイルして (成功したか, コンパイラのメッセージ) を返す。"""
    log_path = ws.io / "compile.log"
    with open(log_path, "wb") as log:
        res = run_limited(
            compile_cmd,
            cwd=ws.build,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            cpu_limit_sec=config.COMPILE_TIMEOUT_SEC,
            wall_limit_sec=config.COMPILE_TIMEOUT_SEC * 3,
            memory_mb=None,
        )
    message = log_path.read_bytes().decode("utf-8", errors="replace")
    message = message.replace(str(ws.build) + "/", "")
    if len(message) > COMPILE_MESSAGE_LIMIT:
        message = message[:COMPILE_MESSAGE_LIMIT] + "\n...(省略)"
    if res.wall_timeout or (res.cpu_sec > config.COMPILE_TIMEOUT_SEC):
        return False, message + "\nコンパイルが時間内に終わりませんでした。"
    return res.exit_code == 0, message


@dataclass
class ExecResult:
    status: str  # "OK" / "TLE" / "RE"
    time_ms: int
    output: bytes


def execute(ws: Workspace, run_cmd, input_data: bytes, time_limit_ms: int, memory_mb: int) -> ExecResult:
    in_path = ws.io / "input.txt"
    out_path = ws.io / "output.txt"
    in_path.write_bytes(input_data)
    tl = time_limit_ms / 1000
    with open(in_path, "rb") as fin, open(out_path, "wb") as fout:
        res = run_limited(
            run_cmd,
            cwd=ws.build,
            stdin=fin,
            stdout=fout,
            stderr=subprocess.DEVNULL,
            cpu_limit_sec=tl,
            wall_limit_sec=tl * config.WALL_TIME_FACTOR + 1,
            memory_mb=memory_mb,
        )
    time_ms = int(res.cpu_sec * 1000)
    if res.wall_timeout or res.cpu_sec > tl or res.signal == signal.SIGXCPU:
        status = "TLE"
    elif res.signal is not None or res.exit_code != 0:
        status = "RE"
    else:
        status = "OK"
    return ExecResult(status=status, time_ms=time_ms, output=out_path.read_bytes())
