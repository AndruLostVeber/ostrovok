"""Таблицы состояния и аудита Gateway."""
from sqlalchemy import MetaData, Table, Column, Text, Float, BigInteger, DateTime, ForeignKey, func, Integer, Boolean, ARRAY, text
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData(schema="gateway")
users = Table('users',metadata,Column('id',Text,primary_key=True),Column('created_at',DateTime(timezone=True),server_default=func.now()),
    Column('email',Text),Column('password_hash',Text),Column('registered_at',DateTime(timezone=True)))
auth_tokens = Table('auth_tokens',metadata,Column('token_hash',Text,primary_key=True),
    Column('user_id',Text,ForeignKey('gateway.users.id',ondelete='CASCADE'),nullable=False),
    Column('created_at',DateTime(timezone=True),server_default=func.now()),Column('expires_at',DateTime(timezone=True),nullable=False))
auth_failures = Table('auth_failures',metadata,Column('id',BigInteger,primary_key=True,autoincrement=True),
    Column('email',Text,nullable=False),Column('created_at',DateTime(timezone=True),server_default=func.now()))
turn_requests = Table('turn_requests',metadata,Column('id',BigInteger,primary_key=True,autoincrement=True),
    Column('user_id',Text,ForeignKey('gateway.users.id',ondelete='CASCADE'),nullable=False),
    Column('created_at',DateTime(timezone=True),server_default=func.now()))
sessions = Table("sessions", metadata, Column("id", Text, primary_key=True), Column("user_id", Text),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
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

trip_states = Table('trip_states',metadata,
    Column('session_id',Text,ForeignKey('gateway.sessions.id',ondelete='CASCADE'),primary_key=True),
    Column('version',Integer,nullable=False),Column('state',JSONB,nullable=False),Column('updated_at',DateTime(timezone=True),server_default=func.now()))
trip_state_history = Table('trip_state_history',metadata,
    Column('session_id',Text,ForeignKey('gateway.sessions.id',ondelete='CASCADE'),primary_key=True),
    Column('version',Integer,primary_key=True),Column('state',JSONB,nullable=False),Column('event',JSONB,nullable=False),
    Column('created_at',DateTime(timezone=True),server_default=func.now()))
idempotency_keys = Table('idempotency_keys',metadata,Column('key',Text,primary_key=True),
    Column('session_id',Text,ForeignKey('gateway.sessions.id',ondelete='CASCADE'),nullable=False),
    Column('request_hash',Text,nullable=False),Column('response',JSONB),Column('owner',Text,nullable=False),
    Column('lease_until',DateTime(timezone=True),nullable=False),Column('created_at',DateTime(timezone=True),server_default=func.now()))
outbox = Table('outbox',metadata,Column('seq',BigInteger,autoincrement=True,server_default=text("nextval('gateway.outbox_seq_seq')")),Column('id',Text,primary_key=True),Column('topic',Text,nullable=False),Column('payload',JSONB,nullable=False),
    Column('created_at',DateTime(timezone=True),server_default=func.now()),Column('sent_at',DateTime(timezone=True)),
    Column('attempts',Integer,nullable=False,server_default='0'),Column('locked_until',DateTime(timezone=True),server_default=func.now()))
guard_events = Table('guard_events',metadata,Column('id',Text,primary_key=True),Column('session_id',Text,nullable=False),Column('message_id',Text),
    Column('direction',Text,nullable=False),Column('verdict',Text,nullable=False),Column('labels',ARRAY(Text),nullable=False),
    Column('rules',ARRAY(Text),nullable=False),Column('score',Float,nullable=False),
    Column('degraded',Boolean,nullable=False),Column('latency_ms',Integer,nullable=False),Column('policy_version',Text,nullable=False),Column('created_at',DateTime(timezone=True),server_default=func.now()))
stream_events = Table('stream_events',metadata,Column('id',BigInteger,primary_key=True,autoincrement=True),
    Column('session_id',Text,nullable=False),Column('kind',Text,nullable=False),Column('payload',JSONB,nullable=False),
    Column('created_at',DateTime(timezone=True),server_default=func.now()))
