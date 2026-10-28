"""STM delivery state and relational LTM; vector extension is owned by bootstrap."""
from alembic import op
revision = 'memory_003'
down_revision = 'memory_002'
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE memory.users (id text PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(), last_seen_at timestamptz NOT NULL DEFAULT now());
        CREATE TABLE memory.profiles (user_id text PRIMARY KEY REFERENCES memory.users(id) ON DELETE CASCADE, data jsonb NOT NULL DEFAULT '{}', updated_at timestamptz NOT NULL DEFAULT now());
        CREATE TABLE memory.trips (id text PRIMARY KEY, user_id text NOT NULL REFERENCES memory.users(id) ON DELETE CASCADE, session_id text NOT NULL, brief jsonb NOT NULL DEFAULT '{}', chosen_bundle jsonb, status text NOT NULL DEFAULT 'planning', created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(user_id, session_id));
        CREATE TABLE memory.preference_events (id text PRIMARY KEY, event_id text NOT NULL UNIQUE, user_id text NOT NULL REFERENCES memory.users(id) ON DELETE CASCADE, kind text NOT NULL CHECK (kind IN ('chose','rejected','edited','asked')), payload jsonb NOT NULL, at timestamptz NOT NULL DEFAULT now());
        CREATE INDEX preference_events_user ON memory.preference_events(user_id, at, id);
        CREATE TABLE memory.trip_embeddings (trip_id text PRIMARY KEY REFERENCES memory.trips(id) ON DELETE CASCADE, embedding vector(64) NOT NULL);
        CREATE TABLE memory.stm_sessions (session_id text PRIMARY KEY, user_id text REFERENCES memory.users(id) ON DELETE CASCADE, generation bigint NOT NULL DEFAULT 0, needs_compact boolean NOT NULL DEFAULT false);
        CREATE INDEX stm_sessions_user ON memory.stm_sessions(user_id);
        ALTER TABLE memory.inbox ADD COLUMN seq bigint GENERATED ALWAYS AS IDENTITY, ADD COLUMN session_id text, ADD COLUMN user_id text, ADD COLUMN generation bigint NOT NULL DEFAULT 0, ADD COLUMN processed_at timestamptz;
        UPDATE memory.inbox SET session_id=payload->>'session_id', user_id=NULLIF(payload->>'user_id','');
        CREATE INDEX inbox_pending ON memory.inbox(seq) WHERE processed_at IS NULL;
    """)


def downgrade():
    op.execute("""
        DROP INDEX memory.inbox_pending;
        ALTER TABLE memory.inbox DROP COLUMN processed_at, DROP COLUMN generation, DROP COLUMN user_id, DROP COLUMN session_id, DROP COLUMN seq;
        DROP TABLE memory.stm_sessions, memory.trip_embeddings, memory.preference_events, memory.trips, memory.profiles, memory.users;
    """)
