"""参加者向けの画面: コンテスト一覧・コンテストのトップ・問題・提出・順位表。

URL はコンテストごとに /contests/{id}/... に分かれる。問題・提出はコンテストをまたいで一意な id を持つので
/problems/{id} と /submissions/{id} のまま（所属コンテストは問題から分かる）。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config
from ..auth import current_user, is_admin
from ..contest import (
    can_see_contest, can_submit, can_view_problems, count_problems, group_contests, list_contests, list_problems,
    list_samples, team_of,
)
from ..db import get_db
from ..judge.languages import DEFAULT_LANGUAGE, LANGUAGES
from ..judge.worker import worker
from ..models import AC, Contest, Problem, ProblemAsset, Submission, TeamMember, Testcase
from ..standings import compute_standings
from ..web import flash, redirect, render

router = APIRouter()


# ---------- コンテスト一覧・トップ ----------

@router.api_route("/", methods=["GET", "HEAD"])
def home(request: Request, db: Session = Depends(get_db)):
    admin = is_admin(request)
    return render(
        request, db, "contests.html", groups=group_contests(list_contests(db, admin)),
        problem_counts=count_problems(db) if admin else {},
    )


def get_visible_contest(db: Session, request: Request, contest_id: int) -> Contest:
    contest = db.get(Contest, contest_id)
    if not can_see_contest(contest, is_admin(request)):
        raise HTTPException(404)
    return contest


@router.get("/contests/{contest_id}")
def contest_top(contest_id: int, request: Request, db: Session = Depends(get_db)):
    contest = get_visible_contest(db, request, contest_id)
    return render(request, db, "home.html", contest=contest)


def _legacy_redirect(request: Request, db: Session, path: str):
    """コンテストが 1 つだった頃の URL（/problems など）。公開中のコンテストが 1 つならそこへ移す。"""
    contests = list_contests(db, admin=False)
    if len(contests) == 1:
        return redirect(f"/contests/{contests[0].id}{path}")
    return redirect("/")


@router.get("/problems")
def legacy_problems(request: Request, db: Session = Depends(get_db)):
    return _legacy_redirect(request, db, "/problems")


@router.get("/submit")
def legacy_submit(request: Request, db: Session = Depends(get_db)):
    return _legacy_redirect(request, db, "/submit")


@router.get("/submissions")
def legacy_submissions(request: Request, db: Session = Depends(get_db)):
    return _legacy_redirect(request, db, "/submissions")


@router.get("/standings")
def legacy_standings(request: Request, db: Session = Depends(get_db)):
    return _legacy_redirect(request, db, "/standings")


# ---------- 問題 ----------

def _require_team(request: Request, db: Session, contest: Contest):
    """提出にはログインとそのコンテストのチームへの所属が必要。(user, team, リダイレクト) を返す。"""
    user = current_user(request, db)
    if user is None:
        flash(request, "提出するにはログインしてください。", "warn")
        return None, None, redirect("/login")
    team = team_of(db, user, contest.id)
    if team is None:
        flash(request, "提出するにはこのコンテストでチームを作成するか、チームに参加してください。", "warn")
        return user, None, redirect(f"/contests/{contest.id}")
    return user, team, None


def _solved_ids(db: Session, team) -> set[int]:
    if team is None:
        return set()
    q = select(Submission.problem_id).where(Submission.team_id == team.id, Submission.status == AC)
    return set(db.scalars(q))


def _guard_problems(request: Request, contest: Contest):
    if not can_view_problems(contest, is_admin(request)):
        flash(request, "問題はコンテスト開始後に公開されます。", "warn")
        return redirect(f"/contests/{contest.id}")
    return None


@router.get("/contests/{contest_id}/problems")
def problems(contest_id: int, request: Request, db: Session = Depends(get_db)):
    contest = get_visible_contest(db, request, contest_id)
    if r := _guard_problems(request, contest):
        return r
    team = team_of(db, current_user(request, db), contest.id)
    return render(
        request, db, "problems.html", contest=contest,
        problems=list_problems(db, contest.id), solved=_solved_ids(db, team),
    )


def _get_problem(db: Session, request: Request, problem_id: int) -> Problem:
    problem = db.get(Problem, problem_id)
    if problem is None or not can_see_contest(problem.contest, is_admin(request)):
        raise HTTPException(404)
    return problem


@router.get("/problems/{problem_id}")
def problem_detail(problem_id: int, request: Request, db: Session = Depends(get_db)):
    problem = _get_problem(db, request, problem_id)
    if r := _guard_problems(request, problem.contest):
        return r
    return render(
        request, db, "problem.html", contest=problem.contest, problem=problem, samples=list_samples(db, problem_id),
    )


@router.get("/problems/{problem_id}/samples/{case_id}/{kind}.txt")
def sample_file(problem_id: int, case_id: int, kind: str, request: Request, db: Session = Depends(get_db)):
    """サンプルの入力・出力のダウンロード（サンプル以外のケースは返さない）。"""
    problem = _get_problem(db, request, problem_id)
    if not can_view_problems(problem.contest, is_admin(request)):
        raise HTTPException(404)
    case = db.get(Testcase, case_id)
    if case is None or case.problem_id != problem_id or not case.is_sample or kind not in ("input", "output"):
        raise HTTPException(404)
    data = case.input_data if kind == "input" else case.output_data
    return Response(data, media_type="text/plain; charset=utf-8", headers={"Cache-Control": "private, no-cache"})


@router.get("/problems/{problem_id}/assets/{name}")
def problem_asset(problem_id: int, name: str, request: Request, db: Session = Depends(get_db)):
    """問題文の画像。問題と同じく、コンテスト開始前は管理者にしか見えない。"""
    problem = _get_problem(db, request, problem_id)
    if not can_view_problems(problem.contest, is_admin(request)):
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


# ---------- 提出 ----------

@router.get("/contests/{contest_id}/submit")
def submit_form(contest_id: int, request: Request, problem_id: int | None = None, db: Session = Depends(get_db)):
    contest = get_visible_contest(db, request, contest_id)
    _, _, r = _require_team(request, db, contest)
    if r:
        return r
    if r := _guard_problems(request, contest):
        return r
    return render(
        request, db, "submit.html", contest=contest,
        problems=list_problems(db, contest.id), selected=problem_id, source="",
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
    problem = _get_problem(db, request, problem_id)
    contest = problem.contest
    user, team, r = _require_team(request, db, contest)
    if r:
        return r
    if not can_submit(contest, is_admin(request)):
        flash(request, "現在は提出できません（コンテスト時間外です）。", "error")
        return redirect(f"/contests/{contest.id}")
    if language not in LANGUAGES:
        flash(request, "言語が不正です。", "error")
        return redirect(f"/contests/{contest.id}/submit")

    if source_file is not None and source_file.filename:
        raw = await source_file.read(config.MAX_SOURCE_BYTES + 1)
        source = raw.decode("utf-8", errors="replace").lstrip("\ufeff")
    source = source.replace("\r\n", "\n")

    error = None
    if not source.strip():
        error = "ソースコードが空です。"
    elif len(source.encode("utf-8")) > config.MAX_SOURCE_BYTES:
        error = f"ソースコードが大きすぎます（上限 {config.MAX_SOURCE_BYTES // 1024} KB）。"
    if error:
        flash(request, error, "error")
        return render(
            request, db, "submit.html", status_code=400, contest=contest,
            problems=list_problems(db, contest.id), selected=problem_id, source=source,
        )

    sub = Submission(team_id=team.id, user_id=user.id, problem_id=problem.id, language=language, source=source)
    db.add(sub)
    db.commit()
    worker.wake()
    return redirect(f"/submissions/{sub.id}")


@router.get("/contests/{contest_id}/submissions")
def my_submissions(contest_id: int, request: Request, db: Session = Depends(get_db)):
    contest = get_visible_contest(db, request, contest_id)
    _, team, r = _require_team(request, db, contest)
    if r:
        return r
    subs = db.scalars(
        select(Submission)
        .where(Submission.team_id == team.id)
        .order_by(Submission.id.desc())
        .limit(300)
    ).all()
    return render(request, db, "submissions.html", contest=contest, submissions=subs, title="チームの提出")


@router.get("/submissions/{submission_id}")
def submission_detail(submission_id: int, request: Request, db: Session = Depends(get_db)):
    sub = db.get(Submission, submission_id)
    if sub is None:
        raise HTTPException(404)
    if not is_admin(request):
        user = current_user(request, db)
        member = user is not None and db.scalars(
            select(TeamMember.id).where(TeamMember.team_id == sub.team_id, TeamMember.user_id == user.id)
        ).first()
        if not member:
            raise HTTPException(404)
    return render(request, db, "submission.html", contest=sub.problem.contest, sub=sub)


# ---------- 順位表 ----------

@router.get("/contests/{contest_id}/standings")
def standings(contest_id: int, request: Request, db: Session = Depends(get_db)):
    contest = get_visible_contest(db, request, contest_id)
    problems, rows = compute_standings(db, contest)
    return render(request, db, "standings.html", contest=contest, problems=problems, rows=rows)
