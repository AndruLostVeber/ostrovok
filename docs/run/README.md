# Запуск, настройки и эксплуатация

[← Документация](../README.md) · [Архитектура](../../architect/README.md)

## Секреты

Ключи передаются организаторам только в зашифрованном виде (age, публичный ключ организаторов):

| Файл | Что это |
|---|---|
| [`secrets.env.age`](../../secrets.env.age) | зашифрованный `.env`: `LLM_PROVIDER`, `GIGACHAT_CREDENTIALS`, `GIGACHAT_SCOPE`, `GIGACHAT_MODEL` |
| [`.env.example`](../../.env.example) | все переменные без значений, с комментариями |
| `.gitignore` | содержит `.env`, открытый файл в git не попадает |

**LLM: провайдер GigaChat, модель `GigaChat-3-Ultra`** (ключ отдельный, для жюри). Расшифровка у организаторов:

```sh
age -d -i <закрытый_ключ> -o .env secrets.env.age
docker compose up --build
```

Перешифровать после изменения `.env`: `age -r age1932fu7f70rwyfhaxflyfszz4gf6avxwc95wc0yjwm6zns9tspycqpgdnc0 -o secrets.env.age .env`.
Без `.env` агент работает на правилах (`LLM_PROVIDER=none`), ключи только в контейнере `llm`.

## Запуск

Нужен Docker с [Compose 2.33.1+](https://docs.docker.com/reference/compose-file/services/#gw_priority).
Для проверки составной версии:

```sh
git clone https://github.com/ostrovok-hackathon-2026/pozharnye-iandeks.git
cd pozharnye-iandeks
```

```sh
cp .env.example .env
docker compose up --build
```

Открыть [localhost:8080](http://localhost:8080). Остановить: `docker compose down`.
`make dev` дополнительно открывает внутренние порты на localhost и диагностический MCP parsing.
`make mock` запускает записанные ответы для разработки витрины.

Маршруты: `/` — интерфейс, `/health` — `{"status":"ok"}`, `/api` — REST, `/mcp` — внешний MCP.
Регистрация необязательна: без неё агент помнит пользователя по анонимной cookie в этом браузере.
Кнопка «Войти» сохраняет те же поездки и предпочтения в аккаунт (email + пароль) и открывает их
на другом устройстве; тестовых учётных данных нет, аккаунт создаётся в интерфейсе за один шаг.
Чужие сессии недоступны по ID; ссылка на готовую корзину создаёт свою копию без чужой переписки.
«Забыть меня» удаляет данные Gateway/Memory и меняет идентификатор пользователя.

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
| llm | 50053 gRPC | Task routing, каскад, Redis-кэш/квоты, retry/breaker, usage |
| memory | 50054 gRPC | Durable inbox, Redis STM/compact, PostgreSQL профиль/LTM/pgvector, Forget |
| guards | 50055 gRPC | L1, опциональные ONNX L2/LLM L3, policy, schema/facts/canary |
| postgres | 5432 | pgvector/pgvector:pg16; схемы и роли gateway/parsing/memory |
| migrate | — | Одноразовый goose up по схемам, [migrations](../../migrations/README.md) |
| redis | 6379 | Производные STM, кэш LLM и квоты |

Межсервисные контракты — [api/proto](../../api/proto). Сгенерированный код не коммитится.
Схема состояния — [trip_state.schema.json](../../api/schemas/trip_state.schema.json), генерируется из Pydantic и используется для типов фронта.
Все межсервисные вызовы — gRPC; HTTP-вход агента удалён. REST, SSE и внешний MCP обслуживает Gateway.

## Данные и настройки

- Отели — OpenStreetMap, настоящие названия, координаты и адреса. Цены, наличие, питание — **демо**, отмечены в `demo_fields` и интерфейсе.
- Островок не скрапится: парсера выдачи в коде нет. `PartnerApiProvider` остаётся точкой интеграции с разрешённым партнёрским API.
- Недокументированного календаря Aviasales в коде нет; перелёты — только документированный Travelpayouts Data API.
- Перелёты по умолчанию из локального seed или синтетические; поезда и трансферы синтетические. Документированный Travelpayouts Data API включается отдельно: `TRAVELPAYOUTS_LIVE=on` и `AVIASALES_TOKEN`. Он даёт кэш цен, а не гарантию наличия.
- Климат — подготовленные средние Open-Meteo за 2023–2025 годы, сеть для запуска не нужна.
- Покупка и действия после покупки имитируются.

`LLM_PROVIDER=none|gigachat|openai`; без ключей режим `none`. Только контейнер llm получает `GIGACHAT_CREDENTIALS`, `OPENAI_API_KEY`, модели и сертификат.
`TURN_DEADLINE_S=25` ограничивает ход и передаётся по gRPC. Все настройки с пояснениями в [.env.example](../../.env.example).

## Проверки

```sh
make test       # компиляция proto и тесты в изолированном образе
make schemas    # схема и TypeScript из модели
make examples   # примеры ходов через gRPC, при поднятом compose
make contracts  # примеры по схемам
make eval       # 45 обычных сценариев, без LLM-ключей; нужен поднятый compose
make e2e E2E_PROJECT=odin-zapros # реальный Compose: профиль/Forget/SSE/MCP/конкуренция и сбои пяти соседей
python3 scripts/check_agent_isolation.py  # реальная изоляция сети агента; нужен make test-image
python3 scripts/check_submission.py       # REST до имитации заказа, без Python-зависимостей
```

Исходный прогон до изменений: **246 passed**; финальный состав фазы 2 — **534 passed**.
Точные результаты текущего этапа публикуются в [отчёте фазы 3](../reports/PHASE3.md).
`make e2e` требует уже поднятый проект без LLM-ключей и действительно останавливает
llm/redis/memory/guards/agent по одному; после каждой проверки сервис восстанавливается.
Для отдельного стенда: `APP_PORT=28090 docker compose -p odin-e2e up -d --build --wait`, затем `make e2e`.
Текущие метрики и ошибки разбора приведены в [отчёте агента](../../services/agent/eval/REPORT.md),
условия итоговой проверки — в [отчёте фазы 3](../reports/PHASE3.md).
Это проверка агента через gRPC-инструменты, без Gateway/guards и браузера. Живой LLM в этом прогоне не проверялся;
его прежние результаты сохранены отдельно в [историческом отчёте](../../services/agent/eval/HISTORICAL_REPORT.md).
Сценарий без ключей: «к морю в ноябре из Москвы на неделю вдвоём» → выбрать направление → выбрать пакет → корзина.

Gateway хранит версии и историю TripState, а каждый ход фиксирует одной короткой транзакцией.
`Idempotency-Key` обязателен для сообщений, действий, корзины, checkout и запросов к заказу; повтор возвращает тот же status/body.
Создание сессии тоже принимает ключ. Перекрывающийся ход одной сессии получает429;
после завершения первого его можно повторить с тем же ключом. CAS версии дополнительно защищает от конфликтов.
`GET /api/sessions/{id}/state?version=N` читает исторический снимок; история не переписывается.
`GET /api/sessions/{id}/stream` отдаёт долговечные step/final с Last-Event-ID, хранение событий 24ч.

Отказ агента сохраняет прежнее состояние и возвращает ошибку хода. `AGENT_MODE=mock` используется только явно.
Недоступный guards заменяется локальным L1 (`GUARDS_FAIL_MODE=open`) или безопасным отказом (`closed`).
Memory получает события из outbox с неизменными идентификаторами и порядком одной сессии. Inbox сохраняет их до ACK,
STM хранит последние10 сообщений в Redis, долговечный inbox — в PostgreSQL; compact выполняется в фоне. LTM содержит профиль, предпочтения и поездки с pgvector. Новая поездка подставляет профиль с явным источником значения; при сбоях история берётся из Gateway.
PostgreSQL обязателен для сервисов хранения. Redis содержит STM, LLM-кэш и общие квоты; при его потере включается явно помеченная деградация.
Фронт применяет только состояние сервера. Корзину создаёт явный выбор пакета, checkout имитирует оплату.

| Отказ | Фактическое поведение |
|---|---|
| llm | Разбор на правилах, объяснения по шаблонам |
| redis | История из Gateway, кэш выключен, квоты LLM временно на реплику |
| memory | История из Gateway, без профиля; outbox ждёт восстановления и доставляет события |
| guards | Локальный L1 в режиме open; closed возвращает отказ с прежней версией |
| внешний источник | DB-first отдаёт старые записи с fetched_at/stale, затем запасной источник; retry/deadline и часовой breaker |
| agent | Ошибка хода с прежним состоянием; автоматическая подстановка записанного мока отключена |
| PostgreSQL | Сервисы хранения не готовы; новая запись/ход недоступны до восстановления |

Агент подключён только к internal-сети: исходящие соединения доступны к parsing/llm.
Gateway принимает его ответы, но HTTP Gateway слушает только собственный адрес сети БД.
У агента нет DATABASE_URL, ключей, persistent mounts и внешнего маршрута.

## Документация

[Архитектура](../ARCHITECTURE.md), [схема draw.io](../architecture.drawio),
[MCP](../MCP_TOOLS.md), [порядок работы](../../CONTRIBUTING.md), [задачи сдачи](../../TASKS.md), [кейс](../CASE.md).
[Гварды](../GUARDS.md), [оставшиеся пункты плана](../reports/REMAINING.md), [сдача и сценарий видео](../SUBMISSION.md).
Сдача требует чистого запуска на другой машине, видео собственным голосом и репозитория организаторов; эти внешние пункты пока не подтверждены.

## Перенос старых данных

Сначала остановить прежний Gateway/parsing и сделать backup/checkpoint SQLite.
`PYTHONPATH=libs:services/gateway:services/parsing python scripts/migrate_sqlite_to_pg.py --app-db /backup/app.db --flights-db /backup/flights.db`
использует `GATEWAY_DATABASE_URL` и `PARSING_DATABASE_URL` после миграций goose. Исходники открываются только для чтения; активный WAL отклоняется.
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


Пользователь определяется непрозрачной HttpOnly cookie `odin_user`. Новая поездка
использует сохранённые предпочтения, явные ответы имеют приоритет. Ссылка на корзину
создаёт свою копию без чужой переписки; «Забыть меня» удаляет данные Gateway/Memory и
меняет идентификатор. Удаление ждёт начатую доставку outbox, чтобы старое событие не
восстановило профиль. Лимит: 30 ходов/мин на пользователя и один активный ход на сессию.

Долгосрочная память привязана к аккаунту. `POST /api/auth/register` превращает текущего
анонима в аккаунт на месте — поездки и профиль Memory остаются под тем же user_id.
`POST /api/auth/login` в другом браузере переносит его анонимные поездки, корзины, заказы и
события предпочтений в аккаунт (Memory.Merge пересчитывает профиль по общей истории), затем
выдаёт токен входа. Cookie аккаунта — токен `t_…`, на сервере хранится только его sha256;
id аккаунта по cookie не принимается, выход отзывает токен. Пароль хэшируется scrypt,
не больше 10 неудачных входов на email за 15 минут. `GET /api/me` показывает, что агент помнит.
`GET /api/sessions` отдаёт начатые поездки пользователя, и левое меню после входа на новом
устройстве заполняется поездками аккаунта; убранная из меню поездка обратно не возвращается.

Закреплённая сводка показывает транспорт, место, даты, состав, бюджет и визы с источниками
значений; реальные шаги поступают по SSE. Для ONNX guards и внешнего eval см. [GUARDS.md](../GUARDS.md).
Веса и корпус атак не включены в git и обычную сборку.
