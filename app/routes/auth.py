"""アカウント（個人）の登録・ログイン・設定と、チームの作成・参加・脱退。"""
from __future__ import annotations

import re
import secrets

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from sqlalchemy import case, delete, func, or_, select, update
from sqlalchemy.orm import Session

from .. import config, mail
from ..auth import SUSPENDED_MESSAGE, current_user, hash_password, verify_password
from ..contest import BEFORE, UNSET, contest_phase, team_of
from ..db import get_db
from ..judge.languages import LANGUAGES
from ..models import PasswordRequest, Submission, Team, TeamMember, User
from ..timeutil import fmt_jst, utcnow
from ..web import flash, redirect, render
from .public import get_visible_contest

router = APIRouter()

NAME_MAX = 32
NAME_CHANGES_MAX = 3  # ユーザー名を変更できる回数（アカウントごとの合計）
PASSWORD_MIN = 6
NAME_LOGIN_FAILURES = 5  # ユーザー名でのログインで、1 日に間違えられる回数。メールアドレスなら数えない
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

def email_format_error(email: str) -> str | None:
    if not EMAIL_RE.fullmatch(email) or len(email) > 254:
        return "メールアドレスの形式が正しくありません。"
    return None


def _email_error(db: Session, email: str, user: User | None = None) -> str | None:
    if error := email_format_error(email):
        return error
    owner = db.scalars(select(User).where(User.email == email)).first()
    if owner is not None and owner is not user:
        return "そのメールアドレスは既に登録されています。"
    return None


def _users_named(db: Session, name: str) -> list[User]:
    """そのユーザー名の人。大文字と小文字は区別しない。

    昔は同じ名前でも登録できたので、2 人以上いることがある。SQLite の lower() は英字だけなので、完全一致でも探す。
    """
    return list(db.scalars(select(User).where(or_(User.name == name, func.lower(User.name) == name.lower()))))


def _name_error(db: Session, name: str, user: User | None = None) -> str | None:
    if not name or len(name) > NAME_MAX:
        return f"ユーザー名は 1〜{NAME_MAX} 文字で入力してください。"
    if EMAIL_RE.fullmatch(name):  # ログインで、ほかの人のメールアドレスと紛らわしい
        return "メールアドレスの形のユーザー名は使えません。"
    if any(owner is not user for owner in _users_named(db, name)):
        return "そのユーザー名は既に使われています。"
    return None


def password_error(password: str, confirm: str) -> str | None:
    if len(password) < PASSWORD_MIN:
        return f"パスワードは {PASSWORD_MIN} 文字以上にしてください。"
    return None if password == confirm else "新しいパスワードが確認用と一致しません。"


def set_password(db: Session, user: User, password: str) -> None:
    """パスワードを変える（保存は呼び出し側）。管理者への再設定のリクエストが残っていれば、もう要らないので消す。"""
    user.password_hash = hash_password(password)
    user.login_failures = 0
    db.execute(delete(PasswordRequest).where(PasswordRequest.email == user.email))


@router.get("/register")
def register_form(request: Request, db: Session = Depends(get_db)):
    return render(request, db, "register.html", email="", name="", agree=False, confirm_email=True, mail_mode=mail.mode())


@router.post("/register")
def register(
    request: Request,
    tasks: BackgroundTasks,
    email: str = Form(""),
    name: str = Form(""),
    password: str = Form(""),
    agree: str = Form(""),
    confirm_email: str = Form(""),
    db: Session = Depends(get_db),
):
    email, name = email.strip().lower(), _clean(name)
    error = _email_error(db, email) or _name_error(db, name) or password_error(password, password)
    if not error and not agree:
        error = "アカウントを作るには、利用規約とプライバシーポリシーへの同意が必要です。"
    if error:
        flash(request, error, "error")
        return render(
            request, db, "register.html", status_code=400,
            email=email, name=name, agree=bool(agree), confirm_email=bool(confirm_email), mail_mode=mail.mode(),
        )

    user = User(email=email, name=name, password_hash=hash_password(password))
    db.add(user)
    db.commit()
    request.session["user_id"] = user.id
    flash(request, "アカウントを作成しました。参加するコンテストを選んで、チームを作成するか参加してください。", "success")
    flash(request, "Ctrl + D（Mac は ⌘ + D）で、このサイトをブックマークできます。", "info")
    if confirm_email and mail.mode() != "off" and mail.queue_confirmation(tasks, user):
        flash(request, f"{user.email} に確認メールを送りました。リンクを開かなくても、サイトは使えます。", "info")
    return redirect("/contests")


@router.get("/login")
def login_form(request: Request, db: Session = Depends(get_db)):
    return render(request, db, "login.html", login="")


def _start_name_login(db: Session, user: User) -> bool:
    """ユーザー名でのログインを、今日もう 1 回試せるか。

    同時に何回も試されても上限を超えないよう、パスワードを確かめる前に失敗として数えておき、合っていたら取り消す。
    """
    today = fmt_jst(utcnow(), "%Y-%m-%d")
    counted = db.execute(
        update(User)
        .where(User.id == user.id, or_(User.login_failed_on != today, User.login_failures < NAME_LOGIN_FAILURES))
        .values(login_failures=case((User.login_failed_on == today, User.login_failures + 1), else_=1), login_failed_on=today)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    db.refresh(user)
    return counted.rowcount == 1


@router.post("/login")
def login(request: Request, login: str = Form(""), password: str = Form(""), db: Session = Depends(get_db)):
    """ユーザー名かメールアドレスと、パスワードでログインする。"""
    login = _clean(login)
    found = list(db.scalars(select(User).where(User.email == login.lower())))
    named = [] if found else _users_named(db, login)
    found += [u for u in named if _start_name_login(db, u)]
    matched = [u for u in found if verify_password(password, u.password_hash)]
    if matched:
        for u in found:  # 本人だと分かったので、数え直す。同じ名前のほかの人の分は、今の 1 回を取り消す
            u.login_failures = 0 if u in matched else User.login_failures - 1
        db.commit()
    if len(matched) != 1:
        error = "ユーザー名（メールアドレス）またはパスワードが違います。"
        if matched:  # 昔からある同じ名前の人どうしで、パスワードまで同じ
            error = "このユーザー名では区別できません。メールアドレスでログインしてください。"
        elif named:
            left = NAME_LOGIN_FAILURES - min(u.login_failures for u in named)
            error += f"ユーザー名でのログインは、今日はあと {left} 回まで間違えられます。"
            if left <= 0:
                error = (f"パスワードを {NAME_LOGIN_FAILURES} 回間違えたので、今日はもうユーザー名ではログインできません。"
                         "メールアドレスでログインするか、明日もう一度試してください。")
        flash(request, error, "error")
        return render(request, db, "login.html", status_code=400 if found or not named else 429, login=login)
    user = matched[0]
    if user.suspended:
        flash(request, SUSPENDED_MESSAGE, "error")
        return render(request, db, "login.html", status_code=403, login=login)
    request.session["user_id"] = user.id
    flash(request, f"{user.name} さん、ようこそ。", "success")
    return redirect("/contests")


@router.post("/logout")
def logout(request: Request):
    request.session.pop("user_id", None)
    return redirect("/")


ACCOUNT_ITEMS = {"email": "メールアドレス", "name": "ユーザー名", "password": "パスワード"}


def _account_page(request: Request, db: Session, code_templates: dict[str, str], status_code: int = 200, unsaved=False):
    return render(
        request, db, "account.html", status_code=status_code, code_templates=code_templates,
        unsaved=unsaved, items=ACCOUNT_ITEMS, mail_mode=mail.mode(),
    )


@router.get("/account")
def account(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if user is None:
        return redirect("/login")
    return _account_page(request, db, user.code_templates)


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
        return _account_page(request, db, templates, status_code=400, unsaved=True)
    user.code_templates = templates
    db.commit()
    flash(request, "コードのひな形を保存しました。開いたままの問題のページは、再読み込みすると変わります。", "success")
    return redirect("/account")


def _rename(db: Session, user: User, name: str) -> str | None:
    """ユーザー名を変えて、回数を数える。変えられなければ、その理由を返す。"""
    if name == user.name:
        return "今と同じユーザー名です。"
    if error := _name_error(db, name, user):
        return error
    # 同時に何回も送られても上限を超えないよう、回数の確認と変更を一度に行う
    renamed = db.execute(
        update(User).where(User.id == user.id, User.name_changes < NAME_CHANGES_MAX)
        .values(name=name, name_changes=User.name_changes + 1).execution_options(synchronize_session=False)
    )
    db.commit()
    db.refresh(user)
    return None if renamed.rowcount == 1 else f"ユーザー名を変更できるのは {NAME_CHANGES_MAX} 回までです。"


def _change_page(request: Request, db: Session, item: str, status_code: int = 200, **values):
    return render(
        request, db, "account_change.html", status_code=status_code,
        item=item, title=f"{ACCOUNT_ITEMS[item]}の変更", mail_mode=mail.mode(), name_changes_max=NAME_CHANGES_MAX, **values,
    )


@router.get("/account/{item}")
def change_form(item: str, request: Request, db: Session = Depends(get_db)):
    if item not in ACCOUNT_ITEMS:
        raise HTTPException(404)
    user = current_user(request, db)
    if user is None:
        return redirect("/login")
    return _change_page(request, db, item, email="", name="")


@router.post("/account/{item}")
def change_account(
    item: str, request: Request, tasks: BackgroundTasks, current: str = Form(""),
    email: str = Form(""), name: str = Form(""), password: str = Form(""), confirm: str = Form(""),
    db: Session = Depends(get_db),
):
    """メールアドレス・ユーザー名・パスワードのどれか 1 つを変える。どれも今のパスワードが要る。"""
    if item not in ACCOUNT_ITEMS:
        raise HTTPException(404)
    user = current_user(request, db)
    if user is None:
        return redirect("/login")
    email, name = email.strip().lower(), _clean(name)
    if not verify_password(current, user.password_hash):
        error = "現在のパスワードが違います。"
    elif item == "email":
        error = _email_error(db, email, user)
    elif item == "name":
        error = _rename(db, user, name)
    else:
        error = password_error(password, confirm)
    if error:
        flash(request, error, "error")
        return _change_page(request, db, item, status_code=400, email=email, name=name)

    if item == "email" and email != user.email:
        user.email, user.email_verified = email, False
    elif item == "password":
        set_password(db, user, password)
    db.commit()
    flash(request, f"{ACCOUNT_ITEMS[item]}を変更しました。", "success")
    if item == "email" and not user.email_verified and mail.mode() != "off" and mail.queue_confirmation(tasks, user):
        flash(request, f"{user.email} に確認メールを送りました。届かないときは、アドレスが間違っていないか確認してください。", "info")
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
