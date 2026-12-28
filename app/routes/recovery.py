"""メールアドレスの確認と、パスワードを忘れたときの再設定（メール、または管理者へのリクエスト）。"""
from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, Form, Request
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .. import mail
from ..auth import RESET_TOKEN_MINUTES, current_user, user_from_email_token, user_from_reset_token
from ..db import get_db
from ..models import PasswordRequest, User
from ..timeutil import utcnow
from ..web import flash, redirect, render
from .auth import email_format_error, password_error, set_password

router = APIRouter()

MESSAGE_MAX = 500
MAX_REQUESTS = 200  # 対応していないリクエストの上限（いたずらで DB を埋められないように）
TOO_OFTEN = "続けて何度も送ることはできません。1 分以上あけて、もう一度試してください（1 時間に 5 通までです）。"


def _find_user(db: Session, email: str) -> User | None:
    return db.scalars(select(User).where(User.email == email)).first()


# ---------- メールアドレスの確認 ----------

@router.post("/account/verify")
def send_confirmation(request: Request, tasks: BackgroundTasks, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if user is None:
        return redirect("/login")
    if mail.mode() == "off":
        flash(request, "このサイトは今、メールを送れません。", "error")
    elif mail.queue_confirmation(tasks, user):
        flash(request, f"{user.email} に確認メールを送りました。メールのリンクを開いてください。", "success")
    else:
        flash(request, TOO_OFTEN, "error")
    return redirect("/account")


@router.get("/email/verify")
def verify_email(request: Request, token: str = "", db: Session = Depends(get_db)):
    user = user_from_email_token(db, token)
    if user is None:
        flash(request, "この確認リンクは使えません（期限が切れたか、メールアドレスが変更されています）。", "error")
    else:
        user.email_verified = True
        db.commit()
        flash(request, f"メールアドレス {user.email} を確認しました。", "success")
    return redirect("/account" if current_user(request, db) else "/login")


# ---------- パスワードの再設定 ----------

@router.get("/password/forgot")
def forgot_form(request: Request, db: Session = Depends(get_db)):
    if mail.mode() == "off":
        return redirect("/password/help")
    user = current_user(request, db)
    return render(request, db, "password_forgot.html", email=user.email if user else "")


@router.post("/password/forgot")
def forgot(request: Request, tasks: BackgroundTasks, email: str = Form(""), db: Session = Depends(get_db)):
    email = email.strip().lower()
    if mail.mode() == "off":
        return redirect("/password/help")
    if error := email_format_error(email):
        flash(request, error, "error")
        return render(request, db, "password_forgot.html", status_code=400, email=email)
    request.session["reset_email"] = email
    # 登録されているかどうかは、画面からは分からないようにする
    if not mail.queue_reset(tasks, email, _find_user(db, email)):
        flash(request, TOO_OFTEN, "error")
    return redirect("/password/sent")


@router.get("/password/sent")
def reset_mail_sent(request: Request, db: Session = Depends(get_db)):
    email = request.session.get("reset_email")
    if not email:
        return redirect("/password/forgot")
    return render(request, db, "password_sent.html", email=email, minutes=RESET_TOKEN_MINUTES, mail_mode=mail.mode())


@router.get("/password/reset")
def reset_form(request: Request, token: str = "", db: Session = Depends(get_db)):
    return _reset_page(request, db, token)


def _reset_page(request: Request, db: Session, token: str, status_code: int = 200):
    target = user_from_reset_token(db, token)
    if target is None:
        flash(request, "このリンクは使えません（期限が切れたか、すでに使われています）。もう一度メールを送ってください。", "error")
        return redirect("/password/forgot")
    page = render(request, db, "password_reset.html", status_code=status_code, target=target, token=token)
    page.headers["Referrer-Policy"] = "no-referrer"  # リンクの中のトークンを、ほかのサイトに渡さない
    return page


@router.post("/password/reset")
def reset(
    request: Request, token: str = Form(""), password: str = Form(""), confirm: str = Form(""), db: Session = Depends(get_db),
):
    if error := password_error(password, confirm):
        flash(request, error, "error")
        return _reset_page(request, db, token, status_code=400)
    user = user_from_reset_token(db, token)
    if user is None:
        return _reset_page(request, db, token)
    set_password(db, user, password)
    user.email_verified = True  # このアドレスに届いたリンクを開いている
    db.commit()
    request.session.pop("reset_email", None)
    if current_user(request, db) is user:
        flash(request, "パスワードを再設定しました。", "success")
        return redirect("/account")
    flash(request, "パスワードを再設定しました。新しいパスワードでログインしてください。", "success")
    return redirect("/login")


# ---------- メールが届かないとき: 管理者へのリクエスト ----------

def _help_page(request: Request, db: Session, status_code: int = 200, message: str = ""):
    user = current_user(request, db)
    email = request.session.get("reset_email") or (user.email if user else "")
    return render(request, db, "password_help.html", status_code=status_code, email=email, message=message, mail_mode=mail.mode())


@router.get("/password/help")
def help_form(request: Request, db: Session = Depends(get_db)):
    return _help_page(request, db)


@router.post("/password/request")
def send_request(
    request: Request, email: str = Form(""), message: str = Form(""),
    checked_spam: str = Form(""), checked_resend: str = Form(""), db: Session = Depends(get_db),
):
    email, message = email.strip().lower(), message.strip()
    existing = db.scalars(select(PasswordRequest).where(PasswordRequest.email == email)).first()
    error = email_format_error(email)
    if error is None:
        request.session["reset_email"] = email
        if mail.mode() != "off" and not (checked_spam and checked_resend):
            error = "先に、再送信と迷惑メールフォルダの確認をしてください。"
        elif not message or len(message) > MESSAGE_MAX:
            error = f"名前と連絡先を、{MESSAGE_MAX} 文字以内で入力してください。"
        elif existing is None and db.scalar(select(func.count()).select_from(PasswordRequest)) >= MAX_REQUESTS:
            error = "リクエストが多すぎて受け付けられません。管理者に直接連絡してください。"
    if error:
        flash(request, error, "error")
        return _help_page(request, db, 400, message)
    if existing is not None:  # 送り直したときは、前のリクエストと入れ替える
        db.execute(delete(PasswordRequest).where(PasswordRequest.id == existing.id))
    db.add(PasswordRequest(email=email, message=message, created_at=utcnow()))
    db.commit()
    flash(request, "管理者にリクエストを送りました。管理者から連絡が来るまでお待ちください。", "success")
    return redirect("/account" if current_user(request, db) else "/login")
