from alembic import op
revision = 'gateway_001'
down_revision = None


def upgrade():
    op.execute('''CREATE TABLE gateway.sessions (
        id text PRIMARY KEY, user_id text, state jsonb NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now());
    CREATE TABLE gateway.messages (
        seq bigserial PRIMARY KEY, id text UNIQUE NOT NULL,
        session_id text NOT NULL REFERENCES gateway.sessions ON DELETE CASCADE,
        role text NOT NULL, text text NOT NULL, blocks jsonb NOT NULL, trace jsonb,
        created_at timestamptz NOT NULL DEFAULT now());
    CREATE INDEX messages_by_session ON gateway.messages(session_id, seq);
    CREATE TABLE gateway.carts (
        session_id text PRIMARY KEY REFERENCES gateway.sessions ON DELETE CASCADE,
        bundle jsonb NOT NULL, data jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now());
    CREATE TABLE gateway.orders (
        id text PRIMARY KEY, session_id text NOT NULL REFERENCES gateway.sessions ON DELETE CASCADE,
        idempotency_key text UNIQUE, data jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now());''')


def downgrade():
    op.execute('DROP TABLE gateway.orders, gateway.carts, gateway.messages, gateway.sessions')
