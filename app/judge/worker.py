"""ジャッジのワーカー。

Render 無料プランでは Background Worker が使えないため、Web サーバーと同じプロセス内の
スレッドで 1 件ずつ順番にジャッジする。提出は DB の status=WJ を「キュー」として扱うので、
サーバーが再起動しても未ジャッジの提出は失われない。
※ uvicorn のワーカー数は 1 にすること（複数にしても二重ジャッジはしないが CPU を奪い合う）。
"""
from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass, field

from sqlalchemy import and_, case, select, update

from ..db import SessionLocal
from ..models import (
    AC, CE, IE, JUDGING, MLE, RE, TLE, WA, WJ, Contest, Problem, Submission, SubmissionResult,
)
from ..timeutil import utcnow
from .checker import CheckerError, Judge, JudgeSpec
from .languages import LANGUAGES, Language
from .sandbox import Workspace, compile_in, execute
from .scheduler import cpu_lock

log = logging.getLogger("judge")
# 判定プログラムの不具合の詳細（ソースの一部が含まれうる）は参加者に見せずログにだけ残す
CHECKER_FAILURE_MESSAGE = "判定プログラムでエラーが発生しました。運営に連絡してください。"


def natural_key(name: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name)]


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


def judge_source(
    lang: Language,
    source: str,
    time_limit_ms: int,
    memory_limit_mb: int,
    testcases: list[tuple[str, bytes, bytes]],
    spec: JudgeSpec = JudgeSpec(),
) -> JudgeOutcome:
    """ソースをコンパイルし、テストケースを順に実行して判定する。

    最初に AC 以外になった時点で打ち切る（Render 無料プランの少ない CPU を節約するため）。
    """
    if not testcases:
        return JudgeOutcome(status=IE, compile_message="テストケースが登録されていません。")
    try:
        judge = Judge(spec)
    except CheckerError:
        log.exception("checker compile failed")
        return JudgeOutcome(status=IE, compile_message=CHECKER_FAILURE_MESSAGE)
    with Workspace() as ws:
        ws.write_source(lang.source_name, source)
        message = ""
        if lang.compile_cmd:
            ok, message = compile_in(ws, lang.compile_cmd, env=lang.env)
            if not ok:
                return JudgeOutcome(status=CE, compile_message=message)

        outcome = JudgeOutcome(status=AC, compile_message=message, time_ms=0, memory_kb=0)
        for name, input_data, expected in testcases:
            res = execute(ws, lang, input_data, time_limit_ms, memory_limit_mb)
            if res.status == "OK":
                try:
                    status = AC if judge.accepts(ws, input_data, res.output, expected) else WA
                except CheckerError:
                    log.exception("checker failed on case %s", name)
                    return JudgeOutcome(status=IE, compile_message=CHECKER_FAILURE_MESSAGE)
            else:
                status = {"TLE": TLE, "MLE": MLE}.get(res.status, RE)
            outcome.cases.append(CaseResult(name, status, res.time_ms, res.memory_kb))
            outcome.time_ms = max(outcome.time_ms or 0, res.time_ms)
            outcome.memory_kb = max(outcome.memory_kb or 0, res.memory_kb)
            if status != AC:
                outcome.status = status
                break
        return outcome


def judge_submission(submission_id: int) -> None:
    with SessionLocal() as db:
        sub = db.get(Submission, submission_id)
        if sub is None:
            return
        problem = sub.problem
        lang = LANGUAGES.get(sub.language)
        cases = sorted(problem.testcases, key=lambda c: natural_key(c.name))
        case_data = [(c.name, c.input_data, c.output_data) for c in cases]
        source, tl, ml = sub.source, problem.time_limit_ms, problem.memory_limit_mb
        spec = JudgeSpec.of(problem)

    if lang is None:
        outcome = JudgeOutcome(status=IE, compile_message=f"未対応の言語です: {sub.language}")
    else:
        try:
            with cpu_lock.high():  # コードテスト・構文チェックより優先する
                outcome = judge_source(lang, source, tl, ml, case_data, spec)
        except Exception as e:  # ジャッジ環境側の問題
            log.exception("judge failed: submission %s", submission_id)
            outcome = JudgeOutcome(status=IE, compile_message=f"内部エラー: {e}")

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
        for c in outcome.cases:
            sub.results.append(SubmissionResult(
                testcase_name=c.name, status=c.status, time_ms=c.time_ms, memory_kb=c.memory_kb
            ))
        db.commit()
    log.info("submission %s judged: %s", submission_id, outcome.status)


def claim_next() -> int | None:
    """WJ の提出を 1 件取り出して JUDGING にする。

    終了したコンテストへの練習提出は、開催中のコンテストのジャッジを待たせないよう後回しにする。
    """
    practice = and_(Contest.end_at.is_not(None), Submission.submitted_at >= Contest.end_at)
    with SessionLocal() as db:
        sid = db.scalars(
            select(Submission.id)
            .join(Problem, Problem.id == Submission.problem_id)
            .join(Contest, Contest.id == Problem.contest_id)
            .where(Submission.status == WJ)
            .order_by(case((practice, 1), else_=0), Submission.id)
            .limit(1)
        ).first()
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
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        reset_stuck()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="judge-worker", daemon=True)
        self._thread.start()
        log.info("judge worker started")

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def wake(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                sid = claim_next()
            except Exception:
                log.exception("failed to fetch submission")
                self._stop.wait(3)
                continue
            if sid is None:
                self._wake.wait(2)
                self._wake.clear()
                continue
            try:
                judge_submission(sid)
            except Exception:
                log.exception("failed to judge submission %s", sid)
                with SessionLocal() as db:
                    db.execute(update(Submission).where(Submission.id == sid).values(status=IE))
                    db.commit()


worker = JudgeWorker()
