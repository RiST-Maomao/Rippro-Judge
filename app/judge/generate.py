"""テストケースの自動生成。

作問者が書いた Python のコード（gen_runner.py の関数を使える）で入力を作り、模範解答を実行して出力を作る。
時間がかかるので別のスレッドで実行し、経過は管理画面（admin/generate.html）に表示する。
ジャッジやコードテストが来たら中断して譲るので、コンテスト中に使っても参加者を待たせない。
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import delete, insert, select, update

from ..db import SessionLocal
from ..models import Problem, Testcase
from .checker import INTERACTIVE, SPECIAL, CheckerError, Judge, JudgeSpec
from .languages import LANGUAGES, Language, python_language
from .sandbox import ExecResult, Workspace, compile_in, execute
from .scheduler import cpu_lock
from .worker import MAX_PAUSE_SEC

log = logging.getLogger("judge")

MAX_COUNT = 20  # 1 種類あたりの個数の上限
MAX_FILE_BYTES = 16 * 1024 * 1024  # 入力・出力 1 つの大きさの上限
MAX_TOTAL_BYTES = 100 * 1024 * 1024
GENERATOR_TIME_LIMIT_MS = 10000  # 本番は CPU が遅いので長めに取る（ほかの処理が来たら譲るので、待たせない）
GENERATOR_MEMORY_MB = 256
PREVIEW_BYTES = 2000


@dataclass(frozen=True)
class Kind:
    label: str
    description: str
    count: int  # 最初に表示する個数


# この順に番号を付けて登録する（小さいケースから順にジャッジされ、間違いが早く見つかる）
KINDS = {
    "min": Kind("最小", "個数も値も最小", 1),
    "small": Kind("小さいランダム", "個数は最小から +9 まで、値は 0 の近く", 5),
    "random": Kind("ランダム", "個数も値も、範囲全体から選ぶ", 5),
    "edge": Kind("エッジケース", "順に、個数は最小で値は最大・個数は最大で値は最小・最小と最大の値だけ・昇順・降順・全て同じ値", 6),
    "max": Kind("最大", "個数も値も最大", 1),
    "large": Kind("最大サイズのランダム", "個数は最大で、値はランダム（実行時間の確認用）", 3),
}
TRIAL = {"min": 1, "small": 1}  # 「試しに作る」で作るケース

TEMPLATES = {
    "数列": "n = size(1, 200000)\nprint(n)\nprint(*nums(n, 1, 10**9))\n",
    "整数いくつか": "a = num(1, 10**9)\nb = num(1, 10**9)\nprint(a, b)\n",
    "文字列": "n = size(1, 200000)\nprint(n)\nprint(string(n))\n",
    "マス目": 'h = size(1, 1000)\nw = size(1, 1000)\nprint(h, w)\nfor row in grid(h, w, ".#"):\n    print(row)\n',
    "順列": "n = size(1, 200000)\nprint(n)\nprint(*perm(n))\n",
    "木": "n = size(2, 200000)\nprint(n)\nfor u, v in tree(n):\n    print(u, v)\n",
    "グラフ（重み付き）": (
        "n = size(2, 100000)\nm = size(n - 1, min(n * (n - 1) // 2, 200000))\nprint(n, m)\n"
        "for u, v in graph(n, m):  # 連結でなくてもよいなら graph(n, m, connected=False)\n    print(u, v, num(1, 10**9))\n"
    ),
    "区間のクエリ": (
        "n = size(1, 200000)\nq = size(1, 200000)\nprint(n, q)\nprint(*nums(n, 1, 10**9))\n"
        "for _ in range(q):\n    l = num(1, n)\n    r = num(l, n)\n    print(l, r)\n"
    ),
    "複数のテスト（合計に上限）": (
        "t = size(1, 100)\nprint(t)\nfor _ in range(t):\n    n = size(1, 200000 // t)\n    print(n)\n"
        "    print(*nums(n, 1, 10**9))\n"
    ),
}


class GenerationError(Exception):
    """作問者のコードや模範解答に問題があって生成できない（メッセージを画面に表示する）。"""


@dataclass
class Case:
    kind: str
    no: int
    input_path: Path
    output_path: Path
    input_size: int
    output_size: int
    time_ms: int | None = None  # 模範解答の実行時間
    name: str = ""  # 登録したときの名前
    input_preview: str = ""  # 試しに作ったときだけ
    output_preview: str = ""


@dataclass
class Job:
    """1 回の生成。画面には、問題ごとに最後の 1 回を表示する。"""

    problem_id: int
    counts: dict[str, int]  # 種類ごとの個数（KINDS の順）
    trial: bool  # 試しに作るだけで、登録しない
    form_counts: dict[str, int]  # 画面で指定した個数
    running: bool = True
    cancelled: bool = False  # 画面の「中止」が押された
    current: str = "準備"  # いましていること
    cases: list[Case] = field(default_factory=list)
    duplicates: int = 0  # 同じ入力になって省いた数
    replaced: int = 0  # 入れ替えで消した、前に生成したケースの数
    error: str = ""

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    @property
    def done(self) -> int:
        return len(self.cases) + self.duplicates


_lock = threading.Lock()
_jobs: dict[int, Job] = {}  # 問題の id → 最後の生成。サーバーが再起動すると消える


def latest_job(problem_id: int) -> Job | None:
    return _jobs.get(problem_id)


def start(problem_id: int, form_counts: dict[str, int], *, trial: bool = False) -> bool:
    """生成を始める。ほかの生成が終わっていなければ、何もせず False を返す。"""
    counts = TRIAL if trial else {kind: form_counts[kind] for kind in KINDS if form_counts[kind]}
    with _lock:
        if any(job.running for job in _jobs.values()):
            return False
        job = _jobs[problem_id] = Job(problem_id, counts, trial, form_counts)
    threading.Thread(target=run, args=(job,), name="generate", daemon=True).start()
    return True


def cancel(problem_id: int) -> None:
    """実行中の生成を、いまのケースが終わったところで中止する。"""
    if job := _jobs.get(problem_id):
        job.cancelled = True


def run(job: Job) -> None:
    try:
        with SessionLocal() as db:
            problem = db.get(Problem, job.problem_id)
            if problem is None:
                return
            db.expunge(problem)
        with Workspace() as generator, Workspace() as solution:
            _Generation(job, problem, generator, solution).run()
    except GenerationError as e:
        job.error = str(e)
    except Exception as e:
        log.exception("failed to generate test cases of problem %s", job.problem_id)
        job.error = f"内部エラー: {e}"
    finally:
        job.running = False


class _Generation:
    def __init__(self, job: Job, problem: Problem, generator: Workspace, solution: Workspace) -> None:
        self.job, self.problem, self.generator, self.solution = job, problem, generator, solution
        self.python = python_language()
        self.spec = JudgeSpec.of(problem)
        self.language: Language | None = LANGUAGES.get(problem.solution_language)
        self.judge: Judge | None = None
        for ws in (generator, solution):
            ws.hide()

    def run(self) -> None:
        self._prepare()
        seen: set[str] = set()
        for kind, count in self.job.counts.items():
            for no in range(1, count + 1):
                if self.job.cancelled:
                    raise GenerationError("中止しました。")
                self.job.current = f"{KINDS[kind].label} {no}"
                case = self._make_case(kind, no, seen)
                if case is None:
                    self.job.duplicates += 1
                else:
                    self.job.cases.append(case)
                    if sum(c.input_size + c.output_size for c in self.job.cases) > MAX_TOTAL_BYTES:
                        raise GenerationError(f"合計が {_mb(MAX_TOTAL_BYTES)} を超えました。個数か大きさを減らしてください。")
        if not self.job.trial:
            self.job.current = "登録"
            self._save()

    @property
    def has_solution(self) -> bool:
        return bool(self.problem.solution_source.strip())

    def _prepare(self) -> None:
        """入力を作るコードを置き、模範解答と判定プログラムをコンパイルする。"""
        runner = Path(__file__).with_name("gen_runner.py").read_text(encoding="utf-8")
        self.generator.write_source(self.python.source_name, runner)
        self.generator.write_source("generator.py", self.problem.generator_source)
        if not self.has_solution:
            return
        if self.language is None:
            raise GenerationError(f"模範解答の言語が使えません: {self.problem.solution_language}")
        self.job.current = "模範解答のコンパイル"
        self.solution.write_source(self.language.source_name, self.problem.solution_source)
        with _turn(self.solution):
            if self.language.compile_cmd:
                ok, message = compile_in(self.solution, self.language.compile_cmd, env=self.language.env)
                if not ok:
                    raise GenerationError(f"模範解答のコンパイルに失敗しました。\n{message}")
            if self.spec.uses_program:
                try:
                    self.judge = Judge(self.spec)
                except CheckerError as e:
                    raise GenerationError(str(e)) from e

    def _make_case(self, kind: str, no: int, seen: set[str]) -> Case | None:
        """1 ケース作ってファイルに置く。同じ入力をもう作っていたら None。"""
        where = f"「{KINDS[kind].label}」の {no} 個目"
        ws, limits = self.generator, (GENERATOR_TIME_LIMIT_MS, GENERATOR_MEMORY_MB)
        res = _run(ws, lambda stop: execute(ws, self.python, f"{kind} {no}\n".encode(), *limits, stop=stop))
        if res.status != "OK":
            raise GenerationError(f"入力を作るコードが、{where}で失敗しました。\n{_describe(res, GENERATOR_TIME_LIMIT_MS)}")
        data = res.output
        if not data.strip():
            raise GenerationError(f"入力を作るコードが、{where}で何も出力しませんでした（print で出力してください）。")
        _check_size(data, f"{where}の入力")
        digest = hashlib.sha256(data).hexdigest()
        if digest in seen:
            return None
        seen.add(digest)

        output, time_ms = self._solve(data, where) if self.has_solution else (b"", None)
        folder = ws.io  # 入出力を置いておく場所。生成に使うコードからは読めない
        case = Case(
            kind, no, folder / f"{kind}_{no}.in", folder / f"{kind}_{no}.out", len(data), len(output), time_ms,
        )
        case.input_path.write_bytes(data)
        case.output_path.write_bytes(output)
        if self.job.trial:
            case.input_preview, case.output_preview = _preview(data), _preview(output)
        return case

    def _solve(self, data: bytes, where: str) -> tuple[bytes, int]:
        """模範解答を実行して (出力, 実行時間) を返す。インタラクティブ問題では、対話して正解することだけを確かめる。"""
        ws, limits = self.solution, (self.problem.time_limit_ms, self.problem.memory_limit_mb)
        try:
            if self.spec.mode == INTERACTIVE:
                res = _run(ws, lambda stop: self.judge.run(ws, self.language, data, b"", *limits, stop=stop))
            else:
                res = _run(ws, lambda stop: execute(ws, self.language, data, *limits, stop=stop))
            if res.status not in ("OK", "AC", "WA"):
                raise GenerationError(
                    f"模範解答が、{where}で失敗しました。\n{_describe(res, limits[0])}\n\n入力:\n{_preview(data)}"
                )
            _check_size(res.output, f"{where}の出力")
            accepted = res.status != "WA"
            if self.spec.mode == SPECIAL:
                with _turn(ws):
                    accepted, _ = self.judge.accepts(ws, data, res.output, res.output)
        except CheckerError as e:
            raise GenerationError(f"{where}で、{e}\n\n入力:\n{_preview(data)}") from e
        if not accepted:
            raise GenerationError(f"判定プログラムが、{where}で模範解答を不正解にしました。\n\n入力:\n{_preview(data)}")
        return res.output, res.time_ms

    def _save(self) -> None:
        """前回までに生成したケースと入れ替える。手で追加・変更したケースやサンプルは残す。"""
        prefixes = {kind: f"{i:02}_{kind}" for i, kind in enumerate(KINDS, 1)}
        with SessionLocal() as db:
            old = db.execute(delete(Testcase).where(Testcase.problem_id == self.problem.id, Testcase.generated))
            self.job.replaced = old.rowcount
            taken = set(db.scalars(select(Testcase.name).where(Testcase.problem_id == self.problem.id)))
            for case in self.job.cases:
                output = case.output_path.read_bytes()
                if not output and self.spec.mode != INTERACTIVE:
                    output = b"\n"  # 長さ 0 だと、まだ登録していないことになる
                no = case.no
                while (name := f"{prefixes[case.kind]}_{no:02}") in taken:
                    no += 1
                taken.add(name)
                case.name = name
                db.execute(insert(Testcase).values(  # 大きいことがあるので、1 つずつ読んで書き込む
                    problem_id=self.problem.id, name=name, is_sample=False, generated=True,
                    input_data=case.input_path.read_bytes(), output_data=output, note="",
                ))
            # ケースが変わったので、AC チェックを未チェックに戻す
            unchecked = update(Problem).where(Problem.id == self.problem.id).values(solution_status="", solution_result=None)
            db.execute(unchecked)
            db.commit()


@contextmanager
def _turn(ws: Workspace):
    """ほかに待っている処理が無いときに ws を使う。使っていない間は、ほかの提出から中を読めないようにする。"""
    with cpu_lock.idle() as wanted:
        ws.show()
        try:
            yield wanted
        finally:
            ws.hide()


def _run(ws: Workspace, action: Callable[[Callable[[], bool]], ExecResult]) -> ExecResult:
    """ws のプログラムを実行する。途中でほかの処理に譲ったら、最初からやり直す。"""
    while True:
        with _turn(ws) as wanted:
            started = time.monotonic()
            res = action(wanted)
        if res.status != "STOPPED":
            # 構文チェックは待たずに諦めるので、使った時間だけ休んで入れるようにする
            time.sleep(min(time.monotonic() - started, MAX_PAUSE_SEC))
            return res


def _describe(res: ExecResult, time_limit_ms: int) -> str:
    reason = {
        "TLE": f"実行時間が {time_limit_ms} ms を超えました（TLE）。",
        "MLE": "メモリの使用量が制限を超えました（MLE）。",
    }.get(res.status, "異常終了しました（RE）。")
    return f"{reason}\n{res.stderr.decode('utf-8', errors='replace')}".strip()


def _check_size(data: bytes, what: str) -> None:
    if len(data) > MAX_FILE_BYTES:
        raise GenerationError(f"{what}が大きすぎます（上限 {_mb(MAX_FILE_BYTES)}）。")


def _mb(size: int) -> str:
    return f"{size // 1024 // 1024} MB"


def _preview(data: bytes) -> str:
    text = data[:PREVIEW_BYTES].decode("utf-8", errors="replace")
    return text + ("\n...(省略)" if len(data) > PREVIEW_BYTES else "")
