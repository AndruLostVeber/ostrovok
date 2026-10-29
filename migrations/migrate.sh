#!/bin/sh
# goose up для каждой схемы под её собственной ролью.
# База, которую раньше вёл Alembic, принимается один раз: номер ревизии переносится в goose_db_version,
# дальше goose применяет оставшиеся SQL-миграции.
set -eu
DIR=${MIGRATIONS_DIR:-/migrations}
HOST=${PGHOST:-postgres}
DB=${PGDATABASE:-odin}

for schema in gateway parsing memory; do
  case $schema in
    gateway) password=${GATEWAY_DB_PASSWORD:-gateway-local};;
    parsing) password=${PARSING_DB_PASSWORD:-parsing-local};;
    memory)  password=${MEMORY_DB_PASSWORD:-memory-local};;
  esac
  dsn="postgres://$schema:$password@$HOST:5432/$DB?sslmode=disable"
  table="$schema.goose_db_version"
  state=$(psql "$dsn" -At -v ON_ERROR_STOP=1 -c "SELECT to_regclass('$schema.alembic_version') IS NOT NULL, to_regclass('$table') IS NOT NULL")
  if [ "$state" = "t|f" ]; then
    revision=$(psql "$dsn" -At -v ON_ERROR_STOP=1 -c "SELECT version_num FROM $schema.alembic_version")
    # gateway_001 → 002 маскировал PII в старых строках кодом на Python; в SQL этого шага нет.
    if [ "$revision" = gateway_001 ]; then
      echo "gateway: Alembic на gateway_001; сначала обновите базу прежней версией сервиса" >&2
      exit 1
    fi
    goose -dir "$DIR/$schema" -table "$table" postgres "$dsn" version >/dev/null
    psql "$dsn" -q -v ON_ERROR_STOP=1 -1 \
      -c "INSERT INTO $table(version_id,is_applied) SELECT n,true FROM generate_series(1,${revision##*_}) n" \
      -c "DROP TABLE $schema.alembic_version"
    echo "$schema: принята из Alembic $revision"
  fi
  goose -dir "$DIR/$schema" -table "$table" postgres "$dsn" up
done
