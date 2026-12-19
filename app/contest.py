from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Contest, Problem, Team, TeamMember, User
from .timeutil import utcnow

UNSET, BEFORE, RUNNING, ENDED = "unset", "before", "running", "ended"
PHASE_LABELS = {UNSET: "開始時刻未設定", BEFORE: "開始前", RUNNING: "開催中", ENDED: "終了"}


def contest_phase(contest: Contest, now: datetime | None = None) -> str:
    now = now or utcnow()
    if contest.start_at is None:
        return UNSET
    if now < contest.start_at:
        return BEFORE
    if contest.end_at is not None and now >= contest.end_at:
        return ENDED
    return RUNNING


def can_see_contest(contest: Contest | None, admin: bool) -> bool:
    """非公開（準備中）のコンテストは管理者にしか見えない。"""
    return contest is not None and (admin or contest.visible)


def can_view_problems(contest: Contest, admin: bool) -> bool:
    return admin or (contest.visible and contest_phase(contest) in (RUNNING, ENDED))


def can_submit(contest: Contest, admin: bool) -> bool:
    # 管理者は開始前でも動作確認のために提出できる（順位表には反映されない）。
    return admin or (contest.visible and contest_phase(contest) == RUNNING)


def list_contests(db: Session, admin: bool) -> list[Contest]:
    q = select(Contest).order_by(Contest.start_at.desc().nulls_first(), Contest.id.desc())
    if not admin:
        q = q.where(Contest.visible.is_(True))
    return list(db.scalars(q))


def group_contests(contests: list[Contest]) -> dict[str, list[Contest]]:
    """開催中・開催予定・終了に分ける（開催予定と開催中は開始が早い順）。"""
    groups: dict[str, list[Contest]] = {RUNNING: [], BEFORE: [], ENDED: []}
    for c in contests:
        phase = contest_phase(c)
        groups[BEFORE if phase == UNSET else phase].append(c)
    for key in (RUNNING, BEFORE):
        groups[key].sort(key=lambda c: (c.start_at is None, c.start_at or datetime.max, c.id))
    return groups


def list_problems(db: Session, contest_id: int) -> list[Problem]:
    return list(db.scalars(
        select(Problem).where(Problem.contest_id == contest_id).order_by(Problem.label, Problem.id)
    ))


def team_of(db: Session, user: User | None, contest_id: int) -> Team | None:
    """ユーザーがそのコンテストで所属しているチーム。"""
    if user is None:
        return None
    return db.scalars(
        select(Team).join(TeamMember, TeamMember.team_id == Team.id)
        .where(TeamMember.user_id == user.id, TeamMember.contest_id == contest_id)
    ).first()
