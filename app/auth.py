from __future__ import annotations

import hashlib
import hmac
import secrets
from concurrent.futures import ThreadPoolExecutor

from fastapi import Request
from itsdangerous import BadData, URLSafeTimedSerializer
from sqlalchemy.orm import Session

from . import config
from .models import User

_N, _R, _P = 2**14, 8, 1

# 1 回の計算に約 16 MB を使い、計算したスレッドがそれを抱え続ける。一斉にログインされてもメモリが足りるように、
# リクエストごとのスレッドではなく、専用の 2 スレッドだけで計算する
_hash_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="password-hash")


def _scrypt(password: str, salt: bytes) -> str:
    return _hash_pool.submit(hashlib.scrypt, password.encode(), salt=salt, n=_N, r=_R, p=_P).result().hex()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt${salt.hex()}${_scrypt(password, salt)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, salt_hex, digest_hex = stored.split("$")
    except ValueError:
        return False
    if algo != "scrypt":
        return False
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt_hex)), digest_hex)


# ---------- メールのリンクに付けるトークン（署名してあるので、DB には保存しない） ----------

RESET_TOKEN_MINUTES = 60
EMAIL_TOKEN_HOURS = 72


def _serializer(purpose: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(config.SECRET_KEY, salt=f"rippro-{purpose}")


def _password_mark(user: User) -> str:
    """パスワードかメールアドレスを変えると変わる値。再設定のリンクを 1 回しか使えなくするために使う。"""
    return hashlib.sha256(f"{user.email}\n{user.password_hash}".encode()).hexdigest()[:32]


def reset_token(user: User) -> str:
    return _serializer("password-reset").dumps([user.id, _password_mark(user)])


def user_from_reset_token(db: Session, token: str) -> User | None:
    try:
        user_id, mark = _serializer("password-reset").loads(token, max_age=RESET_TOKEN_MINUTES * 60)
    except BadData:
        return None
    user = db.get(User, user_id)
    return user if user is not None and hmac.compare_digest(mark, _password_mark(user)) else None


def email_token(user: User) -> str:
    return _serializer("verify-email").dumps([user.id, user.email])


def user_from_email_token(db: Session, token: str) -> User | None:
    try:
        user_id, email = _serializer("verify-email").loads(token, max_age=EMAIL_TOKEN_HOURS * 3600)
    except BadData:
        return None
    user = db.get(User, user_id)
    return user if user is not None and user.email == email else None


def verify_admin_password(password: str) -> bool:
    if not config.ADMIN_PASSWORD:
        return False
    return hmac.compare_digest(password.encode(), config.ADMIN_PASSWORD.encode())


SUSPENDED_MESSAGE = "このアカウントは利用停止中です。心当たりが無いときは、管理者に連絡してください。"


def current_user(request: Request, db: Session) -> User | None:
    user_id = request.session.get("user_id")
    if user_id is None:
        return None
    user = db.get(User, user_id)
    if user is None:
        request.session.pop("user_id", None)
    elif user.suspended:  # ログイン中に利用停止になった。ログアウトさせて、次に表示するページで知らせる
        request.session.pop("user_id", None)
        request.session["flash"] = [*request.session.get("flash", []), ["error", SUSPENDED_MESSAGE]]
        return None
    return user


def is_admin(request: Request) -> bool:
    return bool(request.session.get("admin"))
