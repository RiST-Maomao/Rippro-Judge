"""ブラウザの JavaScript から呼ぶ API: エディタの構文チェックとコードテスト、残り時間と通知の更新。"""
from __future__ import annotations

import logging
import threading
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .. import config
from ..auth import current_user, is_admin
from ..contest import can_see_contest, can_view_problems, team_of
from ..db import SessionLocal
from ..judge.checker import CheckerError, JudgeSpec
from ..judge.codetest import run_tests, syntax_check
from ..judge.languages import DEFAULT_LANGUAGE, LANGUAGES
from ..judge.scheduler import cpu_lock
from ..judge.worker import CHECKER_FAILURE_MESSAGE, natural_key
from ..models import Contest, Problem
from ..web import contest_status

router = APIRouter(prefix="/api")
log = logging.getLogger("judge")

SYNTAX_CHECK_INTERVAL_SEC = 2.0  # 1 人あたりの構文チェックの最短間隔
TEST_WAIT_SEC = 60  # コードテストが混雑時に順番を待つ最大時間
MAX_STDIN_BYTES = 1024 * 1024

_state_lock = threading.Lock()
_last_syntax_check: dict[str, float] = {}
_running_tests: set[str] = set()


def _requester_key(request: Request) -> str | None:
    """ログイン中のユーザー（または管理者）を表すキー。未ログインなら None。"""
    with SessionLocal() as db:
        user = current_user(request, db)
        if user is not None:
            return f"user:{user.id}"
    return "admin" if is_admin(request) else None


def _error(message: str, status_code: int = 400) -> JSONResponse:
    return JSONResponse({"status": "error", "message": message}, status_code=status_code)


@router.get("/contests/{contest_id}/status")
def api_contest_status(contest_id: int, request: Request):
    """開いたままのページが、残り時間（時刻の変更を含む）と新しいお知らせ・質問を知るための API。"""
    with SessionLocal() as db:
        contest = db.get(Contest, contest_id)
        admin = is_admin(request)
        if not can_see_contest(contest, admin):
            return _error("コンテストが見つかりません。", 404)
        team = team_of(db, current_user(request, db), contest.id)
        return contest_status(db, contest, team, admin)


class SyntaxCheckRequest(BaseModel):
    language: str = DEFAULT_LANGUAGE
    source: str


@router.post("/syntax-check")
def api_syntax_check(body: SyntaxCheckRequest, request: Request):
    if not config.SYNTAX_CHECK_ENABLED:
        return {"status": "disabled"}
    key = _requester_key(request)
    if key is None:
        return _error("ログインしてください。", 401)
    lang = LANGUAGES.get(body.language)
    if lang is None or len(body.source.encode()) > config.MAX_SOURCE_BYTES:
        return _error("言語またはソースコードが不正です。")
    now = time.monotonic()
    with _state_lock:
        if now - _last_syntax_check.get(key, 0) < SYNTAX_CHECK_INTERVAL_SEC:
            return {"status": "busy"}
        _last_syntax_check[key] = now
    # ジャッジ中など CPU が空いていなければ待たずに諦める（次の入力で再チェックされる）
    with cpu_lock.low(timeout=0) as acquired:
        if not acquired:
            return {"status": "busy"}
        diagnostics = syntax_check(lang, body.source)
    return {"status": "ok", "diagnostics": [d.__dict__ for d in diagnostics]}


class CodeTestRequest(BaseModel):
    problem_id: int
    language: str = DEFAULT_LANGUAGE
    source: str
    stdin: str | None = None  # None ならサンプルを全部試す


@router.post("/test")
def api_code_test(body: CodeTestRequest, request: Request):
    key = _requester_key(request)
    if key is None:
        return _error("コードテストを使うにはログインしてください。", 401)
    lang = LANGUAGES.get(body.language)
    if lang is None:
        return _error("言語が不正です。")
    if not body.source.strip():
        return _error("ソースコードが空です。")
    if len(body.source.encode()) > config.MAX_SOURCE_BYTES:
        return _error("ソースコードが大きすぎます。")

    with SessionLocal() as db:
        problem = db.get(Problem, body.problem_id)
        if problem is None:
            return _error("問題が見つかりません。", 404)
        if not can_view_problems(problem.contest, is_admin(request)):
            return _error("コンテスト開始前です。", 403)
        tl, ml = problem.time_limit_ms, problem.memory_limit_mb
        spec = JudgeSpec.of(problem)
        if body.stdin is not None:
            stdin = body.stdin.replace("\r\n", "\n").encode()
            if len(stdin) > MAX_STDIN_BYTES:
                return _error("入力が大きすぎます。")
            cases = [("自由入力", stdin, None)]
        else:
            samples = sorted((c for c in problem.testcases if c.is_sample), key=lambda c: natural_key(c.name))
            if not samples:
                return _error("この問題にはサンプルが登録されていません。")
            cases = [(c.name, c.input_data, c.output_data) for c in samples]

    with _state_lock:
        if key in _running_tests:
            return _error("前のコードテストが実行中です。終わるまで待ってください。", 429)
        _running_tests.add(key)
    try:
        with cpu_lock.low(timeout=TEST_WAIT_SEC) as acquired:
            if not acquired:
                return {"status": "busy", "message": "ジャッジが混雑しています。少し待ってから試してください。"}
            outcome = run_tests(lang, body.source.replace("\r\n", "\n"), tl, ml, cases, spec)
    except CheckerError as e:
        log.exception("code test failed: problem %s", body.problem_id)
        return _error(str(e) if is_admin(request) else CHECKER_FAILURE_MESSAGE)  # 詳細は作問者だけに見せる
    finally:
        with _state_lock:
            _running_tests.discard(key)

    return {
        "status": "ok",
        "compile_ok": outcome.compile_ok,
        "compile_message": outcome.compile_message,
        "results": [r.__dict__ for r in outcome.results],
    }
