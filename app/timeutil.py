"""時刻ユーティリティ。DB には UTC の naive datetime で保存し、表示は JST に変換する。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9), "JST")


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_jst(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc).astimezone(JST)


def fmt_jst(dt: datetime | None, fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    j = to_jst(dt)
    return j.strftime(fmt) if j else ""


def to_epoch_ms(dt: datetime | None) -> int | None:
    """JavaScript の Date と同じ、1970 年からのミリ秒。"""
    return None if dt is None else int(dt.replace(tzinfo=timezone.utc).timestamp() * 1000)


def to_input_value(dt: datetime | None) -> str:
    """<input type="datetime-local"> 用の値（JST）。"""
    return fmt_jst(dt, "%Y-%m-%dT%H:%M")


def parse_jst_input(value: str | None) -> datetime | None:
    """datetime-local の値（JST とみなす）を UTC naive に変換する。空なら None。"""
    value = (value or "").strip()
    if not value:
        return None
    local = datetime.fromisoformat(value).replace(tzinfo=JST)
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def fmt_elapsed(seconds: float | None) -> str:
    """経過秒を H:MM:SS（1時間未満は MM:SS）で表す。"""
    if seconds is None:
        return ""
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"
