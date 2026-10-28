"""Настоящие PostgreSQL-транзакции с откатом на каждый обычный тест."""
import os
import pytest
from common.db import engine


@pytest.fixture(scope='session')
def databases():
    pools = {name:engine(os.environ[name.upper()+'_DATABASE_URL']) for name in ['gateway','parsing','memory']}
    yield pools
    for pool in pools.values():
        pool.dispose()


@pytest.fixture(autouse=True)
def database_connections(databases, monkeypatch):
    from app import store as gateway
    from memory_service import inbox
    from travel_mcp import offer_store, flights, aviasales_live, ostrovok_live
    flights.reset_cache()
    aviasales_live.reset_cache()
    ostrovok_live.reset_cache()
    with databases['gateway'].connect() as gateway_conn, databases['parsing'].connect() as parsing_conn, databases['memory'].connect() as memory_conn:
        gateway_tx, parsing_tx, memory_tx = gateway_conn.begin(), parsing_conn.begin(), memory_conn.begin()
        monkeypatch.setattr(gateway,'TEST_CONNECTION',gateway_conn)
        monkeypatch.setattr(inbox,'TEST_CONNECTION',memory_conn)
        monkeypatch.setattr(offer_store,'TEST_CONNECTION',parsing_conn)
        try:
            yield {'gateway':gateway_conn,'parsing':parsing_conn,'memory':memory_conn}
        finally:
            for future in list(ostrovok_live._pending.values()):
                future.result(timeout=10)
            flights.reset_cache()
            aviasales_live.reset_cache()
            ostrovok_live.reset_cache()
            gateway_tx.rollback()
            parsing_tx.rollback()
            memory_tx.rollback()
