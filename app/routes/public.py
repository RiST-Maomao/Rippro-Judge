"""参加者向けの画面: ホーム・コンテスト一覧・コンテストのトップ・問題・解説・提出・お知らせと質問・順位表。

URL はコンテストごとに /contests/{id}/... に分かれる。問題・提出はコンテストをまたいで一意な id を持つので
/problems/{id} と /submissions/{id} のまま（所属コンテストは問題から分かる）。
"""
from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from .. import config
from ..auth import current_user, is_admin
from ..clarifications import announcements, pick_problem, visible_clarifications
from ..contest import (
    ENDED, RUNNING, can_see_contest, can_submit, can_view_all_submissions, can_view_editorial, can_view_problems, contest_phase,
    count_problems, freeze_time, group_contests, is_frozen, list_contests, list_problems, list_samples, team_of,
)
from ..db import get_db
from ..judge.languages import DEFAULT_LANGUAGE, LANGUAGES
from ..judge.worker import worker
from ..models import (
    AC, PENDING_STATUSES, Clarification, Contest, Problem, ProblemAsset, Submission, TeamMember, Testcase,
)
from ..standings import compute_standings
from ..statement import STATEMENT_SECTIONS
from ..timeutil import to_epoch_ms, utcnow
from ..web import flash, redirect, render

router = APIRouter()

HOME_ANNOUNCEMENTS = 3  # コンテストのトップに表示するお知らせの数
MAX_QUESTION_CHARS = 2000


# ---------- ホーム・コンテスト一覧・コンテストのトップ ----------

@router.api_route("/", methods=["GET", "HEAD"])
def home(request: Request, db: Session = Depends(get_db)):
    """ホーム。管理者にも、参加者から見えるコンテストだけを出す。"""
    groups = group_contests(list_contests(db, admin=False))
    user = current_user(request, db)
    return render(
        request, db, "top.html", groups=groups, now_ms=to_epoch_ms(utcnow()),
        joined={c.id for c in groups[RUNNING] if team_of(db, user, c.id)},
    )


@router.get("/terms")
def terms(request: Request, db: Session = Depends(get_db)):
    return render(request, db, "terms.html", contact=config.CONTACT)


@router.get("/privacy")
def privacy(request: Request, db: Session = Depends(get_db)):
    return render(request, db, "privacy.html", contact=config.CONTACT)


@router.get("/contests")
def contest_list(request: Request, db: Session = Depends(get_db)):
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
    return render(
        request, db, "home.html", contest=contest, announcements=announcements(db, contest, HOME_ANNOUNCEMENTS),
    )


def _legacy_redirect(request: Request, db: Session, path: str):
    """コンテストが 1 つだった頃の URL（/problems など）。公開中のコンテストが 1 つならそこへ移す。"""
    contests = list_contests(db, admin=False)
    if len(contests) == 1:
        return redirect(f"/contests/{contests[0].id}{path}")
    return redirect("/contests")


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

def _require_team(request: Request, db: Session, contest: Contest, action: str = "提出する"):
    """提出や質問にはログインとそのコンテストのチームへの所属が必要。(user, team, リダイレクト) を返す。"""
    user = current_user(request, db)
    if user is None:
        flash(request, f"{action}にはログインしてください。", "warn")
        return None, None, redirect("/login")
    team = team_of(db, user, contest.id)
    if team is None:
        flash(request, f"{action}にはこのコンテストでチームを作成するか、チームに参加してください。", "warn")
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
        show_editorial=can_view_editorial(contest, is_admin(request)),
    )


def _get_problem(db: Session, request: Request, problem_id: int) -> Problem:
    problem = db.get(Problem, problem_id)
    if problem is None or not can_see_contest(problem.contest, is_admin(request)):
        raise HTTPException(404)
    return problem


def _can_see_submission(request: Request, db: Session, sub: Submission) -> bool:
    """提出を見られるのは、提出したチームのメンバーと管理者だけ。コンテストが終わったら、ログインしている人は全員。"""
    if is_admin(request):
        return True
    user = current_user(request, db)
    if user is None:
        return False
    return can_view_all_submissions(sub.problem.contest) or db.scalars(
        select(TeamMember.id).where(TeamMember.team_id == sub.team_id, TeamMember.user_id == user.id)
    ).first() is not None


@router.get("/problems/{problem_id}")
def problem_detail(
    problem_id: int, request: Request, from_id: int | None = Query(None, alias="from"), db: Session = Depends(get_db),
):
    """問題ページ。?from=提出番号 を付けると、その提出のコードをエディタに入れた状態で開く。"""
    problem = _get_problem(db, request, problem_id)
    contest = problem.contest
    if r := _guard_problems(request, contest):
        return r
    from_sub = db.get(Submission, from_id) if from_id is not None else None
    if from_sub is not None and (from_sub.problem_id != problem.id or not _can_see_submission(request, db, from_sub)):
        from_sub = None
    return render(
        request, db, "problem.html", contest=contest, problem=problem, samples=list_samples(db, problem_id),
        from_sub=from_sub, show_editorial=can_view_editorial(contest, is_admin(request)),
    )


@router.get("/problems/{problem_id}/editorial")
def problem_editorial(problem_id: int, request: Request, db: Session = Depends(get_db)):
    problem = _get_problem(db, request, problem_id)
    if not problem.editorial.strip() or not can_view_editorial(problem.contest, is_admin(request)):
        raise HTTPException(404)
    return render(request, db, "editorial.html", contest=problem.contest, problem=problem)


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


def _only_in_editorial(db: Session, problem: Problem, name: str) -> bool:
    """解説にだけ使う画像か（解説と同じく、コンテストが終わるまで見せない）。"""
    if name not in problem.editorial:
        return False
    notes = db.scalars(select(Testcase.note).where(Testcase.problem_id == problem.id, Testcase.is_sample.is_(True)))
    return not any(name in text for text in [*(getattr(problem, key) for key in STATEMENT_SECTIONS), *notes])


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
    if not can_view_editorial(problem.contest, is_admin(request)) and _only_in_editorial(db, problem, name):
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
def submit(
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
        raw = source_file.file.read(config.MAX_SOURCE_BYTES + 1)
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


MAX_LISTED_SUBMISSIONS = 300


@router.get("/contests/{contest_id}/submissions/all")
def everyones_submissions(
    contest_id: int, request: Request, problem_id: str = "", ac: bool = False, db: Session = Depends(get_db),
):
    """終了したコンテストの、全チームの提出。問題と、AC だけかどうかで絞り込める。"""
    contest = get_visible_contest(db, request, contest_id)
    if not can_view_all_submissions(contest):
        raise HTTPException(404)
    if current_user(request, db) is None and not is_admin(request):
        flash(request, "ほかのチームの提出を見るにはログインしてください。", "warn")
        return redirect("/login")
    problem = pick_problem(db, contest, problem_id)
    q = select(Submission).join(Problem).where(Problem.contest_id == contest.id)
    if problem is not None:
        q = q.where(Submission.problem_id == problem.id)
    if ac:
        q = q.where(Submission.status == AC)
    subs = db.scalars(
        q.options(defer(Submission.source), defer(Submission.compile_message))
        .order_by(Submission.id.desc()).limit(MAX_LISTED_SUBMISSIONS)
    ).all()
    return render(
        request, db, "submissions.html", contest=contest, submissions=subs, title="みんなの提出", show_team=True,
        filters={"problem_id": problem.id if problem else None, "ac": ac}, problems=list_problems(db, contest.id),
        limit=MAX_LISTED_SUBMISSIONS,
    )


@router.get("/submissions/{submission_id}")
def submission_detail(submission_id: int, request: Request, db: Session = Depends(get_db)):
    sub = db.get(Submission, submission_id)
    if sub is None or not _can_see_submission(request, db, sub):
        raise HTTPException(404)
    contest = sub.problem.contest
    refresh_sec = None  # 自動で更新する間隔
    if sub.status in PENDING_STATUSES:
        refresh_sec = 2
    elif sub.cases_left:  # 残りのケースはすぐ終わることが多い。長くかかっていたら間隔を空ける
        refresh_sec = 3 if utcnow() - sub.judged_at < timedelta(seconds=20) else 15
    return render(
        request, db, "submission.html", contest=contest, sub=sub, can_resubmit=can_submit(contest, is_admin(request)),
        refresh_sec=refresh_sec,
    )


# ---------- お知らせ・質問 ----------

@router.get("/contests/{contest_id}/clarifications")
def clarifications(contest_id: int, request: Request, problem_id: str = "", db: Session = Depends(get_db)):
    contest = get_visible_contest(db, request, contest_id)
    team = team_of(db, current_user(request, db), contest.id)
    # 開始前は問題の数や名前が分からないよう、問題の選択肢と問題名を出さない
    visible = can_view_problems(contest, is_admin(request))
    return render(
        request, db, "clarifications.html", contest=contest, items=visible_clarifications(db, contest, team),
        problems=list_problems(db, contest.id) if visible else [], selected=problem_id,
        max_chars=MAX_QUESTION_CHARS,
    )


@router.post("/contests/{contest_id}/clarifications")
def ask_question(
    contest_id: int, request: Request, body: str = Form(""), problem_id: str = Form(""),
    db: Session = Depends(get_db),
):
    contest = get_visible_contest(db, request, contest_id)
    user, team, r = _require_team(request, db, contest, "質問する")
    if r:
        return r
    back = redirect(f"/contests/{contest.id}/clarifications")
    body = body.replace("\r\n", "\n").strip()
    if contest_phase(contest) == ENDED:
        flash(request, "コンテストが終了したため、質問は受け付けていません。", "error")
        return back
    if not body or len(body) > MAX_QUESTION_CHARS:
        flash(request, f"質問は 1〜{MAX_QUESTION_CHARS} 文字で入力してください。", "error")
        return back
    problem = pick_problem(db, contest, problem_id) if can_view_problems(contest, is_admin(request)) else None
    db.add(Clarification(
        contest_id=contest.id, problem_id=problem.id if problem else None, team_id=team.id, user_id=user.id, body=body,
    ))
    db.commit()
    flash(request, "質問を送りました。回答が届くと画面でお知らせします。", "success")
    return back


# ---------- 順位表 ----------

@router.get("/contests/{contest_id}/standings")
def standings(contest_id: int, request: Request, live: bool = False, db: Session = Depends(get_db)):
    """順位表。凍結中は管理者にも参加者と同じものを出し、?live=1 のときだけ最新の結果を見せる
    （会場のスクリーンに映していて、うっかり結果が見えてしまわないように）。"""
    contest = get_visible_contest(db, request, contest_id)
    frozen = is_frozen(contest)
    live = live and frozen and is_admin(request)
    freeze_at = freeze_time(contest)
    problems, rows = compute_standings(db, contest, hide_after=freeze_at if frozen and not live else None)
    return render(
        request, db, "standings.html", contest=contest, problems=problems, rows=rows,
        frozen=frozen, live=live, freeze_at=freeze_at,
    )
