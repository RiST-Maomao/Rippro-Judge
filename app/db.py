from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from . import config

_connect_args: dict = {}
if config.DATABASE_URL.startswith("sqlite"):
    _connect_args = {"check_same_thread": False, "timeout": 30}
    _path = config.DATABASE_URL.split("///", 1)[-1]
    if _path and _path != ":memory:":
        Path(_path).parent.mkdir(parents=True, exist_ok=True)

engine = create_engine(config.DATABASE_URL, connect_args=_connect_args, pool_pre_ping=True)

if engine.dialect.name == "sqlite":

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")  # ON DELETE CASCADE を有効にする
        # Ubuntu の SQLite は、消したデータを 0 で上書きするのが既定で、大きいテストケースの削除が 10 倍ほど遅くなる
        cur.execute("PRAGMA secure_delete=FAST")
        cur.close()

SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    """リクエストごとの DB セッション。使うルートは def で書く（async def だと、DB を待つ間サイト全体が止まる）。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
