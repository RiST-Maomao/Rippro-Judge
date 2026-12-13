"""DB モデル。スキーマを変えたら app/migrations/versions/ にマイグレーションを追加すること。"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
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


class Contest(Base):
    """開催中のコンテスト（1 行のみ使う）。"""

    __tablename__ = "contest"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="Rippro コンテスト")
    start_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    end_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    registration_open: Mapped[bool] = mapped_column(Boolean, default=True)
    # AC した問題について「誤答 1 回あたり何分」をタイムに加算するか
    penalty_minutes: Mapped[int] = mapped_column(Integer, default=5)


class User(Base):
    """参加者個人のアカウント（メールアドレスでログインする）。"""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    name: Mapped[str] = mapped_column(String(64))
    password_hash: Mapped[str] = mapped_column(String(255))
    team_id: Mapped[int | None] = mapped_column(
        ForeignKey("team.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    team: Mapped[Team | None] = relationship(back_populates="members")


class Team(Base):
    __tablename__ = "team"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    # チーム参加用の招待コード（チームメンバーにだけ表示される）
    join_code: Mapped[str] = mapped_column(String(16), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    members: Mapped[list[User]] = relationship(back_populates="team", order_by="User.id")
    submissions: Mapped[list[Submission]] = relationship(
        back_populates="team", cascade="all, delete-orphan", passive_deletes=True
    )


class Problem(Base):
    __tablename__ = "problem"

    id: Mapped[int] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(String(16))  # A, B, C ...
    title: Mapped[str] = mapped_column(String(200))
    statement: Mapped[str] = mapped_column(Text, default="")
    points: Mapped[int] = mapped_column(Integer, default=100)
    time_limit_ms: Mapped[int] = mapped_column(Integer, default=2000)
    memory_limit_mb: Mapped[int] = mapped_column(Integer, default=256)
    # 判定方法: exact（完全一致）/ float（誤差許容）/ special（特別ジャッジ）
    judge_mode: Mapped[str] = mapped_column(String(16), default="exact")
    float_tolerance: Mapped[float] = mapped_column(Float, default=1e-6)  # 絶対誤差・相対誤差の許容値
    checker_source: Mapped[str] = mapped_column(Text, default="")  # 特別ジャッジの C++ ソース（testlib 可）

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
    name: Mapped[str] = mapped_column(String(200))
    # Render 無料プランは永続ディスクが無いので、テストケースも DB に保存する。
    input_data: Mapped[bytes] = mapped_column(LargeBinary)
    output_data: Mapped[bytes] = mapped_column(LargeBinary)
    # サンプル（問題ページに入力例・出力例として表示し、コードテストで使う）。ジャッジでも実行される。
    is_sample: Mapped[bool] = mapped_column(Boolean, default=False)

    problem: Mapped[Problem] = relationship(back_populates="testcases")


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
