"""起動時に DB スキーマを最新にする（Alembic）。

スキーマを変更したときは app/migrations/versions/ に新しいファイルを追加する。
Alembic 導入前に create_all で作られた DB（最初のデプロイ）には、
初期リビジョン 0001 を記録してから続きのマイグレーションを適用する。
"""
from __future__ import annotations

import logging
import time
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError

log = logging.getLogger(__name__)

INITIAL_REVISION = "0001"
DEADLOCK = "40P01"  # PostgreSQL のエラーコード
MAX_ATTEMPTS = 10


def alembic_config() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    return cfg


def run_migrations(engine: Engine) -> None:
    """デプロイ中は前の版がまだ動いている。そのアクセスとロックを待ち合って取り消されたら、最初からやり直す。"""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            return _migrate(engine)
        except OperationalError as e:
            if attempt == MAX_ATTEMPTS or getattr(e.orig, "sqlstate", None) != DEADLOCK:
                raise
            log.warning("前の版のアクセスと重なったため、DB の更新をやり直します（%d 回目）", attempt)
            time.sleep(0.5)


def _migrate(engine: Engine) -> None:
    cfg = alembic_config()
    sqlite = engine.dialect.name == "sqlite"
    with engine.connect() as conn:
        if sqlite:
            # SQLite の batch 変更はテーブルを作り直すため、外部キーの連鎖削除が走らないよう一時的に無効化する
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            conn.commit()
        with conn.begin():
            cfg.attributes["connection"] = conn
            tables = set(inspect(conn).get_table_names())
            if "contest" in tables and "alembic_version" not in tables:
                log.info("既存の DB を初期リビジョン %s として記録します", INITIAL_REVISION)
                command.stamp(cfg, INITIAL_REVISION)
            command.upgrade(cfg, "head")
        if sqlite:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            conn.commit()
