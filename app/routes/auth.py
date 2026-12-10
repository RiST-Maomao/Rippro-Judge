"""チームの登録・ログイン・ログアウト。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import hash_password, verify_password
from ..contest import get_contest
from ..db import get_db
from ..models import Team
from ..web import flash, redirect, render

router = APIRouter()

NAME_MAX = 32
PASSWORD_MIN = 4


@router.get("/register")
def register_form(request: Request, db: Session = Depends(get_db)):
    return render(request, db, "register.html", name="")


@router.post("/register")
def register(
    request: Request,
    name: str = Form(""),
    password: str = Form(""),
    db: Session = Depends(get_db),
):
    name = " ".join(name.split())  # 前後と連続する空白を整理
    contest = get_contest(db)
    error = None
    if not contest.registration_open:
        error = "現在チーム登録は締め切られています。"
    elif not name or len(name) > NAME_MAX:
        error = f"チーム名は 1〜{NAME_MAX} 文字で入力してください。"
    elif len(password) < PASSWORD_MIN:
        error = f"パスワードは {PASSWORD_MIN} 文字以上にしてください。"
    elif db.scalars(select(Team).where(Team.name == name)).first() is not None:
        error = "そのチーム名は既に使われています。"
    if error:
        flash(request, error, "error")
        return render(request, db, "register.html", status_code=400, name=name)

    team = Team(name=name, password_hash=hash_password(password))
    db.add(team)
    db.commit()
    request.session["team_id"] = team.id
    flash(request, f"チーム「{name}」を登録しました。", "success")
    return redirect("/")


@router.get("/login")
def login_form(request: Request, db: Session = Depends(get_db)):
    return render(request, db, "login.html", name="")


@router.post("/login")
def login(
    request: Request,
    name: str = Form(""),
    password: str = Form(""),
    db: Session = Depends(get_db),
):
    name = " ".join(name.split())
    team = db.scalars(select(Team).where(Team.name == name)).first()
    if team is None or not verify_password(password, team.password_hash):
        flash(request, "チーム名またはパスワードが違います。", "error")
        return render(request, db, "login.html", status_code=400, name=name)
    request.session["team_id"] = team.id
    flash(request, f"チーム「{team.name}」でログインしました。", "success")
    return redirect("/")


@router.post("/logout")
def logout(request: Request):
    request.session.pop("team_id", None)
    return redirect("/")
