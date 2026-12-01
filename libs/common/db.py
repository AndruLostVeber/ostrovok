"""Движок PostgreSQL и миграции в схеме сервиса."""
import os
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker


def engine(url=None):
    url = url or os.environ["DATABASE_URL"]
    if not url.startswith("postgresql"):
        raise ValueError("требуется PostgreSQL")
    return create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 2})


def sessions(db):
    return sessionmaker(db, expire_on_commit=False)


def migrate(directory, schema, url=None, revision="head"):
    from alembic import command
    from alembic.config import Config
    cfg = Config(str(Path(directory) / "alembic.ini"))
    cfg.set_main_option("script_location", str(Path(directory) / "migrations"))
    cfg.set_main_option("schema", schema)
    cfg.attributes["url"] = url
    db = engine(url)
    try:
        with db.begin() as connection:
            connection.execute(text('select pg_advisory_xact_lock(hashtext(:key))'), {'key':'alembic:'+schema})
            cfg.attributes['connection'] = connection
            command.upgrade(cfg, revision)
    finally:
        db.dispose()
