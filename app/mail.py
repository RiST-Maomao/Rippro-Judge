"""メールの送信。Render の無料プランは SMTP のポートが塞がれているので、Brevo の API（HTTPS）で送る。"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.request

from fastapi import BackgroundTasks

from . import config
from .auth import EMAIL_TOKEN_HOURS, RESET_TOKEN_MINUTES, email_token, reset_token
from .models import User

log = logging.getLogger("mail")

API_URL = "https://api.brevo.com/v3/smtp/email"
TIMEOUT_SEC = 20

# 同じ宛先に続けて送れる間隔と、1 時間に送れる数（いたずらで大量に送らせないため）
MIN_INTERVAL_SEC = 60
MAX_PER_HOUR = 5

_lock = threading.Lock()
_recent: dict[str, list[float]] = {}  # メールの種類と宛先 → この 1 時間に送った時刻


def mode() -> str:
    """on: メールを送る / log: 送る代わりにサーバーのログに出す（手元で動かすとき） / off: 設定が無いので送れない"""
    if config.BREVO_API_KEY and config.MAIL_FROM:
        return "on"
    return "off" if config.ON_RENDER else "log"


def _allow(kind: str, address: str) -> bool:
    """この宛先に今送ってよいか。よければ、送ったものとして数える。"""
    now = time.monotonic()
    with _lock:
        for key, times in list(_recent.items()):
            _recent[key] = [t for t in times if now - t < 3600]
            if not _recent[key]:
                del _recent[key]
        times = _recent.setdefault(f"{kind}:{address}", [])
        if len(times) >= MAX_PER_HOUR or (times and now - times[-1] < MIN_INTERVAL_SEC):
            return False
        times.append(now)
        return True


def queue_confirmation(tasks: BackgroundTasks, user: User) -> bool:
    """メールアドレスの確認メールを送る。続けて送りすぎているときは送らずに False を返す。"""
    if not _allow("confirm", user.email):
        return False
    tasks.add_task(
        _send, user.email, "【RiPPro Judge】メールアドレスの確認",
        f"{user.name} さん\n\n"
        "RiPPro Judge に登録されたメールアドレスの確認です。\n"
        f"次のリンクを開くと、確認が完了します（{EMAIL_TOKEN_HOURS} 時間以内）。\n\n"
        f"{config.SITE_URL}/email/verify?token={email_token(user)}\n\n"
        "心当たりが無い場合は、このメールを無視してください。\n",
    )
    return True


def queue_reset(tasks: BackgroundTasks, email: str, user: User | None) -> bool:
    """パスワードの再設定メールを送る（登録が無ければ何も送らない）。続けて送りすぎているときは False を返す。"""
    if not _allow("reset", email):
        return False
    if user is not None:
        tasks.add_task(
            _send, email, "【RiPPro Judge】パスワードの再設定",
            f"{user.name} さん\n\n"
            f"次のリンクを開いて、新しいパスワードを決めてください（{RESET_TOKEN_MINUTES} 分以内）。\n\n"
            f"{config.SITE_URL}/password/reset?token={reset_token(user)}\n\n"
            "心当たりが無い場合は、このメールを無視してください。パスワードは変わりません。\n",
        )
    return True


def _send(to: str, subject: str, text: str) -> None:
    """時間がかかるので、応答を返した後（BackgroundTasks）に実行する。失敗はログに残す。"""
    if mode() != "on":
        log.warning("メールの設定が無いので、送らずに内容を表示します\n宛先: %s\n件名: %s\n\n%s", to, subject, text)
        return
    request = urllib.request.Request(
        API_URL,
        data=json.dumps({
            "sender": {"name": "RiPPro Judge", "email": config.MAIL_FROM},
            "to": [{"email": to}],
            "subject": subject,
            "textContent": text,
        }).encode(),
        headers={"api-key": config.BREVO_API_KEY, "Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SEC):
            pass
    except urllib.error.HTTPError as e:
        log.error("メールを送れませんでした（%s）: %s", e.code, e.read(500).decode(errors="replace"))
    except OSError as e:
        log.error("メールを送れませんでした: %s", e)
