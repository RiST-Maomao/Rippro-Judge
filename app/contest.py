from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Contest, Problem
from .timeutil import utcnow

UNSET, BEFORE, RUNNING, ENDED = "unset", "before", "running", "ended"
PHASE_LABELS = {UNSET: "開始時刻未設定", BEFORE: "開始前", RUNNING: "開催中", ENDED: "終了"}


def get_contest(db: Session) -> Contest:
    contest = db.scalars(select(Contest).order_by(Contest.id).limit(1)).first()
    if contest is None:
        contest = Contest(id=1)
        db.add(contest)
        db.commit()
    return contest


def contest_phase(contest: Contest, now: datetime | None = None) -> str:
    now = now or utcnow()
    if contest.start_at is None:
        return UNSET
    if now < contest.start_at:
        return BEFORE
    if contest.end_at is not None and now >= contest.end_at:
        return ENDED
    return RUNNING


def can_view_problems(contest: Contest, admin: bool) -> bool:
    return admin or contest_phase(contest) in (RUNNING, ENDED)


def can_submit(contest: Contest, admin: bool) -> bool:
    # 管理者は開始前でも動作確認のために提出できる（順位表には反映されない）。
    return admin or contest_phase(contest) == RUNNING


def list_problems(db: Session) -> list[Problem]:
    return list(db.scalars(select(Problem).order_by(Problem.label, Problem.id)))
