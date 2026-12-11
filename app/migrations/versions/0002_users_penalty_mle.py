"""個人アカウント・チーム参加・ペナルティ・メモリ計測

- users テーブルを追加（メールアドレスでログイン、チームに所属）
- team: パスワードを廃止し、招待コード join_code を追加
- contest: penalty_minutes を追加
- submission: 提出者 user_id と memory_kb を追加
- submission_result: memory_kb を追加

Revision ID: 0002
Revises: 0001
"""
import secrets

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _code() -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(8))


def upgrade() -> None:
    with op.batch_alter_table("contest") as b:
        b.add_column(sa.Column("penalty_minutes", sa.Integer, nullable=False, server_default="5"))

    # 既存チームにも招待コードを発行してから NOT NULL にする
    with op.batch_alter_table("team") as b:
        b.add_column(sa.Column("join_code", sa.String(16), nullable=True))
    conn = op.get_bind()
    team = sa.table("team", sa.column("id", sa.Integer), sa.column("join_code", sa.String))
    for (team_id,) in conn.execute(sa.select(team.c.id)).all():
        conn.execute(team.update().where(team.c.id == team_id).values(join_code=_code()))
    with op.batch_alter_table("team") as b:
        b.alter_column("join_code", existing_type=sa.String(16), nullable=False)
        b.create_unique_constraint("uq_team_join_code", ["join_code"])
        b.drop_column("password_hash")

    op.create_table(
        "users",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("email", sa.String(254), nullable=False, unique=True),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("team_id", sa.Integer, sa.ForeignKey("team.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
    )
    op.create_index("ix_users_team_id", "users", ["team_id"])

    with op.batch_alter_table("submission") as b:
        b.add_column(sa.Column("user_id", sa.Integer, nullable=True))
        b.add_column(sa.Column("memory_kb", sa.Integer, nullable=True))
        b.create_foreign_key("fk_submission_user_id", "users", ["user_id"], ["id"], ondelete="SET NULL")
    with op.batch_alter_table("submission_result") as b:
        b.add_column(sa.Column("memory_kb", sa.Integer, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("submission_result") as b:
        b.drop_column("memory_kb")
    with op.batch_alter_table("submission") as b:
        b.drop_constraint("fk_submission_user_id", type_="foreignkey")
        b.drop_column("memory_kb")
        b.drop_column("user_id")
    op.drop_index("ix_users_team_id", "users")
    op.drop_table("users")
    with op.batch_alter_table("team") as b:
        b.add_column(sa.Column("password_hash", sa.String(255), nullable=False, server_default=""))
        b.drop_constraint("uq_team_join_code", type_="unique")
        b.drop_column("join_code")
    with op.batch_alter_table("contest") as b:
        b.drop_column("penalty_minutes")
