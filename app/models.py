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
    name: Mapped[str] = mapped_column(String(200), default="RiPPro コンテスト")
    start_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    end_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # チームの作成・参加を受け付けるか
    registration_open: Mapped[bool] = mapped_column(Boolean, default=True)
    # AC した問題について「誤答 1 回あたり何分」をタイムに加算するか
    penalty_minutes: Mapped[int] = mapped_column(Integer, default=5)
    # 参加者のコンテスト一覧に表示するか（準備中のコンテストは非公開にしておく）
    visible: Mapped[bool] = mapped_column(Boolean, default=False)
    # 終了の何分前から順位表を凍結するか（0 なら凍結しない）
    freeze_minutes: Mapped[int] = mapped_column(Integer, default=0)
    # 凍結した順位表の最終結果を公開した時刻（contest.is_frozen を参照）
    revealed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 終了後も練習としての提出を受け付けるか（順位表には反映しない）
    practice_open: Mapped[bool] = mapped_column(Boolean, default=True)
    # 1 チームの人数の上限（0 なら制限なし）
    max_team_size: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow, nullable=True)

    problems: Mapped[list[Problem]] = relationship(
        back_populates="contest", cascade="all, delete-orphan", passive_deletes=True,
        order_by=lambda: (Problem.label, Problem.id),
    )
    teams: Mapped[list[Team]] = relationship(
        back_populates="contest", cascade="all, delete-orphan", passive_deletes=True, order_by="Team.id",
    )


class User(Base):
    """参加者個人のアカウント（ユーザー名かメールアドレスでログインする）。"""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    name: Mapped[str] = mapped_column(String(64))
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # 言語 → 自分で決めたコードのひな形。変えていない言語は入れない。大きくなりうるので、使うときだけ読み込む
    code_templates: Mapped[dict[str, str]] = mapped_column(JSON, default=dict, deferred=True)
    # 確認メールや再設定メールのリンクを開いて、このアドレスにメールが届くと分かっているか
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    # 利用停止中か。停止中はログインできない（所属・提出・順位は変えない）
    suspended: Mapped[bool] = mapped_column(Boolean, default=False)
    # 最後に停止した日時と理由（管理者にだけ見せる。解除しても残す）
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    suspend_reason: Mapped[str] = mapped_column(Text, default="")
    # ユーザー名でのログインに失敗した回数と、それを数えた日（日本時間の YYYY-MM-DD）。日が変わると数え直す
    login_failures: Mapped[int] = mapped_column(Integer, default=0)
    login_failed_on: Mapped[str] = mapped_column(String(10), default="")
    # ユーザー名を変更した回数（合計で何回までかは routes/auth.py）
    name_changes: Mapped[int] = mapped_column(Integer, default=0)

    memberships: Mapped[list[TeamMember]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )


class PasswordRequest(Base):
    """再設定メールが届かない人から管理者への、パスワードの再設定のリクエスト。対応したら消す。"""

    __tablename__ = "password_request"

    id: Mapped[int] = mapped_column(primary_key=True)
    # 打ち間違えていても管理者が気づけるよう、登録の無いアドレスでも受け付ける
    email: Mapped[str] = mapped_column(String(254), unique=True)
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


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
    editorial: Mapped[str] = mapped_column(Text, default="")  # 解説（Markdown）。コンテスト終了後に公開する
    points: Mapped[int] = mapped_column(Integer, default=100)
    time_limit_ms: Mapped[int] = mapped_column(Integer, default=DEFAULT_TIME_LIMIT_MS)
    memory_limit_mb: Mapped[int] = mapped_column(Integer, default=DEFAULT_MEMORY_LIMIT_MB)
    # 判定方法: exact（完全一致）/ float（誤差許容）/ special（特別ジャッジ）/ interactive（インタラクティブ）
    judge_mode: Mapped[str] = mapped_column(String(16), default="exact")
    float_tolerance: Mapped[float] = mapped_column(Float, default=1e-6)  # 絶対誤差・相対誤差の許容値
    checker_source: Mapped[str] = mapped_column(Text, default="")  # 特別ジャッジの C++ ソース（testlib 可）
    interactor_source: Mapped[str] = mapped_column(Text, default="")  # インタラクティブ問題の判定プログラム（同上）
    # テストケースの自動生成（judge/generate.py）で、入力を作る Python のコード。出力は模範解答で作る
    generator_source: Mapped[str] = mapped_column(Text, default="")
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
    # 大きいことがあるので、使うときにだけ読み込む（問題ページを開くたびに全ケースを読み込むと、メモリが足りなくなる）。
    input_data: Mapped[bytes] = mapped_column(LargeBinary, deferred=True, deferred_group="data")
    # 長さ 0 は、まだ登録していないことを表す（インタラクティブ問題では、使わないので省略したことを表す）
    output_data: Mapped[bytes] = mapped_column(LargeBinary, deferred=True, deferred_group="data")
    # サンプル（問題ページに入力例・出力例として表示し、コードテストで使う）。ジャッジでも実行される。
    is_sample: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str] = mapped_column(Text, default="")  # サンプルの説明（Markdown）
    # サイトで自動生成したケース（生成し直すと、まとめて入れ替わる）
    generated: Mapped[bool] = mapped_column(Boolean, default=False)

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
    # 結果（status）は決まったが、まだ実行していないテストケースの数
    cases_left: Mapped[int] = mapped_column(Integer, default=0, index=True)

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


class Clarification(Base):
    """運営からのお知らせ（team_id が無いもの）と、チームからの質問。"""

    __tablename__ = "clarification"

    id: Mapped[int] = mapped_column(primary_key=True)
    contest_id: Mapped[int] = mapped_column(ForeignKey("contest.id", ondelete="CASCADE"), index=True)
    # どの問題についてか（コンテスト全体のことなら None）
    problem_id: Mapped[int | None] = mapped_column(
        ForeignKey("problem.id", ondelete="SET NULL"), nullable=True
    )
    team_id: Mapped[int | None] = mapped_column(ForeignKey("team.id", ondelete="CASCADE"), nullable=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    body: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text, default="")
    # 全員に見せるか（お知らせは常に True。質問は回答するときに選ぶ）
    is_public: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # お知らせを出した時刻、または質問に回答した時刻（未回答なら None）。未読の判定に使う
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    contest: Mapped[Contest] = relationship()
    problem: Mapped[Problem | None] = relationship()
    team: Mapped[Team | None] = relationship()
    user: Mapped[User | None] = relationship()
