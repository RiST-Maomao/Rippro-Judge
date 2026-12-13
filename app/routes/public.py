"""参加者向けの画面: トップ・問題・提出・順位表。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config
from ..auth import current_team, current_user, is_admin
from ..contest import can_submit, can_view_problems, get_contest, list_problems
from ..db import get_db
from ..judge.languages import DEFAULT_LANGUAGE, LANGUAGES
from ..judge.worker import worker
from ..judge.worker import natural_key
from ..models import AC, Problem, ProblemAsset, Submission, Testcase
from ..standings import compute_standings
from ..web import flash, redirect, render

router = APIRouter()


@router.api_route("/", methods=["GET", "HEAD"])
def home(request: Request, db: Session = Depends(get_db)):
    return render(request, db, "home.html")


def _require_team(request: Request, db: Session):
    """提出にはログインとチーム所属が必要。(user, team, リダイレクト) を返す。"""
    user = current_user(request, db)
    if user is None:
        flash(request, "提出するにはログインしてください。", "warn")
        return None, None, redirect("/login")
    if user.team is None:
        flash(request, "提出するにはチームを作成するか、チームに参加してください。", "warn")
        return user, None, redirect("/")
    return user, user.team, None


def _solved_ids(db: Session, team) -> set[int]:
    if team is None:
        return set()
    q = select(Submission.problem_id).where(Submission.team_id == team.id, Submission.status == AC)
    return set(db.scalars(q))


@router.get("/problems")
def problems(request: Request, db: Session = Depends(get_db)):
    contest = get_contest(db)
    if not can_view_problems(contest, is_admin(request)):
        flash(request, "問題はコンテスト開始後に公開されます。", "warn")
        return redirect("/")
    team = current_team(request, db)
    return render(
        request, db, "problems.html", problems=list_problems(db), solved=_solved_ids(db, team)
    )


@router.get("/problems/{problem_id}")
def problem_detail(problem_id: int, request: Request, db: Session = Depends(get_db)):
    contest = get_contest(db)
    if not can_view_problems(contest, is_admin(request)):
        flash(request, "問題はコンテスト開始後に公開されます。", "warn")
        return redirect("/")
    problem = db.get(Problem, problem_id)
    if problem is None:
        raise HTTPException(404)
    samples = sorted((c for c in problem.testcases if c.is_sample), key=lambda c: natural_key(c.name))
    return render(request, db, "problem.html", problem=problem, samples=samples)


@router.get("/problems/{problem_id}/samples/{case_id}/{kind}.txt")
def sample_file(problem_id: int, case_id: int, kind: str, request: Request, db: Session = Depends(get_db)):
    """サンプルの入力・出力のダウンロード（サンプル以外のケースは返さない）。"""
    if not can_view_problems(get_contest(db), is_admin(request)):
        raise HTTPException(404)
    case = db.get(Testcase, case_id)
    if case is None or case.problem_id != problem_id or not case.is_sample or kind not in ("input", "output"):
        raise HTTPException(404)
    data = case.input_data if kind == "input" else case.output_data
    return Response(data, media_type="text/plain; charset=utf-8", headers={"Cache-Control": "private, no-cache"})


@router.get("/problems/{problem_id}/assets/{name}")
def problem_asset(problem_id: int, name: str, request: Request, db: Session = Depends(get_db)):
    """問題文の画像。問題と同じく、コンテスト開始前は管理者にしか見えない。"""
    if not can_view_problems(get_contest(db), is_admin(request)):
        raise HTTPException(404)
    asset = db.scalars(
        select(ProblemAsset).where(ProblemAsset.problem_id == problem_id, ProblemAsset.name == name)
    ).first()
    if asset is None:
        raise HTTPException(404)
    return Response(
        asset.data,
        media_type=asset.content_type,
        headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/submit")
def submit_form(request: Request, problem_id: int | None = None, db: Session = Depends(get_db)):
    _, _, r = _require_team(request, db)
    if r:
        return r
    contest = get_contest(db)
    if not can_view_problems(contest, is_admin(request)):
        flash(request, "コンテスト開始前です。", "warn")
        return redirect("/")
    return render(
        request, db, "submit.html", problems=list_problems(db), selected=problem_id, source=""
    )


@router.post("/submit")
async def submit(
    request: Request,
    problem_id: int = Form(...),
    language: str = Form(DEFAULT_LANGUAGE),
    source: str = Form(""),
    source_file: UploadFile | None = File(None),
    db: Session = Depends(get_db),
):
    user, team, r = _require_team(request, db)
    if r:
        return r
    contest = get_contest(db)
    if not can_submit(contest, is_admin(request)):
        flash(request, "現在は提出できません（コンテスト時間外です）。", "error")
        return redirect("/")
    problem = db.get(Problem, problem_id)
    if problem is None or language not in LANGUAGES:
        flash(request, "問題または言語が不正です。", "error")
        return redirect("/submit")

    if source_file is not None and source_file.filename:
        raw = await source_file.read(config.MAX_SOURCE_BYTES + 1)
        source = raw.decode("utf-8", errors="replace").lstrip("﻿")
    source = source.replace("\r\n", "\n")

    error = None
    if not source.strip():
        error = "ソースコードが空です。"
    elif len(source.encode("utf-8")) > config.MAX_SOURCE_BYTES:
        error = f"ソースコードが大きすぎます（上限 {config.MAX_SOURCE_BYTES // 1024} KB）。"
    if error:
        flash(request, error, "error")
        return render(
            request, db, "submit.html", status_code=400,
            problems=list_problems(db), selected=problem_id, source=source,
        )

    sub = Submission(team_id=team.id, user_id=user.id, problem_id=problem.id, language=language, source=source)
    db.add(sub)
    db.commit()
    worker.wake()
    return redirect(f"/submissions/{sub.id}")


@router.get("/submissions")
def my_submissions(request: Request, db: Session = Depends(get_db)):
    _, team, r = _require_team(request, db)
    if r:
        return r
    subs = db.scalars(
        select(Submission)
        .where(Submission.team_id == team.id)
        .order_by(Submission.id.desc())
        .limit(300)
    ).all()
    return render(request, db, "submissions.html", submissions=subs, title="チームの提出")


@router.get("/submissions/{submission_id}")
def submission_detail(submission_id: int, request: Request, db: Session = Depends(get_db)):
    sub = db.get(Submission, submission_id)
    team = current_team(request, db)
    if sub is None or not (is_admin(request) or (team is not None and team.id == sub.team_id)):
        raise HTTPException(404)
    return render(request, db, "submission.html", sub=sub)


@router.get("/standings")
def standings(request: Request, db: Session = Depends(get_db)):
    problems, rows = compute_standings(db)
    return render(request, db, "standings.html", problems=problems, rows=rows)
