"""Единые PostgreSQL-фикстуры для всех сервисов."""
import os

os.environ.setdefault('GATEWAY_DATABASE_URL','postgresql+psycopg://gateway:gateway-local@postgres-test/odin_test')
os.environ.setdefault('PARSING_DATABASE_URL','postgresql+psycopg://parsing:parsing-local@postgres-test/odin_test')
os.environ.setdefault('MEMORY_DATABASE_URL','postgresql+psycopg://memory:memory-local@postgres-test/odin_test')
os.environ['DATABASE_URL'] = os.environ['GATEWAY_DATABASE_URL']
pytest_plugins = ['common.testing.postgres']
