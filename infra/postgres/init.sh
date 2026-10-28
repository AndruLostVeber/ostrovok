#!/bin/sh
set -eu
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    -v gateway_password="${GATEWAY_DB_PASSWORD:-gateway-local}" \
    -v parsing_password="${PARSING_DB_PASSWORD:-parsing-local}" \
    -v memory_password="${MEMORY_DB_PASSWORD:-memory-local}" <<'SQL'
SELECT format('CREATE ROLE gateway LOGIN PASSWORD %L', :'gateway_password') WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname='gateway') \gexec
SELECT format('CREATE ROLE parsing LOGIN PASSWORD %L', :'parsing_password') WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname='parsing') \gexec
SELECT format('CREATE ROLE memory LOGIN PASSWORD %L', :'memory_password') WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname='memory') \gexec
CREATE EXTENSION IF NOT EXISTS vector;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO gateway, parsing, memory;
CREATE SCHEMA IF NOT EXISTS gateway AUTHORIZATION gateway;
CREATE SCHEMA IF NOT EXISTS parsing AUTHORIZATION parsing;
CREATE SCHEMA IF NOT EXISTS memory AUTHORIZATION memory;
ALTER ROLE gateway SET search_path TO gateway, public;
ALTER ROLE parsing SET search_path TO parsing, public;
ALTER ROLE memory SET search_path TO memory, public;
SQL
