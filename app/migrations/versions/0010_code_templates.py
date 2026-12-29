"""コードのひな形を、アカウントごとに変えられるようにする

- users: code_templates（言語 → 自分で決めたひな形）を追加。既存のアカウントは空（どの言語も最初のひな形のまま）になる

Revision ID: 0010
Revises: 0009
"""
import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as b:
        b.add_column(sa.Column("code_templates", sa.JSON, nullable=False, server_default="{}"))


def downgrade() -> None:
    with op.batch_alter_table("users") as b:
        b.drop_column("code_templates")
