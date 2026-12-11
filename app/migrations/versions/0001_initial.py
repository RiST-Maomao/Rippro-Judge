"""初期スキーマ（チーム単位でログインする最初のバージョン）

Revision ID: 0001
"""
import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "contest",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("start_at", sa.DateTime, nullable=True),
        sa.Column("end_at", sa.DateTime, nullable=True),
        sa.Column("registration_open", sa.Boolean, nullable=False),
    )
    op.create_table(
        "team",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(64), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
    )
    op.create_table(
        "problem",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("label", sa.String(16), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("statement", sa.Text, nullable=False),
        sa.Column("points", sa.Integer, nullable=False),
        sa.Column("time_limit_ms", sa.Integer, nullable=False),
        sa.Column("memory_limit_mb", sa.Integer, nullable=False),
    )
    op.create_table(
        "testcase",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("problem_id", sa.Integer, sa.ForeignKey("problem.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("input_data", sa.LargeBinary, nullable=False),
        sa.Column("output_data", sa.LargeBinary, nullable=False),
        sa.UniqueConstraint("problem_id", "name"),
    )
    op.create_index("ix_testcase_problem_id", "testcase", ["problem_id"])
    op.create_table(
        "submission",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("team_id", sa.Integer, sa.ForeignKey("team.id", ondelete="CASCADE"), nullable=False),
        sa.Column("problem_id", sa.Integer, sa.ForeignKey("problem.id", ondelete="CASCADE"), nullable=False),
        sa.Column("language", sa.String(32), nullable=False),
        sa.Column("source", sa.Text, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("submitted_at", sa.DateTime, nullable=False),
        sa.Column("judged_at", sa.DateTime, nullable=True),
        sa.Column("time_ms", sa.Integer, nullable=True),
        sa.Column("compile_message", sa.Text, nullable=False),
    )
    op.create_index("ix_submission_team_id", "submission", ["team_id"])
    op.create_index("ix_submission_problem_id", "submission", ["problem_id"])
    op.create_index("ix_submission_status", "submission", ["status"])
    op.create_table(
        "submission_result",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("submission_id", sa.Integer, sa.ForeignKey("submission.id", ondelete="CASCADE"), nullable=False),
        sa.Column("testcase_name", sa.String(200), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("time_ms", sa.Integer, nullable=True),
    )
    op.create_index("ix_submission_result_submission_id", "submission_result", ["submission_id"])


def downgrade() -> None:
    for table in ("submission_result", "submission", "testcase", "problem", "team", "contest"):
        op.drop_table(table)
