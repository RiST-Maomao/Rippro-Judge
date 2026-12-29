"""お知らせと質問（クラリフィケーション）の取得。

参加者に見えるのは次のものだけ:
  - 運営からのお知らせ
  - 自分のチームの質問（未回答のものも含む）
  - 他のチームの質問のうち、運営が「全員に公開」で回答したもの（どのチームの質問かは見せない）
"""
from __future__ import annotations

from sqlalchemy import and_, false, func, or_, select
from sqlalchemy.orm import Session, joinedload

from .contest import list_problems
from .models import Clarification, Contest, PasswordRequest, Problem, Team

# 画面に出すのは問題記号と問題名だけなので、大きいことがある問題文や解説は読み込まない
_WITH_PROBLEM = joinedload(Clarification.problem).load_only(Problem.label, Problem.title)


def _visible_to(contest: Contest, team: Team | None):
    public = and_(Clarification.is_public.is_(True), Clarification.published_at.is_not(None))
    own = Clarification.team_id == team.id if team is not None else false()
    return and_(Clarification.contest_id == contest.id, or_(public, own))


def visible_clarifications(db: Session, contest: Contest, team: Team | None) -> list[Clarification]:
    """参加者に見えるお知らせと質問（新しい順）。"""
    return list(db.scalars(
        select(Clarification).options(_WITH_PROBLEM)
        .where(_visible_to(contest, team))
        .order_by(func.coalesce(Clarification.published_at, Clarification.created_at).desc(), Clarification.id.desc())
    ))


def published_times(db: Session, contest: Contest, team: Team | None) -> list:
    """参加者に届いたお知らせ・回答の時刻（ブラウザ側で未読の件数を数えるのに使う）。"""
    return list(db.scalars(
        select(Clarification.published_at)
        .where(_visible_to(contest, team), Clarification.published_at.is_not(None))
        .order_by(Clarification.published_at)
    ))


def announcements(db: Session, contest: Contest, limit: int) -> list[Clarification]:
    """運営からのお知らせ（新しい順）。"""
    return list(db.scalars(
        select(Clarification).options(_WITH_PROBLEM)
        .where(Clarification.contest_id == contest.id, Clarification.team_id.is_(None))
        .order_by(Clarification.published_at.desc(), Clarification.id.desc()).limit(limit)
    ))


def all_clarifications(db: Session, contest: Contest) -> list[Clarification]:
    """管理画面用: コンテストの全てのお知らせと質問（古い順）。"""
    return list(db.scalars(
        select(Clarification)
        .options(_WITH_PROBLEM, joinedload(Clarification.team), joinedload(Clarification.user))
        .where(Clarification.contest_id == contest.id).order_by(Clarification.id)
    ))


def unanswered_counts(db: Session) -> dict[int, int]:
    """コンテストごとの未回答の質問の数。"""
    return dict(db.execute(
        select(Clarification.contest_id, func.count())
        .where(Clarification.team_id.is_not(None), Clarification.published_at.is_(None))
        .group_by(Clarification.contest_id)
    ).all())


def unanswered_questions(db: Session) -> list[Clarification]:
    """全コンテストの未回答の質問（コンテストごとに、古い順）。"""
    return list(db.scalars(
        select(Clarification)
        .options(_WITH_PROBLEM, *(joinedload(r) for r in (Clarification.contest, Clarification.team, Clarification.user)))
        .where(Clarification.team_id.is_not(None), Clarification.published_at.is_(None))
        .order_by(Clarification.contest_id, Clarification.id)
    ))


def inbox_count(db: Session) -> int:
    """管理者がまだ対応していない、パスワードの再設定のリクエストと質問の数。"""
    return db.scalar(select(func.count()).select_from(PasswordRequest)) + sum(unanswered_counts(db).values())


def pick_problem(db: Session, contest: Contest, problem_id: str) -> Problem | None:
    """フォームで選ばれた問題。空欄（コンテスト全体）や、別のコンテストの問題なら None。"""
    return next((p for p in list_problems(db, contest.id) if str(p.id) == problem_id), None)
