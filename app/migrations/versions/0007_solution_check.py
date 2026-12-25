"""模範解答と、AC チェック（模範解答が全ケースで正解するかの確認）の結果を追加

- problem: solution_language / solution_source / solution_status / solution_result を追加（既存の問題は未チェック）

Revision ID: 0007
Revises: 0006
"""
import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("problem") as b:
        b.add_column(sa.Column("solution_language", sa.String(32), nullable=False, server_default="cpp"))
        b.add_column(sa.Column("solution_source", sa.Text, nullable=False, server_default=""))
        b.add_column(sa.Column("solution_status", sa.String(16), nullable=False, server_default=""))
        b.add_column(sa.Column("solution_result", sa.JSON, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("problem") as b:
        for name in ("solution_result", "solution_status", "solution_source", "solution_language"):
            b.drop_column(name)
