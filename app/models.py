"""DB モデル。スキーマを変えたら app/migrations/versions/ にマイグレーションを追加すること。"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base
from .timeutil import utcnow

# 判定結果
WJ = "WJ"  # 待機中
JUDGING = "JUDGING"
AC = "AC"
WA = "WA"
CE = "CE"
RE = "RE"
TLE = "TLE"
MLE = "MLE"
IE = "IE"  # 内部エラー（テストケース未登録など）
PENDING_STATUSES = (WJ, JUDGING)
# ペナルティの対象外（コンパイルエラーと内部エラー）
NO_PENALTY_STATUSES = (CE, IE)

# 新しい問題の制限の初期値。これと違う実行時間制限は、参加者が見落とさないように太字で表示する
DEFAULT_TIME_LIMIT_MS = 2000
DEFAULT_MEMORY_LIMIT_MB = 256


class Contest(Base):
    """コンテスト。複数を同時に開催できる（問題・チームはコンテストごと）。"""

    __tablename__ = "contest"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="Rippro コンテスト")
    start_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    end_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # チームの作成・参加を受け付けるか
    registration_open: Mapped[bool] = mapped_column(Boolean, default=True)
    # AC した問題について「誤答 1 回あたり何分」をタイムに加算するか
    penalty_minutes: Mapped[int] = mapped_column(Integer, default=5)
    # 参加者のコンテスト一覧に表示するか（準備中のコンテストは非公開にしておく）
    visible: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow, nullable=True)

    problems: Mapped[list[Problem]] = relationship(
        back_populates="contest", cascade="all, delete-orphan", passive_deletes=True,
        order_by=lambda: (Problem.label, Problem.id),
    )
    teams: Mapped[list[Team]] = relationship(
        back_populates="contest", cascade="all, delete-orphan", passive_deletes=True, order_by="Team.id",
    )


class User(Base):
    """参加者個人のアカウント（メールアドレスでログインする）。"""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    name: Mapped[str] = mapped_column(String(64))
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    memberships: Mapped[list[TeamMember]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )


class Team(Base):
    __tablename__ = "team"
    __table_args__ = (UniqueConstraint("contest_id", "name", name="uq_team_contest_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    contest_id: Mapped[int] = mapped_column(ForeignKey("contest.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(64))  # コンテスト内で一意
    # チーム参加用の招待コード（チームメンバーにだけ表示される）
    join_code: Mapped[str] = mapped_column(String(16), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    contest: Mapped[Contest] = relationship(back_populates="teams")
    memberships: Mapped[list[TeamMember]] = relationship(
        back_populates="team", cascade="all, delete-orphan", passive_deletes=True,
        order_by="TeamMember.id",
    )
    members: Mapped[list[User]] = relationship(
        secondary="team_member", order_by="User.id", viewonly=True
    )
    submissions: Mapped[list[Submission]] = relationship(
        back_populates="team", cascade="all, delete-orphan", passive_deletes=True
    )


class TeamMember(Base):
    """チームの所属。1 人はコンテストごとに 1 チームまで。"""

    __tablename__ = "team_member"
    __table_args__ = (UniqueConstraint("user_id", "contest_id", name="uq_team_member_user_contest"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("team.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    contest_id: Mapped[int] = mapped_column(ForeignKey("contest.id", ondelete="CASCADE"))
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    team: Mapped[Team] = relationship(back_populates="memberships")
    user: Mapped[User] = relationship(back_populates="memberships")


class Problem(Base):
    __tablename__ = "problem"

    id: Mapped[int] = mapped_column(primary_key=True)
    contest_id: Mapped[int] = mapped_column(ForeignKey("contest.id", ondelete="CASCADE"), index=True)
    label: Mapped[str] = mapped_column(String(16))  # A, B, C ...
    title: Mapped[str] = mapped_column(String(200))
    # 問題文は項目ごとに分けて持つ（どれも Markdown）。見出しは statement.STATEMENT_SECTIONS
    statement: Mapped[str] = mapped_column(Text, default="")
    constraints: Mapped[str] = mapped_column(Text, default="")
    input_format: Mapped[str] = mapped_column(Text, default="")
    output_format: Mapped[str] = mapped_column(Text, default="")
    points: Mapped[int] = mapped_column(Integer, default=100)
    time_limit_ms: Mapped[int] = mapped_column(Integer, default=DEFAULT_TIME_LIMIT_MS)
    memory_limit_mb: Mapped[int] = mapped_column(Integer, default=DEFAULT_MEMORY_LIMIT_MB)
    # 判定方法: exact（完全一致）/ float（誤差許容）/ special（特別ジャッジ）
    judge_mode: Mapped[str] = mapped_column(String(16), default="exact")
    float_tolerance: Mapped[float] = mapped_column(Float, default=1e-6)  # 絶対誤差・相対誤差の許容値
    checker_source: Mapped[str] = mapped_column(Text, default="")  # 特別ジャッジの C++ ソース（testlib 可）
    # 模範解答と、それを全ケースで判定した結果（AC チェック）。判定に関わるものを変えると未チェックに戻す
    solution_language: Mapped[str] = mapped_column(String(32), default="cpp")
    solution_source: Mapped[str] = mapped_column(Text, default="")
    solution_status: Mapped[str] = mapped_column(String(16), default="")  # 提出と同じ判定結果。空なら未チェック
    solution_result: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))  # 作問画面に出す詳細

    contest: Mapped[Contest] = relationship(back_populates="problems")
    testcases: Mapped[list[Testcase]] = relationship(
        back_populates="problem", cascade="all, delete-orphan", passive_deletes=True
    )
    assets: Mapped[list[ProblemAsset]] = relationship(
        back_populates="problem", cascade="all, delete-orphan", passive_deletes=True,
        order_by="ProblemAsset.name",
    )
    submissions: Mapped[list[Submission]] = relationship(
        back_populates="problem", cascade="all, delete-orphan", passive_deletes=True
    )


class ProblemAsset(Base):
    """問題文に貼る画像。問題文の Markdown から ![説明](ファイル名) で参照する。"""

    __tablename__ = "problem_asset"
    __table_args__ = (UniqueConstraint("problem_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    problem_id: Mapped[int] = mapped_column(ForeignKey("problem.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    content_type: Mapped[str] = mapped_column(String(64))
    data: Mapped[bytes] = mapped_column(LargeBinary)

    problem: Mapped[Problem] = relationship(back_populates="assets")


class Testcase(Base):
    __tablename__ = "testcase"
    __table_args__ = (UniqueConstraint("problem_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    problem_id: Mapped[int] = mapped_column(ForeignKey("problem.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))  # テスト名の「.txt」より前の部分
    # Render 無料プランは永続ディスクが無いので、テストケースも DB に保存する。
    input_data: Mapped[bytes] = mapped_column(LargeBinary)
    output_data: Mapped[bytes] = mapped_column(LargeBinary)  # 長さ 0 は、まだ登録していないことを表す
    # サンプル（問題ページに入力例・出力例として表示し、コードテストで使う）。ジャッジでも実行される。
    is_sample: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str] = mapped_column(Text, default="")  # サンプルの説明（Markdown）

    problem: Mapped[Problem] = relationship(back_populates="testcases")

    @property
    def file_name(self) -> str:
        """画面に出すテスト名。"""
        return f"{self.name}.txt"


class Submission(Base):
    __tablename__ = "submission"

    id: Mapped[int] = mapped_column(primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("team.id", ondelete="CASCADE"), index=True)
    # 提出したメンバー（アカウント削除後も提出は残す）
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    problem_id: Mapped[int] = mapped_column(ForeignKey("problem.id", ondelete="CASCADE"), index=True)
    language: Mapped[str] = mapped_column(String(32))
    source: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default=WJ, index=True)
    submitted_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    judged_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    time_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    memory_kb: Mapped[int | None] = mapped_column(Integer, nullable=True)
    compile_message: Mapped[str] = mapped_column(Text, default="")

    team: Mapped[Team] = relationship(back_populates="submissions")
    user: Mapped[User | None] = relationship()
    problem: Mapped[Problem] = relationship(back_populates="submissions")
    results: Mapped[list[SubmissionResult]] = relationship(
        back_populates="submission",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="SubmissionResult.id",
    )


class SubmissionResult(Base):
    """テストケースごとの結果。"""

    __tablename__ = "submission_result"

    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(
        ForeignKey("submission.id", ondelete="CASCADE"), index=True
    )
    testcase_name: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(16))
    time_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    memory_kb: Mapped[int | None] = mapped_column(Integer, nullable=True)

    submission: Mapped[Submission] = relationship(back_populates="results")
