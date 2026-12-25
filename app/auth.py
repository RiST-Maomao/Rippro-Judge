from __future__ import annotations

import hashlib
import hmac
import secrets
from concurrent.futures import ThreadPoolExecutor

from fastapi import Request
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


def verify_admin_password(password: str) -> bool:
    if not config.ADMIN_PASSWORD:
        return False
    return hmac.compare_digest(password.encode(), config.ADMIN_PASSWORD.encode())


def current_user(request: Request, db: Session) -> User | None:
    user_id = request.session.get("user_id")
    if user_id is None:
        return None
    user = db.get(User, user_id)
    if user is None:
        request.session.pop("user_id", None)
    return user


def is_admin(request: Request) -> bool:
    return bool(request.session.get("admin"))
