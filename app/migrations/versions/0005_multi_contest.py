"""複数コンテストの同時開催

- contest: visible（参加者に公開するか）と created_at を追加
- problem / team: contest_id を追加（既存の問題・チームは最初のコンテストに所属させる）
- team: チーム名の一意制約を「コンテスト内で一意」に変更
- team_member を追加（1 人がコンテストごとに 1 チームに所属できる）。users.team_id から移す

Revision ID: 0005
Revises: 0004
"""
from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _default_contest_id(conn) -> int | None:
    """既存の問題・チームを入れるコンテスト。無ければ作る（問題もチームも無ければ作らない）。"""
    cid = conn.execute(sa.text("SELECT min(id) FROM contest")).scalar()
    if cid is not None:
        return cid
    has_data = conn.execute(sa.text(
        "SELECT (SELECT count(*) FROM problem) + (SELECT count(*) FROM team)"
    )).scalar()
    if not has_data:
        return None
    conn.execute(sa.text(
        "INSERT INTO contest (name, registration_open, penalty_minutes) VALUES ('Rippro コンテスト', :t, 5)"
    ), {"t": True})
    return conn.execute(sa.text("SELECT min(id) FROM contest")).scalar()


def _add_contest_fk(table: str, cid: int | None) -> None:
    with op.batch_alter_table(table) as b:
        b.add_column(sa.Column("contest_id", sa.Integer, nullable=True))
    if cid is not None:
        op.execute(sa.text(f"UPDATE {table} SET contest_id = :cid").bindparams(cid=cid))
    with op.batch_alter_table(table) as b:
        b.alter_column("contest_id", existing_type=sa.Integer, nullable=False)
        b.create_foreign_key(f"fk_{table}_contest_id", "contest", ["contest_id"], ["id"], ondelete="CASCADE")
        b.create_index(f"ix_{table}_contest_id", ["contest_id"])


def upgrade() -> None:
    conn = op.get_bind()
    sqlite = conn.dialect.name == "sqlite"

    with op.batch_alter_table("contest") as b:
        b.add_column(sa.Column("visible", sa.Boolean, nullable=False, server_default=sa.true()))
        b.add_column(sa.Column("created_at", sa.DateTime, nullable=True))
    op.execute(sa.text("UPDATE contest SET created_at = :t").bindparams(t=_now()))

    cid = _default_contest_id(conn)
    _add_contest_fk("problem", cid)
    _add_contest_fk("team", cid)

    # チーム名の一意制約（0001 で名前を付けずに作ったもの）を外し、コンテスト内で一意にする
    uniques = sa.inspect(conn).get_unique_constraints("team")
    name_uq = next((u for u in uniques if u["column_names"] == ["name"]), None)
    if name_uq is not None:
        if name_uq["name"]:
            with op.batch_alter_table("team") as b:
                b.drop_constraint(name_uq["name"], type_="unique")
        else:  # SQLite の無名制約は命名規則で名前を与えてから消す
            with op.batch_alter_table(
                "team", naming_convention={"uq": "uq_%(table_name)s_%(column_0_name)s"}
            ) as b:
                b.drop_constraint("uq_team_name", type_="unique")
    with op.batch_alter_table("team") as b:
        b.create_unique_constraint("uq_team_contest_name", ["contest_id", "name"])

    op.create_table(
        "team_member",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("team_id", sa.Integer, sa.ForeignKey("team.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("contest_id", sa.Integer, sa.ForeignKey("contest.id", ondelete="CASCADE"), nullable=False),
        sa.Column("joined_at", sa.DateTime, nullable=False),
        sa.UniqueConstraint("user_id", "contest_id", name="uq_team_member_user_contest"),
    )
    op.create_index("ix_team_member_team_id", "team_member", ["team_id"])
    op.execute(sa.text(
        "INSERT INTO team_member (team_id, user_id, contest_id, joined_at) "
        "SELECT u.team_id, u.id, t.contest_id, :t FROM users u JOIN team t ON t.id = u.team_id"
    ).bindparams(t=_now()))

    op.drop_index("ix_users_team_id", "users")
    if sqlite:
        with op.batch_alter_table("users") as b:
            b.drop_column("team_id")  # batch は列を消したテーブルを作り直し、外部キーも外れる
    else:
        op.drop_column("users", "team_id")  # PostgreSQL は列の外部キーも一緒に消える


def downgrade() -> None:
    with op.batch_alter_table("users") as b:
        b.add_column(sa.Column("team_id", sa.Integer, nullable=True))
        b.create_foreign_key("fk_users_team_id", "team", ["team_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_users_team_id", "users", ["team_id"])
    op.execute(sa.text(
        "UPDATE users SET team_id = (SELECT min(m.team_id) FROM team_member m WHERE m.user_id = users.id)"
    ))
    op.drop_index("ix_team_member_team_id", "team_member")
    op.drop_table("team_member")
    with op.batch_alter_table("team") as b:
        b.drop_constraint("uq_team_contest_name", type_="unique")
    for table in ("team", "problem"):
        with op.batch_alter_table(table) as b:
            b.drop_index(f"ix_{table}_contest_id")
            b.drop_constraint(f"fk_{table}_contest_id", type_="foreignkey")
            b.drop_column("contest_id")
    with op.batch_alter_table("team") as b:
        b.create_unique_constraint("uq_team_name", ["name"])
    with op.batch_alter_table("contest") as b:
        b.drop_column("created_at")
        b.drop_column("visible")
