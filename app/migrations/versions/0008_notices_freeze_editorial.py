"""お知らせ・質問、順位表の凍結、解説、練習提出、チームの人数上限

- contest: freeze_minutes / revealed_at（順位表の凍結と結果の公開）、practice_open（終了後の提出）、
  max_team_size（人数上限）を追加。既存のコンテストは全て「使わない」設定になる
- problem: editorial（解説）を追加
- clarification テーブルを追加

Revision ID: 0008
Revises: 0007
"""
import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("contest") as b:
        b.add_column(sa.Column("freeze_minutes", sa.Integer, nullable=False, server_default="0"))
        b.add_column(sa.Column("revealed_at", sa.DateTime, nullable=True))
        b.add_column(sa.Column("practice_open", sa.Boolean, nullable=False, server_default=sa.false()))
        b.add_column(sa.Column("max_team_size", sa.Integer, nullable=False, server_default="0"))
    with op.batch_alter_table("problem") as b:
        b.add_column(sa.Column("editorial", sa.Text, nullable=False, server_default=""))

    op.create_table(
        "clarification",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("contest_id", sa.Integer, sa.ForeignKey("contest.id", ondelete="CASCADE"), nullable=False),
        sa.Column("problem_id", sa.Integer, sa.ForeignKey("problem.id", ondelete="SET NULL"), nullable=True),
        sa.Column("team_id", sa.Integer, sa.ForeignKey("team.id", ondelete="CASCADE"), nullable=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("answer", sa.Text, nullable=False),
        sa.Column("is_public", sa.Boolean, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("published_at", sa.DateTime, nullable=True),
    )
    op.create_index("ix_clarification_contest_id", "clarification", ["contest_id"])


def downgrade() -> None:
    op.drop_index("ix_clarification_contest_id", "clarification")
    op.drop_table("clarification")
    with op.batch_alter_table("problem") as b:
        b.drop_column("editorial")
    with op.batch_alter_table("contest") as b:
        b.drop_column("max_team_size")
        b.drop_column("practice_open")
        b.drop_column("revealed_at")
        b.drop_column("freeze_minutes")
