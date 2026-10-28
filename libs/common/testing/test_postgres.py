import os
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from common.db import engine


def test_roles_are_separate_and_unprivileged():
    for role in ['gateway','parsing','memory']:
        with engine(os.environ[role.upper()+'_DATABASE_URL']).connect() as connection:
            privileges = connection.execute(text('select rolsuper,rolcreaterole,rolcreatedb from pg_roles where rolname=current_user')).one()
            assert privileges == (False,False,False)
            assert connection.execute(text(f'select count(*) from {role}.alembic_version')).scalar_one()==1
            other = 'parsing' if role=='gateway' else 'gateway'
            with pytest.raises(DBAPIError):
                connection.execute(text(f'select * from {other}.alembic_version'))


def test_parsing_cannot_read_gateway_sessions():
    with engine(os.environ['PARSING_DATABASE_URL']).connect() as connection:
        with pytest.raises(DBAPIError):
            connection.execute(text('select * from gateway.sessions'))
