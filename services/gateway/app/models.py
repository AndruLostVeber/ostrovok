"""Таблицы Gateway. Временный state в sessions переносится в версии на шаге 1.3."""
from sqlalchemy import MetaData, Table, Column, Text, BigInteger, DateTime, ForeignKey, func
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData(schema="gateway")
sessions = Table("sessions", metadata, Column("id", Text, primary_key=True), Column("user_id", Text),
    Column("state", JSONB, nullable=False), Column("created_at", DateTime(timezone=True), server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), server_default=func.now()))
messages = Table("messages", metadata, Column("seq", BigInteger, primary_key=True, autoincrement=True),
    Column("id", Text, nullable=False, unique=True),
    Column("session_id", Text, ForeignKey("gateway.sessions.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("role", Text, nullable=False), Column("text", Text, nullable=False), Column("blocks", JSONB, nullable=False),
    Column("trace", JSONB), Column("created_at", DateTime(timezone=True), server_default=func.now()))
carts = Table("carts", metadata, Column("session_id", Text, ForeignKey("gateway.sessions.id", ondelete="CASCADE"), primary_key=True),
    Column("bundle", JSONB, nullable=False), Column("data", JSONB, nullable=False),
    Column("updated_at", DateTime(timezone=True), server_default=func.now()))
orders = Table("orders", metadata, Column("id", Text, primary_key=True),
    Column("session_id", Text, ForeignKey("gateway.sessions.id", ondelete="CASCADE"), nullable=False),
    Column("idempotency_key", Text, unique=True), Column("data", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now()))
