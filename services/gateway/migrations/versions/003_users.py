"""Анонимные пользователи и общий для реплик лимит ходов."""
from alembic import op
revision = 'gateway_003'
down_revision = 'gateway_002'
branch_labels = depends_on = None


def upgrade():
    op.execute("""
    CREATE TABLE gateway.users(id text PRIMARY KEY,created_at timestamptz NOT NULL DEFAULT now());
    UPDATE gateway.sessions SET user_id='legacy_' || md5(random()::text || id) WHERE user_id IS NULL OR user_id='';
    INSERT INTO gateway.users(id) SELECT DISTINCT user_id FROM gateway.sessions;
    UPDATE gateway.outbox o SET payload=jsonb_set(o.payload,'{user_id}',to_jsonb(s.user_id))
      FROM gateway.sessions s WHERE s.id=o.payload->>'session_id';
    ALTER TABLE gateway.sessions ALTER COLUMN user_id SET NOT NULL;
    ALTER TABLE gateway.sessions ADD CONSTRAINT sessions_user_fk FOREIGN KEY(user_id) REFERENCES gateway.users(id) ON DELETE CASCADE;
    CREATE INDEX sessions_user ON gateway.sessions(user_id);
    CREATE TABLE gateway.turn_requests(id bigserial PRIMARY KEY,user_id text NOT NULL REFERENCES gateway.users(id) ON DELETE CASCADE,
      created_at timestamptz NOT NULL DEFAULT now());
    CREATE INDEX turn_requests_user_time ON gateway.turn_requests(user_id,created_at);
    """)


def downgrade():
    raise RuntimeError('откат пользователей требует backup')
