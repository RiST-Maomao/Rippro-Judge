"""アカウント（個人）の登録・ログインと、チームの作成・参加・脱退。"""
from __future__ import annotations

import re
import secrets

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..auth import current_user, hash_password, verify_password
from ..contest import BEFORE, UNSET, contest_phase, get_contest
from ..db import get_db
from ..models import Submission, Team, User
from ..web import flash, redirect, render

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
    contest = get_contest(db)
    error = None
    if not contest.registration_open:
        error = "現在アカウント登録は締め切られています。"
    elif not EMAIL_RE.fullmatch(email) or len(email) > 254:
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
    flash(request, "アカウントを作成しました。続けてチームを作成するか、チームに参加してください。", "success")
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


# ---------- チーム ----------

def _require_teamless_user(request: Request, db: Session):
    """(user, エラー時のリダイレクト) を返す。"""
    user = current_user(request, db)
    if user is None:
        flash(request, "先にログインしてください。", "warn")
        return None, redirect("/login")
    if user.team is not None:
        flash(request, "既にチームに所属しています。", "warn")
        return None, redirect("/")
    if not get_contest(db).registration_open:
        flash(request, "現在チームの作成・参加は締め切られています。", "error")
        return None, redirect("/")
    return user, None


@router.post("/team/create")
def create_team(request: Request, team_name: str = Form(""), db: Session = Depends(get_db)):
    user, r = _require_teamless_user(request, db)
    if r:
        return r
    team_name = _clean(team_name)
    if not team_name or len(team_name) > NAME_MAX:
        flash(request, f"チーム名は 1〜{NAME_MAX} 文字で入力してください。", "error")
        return redirect("/")
    if db.scalars(select(Team).where(Team.name == team_name)).first() is not None:
        flash(request, "そのチーム名は既に使われています。", "error")
        return redirect("/")
    team = Team(name=team_name, join_code=new_join_code(db))
    db.add(team)
    user.team = team
    db.commit()
    flash(request, f"チーム「{team.name}」を作成しました。招待コードをチームメンバーに伝えてください。", "success")
    return redirect("/")


@router.post("/team/join")
def join_team(request: Request, join_code: str = Form(""), db: Session = Depends(get_db)):
    user, r = _require_teamless_user(request, db)
    if r:
        return r
    code = join_code.strip().upper().replace("-", "").replace(" ", "")
    team = db.scalars(select(Team).where(Team.join_code == code)).first() if code else None
    if team is None:
        flash(request, "招待コードが正しくありません。", "error")
        return redirect("/")
    user.team = team
    db.commit()
    flash(request, f"チーム「{team.name}」に参加しました。", "success")
    return redirect("/")


@router.post("/team/leave")
def leave_team(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if user is None or user.team is None:
        return redirect("/")
    if contest_phase(get_contest(db)) not in (UNSET, BEFORE):
        flash(request, "コンテスト開始後はチームを抜けられません。", "error")
        return redirect("/")
    team = user.team
    user.team = None
    db.flush()
    # 誰もいなくなり提出も無いチームは削除する
    remaining = db.scalar(select(func.count()).select_from(User).where(User.team_id == team.id))
    has_subs = db.scalars(select(Submission.id).where(Submission.team_id == team.id)).first()
    if remaining == 0 and has_subs is None:
        db.delete(team)
    db.commit()
    flash(request, "チームを抜けました。", "success")
    return redirect("/")
