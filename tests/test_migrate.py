"""マイグレーションのテスト: 最初のデプロイ（Alembic 導入前）の DB を最新スキーマに更新できるか。"""
from datetime import datetime

import pytest
from alembic import command
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app import migrate
from app.migrate import alembic_config, run_migrations
from app.models import User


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
            " VALUES (1, 'A', 'p', '本文', 100, 2000, 256)"
        ))
        conn.execute(text(
            "INSERT INTO submission (id, team_id, problem_id, language, source, status, submitted_at, compile_message)"
            " VALUES (1, 1, 1, 'cpp', 's', 'AC', :t, '')"
        ), {"t": now})

    run_migrations(engine)

    insp = inspect(engine)
    assert "users" in insp.get_table_names()
    assert "problem_asset" in insp.get_table_names()
    assert "clarification" in insp.get_table_names()
    assert "judge_mode" in {c["name"] for c in insp.get_columns("problem")}
    assert "is_sample" in {c["name"] for c in insp.get_columns("testcase")}
    assert "join_code" in {c["name"] for c in insp.get_columns("team")}
    assert "password_hash" not in {c["name"] for c in insp.get_columns("team")}
    with engine.connect() as conn:
        assert conn.execute(text("SELECT penalty_minutes FROM contest")).scalar() == 5
        assert len(conn.execute(text("SELECT join_code FROM team")).scalar()) == 8
        # 既存の提出が外部キーの連鎖削除で消えていない
        assert conn.execute(text("SELECT count(*) FROM submission")).scalar() == 1
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0014"
        # 後から追加した機能は、既存のコンテストでは全て「使わない」設定になる
        assert conn.execute(text(
            "SELECT freeze_minutes, revealed_at, practice_open, max_team_size FROM contest"
        )).one() == (0, None, 0, 0)
        assert conn.execute(text("SELECT editorial, interactor_source, generator_source FROM problem")).one() == ("", "", "")
        # 既存の問題・チームは最初のコンテストに入る
        assert conn.execute(text("SELECT contest_id FROM problem")).scalar() == 1
        assert conn.execute(text("SELECT contest_id FROM team")).scalar() == 1
        # 既存の問題文はそのまま残り、項目別の欄は空
        assert conn.execute(text("SELECT statement, constraints, input_format, output_format FROM problem")).all() == [
            ("本文", "", "", "")]
        # 既存の問題は AC チェックをしていない状態になる
        assert conn.execute(text("SELECT solution_source, solution_status, solution_result FROM problem")).all() == [
            ("", "", None)]

    run_migrations(engine)  # 2 回目は何もしない

    # 0005 まで戻すと、模範解答の欄が消え、項目別の欄は見出し付きで statement に入る
    with engine.connect() as conn:
        conn.execute(text("PRAGMA foreign_keys=OFF"))  # run_migrations と同じく、表を作り直すときに中身が消えないようにする
        conn.commit()
        conn.execute(text("UPDATE problem SET constraints = '- N', output_format = '答え'"))
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0005")
        assert conn.execute(text("SELECT statement FROM problem")).scalar() == "本文\n\n## 制約\n\n- N\n\n## 出力\n\n答え"
        conn.commit()
    assert not any("solution" in c["name"] for c in inspect(engine).get_columns("problem"))


def test_upgrade_is_retried_after_deadlock(tmp_path, monkeypatch):
    """デプロイ中の前の版とロックを待ち合って取り消されたら、起動をあきらめずにやり直す。"""
    engine, upgrade, errors = _engine(tmp_path / "retry.db"), command.upgrade, ["40P01", None]

    def upgrade_after_deadlock(*args):
        if code := errors.pop(0):
            raise OperationalError("ALTER TABLE", {}, type("Failure", (Exception,), {"sqlstate": code})())
        upgrade(*args)

    monkeypatch.setattr(command, "upgrade", upgrade_after_deadlock)
    monkeypatch.setattr(migrate.time, "sleep", lambda _: None)
    run_migrations(engine)
    assert "problem" in inspect(engine).get_table_names()
    errors[:] = ["08006", None]  # 接続できないなど、ほかの理由ならすぐに知らせる
    with pytest.raises(OperationalError):
        run_migrations(engine)


def test_upgrade_moves_team_membership(tmp_path):
    """0004（1 コンテストだけの時代）の所属を team_member に移し、チーム名はコンテスト内で一意にする。"""
    engine = _engine(tmp_path / "v4.db")
    cfg = alembic_config()
    now = datetime(2026, 12, 1)
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0004")
        conn.execute(text("INSERT INTO contest (id, name, registration_open, penalty_minutes) VALUES (7, 'c', 1, 5)"))
        conn.execute(text("INSERT INTO team (id, name, join_code, created_at) VALUES (1, 'えんじ', 'ABCD2345', :t)"), {"t": now})
        conn.execute(text(
            "INSERT INTO users (id, email, name, password_hash, team_id, created_at)"
            " VALUES (1, 'a@example.com', 'A', 'x', 1, :t), (2, 'b@example.com', 'B', 'x', NULL, :t)"
        ), {"t": now})

    run_migrations(engine)

    insp = inspect(engine)
    assert "team_id" not in {c["name"] for c in insp.get_columns("users")}
    with engine.begin() as conn:
        assert conn.execute(text("SELECT team_id, user_id, contest_id FROM team_member")).all() == [(1, 1, 7)]
        assert conn.execute(text("SELECT contest_id FROM team")).scalar() == 7
        assert conn.execute(text("SELECT visible FROM contest")).scalar() in (1, True)
        # 別のコンテストなら同じチーム名を使える
        conn.execute(text("INSERT INTO contest (id, name, registration_open, penalty_minutes, visible) VALUES (8, 'd', 1, 5, 1)"))
        conn.execute(text(
            "INSERT INTO team (name, join_code, created_at, contest_id) VALUES ('えんじ', 'EFGH2345', :t, 8)"
        ), {"t": now})
    from sqlalchemy.exc import IntegrityError
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO team (name, join_code, created_at, contest_id) VALUES ('えんじ', 'JKLM2345', :t, 8)"
        ), {"t": now})


def test_existing_accounts_keep_default_templates(tmp_path):
    engine = _engine(tmp_path / "users.db")
    cfg = alembic_config()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0009")
        conn.execute(text(
            "INSERT INTO users (id, email, name, password_hash, created_at) VALUES (1, 'a@example.com', 'a', 'x', :t)"
        ), {"t": datetime(2026, 12, 1)})
    run_migrations(engine)
    with Session(engine) as db:
        user = db.get(User, 1)
        assert (user.code_templates, user.email_verified) == ({}, False)
        assert (user.suspended, user.suspended_at, user.suspend_reason) == (False, None, "")
        assert (user.login_failures, user.login_failed_on, user.name_changes) == (0, "", 0)
