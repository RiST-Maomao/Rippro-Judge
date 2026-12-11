from alembic import context

from app import models  # noqa: F401  モデルを読み込んで metadata に登録する
from app.db import Base, engine

target_metadata = Base.metadata


def run() -> None:
    connection = context.config.attributes.get("connection")
    if connection is None:  # alembic コマンドから直接実行した場合
        with engine.begin() as conn:
            _run(conn)
    else:
        _run(connection)


def _run(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=connection.dialect.name == "sqlite",  # SQLite は ALTER が弱いので batch で
    )
    with context.begin_transaction():
        context.run_migrations()


run()
