"""Движок PostgreSQL и миграции в схеме сервиса."""
import os
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


def engine(url=None):
    url = url or os.environ["DATABASE_URL"]
    if not url.startswith("postgresql"):
        raise ValueError("требуется PostgreSQL")
    return create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 2})


def sessions(db):
    return sessionmaker(db, expire_on_commit=False)


def migrate(schema, url=None, version=None):
    """goose up (или up-to version) для схемы сервиса; каталоги миграций — migrations/<schema>."""
    import subprocess
    from sqlalchemy.engine import make_url
    dsn = make_url(url or os.environ["DATABASE_URL"]).set(drivername="postgres", query={"sslmode": "disable"})
    directory = Path(os.getenv("MIGRATIONS_DIR", Path(__file__).resolve().parents[2] / "migrations")) / schema
    command = ["up"] if version is None else ["up-to", str(version)]
    subprocess.run(["goose", "-dir", str(directory), "-table", schema + ".goose_db_version",
        "postgres", dsn.render_as_string(hide_password=False), *command], check=True)
