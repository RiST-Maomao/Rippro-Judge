"""作問者（管理者）向けの画面。"""
from __future__ import annotations

import re

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from .. import config
from ..assets import detect_image_type, sanitize_asset_name
from ..auth import hash_password, is_admin, verify_admin_password
from ..contest import list_contests, list_problems, list_samples
from ..db import get_db
from ..judge.checker import EXACT, JUDGE_MODES, SPECIAL, CheckerError, JudgeSpec, rejected_samples
from ..judge.languages import DEFAULT_LANGUAGE, LANGUAGES
from ..judge.scheduler import cpu_lock
from ..judge.worker import natural_key, worker
from ..models import (
    AC, DEFAULT_MEMORY_LIMIT_MB, DEFAULT_TIME_LIMIT_MS, WJ,
    Contest, Problem, ProblemAsset, Submission, SubmissionResult, Team, TeamMember, Testcase, User,
)
from ..statement import STATEMENT_SECTIONS, split_sections
from ..testcase_upload import collect
from ..timeutil import parse_jst_input
from ..web import flash, redirect, render, templates

router = APIRouter(prefix="/admin")

PREVIEW_BYTES = 4096
MAX_UPLOAD_WARNINGS = 10  # テストケースの登録で表示する警告の数


def _guard(request: Request):
    if not is_admin(request):
        return redirect("/admin/login")
    return None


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
        team_counts=team_counts, problem_counts=problem_counts,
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
    # 公開するときに AC チェックが済んでいない問題があれば、ほかの設定だけを保存して、公開は確認画面で決めてもらう
    confirm = visible is not None and not contest.visible and bool(_unchecked_problems(db, contest))
    contest.visible = visible is not None and not confirm
    contest.penalty_minutes = max(0, min(penalty_minutes, 1000))
    db.commit()
    flash(request, "コンテスト設定を保存しました。", "success")
    return redirect(f"/admin/contests/{contest.id}/publish") if confirm else back


def _unchecked_problems(db: Session, contest: Contest) -> list[Problem]:
    return [p for p in list_problems(db, contest.id) if p.solution_status != AC]


@router.get("/contests/{contest_id}/publish")
def publish_form(contest_id: int, request: Request, db: Session = Depends(get_db)):
    """公開の確認。"""
    if r := _guard(request):
        return r
    contest = _get_contest(db, contest_id)
    if contest.visible:
        return redirect(f"/admin/contests/{contest.id}")
    return render(request, db, "admin/publish.html", contest=contest, problems=_unchecked_problems(db, contest))


@router.post("/contests/{contest_id}/publish")
def publish_contest(contest_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    contest = _get_contest(db, contest_id)
    contest.visible = True
    db.commit()
    flash(request, f"コンテスト「{contest.name}」を公開しました。", "success")
    return redirect(f"/admin/contests/{contest.id}")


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


# ---------- 問題 ----------
#
# 作問画面では、設定・問題文・画像・サンプル・テストケースを 1 つのフォームでまとめて保存する（作成も編集も同じ）。
# 送られてこなかった項目は変更しない。編集画面は変更した欄だけを送るので、複数人で同じ問題の別々の欄を
# 直しても、互いの変更を古い内容で上書きしない。
#
# 「保存してACチェック」（check）では、保存した後にワーカーが模範解答を全ケースで判定する。
# 判定に関わるものを変えて保存すると、未チェックに戻る。

_TEXT_FIELDS = (
    "label", "title", *STATEMENT_SECTIONS, "judge_mode", "checker_source", "solution_language", "solution_source",
)
_NUMBER_FIELDS = {
    "points": ("点数", int),
    "time_limit_ms": ("実行時間制限", int),
    "memory_limit_mb": ("メモリ制限", int),
    "float_tolerance": ("許容誤差", float),
}
_SAMPLE_FIELD = re.compile(r"sample-(new)?(\d+)-(input|output|note)")
_CASE_FIELD = re.compile(r"make_sample|unmake_sample|delete_case|sample-(new)?\d+-(input|output)")
MAX_ASSET_BYTES = 2 * 1024 * 1024


async def read_form(request: Request) -> FormData:
    return await request.form(max_fields=10_000)  # 既定の 1000 では、大量のテストケースをまとめて削除できない


def _text(form: FormData, name: str) -> str:
    text = form.get(name, "").replace("\r\n", "\n")
    return text if text.strip() else ""


def _ids(form: FormData, name: str) -> set[int]:
    """チェックボックスで選ばれた id。"""
    return {int(v) for v in form.getlist(name)}


def _uploads(form: FormData, name: str) -> list[UploadFile]:
    """選ばれたファイル（未選択のときにブラウザが送る、名前の無い空のファイルは除く）。"""
    return [f for f in form.getlist(name) if getattr(f, "filename", None)]


def _read_fields(problem: Problem, form: FormData) -> list[str]:
    """設定・問題文・模範解答をフォームの値にする。数として読めない項目は変えずに、その名前を返す。"""
    for name in _TEXT_FIELDS:
        if name in form:
            setattr(problem, name, _text(form, name))
    unreadable = []
    for name, (title, parse) in _NUMBER_FIELDS.items():
        if name in form:
            try:
                setattr(problem, name, parse(form[name]))
            except ValueError:
                unreadable.append(title)
    return unreadable


def _apply_fields(problem: Problem, form: FormData) -> None:
    """設定・問題文・模範解答をフォームの値にする。不正な値があれば ValueError。"""
    if unreadable := _read_fields(problem, form):
        raise ValueError(f"{'・'.join(unreadable)}の値が不正です。")
    problem.label, problem.title = problem.label.strip(), problem.title.strip()
    if not problem.label or not problem.title:
        raise ValueError("問題記号と問題名は必須です。")
    if problem.points < 0:
        raise ValueError("点数は 0 以上にしてください。")
    if not 100 <= problem.time_limit_ms <= 20000:
        raise ValueError("実行時間制限は 100〜20000 ms にしてください。")
    if not 16 <= problem.memory_limit_mb <= 1024:
        raise ValueError("メモリ制限は 16〜1024 MiB にしてください。")
    if problem.judge_mode not in JUDGE_MODES:
        raise ValueError("判定方法が不正です。")
    if not 0 <= problem.float_tolerance <= 1:
        raise ValueError("許容誤差は 0〜1 にしてください。")
    if problem.judge_mode == SPECIAL and not problem.checker_source:
        raise ValueError("特別ジャッジにする場合は判定プログラムを入力してください。")
    if problem.solution_source and "solution_language" in form and problem.solution_language not in LANGUAGES:
        raise ValueError("模範解答の言語は、このサーバーでは使えません。ほかの言語を選んでください。")
    if len(problem.solution_source.encode()) > config.MAX_SOURCE_BYTES:
        raise ValueError(f"模範解答が大きすぎます（提出と同じく {config.MAX_SOURCE_BYTES // 1024} KB まで）。")


def _normalize_case_text(text: str) -> bytes:
    text = text.replace("\r\n", "\n")
    if text and not text.endswith("\n"):
        text += "\n"
    return text.encode("utf-8")


def _sample_edits(form: FormData) -> tuple[dict[int, dict[str, str]], list[dict[str, str]]]:
    """サンプル欄の入力を、({登録済みのケースの id: 変更する欄}, [新しいサンプルの欄]) に分ける。

    欄の名前は、登録済みのケースが sample-<id>-input、新しいサンプルが sample-new<番号>-input
    （output と note も同様）。何も書かれていない新しいサンプルは無視する。
    """
    edits: dict[int, dict[str, str]] = {}
    new: dict[int, dict[str, str]] = {}
    for key, value in form.multi_items():
        if m := _SAMPLE_FIELD.fullmatch(key):
            (new if m[1] else edits).setdefault(int(m[2]), {})[m[3]] = value
    return edits, [new[n] for n in sorted(new) if any(v.strip() for v in new[n].values())]


def _edit_sample(case: Testcase, values: dict[str, str]) -> Testcase:
    if "input" in values:
        case.input_data = _normalize_case_text(values["input"])
    if "output" in values:
        case.output_data = _normalize_case_text(values["output"])
    if "note" in values:
        case.note = values["note"].replace("\r\n", "\n").strip()
    return case


def _blank_sample(name: str = "") -> Testcase:
    return Testcase(name=name, input_data=b"", output_data=b"", note="", is_sample=True)


def _save_samples(db: Session, problem: Problem, form: FormData) -> None:
    def cases(ids) -> list[Testcase]:
        return list(db.scalars(select(Testcase).where(Testcase.problem_id == problem.id, Testcase.id.in_(ids))))

    for case in cases(_ids(form, "make_sample")):
        case.is_sample = True
    for case in cases(_ids(form, "unmake_sample")):
        case.is_sample = False

    edits, new = _sample_edits(form)
    saved = [_edit_sample(case, edits[case.id]) for case in cases(edits)]
    names = db.scalars(select(Testcase.name).where(Testcase.problem_id == problem.id))
    number = max((int(m[1]) for name in names if (m := re.fullmatch(r"sample(\d+)", name))), default=0)
    for number, values in enumerate(new, number + 1):
        case = _edit_sample(_blank_sample(f"sample{number}"), values)
        case.problem_id = problem.id
        db.add(case)
        saved.append(case)
    if any(not case.output_data.strip() for case in saved):
        raise ValueError("出力が空のサンプルがあります。出力を入力するか、不要なサンプルは削除してください。")


def _save_images(db: Session, problem: Problem, uploads: list[UploadFile]) -> list[tuple[str, str]]:
    images: dict[str, tuple[bytes, str]] = {}
    for f in uploads:
        data = f.file.read(MAX_ASSET_BYTES + 1)
        name, content_type = sanitize_asset_name(f.filename), detect_image_type(data)
        if len(data) > MAX_ASSET_BYTES:
            raise ValueError(f"{f.filename}: 2MB を超えるため登録できません。")
        if content_type is None:
            raise ValueError(f"{f.filename}: PNG / JPEG / GIF / WebP の画像のみ登録できます。")
        if not name:
            raise ValueError(f"{f.filename}: ファイル名が不正です。")
        images[name] = data, content_type
    if not images:
        return []
    existing = {a.name: a for a in db.scalars(
        select(ProblemAsset).where(ProblemAsset.problem_id == problem.id, ProblemAsset.name.in_(images))
    )}
    for name, (data, content_type) in images.items():
        if name in existing:
            existing[name].data, existing[name].content_type = data, content_type
        else:
            db.add(ProblemAsset(problem_id=problem.id, name=name, data=data, content_type=content_type))
    return [("success", f"{len(images)} 個の画像を登録しました。")]


def _save_testcases(db: Session, problem: Problem, uploads: list[UploadFile]) -> list[tuple[str, str]]:
    if not uploads:
        return []
    try:
        pairs, warnings = collect([(f.filename, f.file.read()) for f in uploads])
    except Exception as e:  # 壊れた zip など
        raise ValueError(f"テストケースを読み込めませんでした: {e}") from e
    existing = {c.name: c for c in db.scalars(
        select(Testcase).where(Testcase.problem_id == problem.id, Testcase.name.in_(pairs))
    )}
    for name, (inp, out) in pairs.items():
        sample = "sample" in name.lower()  # 名前に sample を含むケースはサンプルにする
        if name in existing:
            existing[name].input_data, existing[name].output_data = inp, out
            existing[name].is_sample = existing[name].is_sample or sample
        else:
            db.add(Testcase(problem_id=problem.id, name=name, input_data=inp, output_data=out, is_sample=sample))
    messages = [("success" if pairs else "warn", f"{len(pairs)} 個のテストケースを登録しました。")]
    messages += [("warn", w) for w in warnings[:MAX_UPLOAD_WARNINGS]]
    if len(warnings) > MAX_UPLOAD_WARNINGS:
        messages.append(("warn", f"ほか {len(warnings) - MAX_UPLOAD_WARNINGS} 件の警告があります。"))
    return messages


def _judge_settings(problem: Problem) -> tuple:
    """ケースのほかに、模範解答の判定結果を左右するもの。"""
    return (
        problem.time_limit_ms, problem.memory_limit_mb, JudgeSpec.of(problem),
        problem.solution_language, problem.solution_source,
    )


def _count_cases(db: Session, problem: Problem) -> int:
    return db.scalar(select(func.count()).select_from(Testcase).where(Testcase.problem_id == problem.id))


def _update_check(db: Session, problem: Problem, form: FormData, settings_changed: bool) -> list[tuple[str, str]]:
    """AC チェックを始めるか、判定に関わるものが変わったので未チェックに戻す。"""
    messages = []
    if "check" in form:
        if not problem.solution_source:
            raise ValueError("ACチェックをするには、模範解答を入力してください。")
        if not _count_cases(db, problem):
            raise ValueError("ACチェックをするには、サンプルかテストケースを登録してください。")
        status = WJ
    elif settings_changed or _uploads(form, "testcases") or any(_CASE_FIELD.fullmatch(name) for name in form):
        status = ""
        if problem.solution_status == AC:
            messages.append(("warn", "判定に関わる変更をしたので、「ACチェック済み」を外しました。もう一度ACチェックをしてください。"))
    else:
        return []
    # 読み込んだ後にチェックが始まっていても確実に上書きするため、値が同じでも UPDATE する
    db.execute(update(Problem).where(Problem.id == problem.id).values(solution_status=status, solution_result=None))
    return messages


def _save_problem(db: Session, problem: Problem, form: FormData) -> list[tuple[str, str]]:
    """フォームの内容をまとめて保存し、画面に表示する (種類, メッセージ) を返す。

    1 つでも不正な値があれば、何も保存せずに ValueError。
    """
    settings_before = _judge_settings(problem)
    try:
        _apply_fields(problem, form)
        db.add(problem)
        db.flush()  # 新しい問題の id を決める
        # 削除したものと同じ名前で登録し直せるよう、削除を先に行う
        for model, field in ((Testcase, "delete_case"), (ProblemAsset, "delete_image")):
            if ids := _ids(form, field):
                db.execute(delete(model).where(model.problem_id == problem.id, model.id.in_(ids)))
        messages = _save_images(db, problem, _uploads(form, "images"))
        messages += _save_testcases(db, problem, _uploads(form, "testcases"))
        db.flush()  # 新しいサンプルの番号が、いま登録したケースの名前と重ならないようにする
        _save_samples(db, problem, form)
        messages += _update_check(db, problem, form, _judge_settings(problem) != settings_before)
    except ValueError:
        db.rollback()
        raise
    db.commit()
    return messages


def _check_checker(db: Session, problem: Problem) -> list[tuple[str, str]]:
    """特別ジャッジの判定プログラムがコンパイルでき、サンプルの出力を正解と判定するか確かめる。"""
    if problem.judge_mode != SPECIAL:
        return []
    samples = [(c.name, c.input_data, c.output_data) for c in list_samples(db, problem.id)]
    with cpu_lock.low(timeout=120) as acquired:
        if not acquired:
            return [("info", "ジャッジが混雑しているため判定プログラムの確認を省略しました。")]
        try:
            rejected = rejected_samples(problem.checker_source, samples)
        except CheckerError as e:
            return [("error", str(e))]
        except RuntimeError as e:  # Windows などジャッジが動かない環境
            return [("info", f"判定プログラムを確認できませんでした: {e}")]
    messages = [("success", "判定プログラムのコンパイルに成功しました。")]
    if samples and not rejected:
        messages.append(("success", f"サンプル {len(samples)} 件の出力は、判定プログラムですべて正解になりました。"))
    for name, message in rejected:
        messages.append((
            "warn",
            f"サンプル {name} の出力が、判定プログラムで不正解になりました。"
            f"出力か判定プログラムが間違っていないか確認してください。\n{message}".rstrip(),
        ))
    return messages


def _form_result(request: Request, url: str, messages: list[tuple[str, str]], status_code: int = 200):
    """保存の結果を返す。作問画面の JavaScript には JSON で、それ以外には画面を移動して表示する。

    JSON なら、エラーのときに入力した内容が画面に残り、長いコンパイルエラーも表示できる
    （flash は Cookie に入るので 4KB を超えると表示されない）。
    """
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"url": url, "messages": messages}, status_code=status_code)
    for category, message in messages:
        flash(request, message, category)
    return redirect(url)


def _new_problem(contest_id: int | None = None) -> Problem:
    return Problem(
        contest_id=contest_id, label="", title="", **dict.fromkeys(STATEMENT_SECTIONS, ""),
        points=100, time_limit_ms=DEFAULT_TIME_LIMIT_MS, memory_limit_mb=DEFAULT_MEMORY_LIMIT_MB,
        judge_mode=EXACT, float_tolerance=1e-6, checker_source="",
        solution_language=DEFAULT_LANGUAGE, solution_source="", solution_status="",
    )


def _next_label(problems: list[Problem]) -> str:
    """次の問題記号の候補（A, B, C ... の続き。続きが決められなければ空）。"""
    letters = [p.label for p in problems if re.fullmatch("[A-Z]", p.label)]
    if not letters:
        return "" if problems else "A"
    return "" if max(letters) == "Z" else chr(ord(max(letters)) + 1)


@router.get("/contests/{contest_id}/problems/new")
def new_problem_form(contest_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    contest = _get_contest(db, contest_id)
    problem = _new_problem(contest.id)
    problem.label = _next_label(list_problems(db, contest.id))
    return render(
        request, db, "admin/problem_form.html", contest=contest, problem=problem, is_new=True,
        sections=dict.fromkeys(STATEMENT_SECTIONS, ""), max_image_bytes=MAX_ASSET_BYTES,
    )


@router.post("/contests/{contest_id}/problems/new")
def create_problem(
    contest_id: int, request: Request, form: FormData = Depends(read_form), db: Session = Depends(get_db),
):
    if r := _guard(request):
        return r
    problem = _new_problem(_get_contest(db, contest_id).id)
    try:
        messages = _save_problem(db, problem, form)
    except ValueError as e:
        return _form_result(request, f"/admin/contests/{contest_id}/problems/new", [("error", str(e))], 400)
    messages.insert(0, ("success", f"問題 {problem.label} を作成しました。"))
    messages += _check_checker(db, problem)
    worker.wake()  # AC チェックを頼まれていれば始める（判定プログラムの確認より先だと、終わるまで保存が待たされる）
    if not _count_cases(db, problem):
        messages.append(("warn", "テストケースがまだありません。登録するまで提出を判定できません。"))
    return _form_result(request, f"/admin/problems/{problem.id}", messages)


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
    sections = {key: getattr(problem, key) for key in STATEMENT_SECTIONS}
    # 欄が 1 つだった頃の問題文は、見出しをもとに分けて表示する（保存するまで DB は変わらない）
    split = None if any(sections[k] for k in sections if k != "statement") else split_sections(problem.statement)
    # テストケースと画像は大きいことがあるので、一覧には中身を読み込まない
    cases = db.execute(select(
        Testcase.id, Testcase.name, Testcase.is_sample,
        func.length(Testcase.input_data).label("input_size"), func.length(Testcase.output_data).label("output_size"),
    ).where(Testcase.problem_id == problem_id)).all()
    assets = db.execute(
        select(ProblemAsset.id, ProblemAsset.name)
        .where(ProblemAsset.problem_id == problem_id).order_by(ProblemAsset.name)
    ).all()
    return render(
        request, db, "admin/problem_form.html", contest=problem.contest, problem=problem, is_new=False,
        sections=split or sections, was_split=split is not None, assets=assets,
        cases=sorted(cases, key=lambda c: natural_key(c.name)), samples=list_samples(db, problem_id),
        max_image_bytes=MAX_ASSET_BYTES,
    )


@router.post("/problems/{problem_id}")
def update_problem(
    problem_id: int, request: Request, form: FormData = Depends(read_form), db: Session = Depends(get_db),
):
    if r := _guard(request):
        return r
    problem = _get_problem(db, problem_id)
    judge_before = JudgeSpec.of(problem)
    url = f"/admin/problems/{problem_id}"
    try:
        messages = _save_problem(db, problem, form)
    except ValueError as e:
        return _form_result(request, url, [("error", str(e))], 400)
    messages.insert(0, ("success", "問題を保存しました。"))
    messages += _check_checker(db, problem)
    worker.wake()  # AC チェックを頼まれていれば始める（判定プログラムの確認より先だと、終わるまで保存が待たされる）
    if JudgeSpec.of(problem) != judge_before and problem.submissions:
        messages.append((
            "info", "判定方法を変更しました。既存の提出に反映するには「この問題の全提出をリジャッジ」を押してください。",
        ))
    return _form_result(request, url, messages)


@router.post("/preview")
def preview_problem(
    request: Request, problem_id: int | None = None,
    form: FormData = Depends(read_form), db: Session = Depends(get_db),
):
    """作問画面のプレビュー。フォームの内容を、保存せずに問題ページと同じテンプレートで描画する。"""
    if r := _guard(request):
        return r
    problem = _new_problem()
    problem.id = problem_id
    _read_fields(problem, form)  # 入力途中で数として読めない項目は、初期値で表示する
    edits, new = _sample_edits(form)
    stored = []
    if problem_id is not None:
        stored = list_samples(db, problem_id, include=_ids(form, "make_sample"))
    removed = _ids(form, "delete_case") | _ids(form, "unmake_sample")
    # DB のケースを書き換えないよう、写しを作って変更を反映する
    samples = [
        _edit_sample(
            Testcase(id=c.id, input_data=c.input_data, output_data=c.output_data, note=c.note), edits.get(c.id, {})
        )
        for c in stored if c.id not in removed
    ]
    samples += [_edit_sample(_blank_sample(), values) for values in new]
    return templates.TemplateResponse(request, "_problem.html", {"problem": problem, "samples": samples})


@router.get("/problems/{problem_id}/check")
def check_result(problem_id: int, request: Request, db: Session = Depends(get_db)):
    """AC チェックの結果（作問画面がチェック中に繰り返し読み込む）。"""
    if r := _guard(request):
        return r
    problem = _get_problem(db, problem_id)
    return templates.TemplateResponse(request, "admin/_check.html", {"problem": problem})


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
            .values(status=WJ, time_ms=None, judged_at=None, compile_message="")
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
