-- Версии состояния, резервации ключей и доставка событий.
-- Маскирование PII в строках до этой версии делала Python-миграция Alembic;
-- базу Alembic на gateway_001 migrate.sh не принимает, так что данных до 002 здесь не бывает.

-- +goose Up
CREATE TABLE gateway.trip_states(session_id text PRIMARY KEY REFERENCES gateway.sessions(id) ON DELETE CASCADE,
  version integer NOT NULL, state jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now());
INSERT INTO gateway.trip_states SELECT id,1,state || jsonb_build_object('version',1),updated_at FROM gateway.sessions;
CREATE TABLE gateway.trip_state_history(session_id text REFERENCES gateway.sessions(id) ON DELETE CASCADE,
  version integer NOT NULL, state jsonb NOT NULL, event jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(session_id,version));
INSERT INTO gateway.trip_state_history SELECT session_id,version,state,'{"kind":"migration"}',updated_at FROM gateway.trip_states;
ALTER TABLE gateway.sessions DROP COLUMN state;
CREATE TABLE gateway.idempotency_keys(key text PRIMARY KEY,session_id text NOT NULL REFERENCES gateway.sessions(id) ON DELETE CASCADE,
  request_hash text NOT NULL,response jsonb,owner text NOT NULL,lease_until timestamptz NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE gateway.outbox(seq bigserial UNIQUE,id text PRIMARY KEY,topic text NOT NULL,payload jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),sent_at timestamptz,attempts integer NOT NULL DEFAULT 0,
  locked_until timestamptz NOT NULL DEFAULT now());
CREATE INDEX outbox_pending ON gateway.outbox(locked_until) WHERE sent_at IS NULL;
CREATE TABLE gateway.guard_events(id text PRIMARY KEY,session_id text NOT NULL REFERENCES gateway.sessions(id) ON DELETE CASCADE,
  message_id text,direction text NOT NULL CHECK(direction IN ('in','out')),verdict text NOT NULL,labels text[] NOT NULL,
  rules text[] NOT NULL,score double precision NOT NULL,degraded boolean NOT NULL,latency_ms integer NOT NULL,policy_version text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE gateway.stream_events(id bigserial PRIMARY KEY,session_id text NOT NULL REFERENCES gateway.sessions(id) ON DELETE CASCADE,
  kind text NOT NULL,payload jsonb NOT NULL,created_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX stream_session ON gateway.stream_events(session_id,id);

-- +goose Down
-- +goose StatementBegin
DO $$ BEGIN RAISE EXCEPTION 'откат версий требует backup'; END $$;
-- +goose StatementEnd
