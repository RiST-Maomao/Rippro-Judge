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

from sqlalchemy import select, update

from ..db import SessionLocal
from ..models import AC, CE, IE, JUDGING, MLE, RE, TLE, WA, WJ, Problem, Submission, SubmissionResult
from ..timeutil import utcnow
from .checker import SPECIAL, CheckerError, Judge, JudgeSpec, rejected_samples
from .codetest import display_text
from .languages import LANGUAGES, Language
from .sandbox import Workspace, compile_in, execute
from .scheduler import cpu_lock

log = logging.getLogger("judge")
# 判定プログラムの不具合の詳細（ソースの一部が含まれうる）は参加者に見せずログにだけ残す
CHECKER_FAILURE_MESSAGE = "判定プログラムでエラーが発生しました。運営に連絡してください。"


def natural_key(name: str) -> list[str | int]:
    """並べ替えに使う。数字は数として比べる（2 の次に 10 が来る）。"""
    return [int(t) if i % 2 else t for i, t in enumerate(re.split(r"([0-9]+)", name))]


def case_args(cases) -> list[tuple[str, bytes, bytes]]:
    """Testcase を、実行する順に並べた (テスト名, 入力, 出力) にする。"""
    return [(c.file_name, c.input_data, c.output_data) for c in sorted(cases, key=lambda c: natural_key(c.name))]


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
    # 作問者にだけ見せる情報
    output: bytes = b""  # AC 以外になったケースの出力
    checker_message: str = ""  # そのケースでの、判定プログラムのメッセージ
    checker_error: str = ""  # 判定プログラムの不具合の詳細
    rejected_samples: list[tuple[str, str]] = field(default_factory=list)  # 出力例が不正解になったサンプル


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
    except CheckerError as e:
        log.exception("checker compile failed")
        return JudgeOutcome(status=IE, compile_message=CHECKER_FAILURE_MESSAGE, checker_error=str(e))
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
            reason = ""
            if res.status == "OK":
                try:
                    ok, reason = judge.accepts(ws, input_data, res.output, expected)
                    status = AC if ok else WA
                except CheckerError as e:
                    log.exception("checker failed on case %s", name)
                    return JudgeOutcome(
                        status=IE, compile_message=CHECKER_FAILURE_MESSAGE, checker_error=f"ケース {name}: {e}",
                    )
            else:
                status = {"TLE": TLE, "MLE": MLE}.get(res.status, RE)
            outcome.cases.append(CaseResult(name, status, res.time_ms, res.memory_kb))
            outcome.time_ms = max(outcome.time_ms or 0, res.time_ms)
            outcome.memory_kb = max(outcome.memory_kb or 0, res.memory_kb)
            if status != AC:
                outcome.status = status
                outcome.output, outcome.checker_message = res.output, reason
                break
        return outcome


def _judge_args(problem: Problem) -> tuple[int, int, list[tuple[str, bytes, bytes]], JudgeSpec]:
    """judge_source に渡す、問題ごとの引数（制限・ケース・判定方法）。"""
    return problem.time_limit_ms, problem.memory_limit_mb, case_args(problem.testcases), JudgeSpec.of(problem)


def _judge(language: str, source: str, args: tuple, samples=()) -> JudgeOutcome:
    """samples を渡すと、その出力が判定プログラムで正解になるかを先に確かめる。"""
    lang = LANGUAGES.get(language)
    if lang is None:
        return JudgeOutcome(status=IE, compile_message=f"未対応の言語です: {language}")
    try:
        with cpu_lock.high():  # コードテスト・構文チェックより優先する
            if samples and (rejected := rejected_samples(args[-1].checker_source, samples)):
                return JudgeOutcome(status=WA, rejected_samples=rejected)
            return judge_source(lang, source, *args)
    except CheckerError as e:
        return JudgeOutcome(status=IE, compile_message=CHECKER_FAILURE_MESSAGE, checker_error=str(e))
    except Exception as e:  # ジャッジ環境側の問題
        log.exception("judge failed")
        return JudgeOutcome(status=IE, compile_message=f"内部エラー: {e}")


def judge_submission(submission_id: int) -> None:
    with SessionLocal() as db:
        sub = db.get(Submission, submission_id)
        if sub is None:
            return
        language, source, args = sub.language, sub.source, _judge_args(sub.problem)

    outcome = _judge(language, source, args)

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


def check_solution(problem_id: int) -> None:
    """AC チェック: 模範解答を、提出と同じように全ケース（サンプルを含む）で判定して結果を記録する。

    特別ジャッジでは、サンプルの出力例が正解になるかも確かめる（ほかの判定方法では、模範解答の出力と比べれば分かる）。
    """
    with SessionLocal() as db:
        problem = db.get(Problem, problem_id)
        if problem is None:
            return
        language, source, args = problem.solution_language, problem.solution_source, _judge_args(problem)
        special = problem.judge_mode == SPECIAL
        samples = case_args(c for c in problem.testcases if c.is_sample) if special else []

    outcome = _judge(language, source, args, samples)
    cases = args[2]
    result = {
        "total": len(cases),
        "samples": len(samples),
        "rejected_samples": outcome.rejected_samples,
        "time_ms": outcome.time_ms,
        "memory_kb": outcome.memory_kb,
        "message": outcome.checker_error or outcome.compile_message,
    }
    if outcome.cases and outcome.status != AC:  # 最後に実行したケースで AC 以外になった
        name, input_data, expected = cases[len(outcome.cases) - 1]
        result["failed"] = {
            "name": name,
            "number": len(outcome.cases),
            "input": display_text(input_data),
            "output": display_text(outcome.output),
        }
        if not special:
            result["failed"]["expected"] = display_text(expected)
        elif outcome.checker_message:  # 登録されている出力は使わないので、代わりに見せる
            result["failed"]["message"] = outcome.checker_message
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


def _claim(model, status) -> int | None:
    """WJ のものを 1 件取り出して JUDGING にする。"""
    with SessionLocal() as db:
        item_id = db.scalars(select(model.id).where(status == WJ).order_by(model.id).limit(1)).first()
        if item_id is None:
            return None
        res = db.execute(update(model).where(model.id == item_id, status == WJ).values({status: JUDGING}))
        db.commit()
        return item_id if res.rowcount == 1 else None


def run_next() -> bool:
    """待っているものを 1 件処理する。無ければ False。"""
    for model, status, run in _QUEUES:
        item_id = _claim(model, status)
        if item_id is None:
            continue
        try:
            run(item_id)
        except Exception:
            log.exception("failed to judge %s %s", model.__tablename__, item_id)
            with SessionLocal() as db:
                db.execute(update(model).where(model.id == item_id, status == JUDGING).values({status: IE}))
                db.commit()
        return True
    return False


def reset_stuck() -> None:
    """前回の停止時にジャッジ途中だったものを WJ に戻す。"""
    with SessionLocal() as db:
        for model, status, _ in _QUEUES:
            db.execute(update(model).where(status == JUDGING).values({status: WJ}))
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
                found = run_next()
            except Exception:  # DB に接続できないなど
                log.exception("failed to fetch the next item")
                self._stop.wait(3)
                continue
            if not found:
                self._wake.wait(2)
                self._wake.clear()


worker = JudgeWorker()
