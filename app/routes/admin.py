"""作問者（管理者）向けの画面。"""
from __future__ import annotations

import functools
import itertools
import re
import threading
from collections import Counter

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from sqlalchemy import delete, exists, func, insert, literal, select, update
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from .. import config
from ..assets import detect_image_type, sanitize_asset_name
from ..auth import is_admin, verify_admin_password
from ..clarifications import all_clarifications, inbox_count, pick_problem, unanswered_counts, unanswered_questions
from ..contest import count_problems, is_frozen, list_contests, list_problems, list_samples
from ..db import get_db
from ..export import problem_json, testcases_zip
from ..judge import generate
from ..judge.checker import EXACT, INTERACTIVE, JUDGE_MODES, SPECIAL, CheckerError, JudgeSpec, rejected_samples
from ..judge.languages import DEFAULT_LANGUAGE, LANGUAGES
from ..judge.scheduler import cpu_lock
from ..judge.worker import case_args, natural_key, worker
from ..models import (
    AC, DEFAULT_MEMORY_LIMIT_MB, DEFAULT_TIME_LIMIT_MS, PENDING_STATUSES, WJ,
    Clarification, Contest, PasswordRequest, Problem, ProblemAsset, Submission, SubmissionResult, Team, TeamMember, Testcase, User,
)
from ..statement import STATEMENT_SECTIONS, split_sections
from ..timeutil import parse_jst_input, utcnow
from ..web import flash, redirect, render, templates
from .auth import password_error, set_password

router = APIRouter(prefix="/admin")


def _guard(request: Request):
    if not is_admin(request):
        return redirect("/admin/login")
    return None


def _one_at_a_time(f):
    """同時に呼ばれても 1 件ずつ実行する。保存の二度押しで、同じ名前の登録が重なって失敗するのを防ぐ。"""
    lock = threading.Lock()

    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        with lock:
            return f(*args, **kwargs)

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
    return render(
        request, db, "admin/contests.html", contests=contests,
        team_counts=team_counts, problem_counts=count_problems(db), unanswered=unanswered_counts(db),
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
    flash(request, f"コンテスト「{contest.name}」を作成しました（非公開）。時刻と問題を設定し、ACチェックを済ませてから公開してください。", "success")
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
        publish_blocker=_publish_blocker(problems),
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
    visible: bool | None = Form(None),  # 「公開する」「非公開にする」を押したときだけ送られる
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
    contest.penalty_minutes = max(0, min(penalty_minutes, 1000))
    contest.freeze_minutes = max(0, min(freeze_minutes, 1000))
    contest.practice_open = practice_open is not None
    contest.max_team_size = max(0, min(max_team_size, 100))
    # 確かめるのは公開するときだけ。後から AC チェックが外れても公開したままにする（開催中に参加者から見えなくならないように）
    blocker = _publish_blocker(list_problems(db, contest.id)) if visible and not contest.visible else ""
    if visible is not None and not blocker:
        contest.visible = visible
    db.commit()
    if visible is None or blocker:
        flash(request, "コンテスト設定を保存しました。", "success")
    else:
        flash(request, f"設定を保存し、コンテストを{'公開しました' if visible else '非公開にしました'}。", "success")
    if blocker:
        flash(request, f"公開できませんでした。{blocker}", "error")
    if contest.freeze_minutes and end is None:
        flash(request, "終了時刻が無いので、順位表は凍結されません。", "warn")
    return back


def _publish_blocker(problems: list[Problem]) -> str:
    """公開できないなら、その理由。すべての問題が AC チェック済みのときだけ公開できる。"""
    if not problems:
        return "問題が 1 問もありません。"
    unchecked = [p.label for p in problems if p.solution_status != AC]
    return f"ACチェックが済んでいない問題があります（{'、'.join(unchecked)}）。" if unchecked else ""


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
    inbox: str = Form(""), db: Session = Depends(get_db),
):
    if r := _guard(request):
        return r
    item = _get_clarification(db, clarification_id)
    back = redirect("/admin/inbox" if inbox else f"/admin/contests/{item.contest_id}/clarifications")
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
#
# 作問画面では、設定・問題文・画像・サンプル・テストケースを 1 つのフォームでまとめて保存する（作成も編集も同じ）。
# 送られてこなかった項目は変更しない。編集画面は変更した欄だけを送るので、複数人で同じ問題の別々の欄を
# 直しても、互いの変更を古い内容で上書きしない。
#
# 「保存してACチェック」（check）では、保存した後にワーカーが模範解答を全ケースで判定する。
# 判定に関わるものを変えて保存すると、未チェックに戻る。

_TEXT_FIELDS = (
    "label", "title", *STATEMENT_SECTIONS, "editorial", "judge_mode", "checker_source", "interactor_source",
    "solution_language", "solution_source", "generator_source",
)
_NUMBER_FIELDS = {
    "points": ("点数", int),
    "time_limit_ms": ("実行時間制限", int),
    "memory_limit_mb": ("メモリ制限", int),
    "float_tolerance": ("許容誤差", float),
}
_CASE_FIELD = re.compile(r"(sample|case)-(new)?(\d+)-(name|input|output|note)")
MAX_CASE_NAME = 100
SUSPEND_REASON_MAX = 500
MAX_ASSET_BYTES = 2 * 1024 * 1024
MAX_FORM_ITEMS = 20_000  # 既定の 1000 では、大量のテストケースをまとめて登録・削除できない
MAX_TEXT_BYTES = 64 * 1024 * 1024  # 既定の 1 MB では、大きい入力を欄に貼り付けられない


async def read_form(request: Request) -> FormData:
    if not is_admin(request):  # この後ログイン画面へ移るので、大きいかもしれない中身は読まない
        return FormData()
    return await request.form(max_files=MAX_FORM_ITEMS, max_fields=MAX_FORM_ITEMS, max_part_size=MAX_TEXT_BYTES)


def _clean_text(text: str) -> str:
    """改行を LF に揃え、DB（PostgreSQL）に保存できない NUL 文字を除く。空白だけなら空にする。"""
    text = text.replace("\r\n", "\n").replace("\0", "")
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
            setattr(problem, name, _clean_text(form[name]))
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
    if problem.judge_mode == INTERACTIVE and not problem.interactor_source:
        raise ValueError("インタラクティブにする場合は、対話する判定プログラムを入力してください。")
    if problem.solution_source and "solution_language" in form and problem.solution_language not in LANGUAGES:
        raise ValueError("模範解答の言語は、このサーバーでは使えません。ほかの言語を選んでください。")
    if len(problem.solution_source.encode()) > config.MAX_SOURCE_BYTES:
        raise ValueError(f"模範解答が大きすぎます（提出と同じく {config.MAX_SOURCE_BYTES // 1024} KB まで）。")


def _case_fields(form: FormData) -> tuple[dict[int, dict], list[dict]]:
    """サンプルとテストケースの欄を、({登録済みのケースの id: 変更する欄}, [新しいケースの欄]) に分ける。

    欄の名前は、サンプルが sample-<id>-input、それ以外が case-<id>-input（name・output・note も同様）で、
    新しいケースは <id> の代わりに new<番号>。入力と出力は、文字の代わりにファイルでもよい。
    新しいケースの欄には is_sample を加える。何も書かれていない新しいサンプルは無視する。
    """
    edits: dict[int, dict] = {}
    new: dict[tuple[bool, int], dict] = {}
    for key, value in form.multi_items():
        m = _CASE_FIELD.fullmatch(key)
        if m is None or not (isinstance(value, str) or value.filename):  # 選んでいないファイル欄は、名前の無いファイルになる
            continue
        is_sample, number = m[1] == "sample", int(m[3])
        fields = new.setdefault((is_sample, number), {}) if m[2] else edits.setdefault(number, {})
        fields[m[4]] = value
    return edits, [
        {**fields, "is_sample": is_sample} for (is_sample, _), fields in sorted(new.items(), key=lambda item: item[0])
        if not is_sample or any(not isinstance(v, str) or v.strip() for k, v in fields.items() if k != "name")
    ]


def _case_name(fields: dict) -> str:
    """テスト名。「.txt」は画面で付けるので、書かれていたら除く。"""
    return _clean_text(fields.get("name", "")).strip().removesuffix(".txt").strip()


def _case_bytes(value: str | UploadFile) -> bytes:
    """入力・出力の中身。書いてもファイルを選んでも同じになるように、改行を LF にそろえ、最後にも改行を付ける。"""
    # 空のファイルは改行だけにする（長さ 0 だと、まだ登録していないことになる）
    data = value.encode() if isinstance(value, str) else value.file.read() or b"\n"
    data = data.replace(b"\r\n", b"\n")
    return data if not data or data.endswith(b"\n") else data + b"\n"


def _edit_case(case: Testcase, fields: dict) -> Testcase:
    case.generated = False  # 手で変えたケースは、テストケースを生成し直しても消えないようにする
    if "name" in fields:
        case.name = _case_name(fields)
    if "input" in fields:
        case.input_data = _case_bytes(fields["input"])
    if "output" in fields:
        case.output_data = _case_bytes(fields["output"])
    if "note" in fields:
        case.note = _clean_text(fields["note"]).strip()
    return case


def _new_case(is_sample: bool, **values) -> Testcase:
    return Testcase(**{"name": "", "input_data": b"", "output_data": b"", "note": "", "is_sample": is_sample, **values})


def _case_names(names: list[str]) -> str:
    """メッセージに出すテスト名（多ければ途中まで）。"""
    shown = "、".join(f"{name}.txt" for name in sorted(names, key=natural_key)[:5])
    return shown + (f" ほか {len(names) - 5} 件" if len(names) > 5 else "")


def _save_cases(db: Session, problem: Problem, form: FormData) -> list[tuple[str, str]]:
    """サンプルとテストケースを保存する（削除は済んでいる）。"""
    in_problem = Testcase.problem_id == problem.id
    for field, is_sample in (("make_sample", True), ("unmake_sample", False)):
        if ids := _ids(form, field):
            db.execute(  # サンプルにしたケースが、テストケースの生成し直しで消えないようにする
                update(Testcase).where(in_problem, Testcase.id.in_(ids)).values(is_sample=is_sample, generated=False)
            )

    edits, new = _case_fields(form)
    cases = db.scalars(select(Testcase).where(in_problem, Testcase.id.in_(edits))).all()  # 中身は読み込まれない

    renamed = {case.id: _case_name(edits[case.id]) for case in cases if "name" in edits[case.id]}
    given = [*renamed.values(), *map(_case_name, new)]
    if "" in given:
        raise ValueError("テスト名が空のケースがあります。")
    if too_long := [name for name in given if len(name) > MAX_CASE_NAME]:
        raise ValueError(f"テスト名は {MAX_CASE_NAME} 文字までにしてください（{_case_names(too_long)}）。")
    others = db.scalars(select(Testcase.name).where(in_problem, Testcase.id.not_in(renamed)))
    if repeated := [name for name, count in Counter([*given, *others]).items() if count > 1]:
        raise ValueError(f"テスト名が重複しています（{_case_names(repeated)}）。")

    for case in cases:
        if case.id in renamed:
            case.name = f"/{case.id}"  # 名前を入れ替えるときに途中で重複しないように、いったん仮の名前にする
    db.flush()
    # 大きいファイルをいくつも同時にメモリに置かないように、1 件ずつ DB に送る
    for case in cases:
        _edit_case(case, edits[case.id])
        db.flush()
        db.expire(case)
    for fields in new:
        db.add(_edit_case(_new_case(fields["is_sample"], problem_id=problem.id), fields))
        db.flush()

    no_output = [] if problem.judge_mode == INTERACTIVE else db.execute(  # インタラクティブでは、出力は無くてもよい
        select(Testcase.name, Testcase.is_sample).where(in_problem, func.length(Testcase.output_data) == 0)
    ).all()
    if samples := [name for name, is_sample in no_output if is_sample]:
        raise ValueError(
            f"出力が空のサンプルがあります（{_case_names(samples)}）。出力を入れるか、不要なサンプルは削除してください。"
        )
    messages = []
    if added := sum(not fields["is_sample"] for fields in new):
        messages.append(("success", f"テストケースを {added} 件追加しました。"))
    if no_output and problem.judge_mode != SPECIAL:
        messages.append((
            "warn", f"出力が空のテストケースがあります（{_case_names([name for name, _ in no_output])}）。"
            "特別ジャッジとインタラクティブのほかは、すべてのテストケースに出力が必要です。",
        ))
    return messages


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


def _judge_settings(problem: Problem) -> tuple:
    """ケースのほかに、模範解答の判定結果を左右するもの。"""
    return (
        problem.time_limit_ms, problem.memory_limit_mb, JudgeSpec.of(problem),
        problem.solution_language, problem.solution_source,
    )


def _cases_changed(form: FormData) -> bool:
    """判定に関わるケースの変更があるか（テスト名や説明を変えただけなら False）。"""
    edits, new = _case_fields(form)
    return bool(
        new or any(name in form for name in ("make_sample", "unmake_sample", "delete_case"))
        or any({"input", "output"} & fields.keys() for fields in edits.values())
    )


def _count_cases(db: Session, problem: Problem) -> int:
    return db.scalar(select(func.count()).select_from(Testcase).where(Testcase.problem_id == problem.id))


def _set_check(db: Session, problem: Problem, status: str) -> None:
    """AC チェックの状態を変える（WJ なら始まり、空なら未チェックに戻る）。"""
    # 読み込んだ後にチェックが始まっていても確実に上書きするため、値が同じでも UPDATE する
    db.execute(update(Problem).where(Problem.id == problem.id).values(solution_status=status, solution_result=None))


def _update_check(db: Session, problem: Problem, form: FormData, settings_changed: bool) -> list[tuple[str, str]]:
    """AC チェックを始めるか、判定に関わるものが変わったので未チェックに戻す。"""
    messages = []
    if "check" in form:
        if not problem.solution_source:
            raise ValueError("ACチェックをするには、模範解答を入力してください。")
        if not _count_cases(db, problem):
            raise ValueError("ACチェックをするには、サンプルかテストケースを登録してください。")
        status = WJ
    elif settings_changed or _cases_changed(form):
        status = ""
        if problem.solution_status == AC:
            messages.append(("warn", "判定に関わる変更をしたので、「ACチェック済み」を外しました。もう一度ACチェックをしてください。"))
    else:
        return []
    _set_check(db, problem, status)
    return messages


@_one_at_a_time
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
        messages += _save_cases(db, problem, form)
        messages += _update_check(db, problem, form, _judge_settings(problem) != settings_before)
    except ValueError:
        db.rollback()
        raise
    db.commit()
    return messages


def _check_checker(db: Session, problem: Problem) -> list[tuple[str, str]]:
    """判定プログラムがコンパイルできるか確かめる。特別ジャッジでは、サンプルの出力を正解と判定するかも確かめる。"""
    spec = JudgeSpec.of(problem)
    if not spec.uses_program:
        return []
    samples = case_args(list_samples(db, problem.id)) if spec.mode == SPECIAL else []
    with cpu_lock.low(timeout=120) as acquired:
        if not acquired:
            return [("info", "ジャッジが混雑しているため判定プログラムの確認を省略しました。")]
        try:
            rejected = rejected_samples(spec.checker_source, samples)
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


def _after_save(db: Session, problem: Problem, form: FormData) -> list[tuple[str, str]]:
    """AC チェックを始める。頼まれていなければ、判定プログラムだけを確かめる（AC チェックはその確認を含む）。"""
    if "check" in form:
        worker.wake()
        return []
    messages = _check_checker(db, problem)
    if problem.contest.visible and problem.solution_status not in (AC, *PENDING_STATUSES):
        messages.append(("warn", "この問題は、ACチェックが済んでいないまま公開中です。「保存してACチェック」で確かめてください。"))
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
        contest_id=contest_id, points=100, time_limit_ms=DEFAULT_TIME_LIMIT_MS, memory_limit_mb=DEFAULT_MEMORY_LIMIT_MB,
        float_tolerance=1e-6, solution_status="",
        **{**dict.fromkeys(_TEXT_FIELDS, ""), "judge_mode": EXACT, "solution_language": DEFAULT_LANGUAGE},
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
    messages += _after_save(db, problem, form)
    if not _count_cases(db, problem):
        messages.append(("warn", "テストケースがまだありません。登録するまで提出を判定できません。"))
    return _form_result(request, f"/admin/problems/{problem.id}", messages)


def _get_problem(db: Session, problem_id: int) -> Problem:
    problem = db.get(Problem, problem_id)
    if problem is None:
        raise HTTPException(404)
    return problem


def _split_statement(problem: Problem) -> dict[str, str] | None:
    """欄が 1 つだった頃の問題文を、見出しをもとに欄ごとに分ける。分けなくてよければ None。"""
    if any(getattr(problem, key) for key in STATEMENT_SECTIONS if key != "statement"):
        return None
    return split_sections(problem.statement)


@router.get("/problems/{problem_id}")
def edit_problem_form(problem_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    problem = _get_problem(db, problem_id)
    split = _split_statement(problem)  # 分けて表示する（保存するまで DB は変わらない）
    # テストケースと画像は大きいことがあるので、一覧には中身を読み込まない
    cases = db.execute(select(
        Testcase.id, Testcase.name, Testcase.generated,
        func.length(Testcase.input_data).label("input_size"), func.length(Testcase.output_data).label("output_size"),
    ).where(Testcase.problem_id == problem_id, Testcase.is_sample.is_(False))).all()
    assets = db.execute(
        select(ProblemAsset.id, ProblemAsset.name)
        .where(ProblemAsset.problem_id == problem_id).order_by(ProblemAsset.name)
    ).all()
    return render(
        request, db, "admin/problem_form.html", contest=problem.contest, problem=problem, is_new=False,
        sections=split or {key: getattr(problem, key) for key in STATEMENT_SECTIONS},
        was_split=split is not None, assets=assets,
        cases=sorted(cases, key=lambda c: natural_key(c.name)), samples=list_samples(db, problem_id),
        max_image_bytes=MAX_ASSET_BYTES,
        copy_targets=[c for c in list_contests(db, admin=True) if c.id != problem.contest_id],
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
    messages += _after_save(db, problem, form)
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
    edits, new = _case_fields(form)
    stored = []
    if problem_id is not None:
        stored = list_samples(db, problem_id, include=_ids(form, "make_sample"))
    removed = _ids(form, "delete_case") | _ids(form, "unmake_sample")
    # DB のケースを書き換えないよう、写しを作って変更を反映する
    samples = [
        _edit_case(
            _new_case(
                True, id=c.id, name=c.name, input_data=c.input_data, output_data=c.output_data, note=c.note,
            ),
            edits.get(c.id, {}),
        )
        for c in stored if c.id not in removed
    ]
    samples += [_edit_case(_new_case(True), fields) for fields in new if fields["is_sample"]]
    samples.sort(key=lambda c: natural_key(c.name))
    return templates.TemplateResponse(request, "_problem.html", {"problem": problem, "samples": samples})


@router.get("/problems/{problem_id}/check")
def check_result(problem_id: int, request: Request, db: Session = Depends(get_db)):
    """AC チェックの結果（作問画面がチェック中に繰り返し読み込む）。"""
    if r := _guard(request):
        return r
    problem = _get_problem(db, problem_id)
    return templates.TemplateResponse(request, "admin/_check.html", {"problem": problem})


@router.post("/problems/{problem_id}/copy")
def copy_problem(problem_id: int, request: Request, contest_id: int = Form(...), db: Session = Depends(get_db)):
    """問題を、テストケースや画像も含めて別のコンテストへ複製する（提出と AC チェックの結果は複製しない）。"""
    if r := _guard(request):
        return r
    problem, target = _get_problem(db, problem_id), _get_contest(db, contest_id)
    duplicated = db.scalars(
        select(Problem.id).where(Problem.contest_id == target.id, Problem.label == problem.label)
    ).first() is not None
    copied = Problem(contest_id=target.id, **{k: getattr(problem, k) for k in (*_TEXT_FIELDS, *_NUMBER_FIELDS)})
    db.add(copied)
    db.flush()
    # テストケースは大きいことがあるので、サーバーのメモリに読み込まず DB の中で複製する
    for model, columns in (
        (Testcase, ("name", "input_data", "output_data", "is_sample", "note", "generated")),
        (ProblemAsset, ("name", "content_type", "data")),
    ):
        source = select(literal(copied.id), *(getattr(model, c) for c in columns)).where(model.problem_id == problem.id)
        db.execute(insert(model).from_select(["problem_id", *columns], source))
    db.commit()
    flash(
        request, f"「{target.name}」に問題 {copied.label} をコピーしました。いま開いているのはコピー先の問題です。"
        "コンテストを公開する前に、ACチェックをしてください。", "success",
    )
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


# ---------- 登録済みのケースの中身と、問題のコピー ----------

_NO_STORE = {"Cache-Control": "no-store"}  # テストケースや模範解答を、ブラウザのキャッシュに残さない


def _get_case(db: Session, problem_id: int, case_id: int) -> Testcase:
    case = db.get(Testcase, case_id)
    if case is None or case.problem_id != problem_id:
        raise HTTPException(404)
    return case


@router.get("/problems/{problem_id}/testcases/{case_id}")
def testcase_fields(problem_id: int, case_id: int, request: Request, db: Session = Depends(get_db)):
    """登録済みのテストケースの、入力と出力の欄（作問画面が、カードを開いたときに読み込む）。"""
    if r := _guard(request):
        return r
    case = _get_case(db, problem_id, case_id)
    return HTMLResponse(templates.env.get_template("admin/_case.html").module.case_fields("case", case.id, case))


@router.get("/problems/{problem_id}/testcases/{case_id}/{kind}.txt")
def testcase_file(problem_id: int, case_id: int, kind: str, request: Request, db: Session = Depends(get_db)):
    """ケースの入力か出力のダウンロード（作問画面には、大きいと先頭しか出ない）。"""
    if r := _guard(request):
        return r
    case = _get_case(db, problem_id, case_id)
    if kind not in ("input", "output"):
        raise HTTPException(404)
    data = case.input_data if kind == "input" else case.output_data
    return Response(data, media_type="text/plain; charset=utf-8", headers=_NO_STORE)


@router.get("/problems/{problem_id}/testcases.zip")
def testcases_file(problem_id: int, request: Request, db: Session = Depends(get_db)):
    """サンプルとテストケースを、まとめてダウンロードする。"""
    if r := _guard(request):
        return r
    return StreamingResponse(
        testcases_zip(_get_problem(db, problem_id).id), media_type="application/zip", headers=_NO_STORE,
    )


@router.get("/problems/{problem_id}/problem.json")
def problem_file(problem_id: int, request: Request, db: Session = Depends(get_db)):
    """問題のコピー。テストケースや画像も含めた全部を、作成画面に貼り付けられる JSON にする。"""
    if r := _guard(request):
        return r
    problem = _get_problem(db, problem_id)
    # 問題記号は、貼り付ける先のコンテストで決まるので入れない
    values = {name: getattr(problem, name) for name in (*_TEXT_FIELDS, *_NUMBER_FIELDS) if name != "label"}
    values |= _split_statement(problem) or {}
    return StreamingResponse(problem_json(problem_id, values), media_type="application/json", headers=_NO_STORE)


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
    solution_language: str = Form(DEFAULT_LANGUAGE),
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
    judge_before = _judge_settings(problem)
    problem.generator_source, problem.solution_source = generator_source, solution_source
    problem.solution_language = solution_language
    if _judge_settings(problem) != judge_before:
        _set_check(db, problem, "")
    db.commit()

    counts = {
        "min": count_min, "small": count_small, "random": count_random,
        "edge": count_edge, "max": count_max, "large": count_large,
    }
    error = None
    if not generator_source:
        error = "入力を作るコードを書いてください。"
    elif not all(0 <= n <= generate.MAX_COUNT for n in counts.values()) or not any(counts.values()):
        error = f"作る個数は、1 種類につき 0〜{generate.MAX_COUNT} 件で、合わせて 1 件以上にしてください。"
    elif not trial and not solution_source and problem.judge_mode != INTERACTIVE:
        error = "模範解答を入力してください（出力を作るのに使います）。"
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


# ---------- リクエスト・質問 ----------

@router.get("/inbox")
def inbox(request: Request, db: Session = Depends(get_db)):
    """まだ対応していない、パスワードの再設定のリクエストと、全コンテストの質問。"""
    if r := _guard(request):
        return r
    questions = itertools.groupby(unanswered_questions(db), key=lambda c: c.contest)
    return render(
        request, db, "admin/inbox.html",
        requests=db.execute(
            select(PasswordRequest, User).outerjoin(User, User.email == PasswordRequest.email).order_by(PasswordRequest.id)
        ).all(),
        questions=[(contest, list(items)) for contest, items in questions],
    )


@router.get("/inbox/count")
def inbox_status(request: Request, db: Session = Depends(get_db)):
    """開いたままのページが、件数を取り直すための API。"""
    if not is_admin(request):
        raise HTTPException(403)
    return {"count": inbox_count(db)}


@router.post("/password-requests/{request_id}/delete")
def delete_password_request(request_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    db.execute(delete(PasswordRequest).where(PasswordRequest.id == request_id))
    db.commit()
    flash(request, "リクエストを消しました。", "success")
    return redirect("/admin/inbox")


@router.post("/users/{user_id}/password")
def reset_password(user_id: int, request: Request, password: str = Form(""), db: Session = Depends(get_db)):
    """本人からの再設定のリクエストに応えて、パスワードを変える。リクエストの無い人のパスワードは変えられない。"""
    if r := _guard(request):
        return r
    user = _get_user(db, user_id)
    if db.scalar(select(PasswordRequest.id).where(PasswordRequest.email == user.email)) is None:
        flash(request, f"{user.name}（{user.email}）からの再設定のリクエストが無いので、パスワードは変えられません。", "error")
    elif error := password_error(password, password):
        flash(request, error, "error")
    else:
        set_password(db, user, password)
        db.commit()
        flash(request, f"{user.name}（{user.email}）のパスワードを変更しました。新しいパスワードを本人に伝えてください。", "success")
    return redirect("/admin/inbox")


def _get_user(db: Session, user_id: int) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(404)
    return user


@router.get("/users/{user_id}/suspend")
def suspend_form(user_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    return render(request, db, "admin/suspend.html", target=_get_user(db, user_id), reason="", confirm_name="")


@router.post("/users/{user_id}/suspend")
def suspend_user(
    user_id: int, request: Request, reason: str = Form(""), confirm_name: str = Form(""), db: Session = Depends(get_db),
):
    """アカウントを利用停止にする。所属・提出・順位には触らないので、解除すれば元どおりに使える。"""
    if r := _guard(request):
        return r
    user = _get_user(db, user_id)
    if user.suspended:
        flash(request, f"{user.name}（{user.email}）は、すでに利用停止中です。", "info")
        return redirect("/admin/users")
    reason, confirm_name = reason.replace("\r\n", "\n").strip(), confirm_name.strip()
    error = None
    if not reason or len(reason) > SUSPEND_REASON_MAX:
        error = f"理由を、{SUSPEND_REASON_MAX} 文字以内で入力してください。"
    elif confirm_name != user.name:
        error = "入力したユーザー名が違います。止める相手が合っているか確かめてください。"
    if error:
        flash(request, error, "error")
        return render(
            request, db, "admin/suspend.html", status_code=400, target=user, reason=reason, confirm_name=confirm_name,
        )
    user.suspended, user.suspended_at, user.suspend_reason = True, utcnow(), reason
    db.commit()
    flash(request, f"{user.name}（{user.email}）を利用停止にしました。", "success")
    return redirect("/admin/users")


@router.post("/users/{user_id}/unsuspend")
def unsuspend_user(user_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    user = _get_user(db, user_id)
    user.suspended = False  # 停止した日時と理由は、後から見られるように残す
    db.commit()
    flash(request, f"{user.name}（{user.email}）の利用停止を解除しました。もう一度ログインすると使えます。", "success")
    return redirect("/admin/users")


@router.post("/users/{user_id}/delete")
def delete_user(user_id: int, request: Request, db: Session = Depends(get_db)):
    if r := _guard(request):
        return r
    user = _get_user(db, user_id)
    if not user.suspended:  # 元に戻せないので、まず利用停止にしてもらう
        flash(request, "削除できるのは、利用停止中のアカウントだけです。", "error")
    else:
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
