"""メールアドレスの確認と、パスワードの再設定のリクエスト

- users: email_verified（確認メールや再設定メールのリンクを開いて、届くと分かっているか）を追加。既存のアカウントは未確認になる
- password_request テーブル（メールが届かない人から管理者への、再設定のリクエスト）を追加

Revision ID: 0011
Revises: 0010
"""
import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as b:
        b.add_column(sa.Column("email_verified", sa.Boolean, nullable=False, server_default=sa.false()))
    op.create_table(
        "password_request",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("email", sa.String(254), nullable=False, unique=True),
        sa.Column("message", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("password_request")
    with op.batch_alter_table("users") as b:
        b.drop_column("email_verified")
