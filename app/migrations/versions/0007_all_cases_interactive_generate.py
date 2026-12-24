"""全テストケースの実行、インタラクティブ問題、テストケースの自動生成

- submission: cases_left（結果は決まったが、まだ実行していないケースの数）を追加。既存の提出は 0（残りなし）になる
- problem: interactor_source（インタラクティブ問題の判定プログラム）、generator_source / solution_source /
  solution_language（テストケースの生成に使うコードと想定解）を追加
- testcase: generated（サイトで自動生成したケースか）を追加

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
    with op.batch_alter_table("submission") as b:
        b.add_column(sa.Column("cases_left", sa.Integer, nullable=False, server_default="0"))
    op.create_index("ix_submission_cases_left", "submission", ["cases_left"])
    with op.batch_alter_table("problem") as b:
        b.add_column(sa.Column("interactor_source", sa.Text, nullable=False, server_default=""))
        b.add_column(sa.Column("generator_source", sa.Text, nullable=False, server_default=""))
        b.add_column(sa.Column("solution_source", sa.Text, nullable=False, server_default=""))
        b.add_column(sa.Column("solution_language", sa.String(32), nullable=False, server_default="cpp"))
    with op.batch_alter_table("testcase") as b:
        b.add_column(sa.Column("generated", sa.Boolean, nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table("testcase") as b:
        b.drop_column("generated")
    with op.batch_alter_table("problem") as b:
        b.drop_column("solution_language")
        b.drop_column("solution_source")
        b.drop_column("generator_source")
        b.drop_column("interactor_source")
    op.drop_index("ix_submission_cases_left", "submission")
    with op.batch_alter_table("submission") as b:
        b.drop_column("cases_left")
