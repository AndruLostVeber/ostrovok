from alembic import op
revision = 'parsing_001'
down_revision = None


def upgrade():
    op.execute('''CREATE TABLE parsing.source_fetch (
        id text PRIMARY KEY, source text NOT NULL, kind text NOT NULL, request_key text NOT NULL,
        params jsonb NOT NULL, status text NOT NULL CHECK(status IN ('ok','error','empty')),
        http_code integer, latency_ms integer NOT NULL, attempts integer NOT NULL,
        error text, fetched_at timestamptz NOT NULL, raw jsonb);
    CREATE TABLE parsing.offer (
        id text PRIMARY KEY, fetch_id text NOT NULL REFERENCES parsing.source_fetch,
        source text NOT NULL, kind text NOT NULL CHECK(kind IN ('flight','train','hotel','transfer','activity')),
        request_key text NOT NULL, destination_id text, start_at timestamptz, end_at timestamptz,
        price_rub bigint, currency text NOT NULL, payload jsonb NOT NULL, booking_url text,
        valid_until timestamptz NOT NULL);
    CREATE INDEX offer_request_fresh ON parsing.offer(kind,request_key,valid_until);
    CREATE INDEX fetch_source_time ON parsing.source_fetch(source,fetched_at);
    CREATE TABLE parsing.price_calendar (
        source text, origin text, destination text, period text, day date, price_rub bigint NOT NULL,
        fetched_at timestamptz NOT NULL, PRIMARY KEY(source,origin,destination,period,day));
    CREATE TABLE parsing.hotel_region (
        destination_id text PRIMARY KEY, region jsonb, fetched_at timestamptz NOT NULL);''')


def downgrade():
    op.execute('DROP TABLE parsing.hotel_region, parsing.price_calendar, parsing.offer, parsing.source_fetch')
