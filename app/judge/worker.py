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
from collections.abc import Callable, Generator
from contextlib import closing
from dataclasses import dataclass, field

from sqlalchemy import and_, case, select, update

from ..db import SessionLocal
from ..models import (
    AC, CE, IE, JUDGING, PENDING_STATUSES, WJ, Contest, Problem, Submission, SubmissionResult,
    Testcase,
)
from ..timeutil import utcnow
from .checker import CheckerError, Judge, JudgeSpec
from .languages import LANGUAGES, Language
from .sandbox import Workspace, compile_in
from .scheduler import cpu_lock

log = logging.getLogger("judge")
# 判定プログラムの不具合の詳細（ソースの一部が含まれうる）は参加者に見せずログにだけ残す
CHECKER_FAILURE_MESSAGE = "判定プログラムでエラーが発生しました。運営に連絡してください。"
NO_TESTCASES_MESSAGE = "テストケースが登録されていません。"
MAX_PAUSE_SEC = 5  # 残りのケースを 1 つ実行するごとに空ける間の上限（下限は実行にかかった時間）


def natural_key(name: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name)]


# judge_steps が返すジェネレーター
Steps = Generator["JudgeOutcome", "Callable[[], bool] | None", "Callable[[], bool] | None"]


@dataclass
class CaseResult:
    name: str
    status: str
    time_ms: int | None
    memory_kb: int | None = None


@dataclass
class JudgeOutcome:
    status: str
    time_ms: int | None = None
    memory_kb: int | None = None
    compile_message: str = ""
    cases: list[CaseResult] = field(default_factory=list)
    cases_left: int = 0  # まだ実行していないケースの数


class StoredCases:
    """DB にあるテストケースの (名前, 入力, 出力)。合計すると大きいことがあるので、実行する直前に 1 つずつ読み込む。"""

    def __init__(self, ids: list[int]) -> None:
        self._ids = ids

    def __len__(self) -> int:
        return len(self._ids)

    def __iter__(self):
        for case_id in self._ids:
            with SessionLocal() as db:
                row = db.execute(
                    select(Testcase.name, Testcase.input_data, Testcase.output_data).where(Testcase.id == case_id)
                ).first()
            if row is not None:  # ジャッジ中に削除されたケースは飛ばす
                yield tuple(row)


def judge_steps(
    lang: Language,
    source: str,
    time_limit_ms: int,
    memory_limit_mb: int,
    testcases: list[tuple[str, bytes, bytes]] | StoredCases,
    spec: JudgeSpec = JudgeSpec(),
) -> Steps:
    """ソースをコンパイルしてテストケースを順に実行し、コンパイルの後と 1 ケース終わるたびに、そこまでの結果を返す。

    判定（status）は、最初に AC 以外になったケースの結果にする。
    send() で関数を渡すと、次のケースの実行中にそれが True を返したら中断する（続きを呼ぶと、同じケースをやり直す）。
    """
    if not len(testcases):
        yield JudgeOutcome(status=IE, compile_message=NO_TESTCASES_MESSAGE)
        return
    try:
        judge = Judge(spec)
    except CheckerError:
        log.exception("checker compile failed")
        yield JudgeOutcome(status=IE, compile_message=CHECKER_FAILURE_MESSAGE)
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
            try:
                res = judge.run(ws, lang, input_data, expected, time_limit_ms, memory_limit_mb, stop=stop)
            except CheckerError:
                log.exception("checker failed on case %s", name)
                return CaseResult(name, IE, None)
            return None if res.status == "STOPPED" else CaseResult(name, res.status, res.time_ms, res.memory_kb)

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
                if result.status == IE:
                    outcome.compile_message = CHECKER_FAILURE_MESSAGE
            stop = yield from report()
        if not outcome.cases:  # 実行する前に全て削除された
            yield JudgeOutcome(status=IE, compile_message=NO_TESTCASES_MESSAGE)
        elif outcome.cases_left:  # 途中で削除されたケースがあった
            outcome.cases_left = 0
            yield outcome


def judge_source(*args, **kwargs) -> JudgeOutcome:
    """全てのテストケースを実行した結果を返す（引数は judge_steps と同じ）。"""
    *_, outcome = judge_steps(*args, **kwargs)
    return outcome


def _steps(submission_id: int, *, rest: bool = False) -> Steps:
    """提出を DB から読んで judge_steps で実行する。rest なら、まだ実行していないケースだけを実行する。"""
    with SessionLocal() as db:
        sub = db.get(Submission, submission_id)
        if sub is None:
            return
        problem, language, source = sub.problem, sub.language, sub.source
        done = {r.testcase_name for r in sub.results} if rest else set()
        cases = db.execute(select(Testcase.id, Testcase.name).where(Testcase.problem_id == problem.id)).all()
        ids = [c.id for c in sorted(cases, key=lambda c: natural_key(c.name)) if c.name not in done]
        tl, ml, spec = problem.time_limit_ms, problem.memory_limit_mb, JudgeSpec.of(problem)
    lang = LANGUAGES.get(language)
    if lang is None:
        yield JudgeOutcome(status=IE, compile_message=f"未対応の言語です: {language}")
        return
    yield from judge_steps(lang, source, tl, ml, StoredCases(ids), spec)


def judge_submission(submission_id: int) -> None:
    """提出を判定して保存する。AC 以外なら、続けて残りのケースも実行する。"""
    with closing(_steps(submission_id)) as steps:
        outcome = None
        try:
            with cpu_lock.high():  # コードテスト・構文チェックより優先する
                for outcome in steps:
                    if outcome.status != AC:
                        break
        except Exception as e:  # ジャッジ環境側の問題
            log.exception("judge failed: submission %s", submission_id)
            outcome = JudgeOutcome(status=IE, compile_message=f"内部エラー: {e}")
        if outcome is None:  # 提出が削除された
            return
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
    with closing(_steps(submission_id, rest=True)) as steps:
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


def _first(db, *where) -> int | None:
    """条件に合う提出のうち、次に実行するもの。

    終了したコンテストへの練習提出は、開催中のコンテストのジャッジを待たせないよう後回しにする。
    """
    practice = and_(Contest.end_at.is_not(None), Submission.submitted_at >= Contest.end_at)
    return db.scalars(
        select(Submission.id)
        .join(Problem, Problem.id == Submission.problem_id)
        .join(Contest, Contest.id == Problem.contest_id)
        .where(*where)
        .order_by(case((practice, 1), else_=0), Submission.id)
        .limit(1)
    ).first()


def _has_waiting() -> bool:
    with SessionLocal() as db:
        return db.scalars(select(Submission.id).where(Submission.status == WJ).limit(1)).first() is not None


def next_unfinished() -> int | None:
    """判定は決まったが、まだ実行していないケースが残っている提出。"""
    with SessionLocal() as db:
        return _first(db, Submission.cases_left > 0, Submission.status.not_in(PENDING_STATUSES))


def claim_next() -> int | None:
    """WJ の提出を 1 件取り出して JUDGING にする。"""
    with SessionLocal() as db:
        sid = _first(db, Submission.status == WJ)
        if sid is None:
            return None
        res = db.execute(
            update(Submission)
            .where(Submission.id == sid, Submission.status == WJ)
            .values(status=JUDGING)
        )
        db.commit()
        return sid if res.rowcount == 1 else None


def reset_stuck() -> None:
    """前回の停止時にジャッジ途中だった提出を WJ に戻す。"""
    with SessionLocal() as db:
        db.execute(update(Submission).where(Submission.status == JUDGING).values(status=WJ))
        db.commit()


class JudgeWorker:
    def __init__(self) -> None:
        self.arrived = threading.Event()  # 新しい提出（かリジャッジ）が来た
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
                self._process_next()
            except Exception:  # DB に接続できないときなど。スレッドを終わらせず、少し待ってやり直す
                log.exception("judge worker error")
                self.stopping.wait(3)

    def _process_next(self) -> None:
        """次の提出を 1 件処理する。無ければ、新しい提出が来るまで少し待つ。"""
        if (sid := claim_next()) is not None:
            try:
                judge_submission(sid)
            except Exception:
                log.exception("failed to judge submission %s", sid)
                with SessionLocal() as db:
                    db.execute(
                        update(Submission).where(Submission.id == sid, Submission.status == JUDGING).values(status=IE)
                    )
                    db.commit()
        elif (sid := next_unfinished()) is not None:
            try:
                finish_submission(sid)
            except Exception:
                log.exception("failed to run the remaining cases of submission %s", sid)
                _save_rest(sid, None)
        else:
            self.arrived.wait(2)
            self.arrived.clear()


worker = JudgeWorker()
