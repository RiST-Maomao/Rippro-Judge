"""作問者（管理者）向けの画面。"""
from __future__ import annotations

import functools
import threading

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy import delete, exists, func, insert, literal, select, update
from sqlalchemy.orm import Session

from .. import config
from ..auth import hash_password, is_admin, verify_admin_password
from ..clarifications import all_clarifications, pick_problem, unanswered_counts
from ..contest import is_frozen, list_contests, list_problems
from ..db import get_db
from ..judge import generate
from ..judge.checker import EXACT, INTERACTIVE, JUDGE_MODES, SPECIAL, CheckerError, JudgeSpec, compile_checker
from ..judge.languages import LANGUAGES
from ..judge.scheduler import cpu_lock
from ..judge.worker import natural_key, worker
from ..assets import detect_image_type, sanitize_asset_name
from ..models import (
    WJ, Clarification, Contest, Problem, ProblemAsset, Submission, SubmissionResult, Team, TeamMember, Testcase, User,
)
from ..testcase_upload import collect
from ..timeutil import parse_jst_input, utcnow
from ..web import flash, redirect, render

router = APIRouter(prefix="/admin")

PREVIEW_BYTES = 4096
COPIED_PROBLEM_FIELDS = (
    "label", "title", "statement", "editorial", "points", "time_limit_ms", "memory_limit_mb",
    "judge_mode", "float_tolerance", "checker_source", "interactor_source",
    "generator_source", "solution_source", "solution_language",
)


def _guard(request: Request):
    if not is_admin(request):
        return redirect("/admin/login")
    return None


def _one_at_a_time(endpoint):
    """同時に呼ばれても 1 件ずつ実行する。アップロードの二度押しで、同じ名前の登録が重なって失敗するのを防ぐ。"""
    lock = threading.Lock()

    @functools.wraps(endpoint)
    def wrapper(*args, **kwargs):
        with lock:
            return endpoint(*args, **kwargs)

    return wrapper


# ---------- ログイン ----------

@router.get("/login")
def login_form(request: Request, db: Session = Depends(get_db)):
    return render(request, db, "admin/login.html", enabled=bool(config.ADMIN_PASSWORD))


@router.post("/login")
def login(request: Request, password: str = Form(""), db: Session = Depends(get_db)):
    if not verify_admin_password(password):
        flash(request, "パスワードが違います。", "error")
        return redirect("/admin/login")
    request.session["admin"] = True
    flash(request, "管理者としてログインしました。", "success")
    return redirect("/admin")


@router.post("/logout")
def logout(request: Request):
    request.session.pop("admin", None)
    return redirect("/")


# ---------- コンテスト ----------

@router.get("")
def dashboard(request: Request, db: Session = Depends(get_db)):
    """コンテストの一覧と作成。"""
    if r := _guard(request):
        return r
    contests = list_contests(db, admin=True)
    team_counts = dict(db.execute(select(Team.contest_id, func.count()).group_by(Team.contest_id)).all())
    problem_counts = dict(db.execute(select(Problem.contest_id, func.count()).group_by(Problem.contest_id)).all())
    return render(
        request, db, "admin/contests.html", contests=contests,
        team_counts=team_counts, problem_counts=problem_counts, unanswered=unanswered_counts(db),
        user_count=db.scalar(select(func.count()).select_from(User)),
    )


@router.post("/contests/new")
def create_contest(request: Request, name: str = Form(""), db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    name = name.strip()
    if not name:
        flash(request, "コンテスト名を入力してください。", "error")
        return redirect("/admin")
    contest = Contest(name=name[:200], registration_open=True, penalty_minutes=5, visible=False)
    db.add(contest)
    db.commit()
    flash(request, f"コンテスト「{contest.name}」を作成しました（非公開）。時刻と問題を設定してから公開してください。", "success")
    return redirect(f"/admin/contests/{contest.id}")


def _get_contest(db: Session, contest_id: int) -> Contest:
    contest = db.get(Contest, contest_id)
    if contest is None:
        raise HTTPException(404)
    return contest


@router.get("/contests/{contest_id}")
def contest_dashboard(contest_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    contest = _get_contest(db, contest_id)
    problems = list_problems(db, contest.id)
    case_counts = dict(
        db.execute(
            select(Testcase.problem_id, func.count())
            .where(Testcase.problem_id.in_([p.id for p in problems]))
            .group_by(Testcase.problem_id)
        ).all()
    )
    return render(
        request, db, "admin/dashboard.html", contest=contest,
        problems=problems,
        case_counts=case_counts,
        team_count=db.scalar(select(func.count()).select_from(Team).where(Team.contest_id == contest.id)),
        submission_count=db.scalar(
            select(func.count()).select_from(Submission).join(Problem).where(Problem.contest_id == contest.id)
        ),
    )


@router.post("/contests/{contest_id}")
def update_contest(
    contest_id: int,
    request: Request,
    name: str = Form(""),
    start_at: str = Form(""),
    end_at: str = Form(""),
    registration_open: str | None = Form(None),
    visible: str | None = Form(None),
    penalty_minutes: int = Form(5),
    freeze_minutes: int = Form(0),
    practice_open: str | None = Form(None),
    max_team_size: int = Form(0),
    db: Session = Depends(get_db),
):
    if r := _guard(request):
        return r
    contest = _get_contest(db, contest_id)
    back = redirect(f"/admin/contests/{contest.id}")
    try:
        start = parse_jst_input(start_at)
        end = parse_jst_input(end_at)
    except ValueError:
        flash(request, "日時の形式が不正です。", "error")
        return back
    if start and end and end <= start:
        flash(request, "終了時刻は開始時刻より後にしてください。", "error")
        return back
    contest.name = name.strip()[:200] or contest.name
    contest.start_at = start
    contest.end_at = end
    contest.registration_open = registration_open is not None
    contest.visible = visible is not None
    contest.penalty_minutes = max(0, min(penalty_minutes, 1000))
    contest.freeze_minutes = max(0, min(freeze_minutes, 1000))
    contest.practice_open = practice_open is not None
    contest.max_team_size = max(0, min(max_team_size, 100))
    db.commit()
    flash(request, "コンテスト設定を保存しました。", "success")
    if contest.freeze_minutes and end is None:
        flash(request, "終了時刻が無いので、順位表は凍結されません。", "warn")
    return back


@router.post("/contests/{contest_id}/standings/reveal")
def reveal_standings(contest_id: int, request: Request, reveal: bool = Form(...), db: Session = Depends(get_db)):
    """凍結した順位表の最終結果を公開する（reveal=0 なら凍結に戻す）。"""
    if r := _guard(request):
        return r
    contest = _get_contest(db, contest_id)
    if reveal and is_frozen(contest):
        contest.revealed_at = utcnow()
        flash(request, "最終結果を公開しました。参加者にも全ての結果が表示されます。", "success")
    elif not reveal:
        contest.revealed_at = None
        flash(request, "順位表を凍結に戻しました。", "success")
    db.commit()
    return redirect(f"/contests/{contest.id}/standings")


@router.post("/contests/{contest_id}/delete")
def delete_contest(contest_id: int, request: Request, confirm_name: str = Form(""), db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    contest = _get_contest(db, contest_id)
    if confirm_name.strip() != contest.name:
        flash(request, "確認のコンテスト名が一致しないため削除しませんでした。", "error")
        return redirect(f"/admin/contests/{contest.id}")
    db.delete(contest)  # 問題・テストケース・チーム・提出も削除される
    db.commit()
    flash(request, f"コンテスト「{contest.name}」を削除しました。", "success")
    return redirect("/admin")


# ---------- お知らせ・質問 ----------

@router.get("/contests/{contest_id}/clarifications")
def clarifications(contest_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    contest = _get_contest(db, contest_id)
    items = all_clarifications(db, contest)
    return render(
        request, db, "admin/clarifications.html", contest=contest, problems=list_problems(db, contest.id),
        waiting=[c for c in items if c.published_at is None],
        done=sorted((c for c in items if c.published_at is not None), key=lambda c: c.published_at, reverse=True),
    )


@router.post("/contests/{contest_id}/announcements")
def post_announcement(
    contest_id: int, request: Request, body: str = Form(""), problem_id: str = Form(""),
    db: Session = Depends(get_db),
):
    if r := _guard(request):
        return r
    contest = _get_contest(db, contest_id)
    body = body.replace("\r\n", "\n").strip()
    if not body:
        flash(request, "お知らせの内容を入力してください。", "error")
    else:
        problem = pick_problem(db, contest, problem_id)
        db.add(Clarification(
            contest_id=contest.id, problem_id=problem.id if problem else None,
            body=body, is_public=True, published_at=utcnow(),
        ))
        db.commit()
        flash(request, "お知らせを出しました。", "success")
    return redirect(f"/admin/contests/{contest.id}/clarifications")


def _get_clarification(db: Session, clarification_id: int) -> Clarification:
    item = db.get(Clarification, clarification_id)
    if item is None:
        raise HTTPException(404)
    return item


@router.post("/clarifications/{clarification_id}/answer")
def answer_question(
    clarification_id: int, request: Request, answer: str = Form(""), is_public: str | None = Form(None),
    db: Session = Depends(get_db),
):
    if r := _guard(request):
        return r
    item = _get_clarification(db, clarification_id)
    back = redirect(f"/admin/contests/{item.contest_id}/clarifications")
    answer = answer.replace("\r\n", "\n").strip()
    if item.team_id is None or not answer:
        flash(request, "回答を入力してください。", "error")
        return back
    item.answer = answer
    item.is_public = is_public is not None
    item.published_at = utcnow()  # 回答を直したときも、参加者にもう一度知らせる
    db.commit()
    flash(request, f"回答しました（{'全員に公開' if item.is_public else '質問したチームにだけ表示'}）。", "success")
    return back


@router.post("/clarifications/{clarification_id}/delete")
def delete_clarification(clarification_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    item = _get_clarification(db, clarification_id)
    contest_id = item.contest_id
    db.delete(item)
    db.commit()
    flash(request, "削除しました。", "success")
    return redirect(f"/admin/contests/{contest_id}/clarifications")


# ---------- 問題 ----------

def _clean_text(text: str) -> str:
    """改行を LF に揃え、DB（PostgreSQL）に保存できない NUL 文字を除く。"""
    return text.replace("\r\n", "\n").replace("\0", "")


def _problem_form_values(
    label, title, statement, points, time_limit_ms, memory_limit_mb,
    judge_mode=EXACT, float_tolerance=1e-6, checker_source="", interactor_source="", editorial="",
):
    label, title = label.strip(), title.strip()
    if not label or not title:
        raise ValueError("問題記号と問題名は必須です。")
    if points < 0:
        raise ValueError("点数は 0 以上にしてください。")
    if not 100 <= time_limit_ms <= 20000:
        raise ValueError("実行時間制限は 100〜20000 ms にしてください。")
    if not 16 <= memory_limit_mb <= 1024:
        raise ValueError("メモリ制限は 16〜1024 MB にしてください。")
    if judge_mode not in JUDGE_MODES:
        raise ValueError("判定方法が不正です。")
    if not 0 <= float_tolerance <= 1:
        raise ValueError("許容誤差は 0〜1 にしてください。")
    checker_source = checker_source.replace("\r\n", "\n")
    if judge_mode == SPECIAL and not checker_source.strip():
        raise ValueError("特別ジャッジにする場合は判定プログラムを入力してください。")
    interactor_source = _clean_text(interactor_source)
    if judge_mode == INTERACTIVE and not interactor_source.strip():
        raise ValueError("インタラクティブにする場合は、対話する判定プログラムを入力してください。")
    return dict(
        label=label, title=title, statement=statement.replace("\r\n", "\n"), points=points,
        time_limit_ms=time_limit_ms, memory_limit_mb=memory_limit_mb,
        judge_mode=judge_mode, float_tolerance=float_tolerance, checker_source=checker_source,
        interactor_source=interactor_source, editorial=editorial.replace("\r\n", "\n"),
    )


def _check_checker_compiles(request: Request, problem: Problem) -> None:
    """特別ジャッジ・インタラクティブの判定プログラムがコンパイルできるか確かめ、結果を表示する。"""
    spec = JudgeSpec.of(problem)
    if not spec.uses_program:
        return
    with cpu_lock.low(timeout=120) as acquired:
        if not acquired:
            flash(request, "ジャッジが混雑しているため判定プログラムのコンパイル確認を省略しました。", "info")
            return
        try:
            compile_checker(spec.checker_source)
        except CheckerError as e:
            flash(request, str(e), "error")
            return
        except RuntimeError as e:  # Windows などジャッジが動かない環境
            flash(request, f"判定プログラムを確認できませんでした: {e}", "info")
            return
    flash(request, "判定プログラムのコンパイルに成功しました。", "success")


@router.get("/contests/{contest_id}/problems/new")
def new_problem_form(contest_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    contest = _get_contest(db, contest_id)
    blank = Problem(
        contest_id=contest.id, label="", title="", statement="", points=100, time_limit_ms=2000,
        memory_limit_mb=256, judge_mode=EXACT, float_tolerance=1e-6, checker_source="", interactor_source="",
        editorial="",
    )
    return render(request, db, "admin/problem_form.html", contest=contest, problem=blank, is_new=True)


@router.post("/contests/{contest_id}/problems/new")
def create_problem(
    contest_id: int,
    request: Request,
    label: str = Form(""),
    title: str = Form(""),
    statement: str = Form(""),
    points: int = Form(100),
    time_limit_ms: int = Form(2000),
    memory_limit_mb: int = Form(256),
    judge_mode: str = Form(EXACT),
    float_tolerance: float = Form(1e-6),
    checker_source: str = Form(""),
    interactor_source: str = Form(""),
    editorial: str = Form(""),
    db: Session = Depends(get_db),
):
    if r := _guard(request):
        return r
    try:
        values = _problem_form_values(
            label, title, statement, points, time_limit_ms, memory_limit_mb,
            judge_mode, float_tolerance, checker_source, interactor_source, editorial,
        )
    except ValueError as e:
        flash(request, str(e), "error")
        return redirect(f"/admin/contests/{contest_id}/problems/new")
    contest = _get_contest(db, contest_id)
    problem = Problem(contest_id=contest.id, **values)
    db.add(problem)
    db.commit()
    flash(request, f"問題 {problem.label} を作成しました。続けてテストケースを登録してください。", "success")
    _check_checker_compiles(request, problem)
    return redirect(f"/admin/problems/{problem.id}")


def _get_problem(db: Session, problem_id: int) -> Problem:
    problem = db.get(Problem, problem_id)
    if problem is None:
        raise HTTPException(404)
    return problem


@router.get("/problems/{problem_id}")
def edit_problem_form(problem_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    problem = _get_problem(db, problem_id)
    cases = sorted(problem.testcases, key=lambda c: natural_key(c.name))
    sizes = db.execute(
        select(Testcase.id, func.length(Testcase.input_data), func.length(Testcase.output_data))
        .where(Testcase.problem_id == problem_id)
    )
    return render(
        request, db, "admin/problem_form.html", contest=problem.contest, problem=problem, is_new=False, cases=cases,
        sizes={case_id: (inp, out) for case_id, inp, out in sizes},
        copy_targets=[c for c in list_contests(db, admin=True) if c.id != problem.contest_id],
    )


@router.post("/problems/{problem_id}")
def update_problem(
    problem_id: int,
    request: Request,
    label: str = Form(""),
    title: str = Form(""),
    statement: str = Form(""),
    points: int = Form(100),
    time_limit_ms: int = Form(2000),
    memory_limit_mb: int = Form(256),
    judge_mode: str = Form(EXACT),
    float_tolerance: float = Form(1e-6),
    checker_source: str = Form(""),
    interactor_source: str = Form(""),
    editorial: str = Form(""),
    db: Session = Depends(get_db),
):
    if r := _guard(request):
        return r
    problem = _get_problem(db, problem_id)
    try:
        values = _problem_form_values(
            label, title, statement, points, time_limit_ms, memory_limit_mb,
            judge_mode, float_tolerance, checker_source, interactor_source, editorial,
        )
    except ValueError as e:
        flash(request, str(e), "error")
        return redirect(f"/admin/problems/{problem_id}")
    judging = ("judge_mode", "float_tolerance", "checker_source", "interactor_source")
    mode_changed = any(getattr(problem, k) != values[k] for k in judging)
    for k, v in values.items():
        setattr(problem, k, v)
    db.commit()
    flash(request, "問題を保存しました。", "success")
    _check_checker_compiles(request, problem)
    if mode_changed and problem.submissions:
        flash(request, "判定方法を変更しました。既存の提出に反映するには「この問題の全提出をリジャッジ」を押してください。", "info")
    return redirect(f"/admin/problems/{problem_id}")


@router.post("/problems/{problem_id}/copy")
def copy_problem(problem_id: int, request: Request, contest_id: int = Form(...), db: Session = Depends(get_db)):
    """問題文・解説・設定・テストケース・画像を別のコンテストへ複製する（提出は複製しない）。"""
    if r := _guard(request):
        return r
    problem, target = _get_problem(db, problem_id), _get_contest(db, contest_id)
    duplicated = db.scalars(
        select(Problem.id).where(Problem.contest_id == target.id, Problem.label == problem.label)
    ).first() is not None
    copied = Problem(contest_id=target.id, **{k: getattr(problem, k) for k in COPIED_PROBLEM_FIELDS})
    db.add(copied)
    db.flush()
    # テストケースは大きいことがあるので、サーバーのメモリに読み込まず DB の中で複製する
    for model, columns in (
        (Testcase, ("name", "input_data", "output_data", "is_sample", "generated")),
        (ProblemAsset, ("name", "content_type", "data")),
    ):
        source = select(literal(copied.id), *(getattr(model, c) for c in columns)).where(model.problem_id == problem.id)
        db.execute(insert(model).from_select(["problem_id", *columns], source))
    db.commit()
    flash(request, f"「{target.name}」に問題 {copied.label} をコピーしました。いま開いているのはコピー先の問題です。", "success")
    if duplicated:
        flash(request, f"コピー先には既に問題 {copied.label} があります。問題記号を変更してください。", "warn")
    return redirect(f"/admin/problems/{copied.id}")


@router.post("/problems/{problem_id}/delete")
def delete_problem(problem_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    problem = _get_problem(db, problem_id)
    contest_id = problem.contest_id
    db.delete(problem)
    db.commit()
    flash(request, "問題を削除しました（提出も削除されました）。", "success")
    return redirect(f"/admin/contests/{contest_id}")


# ---------- テストケース ----------

@router.post("/problems/{problem_id}/testcases")
@_one_at_a_time
def upload_testcases(
    problem_id: int,
    request: Request,
    files: list[UploadFile] = File(...),
    db: Session = Depends(get_db),
):
    if r := _guard(request):
        return r
    problem = _get_problem(db, problem_id)
    raw = [(f.filename or "", f.file.read()) for f in files if f.filename]
    try:
        pairs, warnings = collect(raw, output_optional=problem.judge_mode == INTERACTIVE)
    except Exception as e:  # 壊れた zip など
        flash(request, f"読み込みに失敗しました: {e}", "error")
        return redirect(f"/admin/problems/{problem_id}")

    existing = {c.name: c for c in problem.testcases}
    for name, (inp, out) in pairs.items():
        sample = "sample" in name.lower()  # 名前に sample を含むケースはサンプルにする
        if name in existing:
            existing[name].input_data, existing[name].output_data = inp, out
            existing[name].is_sample = existing[name].is_sample or sample
            existing[name].generated = False
        else:
            problem.testcases.append(Testcase(name=name, input_data=inp, output_data=out, is_sample=sample))
    db.commit()
    for w in warnings:
        flash(request, w, "warn")
    flash(request, f"{len(pairs)} 個のテストケースを登録しました。", "success" if pairs else "warn")
    return redirect(f"/admin/problems/{problem_id}")


@router.get("/problems/{problem_id}/testcases/{case_id}")
def view_testcase(problem_id: int, case_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    case = db.get(Testcase, case_id)
    if case is None or case.problem_id != problem_id:
        raise HTTPException(404)

    def preview(b: bytes) -> str:
        text = b[:PREVIEW_BYTES].decode("utf-8", errors="replace")
        return text + ("\n...(省略)" if len(b) > PREVIEW_BYTES else "")

    return render(
        request, db, "admin/testcase.html", contest=case.problem.contest, case=case, problem=case.problem,
        input_preview=preview(case.input_data), output_preview=preview(case.output_data),
    )


@router.post("/problems/{problem_id}/testcases/{case_id}/delete")
def delete_testcase(problem_id: int, case_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    db.execute(delete(Testcase).where(Testcase.id == case_id, Testcase.problem_id == problem_id))
    db.commit()
    flash(request, "テストケースを削除しました。", "success")
    return redirect(f"/admin/problems/{problem_id}")


@router.post("/problems/{problem_id}/testcases/delete_all")
def delete_all_testcases(problem_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    db.execute(delete(Testcase).where(Testcase.problem_id == problem_id))
    db.commit()
    flash(request, "全てのテストケースを削除しました。", "success")
    return redirect(f"/admin/problems/{problem_id}")


# ---------- サンプル ----------

def _normalize_case_text(text: str) -> bytes:
    text = text.replace("\r\n", "\n")
    if text and not text.endswith("\n"):
        text += "\n"
    return text.encode("utf-8")


@router.post("/problems/{problem_id}/samples")
def add_sample(
    problem_id: int,
    request: Request,
    input_text: str = Form(""),
    output_text: str = Form(""),
    db: Session = Depends(get_db),
):
    if r := _guard(request):
        return r
    problem = _get_problem(db, problem_id)
    names = {c.name for c in problem.testcases}
    n = 1
    while f"sample{n}" in names:
        n += 1
    problem.testcases.append(Testcase(
        name=f"sample{n}", input_data=_normalize_case_text(input_text),
        output_data=_normalize_case_text(output_text), is_sample=True,
    ))
    db.commit()
    flash(request, f"サンプル sample{n} を追加しました。", "success")
    return redirect(f"/admin/problems/{problem_id}#samples")


def _get_case(db: Session, problem_id: int, case_id: int) -> Testcase:
    case = db.get(Testcase, case_id)
    if case is None or case.problem_id != problem_id:
        raise HTTPException(404)
    return case


@router.post("/problems/{problem_id}/testcases/{case_id}/update")
def update_testcase(
    problem_id: int,
    case_id: int,
    request: Request,
    input_text: str = Form(""),
    output_text: str = Form(""),
    db: Session = Depends(get_db),
):
    if r := _guard(request):
        return r
    case = _get_case(db, problem_id, case_id)
    case.input_data = _normalize_case_text(input_text)
    case.output_data = _normalize_case_text(output_text)
    db.commit()
    flash(request, f"ケース {case.name} を保存しました。", "success")
    return redirect(f"/admin/problems/{problem_id}#samples")


@router.post("/problems/{problem_id}/testcases/{case_id}/toggle_sample")
def toggle_sample(problem_id: int, case_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    case = _get_case(db, problem_id, case_id)
    case.is_sample = not case.is_sample
    case.generated = False  # サンプルにしたケースが、テストケースの生成し直しで消えないようにする
    db.commit()
    flash(request, f"ケース {case.name} を{'サンプルにしました' if case.is_sample else 'サンプルから外しました'}。", "success")
    return redirect(f"/admin/problems/{problem_id}#samples")


# ---------- テストケースの生成 ----------

@router.get("/problems/{problem_id}/generate")
def generate_form(problem_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    problem = _get_problem(db, problem_id)
    job = generate.latest_job(problem_id)
    return render(
        request, db, "admin/generate.html", contest=problem.contest, problem=problem, job=job,
        KINDS=generate.KINDS, TEMPLATES=generate.TEMPLATES, MAX_COUNT=generate.MAX_COUNT,
        counts=job.form_counts if job else {key: kind.count for key, kind in generate.KINDS.items()},
        generated_count=db.scalar(
            select(func.count()).select_from(Testcase).where(Testcase.problem_id == problem_id, Testcase.generated)
        ),
        has_submissions=db.scalar(select(exists().where(Submission.problem_id == problem_id))),
    )


@router.post("/problems/{problem_id}/generate")
def generate_testcases(
    problem_id: int,
    request: Request,
    generator_source: str = Form(""),
    solution_source: str = Form(""),
    solution_language: str = Form("cpp"),
    count_min: int = Form(0),
    count_small: int = Form(0),
    count_random: int = Form(0),
    count_edge: int = Form(0),
    count_max: int = Form(0),
    count_large: int = Form(0),
    action: str = Form("trial"),
    db: Session = Depends(get_db),
):
    if r := _guard(request):
        return r
    problem = _get_problem(db, problem_id)
    url, trial = f"/admin/problems/{problem_id}/generate", action != "generate"
    generator_source, solution_source = _clean_text(generator_source), _clean_text(solution_source)
    if max(len(generator_source.encode()), len(solution_source.encode())) > config.MAX_SOURCE_BYTES:
        flash(request, f"コードが大きすぎます（上限 {config.MAX_SOURCE_BYTES // 1024} KB）。", "error")
        return redirect(url)
    if solution_language not in LANGUAGES:
        flash(request, "言語が不正です。", "error")
        return redirect(url)
    problem.generator_source, problem.solution_source = generator_source, solution_source
    problem.solution_language = solution_language
    db.commit()

    counts = {
        "min": count_min, "small": count_small, "random": count_random,
        "edge": count_edge, "max": count_max, "large": count_large,
    }
    error = None
    if not generator_source.strip():
        error = "入力を作るコードを書いてください。"
    elif not all(0 <= n <= generate.MAX_COUNT for n in counts.values()) or not any(counts.values()):
        error = f"作る個数は、1 種類につき 0〜{generate.MAX_COUNT} 件で、合わせて 1 件以上にしてください。"
    elif not trial and not solution_source.strip() and problem.judge_mode != INTERACTIVE:
        error = "想定解を入力してください（出力を作るのに使います）。"
    elif not generate.start(problem_id, counts, trial=trial):
        error = "ほかのテストケースを生成しています。終わってから、もう一度押してください。"
    if error:
        flash(request, error, "error")
    return redirect(url)


@router.post("/problems/{problem_id}/generate/cancel")
def cancel_generation(problem_id: int, request: Request):
    if r := _guard(request):
        return r
    generate.cancel(problem_id)
    return redirect(f"/admin/problems/{problem_id}/generate")


# ---------- 問題文の画像 ----------

MAX_ASSET_BYTES = 2 * 1024 * 1024


@router.post("/problems/{problem_id}/assets")
@_one_at_a_time
def upload_assets(
    problem_id: int,
    request: Request,
    files: list[UploadFile] = File(...),
    db: Session = Depends(get_db),
):
    if r := _guard(request):
        return r
    problem = _get_problem(db, problem_id)
    existing = {a.name: a for a in problem.assets}
    added = 0
    for f in files:
        if not f.filename:
            continue
        data = f.file.read(MAX_ASSET_BYTES + 1)
        name = sanitize_asset_name(f.filename)
        content_type = detect_image_type(data)
        if len(data) > MAX_ASSET_BYTES:
            flash(request, f"{f.filename}: 2MB を超えるため登録できません。", "error")
        elif content_type is None:
            flash(request, f"{f.filename}: PNG / JPEG / GIF / WebP の画像のみ登録できます。", "error")
        elif not name:
            flash(request, f"{f.filename}: ファイル名が不正です。", "error")
        elif name in existing:
            existing[name].data, existing[name].content_type = data, content_type
            added += 1
        else:
            problem.assets.append(ProblemAsset(name=name, content_type=content_type, data=data))
            added += 1
    db.commit()
    if added:
        flash(request, f"{added} 個の画像を登録しました。問題文に ![説明](ファイル名) と書くと表示されます。", "success")
    return redirect(f"/admin/problems/{problem_id}#assets")


@router.post("/problems/{problem_id}/assets/{asset_id}/delete")
def delete_asset(problem_id: int, asset_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    db.execute(delete(ProblemAsset).where(ProblemAsset.id == asset_id, ProblemAsset.problem_id == problem_id))
    db.commit()
    flash(request, "画像を削除しました。", "success")
    return redirect(f"/admin/problems/{problem_id}#assets")


# ---------- チーム（コンテストごと）・アカウント（共通） ----------

@router.get("/contests/{contest_id}/teams")
def teams(contest_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    contest = _get_contest(db, contest_id)
    rows = db.scalars(select(Team).where(Team.contest_id == contest.id).order_by(Team.id)).all()
    return render(request, db, "admin/teams.html", contest=contest, teams=rows)


@router.post("/teams/{team_id}/delete")
def delete_team(team_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    team = db.get(Team, team_id)
    if team is None:
        raise HTTPException(404)
    contest_id = team.contest_id
    db.delete(team)  # メンバーはこのコンテストで「チーム未所属」になる。提出は削除される
    db.commit()
    flash(request, f"チーム「{team.name}」を削除しました。", "success")
    return redirect(f"/admin/contests/{contest_id}/teams")


@router.post("/teams/{team_id}/members/{user_id}/remove")
def remove_member(team_id: int, user_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    team = db.get(Team, team_id)
    if team is None:
        raise HTTPException(404)
    member = db.scalars(
        select(TeamMember).where(TeamMember.team_id == team_id, TeamMember.user_id == user_id)
    ).first()
    if member is not None:
        name = member.user.name
        db.delete(member)
        db.commit()
        flash(request, f"{name} をチーム「{team.name}」から外しました。", "success")
    return redirect(f"/admin/contests/{team.contest_id}/teams")


@router.get("/users")
def users(request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    rows = db.scalars(select(User).order_by(User.id)).all()
    return render(request, db, "admin/users.html", users=rows)


@router.post("/users/{user_id}/password")
def reset_password(user_id: int, request: Request, password: str = Form(""), db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(404)
    if len(password) < 6:
        flash(request, "パスワードは 6 文字以上にしてください。", "error")
    else:
        user.password_hash = hash_password(password)
        db.commit()
        flash(request, f"{user.name}（{user.email}）のパスワードを変更しました。", "success")
    return redirect("/admin/users")


@router.post("/users/{user_id}/delete")
def delete_user(user_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    user = db.get(User, user_id)
    if user is not None:
        db.delete(user)  # 所属も消える。提出はチームのものとして残る
        db.commit()
        flash(request, f"アカウント {user.email} を削除しました。", "success")
    return redirect("/admin/users")


# ---------- 提出 ----------

@router.get("/contests/{contest_id}/submissions")
def all_submissions(contest_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    contest = _get_contest(db, contest_id)
    subs = db.scalars(
        select(Submission).join(Problem).where(Problem.contest_id == contest.id)
        .order_by(Submission.id.desc()).limit(500)
    ).all()
    return render(
        request, db, "submissions.html", contest=contest, submissions=subs, title="全ての提出", show_team=True,
    )


def _rejudge(db: Session, where) -> int:
    ids = list(db.scalars(select(Submission.id).where(where)))
    if ids:
        db.execute(delete(SubmissionResult).where(SubmissionResult.submission_id.in_(ids)))
        db.execute(
            update(Submission)
            .where(Submission.id.in_(ids))
            .values(status=WJ, time_ms=None, judged_at=None, compile_message="", cases_left=0)
        )
        db.commit()
        worker.wake()
    return len(ids)


@router.post("/submissions/{submission_id}/rejudge")
def rejudge_one(submission_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    _rejudge(db, Submission.id == submission_id)
    flash(request, "リジャッジを開始しました。", "success")
    return redirect(f"/submissions/{submission_id}")


@router.post("/problems/{problem_id}/rejudge")
def rejudge_problem(problem_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    n = _rejudge(db, Submission.problem_id == problem_id)
    flash(request, f"{n} 件の提出をリジャッジします。", "success")
    return redirect(f"/admin/problems/{problem_id}")
