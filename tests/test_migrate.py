"""マイグレーションのテスト: 最初のデプロイ（Alembic 導入前）の DB を最新スキーマに更新できるか。"""
from datetime import datetime

from alembic import command
from sqlalchemy import create_engine, event, inspect, text

from app.migrate import alembic_config, run_migrations


def _engine(path):
    engine = create_engine(f"sqlite:///{path}")

    @event.listens_for(engine, "connect")
    def _fk(conn, _):
        conn.execute("PRAGMA foreign_keys=ON")

    return engine


def test_upgrade_legacy_db_keeps_data(tmp_path):
    engine = _engine(tmp_path / "legacy.db")
    # Alembic 導入前の状態を作る: 0001 のスキーマで、alembic_version が無い DB
    cfg = alembic_config()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0001")
        conn.execute(text("DROP TABLE alembic_version"))
        now = datetime(2026, 12, 1)
        conn.execute(text("INSERT INTO contest (id, name, registration_open) VALUES (1, 'c', 1)"))
        conn.execute(text("INSERT INTO team (id, name, password_hash, created_at) VALUES (1, 'old', 'x', :t)"), {"t": now})
        conn.execute(text(
            "INSERT INTO problem (id, label, title, statement, points, time_limit_ms, memory_limit_mb)"
            " VALUES (1, 'A', 'p', '', 100, 2000, 256)"
        ))
        conn.execute(text(
            "INSERT INTO submission (id, team_id, problem_id, language, source, status, submitted_at, compile_message)"
            " VALUES (1, 1, 1, 'cpp', 's', 'AC', :t, '')"
        ), {"t": now})

    run_migrations(engine)

    insp = inspect(engine)
    assert "users" in insp.get_table_names()
    assert "problem_asset" in insp.get_table_names()
    assert "judge_mode" in {c["name"] for c in insp.get_columns("problem")}
    assert "is_sample" in {c["name"] for c in insp.get_columns("testcase")}
    assert "join_code" in {c["name"] for c in insp.get_columns("team")}
    assert "password_hash" not in {c["name"] for c in insp.get_columns("team")}
    with engine.connect() as conn:
        assert conn.execute(text("SELECT penalty_minutes FROM contest")).scalar() == 5
        assert len(conn.execute(text("SELECT join_code FROM team")).scalar()) == 8
        # 既存の提出が外部キーの連鎖削除で消えていない
        assert conn.execute(text("SELECT count(*) FROM submission")).scalar() == 1
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0004"

    run_migrations(engine)  # 2 回目は何もしない
