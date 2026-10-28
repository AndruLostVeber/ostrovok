"""Движок PostgreSQL и миграции в схеме сервиса."""
import os
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


def engine(url=None):
    url = url or os.environ["DATABASE_URL"]
    if not url.startswith("postgresql"):
        raise ValueError("требуется PostgreSQL")
    return create_engine(url, pool_pre_ping=True)


def sessions(db):
    return sessionmaker(db, expire_on_commit=False)


def migrate(directory, schema):
    from alembic import command
    from alembic.config import Config
    cfg = Config(str(Path(directory) / "alembic.ini"))
    cfg.set_main_option("script_location", str(Path(directory) / "migrations"))
    cfg.set_main_option("schema", schema)
    command.upgrade(cfg, "head")
