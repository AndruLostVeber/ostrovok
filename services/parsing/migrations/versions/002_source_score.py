from alembic import op
revision = 'parsing_002'
down_revision = 'parsing_001'


def upgrade():
    op.execute("""CREATE TABLE parsing.source_score (
        source text NOT NULL, kind text NOT NULL, success_rate double precision NOT NULL,
        completeness double precision NOT NULL, coverage double precision NOT NULL,
        price_accuracy double precision NOT NULL, p50_latency double precision NOT NULL,
        score double precision NOT NULL, samples integer NOT NULL,
        calculated_at timestamptz NOT NULL, PRIMARY KEY(source,kind));
        ALTER TABLE parsing.offer DROP CONSTRAINT offer_kind_check;
        ALTER TABLE parsing.offer ADD CONSTRAINT offer_kind_check CHECK
          (kind IN ('flight','train','hotel','transfer','activity','catalog'));""")


def downgrade():
    op.execute("DELETE FROM parsing.offer WHERE kind='catalog'")
    op.execute("ALTER TABLE parsing.offer DROP CONSTRAINT offer_kind_check")
    op.execute("ALTER TABLE parsing.offer ADD CONSTRAINT offer_kind_check CHECK (kind IN ('flight','train','hotel','transfer','activity'))")
    op.execute('DROP TABLE parsing.source_score')
