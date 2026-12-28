"""アカウントの利用停止

- users: suspended（利用停止中か）、suspended_at と suspend_reason（最後に停止した日時と理由。解除しても残す）を追加

Revision ID: 0012
Revises: 0011
"""
import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as b:
        b.add_column(sa.Column("suspended", sa.Boolean, nullable=False, server_default=sa.false()))
        b.add_column(sa.Column("suspended_at", sa.DateTime, nullable=True))
        b.add_column(sa.Column("suspend_reason", sa.Text, nullable=False, server_default=""))


def downgrade() -> None:
    with op.batch_alter_table("users") as b:
        b.drop_column("suspend_reason")
        b.drop_column("suspended_at")
        b.drop_column("suspended")
