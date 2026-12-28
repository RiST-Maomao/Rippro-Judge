"""アカウント（個人）の登録・ログイン・設定と、チームの作成・参加・脱退。"""
from __future__ import annotations

import re
import secrets

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import config
from ..auth import current_user, hash_password, verify_password
from ..contest import BEFORE, UNSET, contest_phase, team_of
from ..db import get_db
from ..judge.languages import LANGUAGES
from ..models import Submission, Team, TeamMember, User
from ..web import flash, redirect, render
from .public import get_visible_contest

router = APIRouter()

NAME_MAX = 32
PASSWORD_MIN = 6
EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
JOIN_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 紛らわしい 0/O, 1/I を除く


def _clean(s: str) -> str:
    return " ".join(s.split())  # 前後と連続する空白を整理


def new_join_code(db: Session) -> str:
    while True:
        code = "".join(secrets.choice(JOIN_CODE_ALPHABET) for _ in range(8))
        if db.scalars(select(Team.id).where(Team.join_code == code)).first() is None:
            return code


# ---------- アカウント ----------

@router.get("/register")
def register_form(request: Request, db: Session = Depends(get_db)):
    return render(request, db, "register.html", email="", name="")


@router.post("/register")
def register(
    request: Request,
    email: str = Form(""),
    name: str = Form(""),
    password: str = Form(""),
    db: Session = Depends(get_db),
):
    email, name = email.strip().lower(), _clean(name)
    error = None
    if not EMAIL_RE.fullmatch(email) or len(email) > 254:
        error = "メールアドレスの形式が正しくありません。"
    elif not name or len(name) > NAME_MAX:
        error = f"名前は 1〜{NAME_MAX} 文字で入力してください。"
    elif len(password) < PASSWORD_MIN:
        error = f"パスワードは {PASSWORD_MIN} 文字以上にしてください。"
    elif db.scalars(select(User).where(User.email == email)).first() is not None:
        error = "そのメールアドレスは既に登録されています。"
    if error:
        flash(request, error, "error")
        return render(request, db, "register.html", status_code=400, email=email, name=name)

    user = User(email=email, name=name, password_hash=hash_password(password))
    db.add(user)
    db.commit()
    request.session["user_id"] = user.id
    flash(request, "アカウントを作成しました。参加するコンテストを選んで、チームを作成するか参加してください。", "success")
    return redirect("/")


@router.get("/login")
def login_form(request: Request, db: Session = Depends(get_db)):
    return render(request, db, "login.html", email="")


@router.post("/login")
def login(
    request: Request,
    email: str = Form(""),
    password: str = Form(""),
    db: Session = Depends(get_db),
):
    email = email.strip().lower()
    user = db.scalars(select(User).where(User.email == email)).first()
    if user is None or not verify_password(password, user.password_hash):
        flash(request, "メールアドレスまたはパスワードが違います。", "error")
        return render(request, db, "login.html", status_code=400, email=email)
    request.session["user_id"] = user.id
    flash(request, f"{user.name} さん、ようこそ。", "success")
    return redirect("/")


@router.post("/logout")
def logout(request: Request):
    request.session.pop("user_id", None)
    return redirect("/")


@router.get("/account")
def account(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if user is None:
        return redirect("/login")
    return render(request, db, "account.html", code_templates=user.code_templates)


@router.post("/account/name")
def change_name(request: Request, name: str = Form(""), db: Session = Depends(get_db)):
    user = current_user(request, db)
    if user is None:
        return redirect("/login")
    name = _clean(name)
    if not name or len(name) > NAME_MAX:
        flash(request, f"名前は 1〜{NAME_MAX} 文字で入力してください。", "error")
    else:
        user.name = name
        db.commit()
        flash(request, "名前を変更しました。", "success")
    return redirect("/account")


@router.post("/account/password")
def change_password(
    request: Request, current: str = Form(""), password: str = Form(""), confirm: str = Form(""),
    db: Session = Depends(get_db),
):
    user = current_user(request, db)
    if user is None:
        return redirect("/login")
    if not verify_password(current, user.password_hash):
        flash(request, "現在のパスワードが違います。", "error")
    elif len(password) < PASSWORD_MIN:
        flash(request, f"新しいパスワードは {PASSWORD_MIN} 文字以上にしてください。", "error")
    elif password != confirm:
        flash(request, "新しいパスワードが確認用と一致しません。", "error")
    else:
        user.password_hash = hash_password(password)
        db.commit()
        flash(request, "パスワードを変更しました。", "success")
    return redirect("/account")


@router.post("/account/templates")
def change_code_templates(
    request: Request, language: list[str] = Form([]), source: list[str] = Form([]), db: Session = Depends(get_db),
):
    """コードのひな形を、言語ごとに保存する。もとのひな形と同じなら、変えていないものとして扱う。"""
    user = current_user(request, db)
    if user is None:
        return redirect("/login")
    templates = dict(user.code_templates)
    too_large = []
    for key, code in zip(language, source):
        if (lang := LANGUAGES.get(key)) is None:
            continue
        code = code.replace("\r\n", "\n")
        if len(code.encode()) > config.MAX_SOURCE_BYTES:
            too_large.append(lang.label)
        templates[key] = code
        if code == lang.template:
            del templates[key]
    if too_large:
        limit = config.MAX_SOURCE_BYTES // 1024
        flash(request, f"{'、'.join(too_large)} のひな形が大きすぎます（提出と同じく {limit} KB まで）。保存していません。", "error")
        return render(request, db, "account.html", status_code=400, code_templates=templates)
    user.code_templates = templates
    db.commit()
    flash(request, "コードのひな形を保存しました。開いたままの問題のページは、再読み込みすると変わります。", "success")
    return redirect("/account")


# ---------- チーム（コンテストごと） ----------

def _require_teamless_user(request: Request, db: Session, contest_id: int):
    """(user, contest, エラー時のリダイレクト) を返す。"""
    contest = get_visible_contest(db, request, contest_id)
    top = redirect(f"/contests/{contest.id}")
    user = current_user(request, db)
    if user is None:
        flash(request, "先にログインしてください。", "warn")
        return None, contest, redirect("/login")
    if team_of(db, user, contest.id) is not None:
        flash(request, "このコンテストでは既にチームに所属しています。", "warn")
        return None, contest, top
    if not contest.registration_open:
        flash(request, "現在このコンテストのチームの作成・参加は締め切られています。", "error")
        return None, contest, top
    return user, contest, None


@router.post("/contests/{contest_id}/team/create")
def create_team(contest_id: int, request: Request, team_name: str = Form(""), db: Session = Depends(get_db)):
    user, contest, r = _require_teamless_user(request, db, contest_id)
    if r:
        return r
    top = redirect(f"/contests/{contest.id}")
    team_name = _clean(team_name)
    if not team_name or len(team_name) > NAME_MAX:
        flash(request, f"チーム名は 1〜{NAME_MAX} 文字で入力してください。", "error")
        return top
    exists = db.scalars(select(Team.id).where(Team.contest_id == contest.id, Team.name == team_name)).first()
    if exists is not None:
        flash(request, "そのチーム名は既に使われています。", "error")
        return top
    team = Team(contest_id=contest.id, name=team_name, join_code=new_join_code(db))
    db.add(team)
    db.flush()
    db.add(TeamMember(team_id=team.id, user_id=user.id, contest_id=contest.id))
    db.commit()
    flash(request, f"チーム「{team.name}」を作成しました。招待コードをチームメンバーに伝えてください。", "success")
    return top


@router.post("/contests/{contest_id}/team/join")
def join_team(contest_id: int, request: Request, join_code: str = Form(""), db: Session = Depends(get_db)):
    user, contest, r = _require_teamless_user(request, db, contest_id)
    if r:
        return r
    top = redirect(f"/contests/{contest.id}")
    code = join_code.strip().upper().replace("-", "").replace(" ", "")
    # 人数を数えてから追加するまでの間に別の人が参加しないよう、チームの行をロックする（PostgreSQL のみ有効）
    team = db.scalars(select(Team).where(Team.join_code == code).with_for_update()).first() if code else None
    if team is None or team.contest_id != contest.id:
        flash(request, "招待コードが正しくありません。", "error")
        return top
    if contest.max_team_size and len(team.memberships) >= contest.max_team_size:
        flash(request, f"チーム「{team.name}」は人数の上限（{contest.max_team_size} 人）に達しています。", "error")
        return top
    db.add(TeamMember(team_id=team.id, user_id=user.id, contest_id=contest.id))
    db.commit()
    flash(request, f"チーム「{team.name}」に参加しました。", "success")
    return top


@router.post("/contests/{contest_id}/team/leave")
def leave_team(contest_id: int, request: Request, db: Session = Depends(get_db)):
    contest = get_visible_contest(db, request, contest_id)
    top = redirect(f"/contests/{contest.id}")
    user = current_user(request, db)
    team = team_of(db, user, contest.id)
    if team is None:
        return top
    if contest_phase(contest) not in (UNSET, BEFORE):
        flash(request, "コンテスト開始後はチームを抜けられません。", "error")
        return top
    leave_and_cleanup(db, team, user)
    db.commit()
    flash(request, "チームを抜けました。", "success")
    return top


def leave_and_cleanup(db: Session, team: Team, user: User) -> None:
    """チームから外し、誰もいなくなり提出も無いチームは削除する。"""
    for m in list(team.memberships):
        if m.user_id == user.id:
            team.memberships.remove(m)  # delete-orphan で削除される
            if m in user.memberships:
                user.memberships.remove(m)
    db.flush()
    remaining = db.scalar(select(func.count()).select_from(TeamMember).where(TeamMember.team_id == team.id))
    has_subs = db.scalars(select(Submission.id).where(Submission.team_id == team.id)).first()
    if remaining == 0 and has_subs is None:
        db.delete(team)
