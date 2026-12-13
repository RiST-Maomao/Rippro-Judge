"""判定方法（完全一致・誤差許容・特別ジャッジ）

Revision ID: 0004
Revises: 0003
"""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("problem") as b:
        b.add_column(sa.Column("judge_mode", sa.String(16), nullable=False, server_default="exact"))
        b.add_column(sa.Column("float_tolerance", sa.Float, nullable=False, server_default="0.000001"))
        b.add_column(sa.Column("checker_source", sa.Text, nullable=False, server_default=""))


def downgrade() -> None:
    with op.batch_alter_table("problem") as b:
        b.drop_column("checker_source")
        b.drop_column("float_tolerance")
        b.drop_column("judge_mode")
