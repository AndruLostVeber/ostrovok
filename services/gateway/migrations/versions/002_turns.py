"""Версии состояния, резервации ключей и доставка событий."""
import json
from alembic import op
from sqlalchemy import text
from common.sanitize import clean_tree,input_verdict
revision = 'gateway_002'
down_revision = 'gateway_001'
branch_labels = depends_on = None


def upgrade():
    # Старые сообщения тоже не должны переносить PII в новую память/историю.
    c = op.get_bind()
    for row in c.execute(text('SELECT id,state FROM gateway.sessions')).mappings().all():
        c.execute(text('UPDATE gateway.sessions SET state=CAST(:payload AS jsonb) WHERE id=:id'),
            {'id':row['id'],'payload':json.dumps(clean_tree(row['state']),ensure_ascii=False)})
    for row in c.execute(text('SELECT id,role,text,blocks,trace FROM gateway.messages')).mappings().all():
        value = input_verdict(row['text'])
        message = '[запрос отклонён]' if row['role']=='user' and value['verdict']=='block' else value['sanitized_text']
        c.execute(text('UPDATE gateway.messages SET text=:text,blocks=CAST(:blocks AS jsonb),trace=CAST(:trace AS jsonb) WHERE id=:id'),
            {'id':row['id'],'text':message,'blocks':json.dumps(clean_tree(row['blocks'])),
             'trace':json.dumps(clean_tree(row['trace']))})
    for table,pk in [('carts','session_id'),('orders','id')]:
        for row in c.execute(text(f'SELECT {pk},data FROM gateway.{table}')).mappings().all():
            data = clean_tree(row['data'])
            c.execute(text(f'UPDATE gateway.{table} SET data=CAST(:payload AS jsonb) WHERE {pk}=:id'),
                {'id':row[pk],'payload':json.dumps(data)})
            if table=='carts':
                c.execute(text('UPDATE gateway.carts SET bundle=CAST(:bundle AS jsonb) WHERE session_id=:id'),
                    {'id':row[pk],'bundle':json.dumps(data['bundle'])})
    op.execute('''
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
    ''')


def downgrade():
    raise RuntimeError('откат версий требует backup')
