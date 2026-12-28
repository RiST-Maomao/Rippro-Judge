from __future__ import annotations

from collections.abc import Collection
from datetime import datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, undefer_group

from .judge.worker import natural_key
from .models import AC, Contest, Problem, Submission, Team, TeamMember, Testcase, User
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
    if admin:
        return True
    phase = contest_phase(contest)
    return contest.visible and (phase == RUNNING or (phase == ENDED and contest.practice_open))


def is_practice(contest: Contest, submission: Submission) -> bool:
    """コンテスト終了後の提出か（順位表には反映されない）。"""
    return contest.end_at is not None and submission.submitted_at >= contest.end_at


def can_view_editorial(contest: Contest, admin: bool) -> bool:
    """解説はコンテストが終わるまで参加者に見せない。"""
    return admin or (contest.visible and contest_phase(contest) == ENDED)


def can_view_all_submissions(contest: Contest) -> bool:
    """ほかのチームの提出を参加者が見られるか。終了するまでと、順位表の最終結果を発表するまでは見せない。"""
    return contest.visible and contest_phase(contest) == ENDED and not is_frozen(contest)


def freeze_time(contest: Contest) -> datetime | None:
    """順位表を凍結する時刻。凍結しない設定か、終了時刻が無ければ None。"""
    if not contest.freeze_minutes or contest.end_at is None:
        return None
    at = contest.end_at - timedelta(minutes=contest.freeze_minutes)
    return max(at, contest.start_at) if contest.start_at is not None else at


def is_frozen(contest: Contest, now: datetime | None = None) -> bool:
    """順位表が凍結中か。終了しても、管理者が結果を公開するまでは凍結したままにする。"""
    at = freeze_time(contest)
    if at is None or (now or utcnow()) < at:
        return False
    # 公開した後にコンテストを延長した場合などは、凍結開始より前の公開なので無効とみなす
    return contest.revealed_at is None or contest.revealed_at < at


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


def count_problems(db: Session) -> dict[int, tuple[int, int]]:
    """コンテストごとの (問題数, そのうち AC チェック済みの数)。問題が無いコンテストは含まない。"""
    rows = db.execute(
        select(Problem.contest_id, func.count(), func.count().filter(Problem.solution_status == AC))
        .group_by(Problem.contest_id)
    )
    return {contest_id: (total, checked) for contest_id, total, checked in rows}


def list_samples(db: Session, problem_id: int, include: Collection[int] = ()) -> list[Testcase]:
    """問題ページに出すサンプルを表示順に返す。include には、サンプルとして扱いたい他のケースの id を渡せる。

    サンプル以外のケースは大きいことがあるので読み込まない。
    """
    cases = db.scalars(
        select(Testcase)
        .where(Testcase.problem_id == problem_id, or_(Testcase.is_sample.is_(True), Testcase.id.in_(include)))
        .options(undefer_group("data"))
    )
    return sorted(cases, key=lambda c: natural_key(c.name))


def team_of(db: Session, user: User | None, contest_id: int) -> Team | None:
    """ユーザーがそのコンテストで所属しているチーム。"""
    if user is None:
        return None
    return db.scalars(
        select(Team).join(TeamMember, TeamMember.team_id == Team.id)
        .where(TeamMember.user_id == user.id, TeamMember.contest_id == contest_id)
    ).first()
