# О!дин запрос

Планировщик поездки: запрос в чате → уточнения → направления → три пакета → корзина → имитация заказа.
Агент на LangGraph работает по правилам и шаблонам без ключей; подключённая LLM разбирает текст и объясняет варианты.

Репозиторий проходит последовательную миграцию. Текущий этап — **1.3, фундамент Gateway**; результаты приёмки и следующие этапы в [плане выполнения](docs/IMPLEMENTATION_PLAN.md).
Ветка `main` остаётся исходной до тега `submission`; функциональные треки начнутся после принятия всего фундамента.
Этот README описывает `core/1.3-gateway`, а не старый `main@bceed1a`.
Проверки PR не означают, что версия для сдачи уже готова: см. [рубежи сдачи](docs/SUBMISSION.md).

## Запуск

Нужен Docker с [Compose 2.33.1+](https://docs.docker.com/reference/compose-file/services/#gw_priority).
Для отдельной проверки опубликованного фундамента:

```sh
git clone --branch core/1.3-gateway https://github.com/AndruLostVeber/ostrovok.git
cd ostrovok
```

```sh
cp .env.example .env
docker compose up --build
```

Открыть [localhost:8080](http://localhost:8080). Остановить: `docker compose down`.
`make dev` дополнительно открывает внутренние порты на localhost и диагностический MCP parsing.
`make mock` запускает записанные ответы для разработки витрины.

Маршруты: `/` — интерфейс, `/health` — `{"status":"ok"}`, `/api` — REST, `/mcp` — внешний MCP.
Учётных записей и паролей пользователя нет. Пока нет GW1, знание session_id даёт доступ к поездке;
авторизацию, копирование чужой корзины и «Забыть меня» не объявляем реализованными.

Локальный стенд: Linux/ARM64 в Docker VM, 6 CPU и около 11.7 GiB RAM; минимальные ресурсы не измерены.
Первая сборка требует доступа к Docker Hub, PyPI и npm. После сборки сценарий работает на локальном seed без сети источников.
Сидирование автоматическое: parsing загружает локальный seed перелётов в PostgreSQL при старте;
климат, направления и OSM-отели читаются из `data/`. Ручной `make seed` не нужен.

## Сервисы

| Сервис | Порт внутри сети | Назначение |
|---|---|---|
| web | 8080, единственный наружу | React, nginx; `/api`, `/mcp` → Gateway |
| gateway | 8000 HTTP | Сессии, REST, внешний MCP, корзина, заказы |
| agent | 50051 gRPC | LangGraph, поток шагов, проверка состыковок |
| parsing | 50052 gRPC | Источники и каталог; MCP 8002 только в dev |
| llm | 50053 gRPC | Провайдеры, сертификат, ключи и семафор |
| memory | 50054 gRPC | Durable inbox; `Context.stale=true` до трека memory |
| guards | 50055 gRPC | L1: PII, карты, словарь инъекций и разрешённые ссылки |
| postgres | 5432 | pgvector/pgvector:pg16; схемы и роли gateway/parsing/memory |
| redis | 6379 | Производные данные, подключение в функциональных треках |

Межсервисные контракты — [api/proto](api/proto). Сгенерированный код не коммитится.
Схема состояния — [trip_state.schema.json](api/schemas/trip_state.schema.json), генерируется из Pydantic и используется для типов фронта.
Во время перехода `TRANSPORT=http` включает HTTP Gateway → agent; parsing и llm остаются gRPC. В финале этот режим удаляется.

## Данные и настройки

- Отели — OpenStreetMap, настоящие названия, координаты и адреса. Цены, наличие, питание — **демо**, отмечены в `demo_fields` и интерфейсе.
- Островок не скрапится: `HOTELS_LIVE=off` в коде, env и compose. `PartnerApiProvider` остаётся точкой интеграции с разрешённым партнёрским API.
- Недокументированный календарь Aviasales выключен: `FLIGHTS_LIVE=off`.
- Перелёты по умолчанию из локального seed или синтетические; поезда и трансферы синтетические. Документированный Travelpayouts Data API включается отдельно: `TRAVELPAYOUTS_LIVE=on` и `AVIASALES_TOKEN`. Он даёт кэш цен, а не гарантию наличия.
- Климат — подготовленные средние Open-Meteo за 2023–2025 годы, сеть для запуска не нужна.
- Покупка и действия после покупки имитируются.

`LLM_PROVIDER=none|gigachat|openai`; без ключей режим `none`. Только контейнер llm получает `GIGACHAT_CREDENTIALS`, `OPENAI_API_KEY`, модели и сертификат.
`TURN_DEADLINE_S=25` ограничивает ход и передаётся по gRPC. Все настройки с пояснениями в [.env.example](.env.example).

## Проверки

```sh
make test       # компиляция proto и тесты в изолированном образе
make schemas    # схема и TypeScript из модели
make examples   # примеры ходов через gRPC, при поднятом compose
make contracts  # примеры по схемам
make eval       # 45 обычных сценариев, без LLM-ключей; нужен поднятый compose
python3 scripts/check_agent_isolation.py  # реальная изоляция сети агента; нужен make test-image
python3 scripts/check_submission.py       # REST до имитации заказа, без Python-зависимостей
```

Исходный прогон до изменений: **246 passed**. Точные результаты текущего этапа публикуются в плане выполнения.
Текущие [метрики агента](services/agent/eval/REPORT.md): 45/45 до корзины, точность разбора полей 91%,
0 ошибок состыковок и 0 нарушений жёстких фильтров; 6/7 географических сценариев, бюджет выполнен в 5/6.
Это проверка агента через gRPC-инструменты, без Gateway/guards и браузера. Живой LLM в этом прогоне не проверялся;
его прежние результаты сохранены отдельно в [историческом отчёте](services/agent/eval/HISTORICAL_REPORT.md).
Сценарий без ключей: «к морю в ноябре из Москвы на неделю вдвоём» → выбрать направление → выбрать пакет → корзина.

Gateway хранит версии и историю TripState, а каждый ход фиксирует одной короткой транзакцией.
`Idempotency-Key` обязателен для сообщений, действий, корзины, checkout и запросов к заказу; повтор возвращает тот же status/body.
Создание сессии тоже принимает ключ. Конкурирующие процессы проверяют version, повторяют вычисление один раз, затем возвращают 409.
`GET /api/sessions/{id}/state?version=N` читает исторический снимок; история не переписывается.
`GET /api/sessions/{id}/stream` отдаёт долговечные step/final с Last-Event-ID, хранение событий 24ч.

Отказ агента сохраняет прежнее состояние и возвращает ошибку хода. `AGENT_MODE=mock` используется только явно.
Недоступный guards заменяется локальным L1 (`GUARDS_FAIL_MODE=open`) или безопасным отказом (`closed`).
Memory получает события из outbox с неизменными идентификаторами и порядком одной сессии. Inbox сохраняет их до ACK,
но STM/LTM и профиль ещё относятся к фазе 2: текущий Context.stale=true, история берётся из Gateway.
PostgreSQL обязателен для сервисов хранения; Redis пока не участвует в ходе.
Фронт применяет только состояние сервера. Корзину создаёт явный выбор пакета, checkout имитирует оплату.

| Отказ | Фактическое поведение фундамента |
|---|---|
| llm | Разбор на правилах, объяснения по шаблонам |
| redis | На ход пока не влияет; STM/LLM-кэш ещё не подключены |
| memory | История из Gateway, без профиля; outbox ждёт восстановления и доставляет события |
| guards | Локальный L1 в режиме open; closed возвращает отказ с прежней версией |
| внешний источник | Разрешённый провайдер использует кэш/запасные данные; единый механизм всех источников — PA1/PA4 |
| agent | Ошибка хода с прежним состоянием; автоматическая подстановка записанного мока отключена |
| PostgreSQL | Сервисы хранения не готовы; новая запись/ход недоступны до восстановления |

Агент подключён только к internal-сети: исходящие соединения доступны к parsing/llm.
Gateway принимает его ответы, но HTTP Gateway слушает только собственный адрес сети БД.
У агента нет DATABASE_URL, ключей, persistent mounts и внешнего маршрута.

## Документация

[Архитектура](docs/ARCHITECTURE.md), [схема draw.io](docs/architecture.drawio),
[MCP](docs/MCP_TOOLS.md), [порядок работы](CONTRIBUTING.md), [задачи сдачи](TASKS.md), [кейс](docs/CASE.md).
[Гварды](docs/GUARDS.md), [оставшиеся пункты плана](docs/reports/REMAINING.md), [сдача и сценарий видео](docs/SUBMISSION.md).
Сдача требует чистого запуска на другой машине, видео собственным голосом и репозитория организаторов; эти внешние пункты пока не подтверждены.

## Перенос старых данных

Сначала остановить прежний Gateway/parsing и сделать backup/checkpoint SQLite.
`PYTHONPATH=libs:services/gateway:services/parsing python scripts/migrate_sqlite_to_pg.py --app-db /backup/app.db --flights-db /backup/flights.db`
использует `GATEWAY_DATABASE_URL` и `PARSING_DATABASE_URL` после Alembic миграций. Исходники открываются только для чтения; активный WAL отклоняется.
В Docker удобнее выполнить импорт каждой базы в контейнере её владельца после `docker compose up --wait`:
каталог backup должен быть доступен Docker, а копии файлов — читаемы UID 10001. Монтирование остаётся read-only.

```sh
docker compose run --rm --no-deps -v "$PWD:/repo:ro" -v /absolute/backup:/backup:ro \
  -e PYTHONPATH=/app/libs:/repo/services/gateway:/repo/services/parsing \
  gateway sh -c 'GATEWAY_DATABASE_URL="$DATABASE_URL" python /repo/scripts/migrate_sqlite_to_pg.py --app-db /backup/app.db'
docker compose run --rm --no-deps -v "$PWD:/repo:ro" -v /absolute/backup:/backup:ro \
  -e PYTHONPATH=/app/libs:/repo/services/gateway:/repo/services/parsing \
  parsing sh -c 'PARSING_DATABASE_URL="$DATABASE_URL" python /repo/scripts/migrate_sqlite_to_pg.py --flights-db /backup/flights.db'
```
Повтор импорта не создаёт дубликаты, старый кэш не вытесняет свежий. Старый volume сохраняется для сверки.
Тесты работают в отдельном `postgres-test`, обычные изменения откатываются после каждого теста.

Bootstrap `postgres-init` выполняется перед сервисами хранения и на уже существующем `pg-data`.
Он создаёт недостающие роли/схемы, не удаляя данные. Это одноразовый завершённый контейнер; девять основных сервисов остаются работающими.
`bash scripts/test_pg_upgrade.sh` проверяет этот путь на отдельном временном volume и удаляет только свои ресурсы.
