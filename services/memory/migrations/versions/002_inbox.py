"""Надёжный приём outbox до реализации производных STM/LTM."""
from alembic import op
revision = 'memory_002'
down_revision = 'memory_001'
branch_labels = depends_on = None


def upgrade():
    op.execute('CREATE TABLE memory.inbox(event_id text PRIMARY KEY,topic text NOT NULL,payload jsonb NOT NULL,received_at timestamptz NOT NULL DEFAULT now())')


def downgrade():
    op.drop_table('inbox',schema='memory')
