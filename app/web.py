"""テンプレート描画などルート共通の処理。"""
from __future__ import annotations

from pathlib import Path

from fastapi import Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from .auth import current_user, is_admin
from .clarifications import inbox_count, published_times, unanswered_counts
from .contest import BEFORE, PHASE_LABELS, RUNNING, can_view_all_submissions, contest_phase, is_practice, team_of
from .judge.checker import JUDGE_MODES
from .judge.languages import LANGUAGES
from .models import DEFAULT_TIME_LIMIT_MS, PENDING_STATUSES, Contest, Team
from .statement import STATEMENT_SECTIONS, render_statement
from .timeutil import fmt_elapsed, fmt_jst, to_epoch_ms, to_input_value, utcnow

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.filters["jst"] = fmt_jst
templates.env.filters["elapsed"] = fmt_elapsed
templates.env.filters["input_dt"] = to_input_value
templates.env.filters["epoch_ms"] = to_epoch_ms
templates.env.filters["statement"] = render_statement
templates.env.globals["PENDING_STATUSES"] = PENDING_STATUSES
templates.env.globals["DEFAULT_TIME_LIMIT_MS"] = DEFAULT_TIME_LIMIT_MS
templates.env.globals["PHASE_LABELS"] = PHASE_LABELS
templates.env.globals["phase_of"] = contest_phase
templates.env.globals["is_practice"] = is_practice
templates.env.globals["can_view_all_submissions"] = can_view_all_submissions
templates.env.globals["LANGUAGES"] = LANGUAGES
templates.env.globals["JUDGE_MODES"] = JUDGE_MODES
templates.env.globals["STATEMENT_SECTIONS"] = STATEMENT_SECTIONS


_STATIC_DIR = Path(__file__).parent / "static"


def static_url(name: str) -> str:
    """更新後に古いファイルがブラウザのキャッシュに残らないよう、更新時刻を付けた URL を返す。"""
    try:
        version = int((_STATIC_DIR / name).stat().st_mtime)
    except OSError:
        version = 0
    return f"/static/{name}?v={version}"


templates.env.globals["static_url"] = static_url


def format_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    return f"{size / 1024:.1f} KB" if size < 1024 ** 2 else f"{size / 1024 ** 2:.1f} MB"


SAMPLE_PREVIEW_LINES = 20
SAMPLE_PREVIEW_BYTES = 1000


def sample_preview(data: bytes) -> dict:
    """大きいサンプルは先頭だけ表示する（2×10^5 個の入力などで問題ページが重くならないように）。"""
    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    truncated = len(lines) > SAMPLE_PREVIEW_LINES or len(data) > SAMPLE_PREVIEW_BYTES
    if truncated:
        head = "\n".join(lines[:SAMPLE_PREVIEW_LINES])
        if len(head) > SAMPLE_PREVIEW_BYTES:
            head = head[:SAMPLE_PREVIEW_BYTES]
        text = head + "\n…"
    return {"text": text, "truncated": truncated, "lines": len(lines), "size": format_size(len(data))}


templates.env.globals["sample_preview"] = sample_preview

EDITABLE_CASE_BYTES = 100_000


def editable_text(data: bytes) -> str | None:
    """作問画面の欄に入れる文字列。大きいものや、文字として読めないものは None（欄では直せない）。"""
    if len(data) > EDITABLE_CASE_BYTES:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


templates.env.filters["editable_text"] = editable_text


def flash(request: Request, message: str, category: str = "info") -> None:
    items = request.session.get("flash", [])
    items.append([category, message])
    request.session["flash"] = items


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def contest_status(db: Session, contest: Contest, team: Team | None, admin: bool) -> dict:
    """残り時間と通知の表示に使う情報。ページに埋め込み、開いている間は contest.js が API から取り直す。"""
    phase = contest_phase(contest)
    target = {BEFORE: contest.start_at, RUNNING: contest.end_at}.get(phase)
    return {
        "phase": phase,
        "now": to_epoch_ms(utcnow()),
        "target": to_epoch_ms(target),  # 開始前なら開始時刻、開催中なら終了時刻
        # 参加者には届いたお知らせ・回答の時刻を、管理者には未回答の質問の数を渡す
        "published": [] if admin else [to_epoch_ms(t) for t in published_times(db, contest, team)],
        "unanswered": unanswered_counts(db).get(contest.id, 0) if admin else None,
    }


def render(request: Request, db: Session, template: str, status_code: int = 200, *, contest=None, **ctx):
    """テンプレートを描画する。contest を渡すと、そのコンテストのナビゲーションとチームを表示する。"""
    user = current_user(request, db)
    admin = is_admin(request)
    team = team_of(db, user, contest.id) if contest is not None else None
    base = {
        "contest": contest,
        "phase": contest_phase(contest) if contest is not None else None,
        "contest_status": contest_status(db, contest, team, admin) if contest is not None else None,
        "user": user,
        "team": team,
        "is_admin": admin,
        "inbox_count": inbox_count(db) if admin and contest is None else 0,  # コンテストの外のメニューにだけ出す
        "flashes": request.session.pop("flash", []),
        "now": utcnow(),
    }
    base.update(ctx)
    return templates.TemplateResponse(request, template, base, status_code=status_code)
