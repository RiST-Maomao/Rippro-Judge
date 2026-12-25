"""ジャッジのワーカー。

Render 無料プランでは Background Worker が使えないため、Web サーバーと同じプロセス内の
スレッドで 1 件ずつ順番にジャッジする。提出は DB の status=WJ を「キュー」として扱うので、
サーバーが再起動しても未ジャッジの提出は失われない。
※ uvicorn のワーカー数は 1 にすること（複数にしても二重ジャッジはしないが CPU を奪い合う）。

テストケースは全て実行する。ただし、時間のかかる提出 1 件で全員を待たせないよう 2 段階に分ける:
  1. 最初に AC 以外になるケースまで実行し、判定を保存する（残りのケースを実行しても判定は変わらない）
  2. 残りのケースは、ほかに待っている提出やコードテストが無い間に 1 つずつ実行する
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Collection, Generator, Iterator
from contextlib import closing
from dataclasses import dataclass, field

from sqlalchemy import and_, case, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, undefer_group

from ..db import SessionLocal
from ..models import (
    AC, CE, IE, JUDGING, PENDING_STATUSES, WA, WJ, Contest, Problem, Submission, SubmissionResult,
    Testcase,
)
from ..timeutil import utcnow
from .checker import INTERACTIVE, SPECIAL, CheckerError, Judge, JudgeSpec, rejected_samples
from .codetest import display_text
from .languages import LANGUAGES, Language
from .sandbox import Workspace, compile_in
from .scheduler import cpu_lock

log = logging.getLogger("judge")
# 判定プログラムの不具合の詳細（ソースの一部が含まれうる）は参加者に見せずログにだけ残す
CHECKER_FAILURE_MESSAGE = "判定プログラムでエラーが発生しました。運営に連絡してください。"
MAX_PAUSE_SEC = 5  # 残りのケースを 1 つ実行するごとに空ける間の上限（下限は実行にかかった時間）


def natural_key(name: str) -> list[str | int]:
    """並べ替えに使う。数字は数として比べる（2 の次に 10 が来る）。"""
    return [int(t) if i % 2 else t for i, t in enumerate(re.split(r"([0-9]+)", name))]


def case_args(cases) -> list[tuple[str, bytes, bytes]]:
    """Testcase を (テスト名, 入力, 出力) にする。"""
    return [(c.file_name, c.input_data, c.output_data) for c in cases]


class CasesChanged(Exception):
    """判定している間に、テストケースが削除された。"""


class StoredCases:
    """問題のケースの (テスト名, 入力, 出力)。実行する順に、使うときに 1 件ずつ DB から読み込む。

    2×10^5 個の整数のような大きいケースがいくつもある問題で全部を一度に読み込むと、
    Render 無料プランのメモリ（512 MB）が足りなくなる。skip に渡した名前のケースは除く。
    """

    def __init__(
        self, db: Session, problem_id: int, *, samples_only: bool = False, skip: Collection[str] = (),
    ) -> None:
        query = select(Testcase.id, Testcase.name).where(Testcase.problem_id == problem_id).order_by(Testcase.id)
        if samples_only:
            query = query.where(Testcase.is_sample.is_(True))
        rows = sorted(db.execute(query), key=lambda row: natural_key(row.name))
        self._ids = [case_id for case_id, name in rows if name not in skip]

    def __len__(self) -> int:
        return len(self._ids)

    def __iter__(self) -> Iterator[tuple[str, bytes, bytes]]:
        for case_id in self._ids:
            with SessionLocal() as db:
                stored = db.get(Testcase, case_id, options=[undefer_group("data")])
            if stored is None:
                raise CasesChanged  # 飛ばすと、残りのケースだけで AC になってしまう
            yield stored.file_name, stored.input_data, stored.output_data


# judge_steps が返すジェネレーター
Steps = Generator["JudgeOutcome", "Callable[[], bool] | None", "Callable[[], bool] | None"]


@dataclass
class CaseResult:
    name: str
    status: str
    time_ms: int | None
    memory_kb: int | None = None


@dataclass
class FailedCase:
    """AC 以外になったケースの中身。作問者にだけ見せる。"""

    input_data: bytes
    output: bytes  # 判定したコードの出力
    expected: bytes
    checker_message: str  # 判定プログラムのメッセージ
    dialog: str | None  # インタラクティブ問題のやりとり


@dataclass
class JudgeOutcome:
    status: str
    time_ms: int | None = None
    memory_kb: int | None = None
    compile_message: str = ""
    cases: list[CaseResult] = field(default_factory=list)
    cases_left: int = 0  # まだ実行していないケースの数
    # 作問者にだけ見せる情報
    failed: FailedCase | None = None
    checker_error: str = ""  # 判定プログラムの不具合の詳細
    rejected_samples: list[tuple[str, str]] = field(default_factory=list)  # 出力例が不正解になったサンプル


def judge_steps(
    lang: Language,
    source: str,
    time_limit_ms: int,
    memory_limit_mb: int,
    testcases: list[tuple[str, bytes, bytes]] | StoredCases,
    spec: JudgeSpec = JudgeSpec(),
    *,
    record: bool = False,
) -> Steps:
    """ソースをコンパイルしてテストケースを順に実行し、コンパイルの後と 1 ケース終わるたびに、そこまでの結果を返す。

    判定（status）は、最初に AC 以外になったケースの結果にする。record なら、そのケースの中身も残す（大きいことがある）。
    send() で関数を渡すと、次のケースの実行中にそれが True を返したら中断する（続きを呼ぶと、同じケースをやり直す）。
    """
    if not len(testcases):
        yield JudgeOutcome(status=IE, compile_message="テストケースが登録されていません。")
        return
    try:
        judge = Judge(spec)
    except CheckerError as e:
        log.exception("checker compile failed")
        yield JudgeOutcome(status=IE, compile_message=CHECKER_FAILURE_MESSAGE, checker_error=str(e))
        return
    with Workspace() as ws:
        ws.write_source(lang.source_name, source)
        message = ""
        if lang.compile_cmd:
            ok, message = compile_in(ws, lang.compile_cmd, env=lang.env)
            if not ok:
                yield JudgeOutcome(status=CE, compile_message=message)
                return

        def run_case(name: str, input_data: bytes, expected: bytes) -> CaseResult | None:
            """1 ケース実行する。途中で中断したら None。"""
            undecided = outcome.status == AC
            try:
                res = judge.run(
                    ws, lang, input_data, expected, time_limit_ms, memory_limit_mb, record=record, stop=stop,
                )
            except CheckerError as e:
                log.exception("checker failed on case %s", name)
                if undecided:
                    outcome.compile_message, outcome.checker_error = CHECKER_FAILURE_MESSAGE, f"ケース {name}: {e}"
                return CaseResult(name, IE, None)
            if res.status == "STOPPED":
                return None
            if record and undecided and res.status != AC:
                outcome.failed = FailedCase(input_data, res.output, expected, res.message, res.dialog)
            return CaseResult(name, res.status, res.time_ms, res.memory_kb)

        def report() -> Steps:
            """そこまでの結果を返す。続きを呼ばれるまでにほかの提出が動くことがあるので、その間は中を見えなくする。"""
            ws.hide()
            stop = yield outcome
            ws.show()
            return stop

        outcome = JudgeOutcome(
            status=AC, compile_message=message, time_ms=0, memory_kb=0, cases_left=len(testcases),
        )
        stop = yield from report()
        for testcase in testcases:
            while (result := run_case(*testcase)) is None:
                stop = yield from report()
            outcome.cases.append(result)
            outcome.cases_left -= 1
            outcome.time_ms = max(outcome.time_ms, result.time_ms or 0)
            outcome.memory_kb = max(outcome.memory_kb, result.memory_kb or 0)
            if outcome.status == AC:
                outcome.status = result.status
            stop = yield from report()


def judge_source(*args, **kwargs) -> JudgeOutcome:
    """全てのテストケースを実行した結果を返す（引数は judge_steps と同じ）。"""
    *_, outcome = judge_steps(*args, **kwargs)
    return outcome


def _judge_args(db: Session, problem: Problem, skip: Collection[str] = ()) -> tuple[int, int, StoredCases, JudgeSpec]:
    """judge_steps に渡す、問題ごとの引数（制限・ケース・判定方法）。"""
    cases = StoredCases(db, problem.id, skip=skip)
    return problem.time_limit_ms, problem.memory_limit_mb, cases, JudgeSpec.of(problem)


def _steps(language: str, source: str, args: tuple, samples: Collection = (), *, record: bool = False) -> Steps:
    """judge_steps で実行する。samples を渡すと、その出力が判定プログラムで正解になるかを先に確かめる。"""
    lang = LANGUAGES.get(language)
    if lang is None:
        yield JudgeOutcome(status=IE, compile_message=f"未対応の言語です: {language}")
        return
    if len(samples) and (rejected := rejected_samples(args[-1].checker_source, samples)):
        yield JudgeOutcome(status=WA, rejected_samples=rejected)
        return
    yield from judge_steps(lang, source, *args, record=record)


def _run_until_decided(steps: Steps) -> JudgeOutcome:
    """判定が決まるまで（最初に AC 以外になるか、全てのケースが終わるまで）実行する。"""
    try:
        with cpu_lock.high():  # コードテスト・構文チェックより優先する
            for outcome in steps:
                if outcome.status != AC:
                    break
            return outcome
    except (CasesChanged, SQLAlchemyError):
        raise  # ケースを読み込めなかった。run_next で扱う（SQL などが出るので、参加者に見えるメッセージにはしない）
    except CheckerError as e:
        return JudgeOutcome(status=IE, compile_message=CHECKER_FAILURE_MESSAGE, checker_error=str(e))
    except Exception as e:  # ジャッジ環境側の問題
        log.exception("judge failed")
        return JudgeOutcome(status=IE, compile_message=f"内部エラー: {e}")


def _submission_steps(submission_id: int, *, rest: bool = False) -> Steps | None:
    """提出を DB から読む。rest なら、まだ実行していないケースだけを実行する。削除されていたら None。"""
    with SessionLocal() as db:
        sub = db.get(Submission, submission_id)
        if sub is None:
            return None
        done = {r.testcase_name.removesuffix(".txt") for r in sub.results} if rest else ()
        return _steps(sub.language, sub.source, _judge_args(db, sub.problem, skip=done))


def judge_submission(submission_id: int) -> None:
    """提出を判定して保存する。AC 以外なら、続けて残りのケースも実行する。"""
    steps = _submission_steps(submission_id)
    if steps is None:
        return
    with closing(steps):
        outcome = _run_until_decided(steps)
        with SessionLocal() as db:
            sub = db.get(Submission, submission_id)
            if sub is None:
                return
            sub.results.clear()
            sub.status = outcome.status
            sub.time_ms = outcome.time_ms
            sub.memory_kb = outcome.memory_kb
            sub.compile_message = outcome.compile_message
            sub.judged_at = utcnow()
            _add_results(sub, outcome)
            db.commit()
        log.info("submission %s judged: %s", submission_id, outcome.status)
        if outcome.cases_left:
            _run_rest(submission_id, steps)


def finish_submission(submission_id: int) -> None:
    """判定は決まっていて、途中で中断した提出の残りのケースを実行する。"""
    steps = _submission_steps(submission_id, rest=True)
    if steps is None:
        return
    with closing(steps):
        with cpu_lock.idle():
            outcome = next(steps, None)  # コンパイルし直す
        if _save_rest(submission_id, outcome):
            _run_rest(submission_id, steps)


def _run_rest(submission_id: int, steps: Steps) -> None:
    """残りのケースを 1 つずつ実行する。

    コードテストなどが来たら実行中のケースを中断して譲る。新しい提出が来たら、ここで終わる
    （続きは、手が空いたときに finish_submission で実行する）。
    """
    while True:
        with cpu_lock.idle() as wanted:
            started = time.monotonic()
            worker.arrived.clear()
            if worker.stopping.is_set() or _has_waiting():
                return
            try:
                outcome = steps.send(lambda: worker.arrived.is_set() or wanted())
            except StopIteration:
                outcome = None
            except CasesChanged:  # 続きは、finish_submission が今のケースで実行する
                return
        if not _save_rest(submission_id, outcome):
            return
        # 構文チェックは CPU が空いているときにしか動かないので、続けて実行せずに間を空ける
        worker.arrived.wait(min(time.monotonic() - started, MAX_PAUSE_SEC))


def _save_rest(submission_id: int, outcome: JudgeOutcome | None) -> bool:
    """残りのケースの結果を保存し、まだ残りがあるかを返す。outcome が無ければ、残りは実行しないことにする。"""
    with SessionLocal() as db:
        sub = db.get(Submission, submission_id)
        if sub is None or sub.status in PENDING_STATUSES:  # 削除されたか、リジャッジになった
            return False
        if outcome is None:
            sub.cases_left = 0
        else:
            _add_results(sub, outcome)
        db.commit()
        return sub.cases_left > 0


def _add_results(sub: Submission, outcome: JudgeOutcome) -> None:
    """まだ保存していないケースの結果を書き足す。"""
    saved = {r.testcase_name for r in sub.results}
    for c in outcome.cases:
        if c.name not in saved:
            sub.results.append(SubmissionResult(
                testcase_name=c.name, status=c.status, time_ms=c.time_ms, memory_kb=c.memory_kb
            ))
            sub.time_ms = max(sub.time_ms or 0, c.time_ms or 0)
            sub.memory_kb = max(sub.memory_kb or 0, c.memory_kb or 0)
    sub.cases_left = outcome.cases_left


def check_solution(problem_id: int) -> None:
    """AC チェック: 模範解答を、提出と同じように全ケース（サンプルを含む）で判定して結果を記録する。

    最初に AC 以外になったケースで終わり、その中身を作問者に見せる。
    特別ジャッジでは、サンプルの出力例が正解になるかも確かめる（ほかの判定方法では、模範解答の出力と比べれば分かる）。
    """
    with SessionLocal() as db:
        problem = db.get(Problem, problem_id)
        if problem is None:
            return
        args, mode = _judge_args(db, problem), problem.judge_mode
        samples = StoredCases(db, problem_id, samples_only=True) if mode == SPECIAL else []
        steps = _steps(problem.solution_language, problem.solution_source, args, samples, record=True)

    with closing(steps):
        outcome = _run_until_decided(steps)
    result = {
        "total": len(args[2]),
        "samples": len(samples),
        "rejected_samples": outcome.rejected_samples,
        "time_ms": outcome.time_ms,
        "memory_kb": outcome.memory_kb,
        "message": outcome.checker_error or outcome.compile_message,
    }
    if failed := outcome.failed:  # 最後に実行したケースで AC 以外になった
        result["failed"] = details = {
            "name": outcome.cases[-1].name,
            "number": len(outcome.cases),
            "input": display_text(failed.input_data),
        }
        if mode == INTERACTIVE:
            details["dialog"] = failed.dialog  # 判定プログラムのメッセージも入っている
        else:
            details["output"] = display_text(failed.output)
            if failed.expected or mode != SPECIAL:  # 特別ジャッジでは、出力を登録していないことがある
                details["expected"] = display_text(failed.expected)
            if failed.checker_message:
                details["message"] = failed.checker_message
    with SessionLocal() as db:
        # チェック中に問題が変わったら JUDGING ではなくなっている。その結果は今の問題のものではないので捨てる
        db.execute(
            update(Problem)
            .where(Problem.id == problem_id, Problem.solution_status == JUDGING)
            .values(solution_status=outcome.status, solution_result=result)
        )
        db.commit()
    log.info("solution of problem %s checked: %s", problem_id, outcome.status)


# ジャッジ待ちを WJ で表す列と、その処理。上から順に優先する（コンテスト中の提出を待たせない）
_QUEUES = ((Submission, Submission.status, judge_submission), (Problem, Problem.solution_status, check_solution))


def _first(db: Session, model, *where) -> int | None:
    """条件に合うもののうち、次に処理するもの。

    終了したコンテストへの練習提出は、開催中のコンテストのジャッジを待たせないよう後回しにする。
    """
    query = select(model.id).where(*where)
    if model is Submission:
        practice = and_(Contest.end_at.is_not(None), Submission.submitted_at >= Contest.end_at)
        query = query.join(Submission.problem).join(Problem.contest).order_by(case((practice, 1), else_=0))
    return db.scalars(query.order_by(model.id).limit(1)).first()


def _has_waiting() -> bool:
    with SessionLocal() as db:
        return any(_first(db, model, status == WJ) is not None for model, status, _ in _QUEUES)


def next_unfinished() -> int | None:
    """判定は決まったが、まだ実行していないケースが残っている提出。"""
    with SessionLocal() as db:
        return _first(db, Submission, Submission.cases_left > 0, Submission.status.not_in(PENDING_STATUSES))


def claim_next(model=Submission, status=Submission.status) -> int | None:
    """WJ のものを 1 件取り出して JUDGING にする。"""
    with SessionLocal() as db:
        item_id = _first(db, model, status == WJ)
        if item_id is None:
            return None
        res = db.execute(update(model).where(model.id == item_id, status == WJ).values({status: JUDGING}))
        db.commit()
        return item_id if res.rowcount == 1 else None


def _give_back(model, status, item_id: int, value: str) -> None:
    """結果を出せなかったものを JUDGING から value にする（その間に保存されて変わっていたら、何もしない）。"""
    with SessionLocal() as db:
        db.execute(update(model).where(model.id == item_id, status == JUDGING).values({status: value}))
        db.commit()


def run_next() -> bool:
    """待っているものを 1 件処理する。無ければ、判定が決まった提出の残りのケースを実行する。それも無ければ False。"""
    for model, status, run in _QUEUES:
        item_id = claim_next(model, status)
        if item_id is None:
            continue
        try:
            run(item_id)
        except CasesChanged:
            log.info("cases changed while judging %s %s", model.__tablename__, item_id)
            _give_back(model, status, item_id, WJ)  # 今のケースで、最初から判定し直す
        except Exception:
            log.exception("failed to judge %s %s", model.__tablename__, item_id)
            _give_back(model, status, item_id, IE)
        return True
    item_id = next_unfinished()
    if item_id is None:
        return False
    try:
        finish_submission(item_id)
    except Exception:
        log.exception("failed to run the remaining cases of submission %s", item_id)
        _save_rest(item_id, None)
    return True


def reset_stuck() -> None:
    """前回の停止時にジャッジ途中だったものを WJ に戻す。"""
    with SessionLocal() as db:
        for model, status, _ in _QUEUES:
            db.execute(update(model).where(status == JUDGING).values({status: WJ}))
        db.commit()


class JudgeWorker:
    def __init__(self) -> None:
        self.arrived = threading.Event()  # 新しい提出（かリジャッジ・AC チェック）が来た
        self.stopping = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        reset_stuck()
        self.stopping.clear()
        self._thread = threading.Thread(target=self._loop, name="judge-worker", daemon=True)
        self._thread.start()
        log.info("judge worker started")

    def stop(self) -> None:
        self.stopping.set()
        self.arrived.set()

    def wake(self) -> None:
        self.arrived.set()

    def _loop(self) -> None:
        while not self.stopping.is_set():
            try:
                found = run_next()
            except Exception:  # DB に接続できないときなど。スレッドを終わらせず、少し待ってやり直す
                log.exception("judge worker error")
                self.stopping.wait(3)
                continue
            if not found:
                self.arrived.wait(2)
                self.arrived.clear()


worker = JudgeWorker()
