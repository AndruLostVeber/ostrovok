# Миграции PostgreSQL (goose)

SQL-миграции по схемам: `gateway/`, `parsing/`, `memory/`. Каждая схема применяется под своей ролью,
версии лежат в `<схема>.goose_db_version`.

В compose миграции выполняет одноразовый сервис `migrate` после `postgres-init`; gateway, parsing и memory
стартуют только после его успешного завершения. Новая миграция — следующий номер в каталоге схемы:

```sh
goose -dir migrations/gateway create add_something sql
```

База, которую вёл Alembic, принимается автоматически: номера goose совпадают с номерами ревизий
(`gateway_002` → версия 2), `alembic_version` удаляется, остальные миграции применяет goose.
Исключение — `gateway_001`: переход на 002 маскировал PII в старых строках кодом на Python,
поэтому такую базу сначала обновите прежней версией сервиса.

Тесты вызывают тот же goose через `common.db.migrate(schema, url, version)`.
