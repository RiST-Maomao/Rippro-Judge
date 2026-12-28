"""ユーザー名でのログインの失敗回数

- users: login_failures（その日に失敗した回数）と login_failed_on（数えた日。日本時間の YYYY-MM-DD）を追加

Revision ID: 0013
Revises: 0012
"""
import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as b:
        b.add_column(sa.Column("login_failures", sa.Integer, nullable=False, server_default="0"))
        b.add_column(sa.Column("login_failed_on", sa.String(10), nullable=False, server_default=""))


def downgrade() -> None:
    with op.batch_alter_table("users") as b:
        b.drop_column("login_failed_on")
        b.drop_column("login_failures")
