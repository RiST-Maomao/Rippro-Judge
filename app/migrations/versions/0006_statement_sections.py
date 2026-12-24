"""問題文を項目（問題文・制約・入力・出力）に分け、サンプルに説明を付けられるようにする

- problem: constraints / input_format / output_format を追加（既存の問題文は statement にそのまま残る）
- testcase: note（サンプルの説明）を追加

Revision ID: 0006
Revises: 0005
"""
import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

_SECTIONS = {"constraints": "制約", "input_format": "入力", "output_format": "出力"}


def upgrade() -> None:
    with op.batch_alter_table("problem") as b:
        for name in _SECTIONS:
            b.add_column(sa.Column(name, sa.Text, nullable=False, server_default=""))
    with op.batch_alter_table("testcase") as b:
        b.add_column(sa.Column("note", sa.Text, nullable=False, server_default=""))


def downgrade() -> None:
    # 書いた内容が消えないよう、見出しを付けて statement に戻す
    problem = sa.table("problem", sa.column("id"), sa.column("statement"), *map(sa.column, _SECTIONS))
    conn = op.get_bind()
    for row in conn.execute(sa.select(problem)).mappings().all():
        parts = [row["statement"]] + [f"## {title}\n\n{row[name]}" for name, title in _SECTIONS.items() if row[name]]
        conn.execute(
            problem.update().where(problem.c.id == row["id"]).values(statement="\n\n".join(filter(None, parts)))
        )
    with op.batch_alter_table("testcase") as b:
        b.drop_column("note")
    with op.batch_alter_table("problem") as b:
        for name in _SECTIONS:
            b.drop_column(name)
