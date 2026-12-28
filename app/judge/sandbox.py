"""提出コードのコンパイルと実行（Linux 専用）。

Render のようなマネージド環境では isolate / nsjail などの本格的なサンドボックスが
使えない（特権やcgroupが必要）ため、次の簡易的な対策で隔離する:

  - アプリ本体は root で動かし、提出コードは専用ユーザー（SANDBOX_USER）で実行する。
    → 別ユーザーからは /proc/<pid>/environ が読めないので DATABASE_URL 等を盗まれない。
  - 環境変数は空にして渡す。
  - rlimit で CPU 時間・メモリ・出力サイズ・プロセス数を制限する（launcher.c が設定・計測する）。
  - 壁時計時間の上限を超えたらプロセスグループごと SIGKILL する。
  - 実行後は SANDBOX_USER の全プロセスを kill する（バックグラウンドに残る子プロセス対策）。

ネットワークは遮断できない点に注意（README 参照）。
"""
from __future__ import annotations

import contextlib
import math
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .. import config

try:
    import pwd
except ImportError:  # Windows ではジャッジは動かない（WSL / Docker を使う）
    pwd = None  # type: ignore[assignment]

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
    max_rss_kb: int
    stopped: bool = False  # stop の指示で途中で止めた


def _sandbox_ids(user: str | None = None) -> tuple[int, int] | None:
    """実行に使うユーザーの (uid, gid)。user を省くと SANDBOX_USER。切り替えない環境（ローカル開発）では None。"""
    if not config.SANDBOX_USER or pwd is None:
        return None
    if os.geteuid() != 0:
        raise RuntimeError("SANDBOX_USER を使うにはアプリを root で起動する必要があります")
    pw = pwd.getpwnam(user or config.SANDBOX_USER)
    return pw.pw_uid, pw.pw_gid


_launcher_lock = threading.Lock()
_launcher_path: str | None = None


def launcher_path() -> str:
    """launcher.c を（プロセスごとに 1 回）コンパイルしてパスを返す。

    提出コードのユーザーが書き換えられないよう、root だけが書ける一時ディレクトリに置く。
    """
    global _launcher_path
    with _launcher_lock:
        if _launcher_path is None:
            out_dir = Path(tempfile.mkdtemp(prefix="judge-launcher-"))  # 0700
            out = out_dir / "launcher"
            cc = shutil.which("gcc") or config.CXX
            src = Path(__file__).with_name("launcher.c")
            subprocess.run(
                [cc, "-x", "c", "-O2", "-o", str(out), str(src)],
                check=True, capture_output=True, timeout=120,
            )
            os.chmod(out_dir, 0o711)
            os.chmod(out, 0o755)
            _launcher_path = str(out)
        return _launcher_path


def _kill_sandbox_processes(ids) -> None:
    """実行に使ったユーザーとして kill(-1) し、そのユーザーの残存プロセスを全て止める。"""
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
    _reap(ids[0])


def _reap(uid: int) -> None:
    """止めたプロセスのうち、親がいなくなってこのアプリの子になったものを片付ける（コンテナではアプリが PID 1 になる）。

    片付けないと、終わったプロセスが数に残ったままになり、上限に達して、ほかの人の提出も動かなくなる。
    """
    deadline = time.monotonic() + 1
    for name in filter(str.isdigit, os.listdir("/proc")):
        with contextlib.suppress(OSError):  # もう無いプロセスや、このアプリの子ではないプロセス
            if os.stat(f"/proc/{name}").st_uid == uid:
                while not os.waitpid(int(name), os.WNOHANG)[0] and time.monotonic() < deadline:
                    time.sleep(0.005)


def _stop(pid: int):
    """実行中のプログラムを止めて wait4 の結果を返す。ランチャーには、使った時間とメモリを書いてから終わらせる。"""
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 1
    done, status, usage = os.wait4(pid, os.WNOHANG)
    while not done and time.monotonic() < deadline:
        time.sleep(0.005)
        done, status, usage = os.wait4(pid, os.WNOHANG)
    try:
        os.killpg(pid, signal.SIGKILL)  # 応答しないランチャーと、残った子プロセス
    except (ProcessLookupError, PermissionError):
        pass
    return (status, usage) if done else os.wait4(pid, 0)[1:]


def run_limited(
    cmd: list[str] | tuple[str, ...],
    cwd: Path,
    result_dir: Path,
    stdin,
    stdout,
    stderr,
    cpu_limit_sec: float | None,
    wall_limit_sec: float,
    memory_mb: int | None,
    *,
    data_mb: int | None = None,
    rss_mb: int | None = None,
    stack_mb: int | None = None,
    env: dict[str, str] | None = None,
    nproc: int = 64,
    user: str | None = None,
    close_after_start: tuple = (),
    stop: Callable[[], bool] | None = None,
) -> ProcessResult:
    """制限付きでコマンドを実行する。実際の制限設定と計測は launcher.c が行う。

    memory_mb は仮想メモリ上限(RLIMIT_AS)、data_mb は書き込み可能メモリの上限(RLIMIT_DATA)。
    rss_mb は実際に使ってよいメモリの上限で、超えたらその場で止める。
    user は実行に使うユーザー（省くと SANDBOX_USER）。stop が True を返したら途中で止める。
    close_after_start は起動したら閉じるファイル（パイプの端は、こちらで開いたままだと相手に終わりが伝わらない）。
    """
    if pwd is None:
        raise RuntimeError("ジャッジは Linux 上でのみ動作します（WSL か Docker を使ってください）")
    ids = _sandbox_ids(user)
    result_path = result_dir / "rusage.txt"
    result_path.unlink(missing_ok=True)
    as_bytes = memory_mb * MB if memory_mb is not None else -1
    data_bytes = data_mb * MB if data_mb is not None else -1
    args = [
        launcher_path(),
        str(math.ceil(cpu_limit_sec) + 1 if cpu_limit_sec is not None else -1),
        str(as_bytes),
        str(data_bytes),
        str(rss_mb * 1024 if rss_mb is not None else -1),
        str(config.MAX_OUTPUT_MB * MB),
        # スタックもメモリ上限まで使えるようにする（深い再帰用）
        str(stack_mb * MB if stack_mb is not None else max(as_bytes, data_bytes)),
        str(ids[0] if ids else -1),
        str(ids[1] if ids else -1),
        str(nproc),
        str(result_path),
        *cmd,
    ]
    start = time.monotonic()
    proc = subprocess.Popen(
        args, cwd=str(cwd), stdin=stdin, stdout=stdout, stderr=stderr,
        env={**SAFE_ENV, **(env or {})}, start_new_session=True, close_fds=True,
    )
    for f in close_after_start:
        f.close()
    wall_timeout = stopped = False
    while True:
        pid, status, usage = os.wait4(proc.pid, os.WNOHANG)
        if pid != 0:
            break
        wall_timeout = time.monotonic() - start > wall_limit_sec
        stopped = not wall_timeout and stop is not None and stop()
        if wall_timeout or stopped:
            status, usage = _stop(proc.pid)
            break
        time.sleep(0.005)
    wall = time.monotonic() - start
    proc.returncode = os.waitstatus_to_exitcode(status)  # Popen に二重 wait させない
    _kill_sandbox_processes(ids)

    try:
        code, sig, utime_us, stime_us, rss = (int(x) for x in result_path.read_text().split())
    except (FileNotFoundError, ValueError):
        # ランチャーごと kill された（時間超過）などで結果が無い
        return ProcessResult(
            exit_code=None, signal=signal.SIGKILL, cpu_sec=usage.ru_utime + usage.ru_stime,
            wall_sec=wall, wall_timeout=wall_timeout, max_rss_kb=0, stopped=stopped,
        )
    return ProcessResult(
        exit_code=code if code >= 0 else None,
        signal=sig or None,
        cpu_sec=(utime_us + stime_us) / 1e6,
        wall_sec=wall,
        wall_timeout=wall_timeout,
        max_rss_kb=rss,
        stopped=stopped and sig == signal.SIGKILL,  # 止める直前に自分で終わっていたら、その結果を使う
    )


def sandbox_dir(path: Path, user: str | None = None) -> Path:
    """user（省くと SANDBOX_USER）だけが使えるディレクトリを作る。"""
    path.mkdir(mode=0o700)
    ids = _sandbox_ids(user)
    if ids is not None:
        os.chown(path, ids[0], ids[1])
    return path


class Workspace:
    """1 提出ぶんの作業ディレクトリ。

    build/ … ソースと実行ファイル（SANDBOX_USER が書き込める）
    io/    … 入出力ファイル（親プロセスだけが触る。提出コードからは読めない）

    提出コードは全て同じユーザーで動くので、途中でほかの提出に順番を譲るときは、hide() で中を読めないようにすること。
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

    def hide(self) -> None:
        os.chmod(self.root, 0o700)

    def show(self) -> None:
        os.chmod(self.root, 0o711)

    def cleanup(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def __enter__(self) -> Workspace:
        return self

    def __exit__(self, *exc) -> None:
        self.cleanup()


def compile_in(
    ws: Workspace, compile_cmd, timeout_sec: float | None = None, env: dict[str, str] | None = None,
) -> tuple[bool, str]:
    """コンパイルして (成功したか, コンパイラのメッセージ) を返す。"""
    timeout_sec = timeout_sec or config.COMPILE_TIMEOUT_SEC
    log_path = ws.io / "compile.log"
    with open(log_path, "wb") as log:
        res = run_limited(
            compile_cmd,
            cwd=ws.build,
            result_dir=ws.io,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            cpu_limit_sec=timeout_sec,
            wall_limit_sec=timeout_sec * 3,
            memory_mb=None,
            env=env,
            nproc=256,  # javac / go build などはスレッドを多く使う
        )
    message = log_path.read_bytes().decode("utf-8", errors="replace")
    message = message.replace(str(ws.build) + "/", "")
    if len(message) > COMPILE_MESSAGE_LIMIT:
        message = message[:COMPILE_MESSAGE_LIMIT] + "\n...(省略)"
    if res.wall_timeout or (res.cpu_sec > timeout_sec):
        return False, message + "\nコンパイルが時間内に終わりませんでした。"
    return res.exit_code == 0, message


# 仮想メモリ上限はメモリ制限にこの分の余裕を足す（libstdc++ などの読み込み分）。
# 実際の使用量は最大常駐メモリ(ru_maxrss)で判定する。
MEMORY_SLACK_MB = 32
# 確保失敗で異常終了したときに stderr に出るメッセージ
_ALLOC_FAILURE_MARKERS = (
    b"bad_alloc", b"Cannot allocate memory", b"out of memory", b"OutOfMemoryError", b"MemoryError",
)

STDERR_TAIL_BYTES = 4096
_SIGNAL_REASONS = {
    signal.SIGSEGV: "不正なメモリアクセス（配列の範囲外や、深すぎる再帰など）",
    signal.SIGBUS: "不正なメモリアクセス",
    signal.SIGFPE: "計算のエラー（0 での割り算など）",
    signal.SIGABRT: "異常終了（assert の失敗や、受け止められていない例外など）",
    signal.SIGXFSZ: "出力が多すぎます",
} if hasattr(signal, "SIGXFSZ") else {}  # Windows には無いシグナルがある


@dataclass
class ExecResult:
    # "OK" / "TLE" / "MLE" / "RE"、stop の指示で途中で止めたら "STOPPED"。checker.Judge.run は "OK" を "AC" / "WA" にする
    status: str
    time_ms: int
    memory_kb: int
    output: bytes = b""
    stderr: bytes = b""  # 末尾の STDERR_TAIL_BYTES だけ
    reason: str = ""  # RE の理由（標準エラー出力から分かるときは空のことがある）
    message: str = ""  # 判定プログラムのメッセージ
    dialog: str | None = None  # インタラクティブ問題のやりとり（コードテストと AC チェックのときだけ記録する）


def wall_limit_sec(time_limit_ms: int) -> float:
    return time_limit_ms / 1000 * config.WALL_TIME_FACTOR + 1


def execute(ws: Workspace, lang, input_data: bytes, time_limit_ms: int, memory_mb: int, *, stop=None) -> ExecResult:
    """lang（languages.Language）のプログラムを 1 ケース実行する。"""
    in_path = ws.io / "input.txt"
    out_path = ws.io / "output.txt"
    in_path.write_bytes(input_data)
    with open(in_path, "rb") as fin, open(out_path, "wb") as fout:
        res = run_program(ws, lang, fin, fout, time_limit_ms, memory_mb, stop=stop)
    res.output = out_path.read_bytes()
    return res


def run_program(ws: Workspace, lang, stdin, stdout, time_limit_ms: int, memory_mb: int, **kwargs) -> ExecResult:
    """プログラムを実行し、使った時間・メモリと終わり方から TLE / MLE / RE を決める。kwargs は run_limited に渡す。"""
    err_path = ws.io / "stderr.txt"
    tl = time_limit_ms / 1000
    with open(err_path, "wb") as ferr:
        res = run_limited(
            lang.run_args(memory_mb),
            cwd=ws.build,
            result_dir=ws.io,
            stdin=stdin,
            stdout=stdout,
            stderr=ferr,
            cpu_limit_sec=tl,
            wall_limit_sec=wall_limit_sec(time_limit_ms),
            rss_mb=memory_mb,
            **lang.run_limits(memory_mb),
            **kwargs,
        )
    time_ms = int(res.cpu_sec * 1000)
    failed = res.signal is not None or res.exit_code != 0
    with open(err_path, "rb") as f:
        f.seek(max(0, err_path.stat().st_size - STDERR_TAIL_BYTES))
        stderr_tail = f.read()
    if res.wall_timeout or res.cpu_sec > tl or res.signal == signal.SIGXCPU:
        status = "TLE"
    elif res.stopped:
        status = "STOPPED"
    elif res.max_rss_kb > memory_mb * 1024 or (
        failed and any(m in stderr_tail for m in _ALLOC_FAILURE_MARKERS)
    ):
        status = "MLE"
    elif failed:
        status = "RE"
    else:
        status = "OK"
    reason = ""
    if status == "RE" and res.signal is not None:
        reason = _SIGNAL_REASONS.get(res.signal, f"シグナル {res.signal} で終了しました")
    elif status == "RE" and not stderr_tail.strip():
        reason = f"終了コード {res.exit_code} で終了しました（0 以外は実行時エラーになります）"
    return ExecResult(status=status, time_ms=time_ms, memory_kb=res.max_rss_kb, stderr=stderr_tail, reason=reason)
