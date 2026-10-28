#!/usr/bin/env bash
# Проверяем bootstrap на уже существующем volume без старых сервисных ролей.
set -euo pipefail
export POSTGRES_PASSWORD=odin-local GATEWAY_DB_PASSWORD=gateway-local PARSING_DB_PASSWORD=parsing-local MEMORY_DB_PASSWORD=memory-local
upgrade_project="${COMPOSE_PROJECT_NAME:-odin-ci}-upgrade"
upgrade_volume="${upgrade_project}_pg-data"
upgrade_seed="${upgrade_project}-seed"
cleanup() {
  docker rm -f "$upgrade_seed" >/dev/null 2>&1 || true
  docker compose -p "$upgrade_project" down -v --remove-orphans >/dev/null 2>&1 || true
  docker volume rm "$upgrade_volume" >/dev/null 2>&1 || true
}
trap cleanup EXIT
# Имитируем volume этапа1.1: образ ещё не знает infra/postgres/init.sh.
docker volume create --label "com.docker.compose.project=$upgrade_project" --label com.docker.compose.volume=pg-data "$upgrade_volume" >/dev/null
docker run -d --name "$upgrade_seed" -e POSTGRES_USER=odin -e POSTGRES_PASSWORD=odin-local -e POSTGRES_DB=odin -v "$upgrade_volume:/var/lib/postgresql/data" pgvector/pgvector:pg16 >/dev/null
upgrade_ready=false
for attempt in {1..40}; do
  # initdb временно поднимает сервер только на Unix socket, ещё до CREATE DATABASE.
  # TCP готов лишь после завершения init; pg_isready сам не проверяет наличие БД.
  if docker exec "$upgrade_seed" pg_isready -h 127.0.0.1 -U odin -d odin >/dev/null 2>&1; then upgrade_ready=true; break; fi
  sleep 1
done
[[ "$upgrade_ready" == true ]]
docker exec "$upgrade_seed" psql -U odin -d odin -v ON_ERROR_STOP=1 -c "CREATE TABLE public.upgrade_marker(value text); INSERT INTO public.upgrade_marker VALUES('preserved');" >/dev/null
docker stop "$upgrade_seed" >/dev/null
docker rm "$upgrade_seed" >/dev/null
docker compose -p "$upgrade_project" up -d --wait postgres
docker compose -p "$upgrade_project" run --rm postgres-init
docker compose -p "$upgrade_project" run --rm postgres-init
roles=$(docker compose -p "$upgrade_project" exec -T postgres psql -U odin -d odin -At -c "SELECT count(*) FROM pg_roles WHERE rolname IN ('gateway','parsing','memory') AND NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole")
marker=$(docker compose -p "$upgrade_project" exec -T postgres psql -U odin -d odin -At -c 'SELECT value FROM public.upgrade_marker')
[[ "$roles" == 3 && "$marker" == preserved ]]
echo 'PostgreSQL upgrade: roles created, existing data preserved, bootstrap repeatable'
