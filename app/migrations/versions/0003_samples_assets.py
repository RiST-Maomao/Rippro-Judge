"""サンプルケースと問題文の画像

- testcase: is_sample を追加（名前に sample を含む既存ケースはサンプル扱いにする）
- problem_asset テーブルを追加

Revision ID: 0003
Revises: 0002
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("testcase") as b:
        b.add_column(sa.Column("is_sample", sa.Boolean, nullable=False, server_default=sa.false()))
    testcase = sa.table("testcase", sa.column("name", sa.String), sa.column("is_sample", sa.Boolean))
    op.execute(
        testcase.update().where(sa.func.lower(testcase.c.name).like("%sample%")).values(is_sample=True)
    )

    op.create_table(
        "problem_asset",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("problem_id", sa.Integer, sa.ForeignKey("problem.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("content_type", sa.String(64), nullable=False),
        sa.Column("data", sa.LargeBinary, nullable=False),
        sa.UniqueConstraint("problem_id", "name"),
    )
    op.create_index("ix_problem_asset_problem_id", "problem_asset", ["problem_id"])


def downgrade() -> None:
    op.drop_index("ix_problem_asset_problem_id", "problem_asset")
    op.drop_table("problem_asset")
    with op.batch_alter_table("testcase") as b:
        b.drop_column("is_sample")
