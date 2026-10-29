# Архитектура «О!дин запрос» — подробный разбор

Этот раздел объясняет, как устроена система, почему она устроена именно так и что происходит при сбоях.
Исходные схемы — [odin-zapros-architecture.drawio](odin-zapros-architecture.drawio) (открывается в draw.io / diagrams.net, 4 листа).
Картинки в [img/](img) — те же схемы в виде слайдов из [презентации](../presentation/odin-zapros.pdf).

| Лист draw.io | Что на нём | Раздел ниже |
|---|---|---|
| 01 · Целевая архитектура | 7 прикладных сервисов, PostgreSQL, Redis, источники, модели | [1](#1-система-целиком), [2](#2-сервисы-и-их-ответственность), [3](#3-данные-и-владение) |
| 02 · Поток одного хода | Последовательность вызовов от сообщения до ответа | [4](#4-путь-одного-сообщения) |
| 03 · Guards — контуры проверки | Входной и выходной контур, деградация, аудит | [5](#5-защита-guards) |
| 04 · Текущая архитектура bceed1a | Прототип хакатона: 4 контейнера, SQLite, файлы | [9](#9-эволюция-от-прототипа-к-платформе) |

---

## 0. Главная идея

![Айсберг](img/01-iceberg.png)

Путешественник видит один чат. Под ним — платформа, где каждая ответственность вынесена в отдельный сервис
с собственным контрактом, хранилищем и режимом отказа. Это нужно, чтобы:

- **никакой текст модели не попадал к пользователю без проверки** (два контура guards);
- **ни одна цена не была выдумана** (выходной контур сверяет числа с фактами пакета);
- **двойной клик не создавал два заказа** (идемпотентность), а **две вкладки не затирали поездку** (версии + CAS);
- **отказ любой части не ломал продукт** (у каждого сервиса описанная деградация).

---

## 1. Система целиком

![Карта системы](img/02-system-map.png)

```mermaid
flowchart TB
    user([Путешественник · браузер])
    mcpc([Внешний AI-агент · MCP-клиент])
    web[Web :8080<br/>React + nginx<br/>единственный внешний порт]
    gw[Gateway :8000<br/>REST · SSE · MCP<br/>run_turn — оркестратор хода<br/>владелец TripState]
    guards[Guards :50055<br/>L1 правила · L2 классификатор · L3 судья]
    agent[Agent :50051<br/>LangGraph, без состояния]
    parsing[Parsing :50052<br/>источники, DB-first, retry, breaker]
    llm[LLM :50053<br/>каскад моделей, кэш, бюджет<br/>ключи только здесь]
    memory[Memory :50054<br/>STM · LTM · pgvector · Forget]
    pg[(PostgreSQL 16 + pgvector<br/>схемы gateway · parsing · memory)]
    redis[(Redis 7<br/>STM, кэш LLM, квоты)]
    src[[OSM · Open-Meteo · seed<br/>Travelpayouts по токену<br/>Partner API — заготовка]]
    prov[[GigaChat / OpenAI-совместимое API<br/>без ключа — правила]]

    user -->|01 HTTPS| web
    mcpc -->|02 MCP /mcp| web
    web -->|03 REST + SSE| gw
    gw -->|04 CheckInput до агента| guards
    gw -->|05 CheckOutput после агента| guards
    gw -->|06 TurnStream: state + событие + контекст| agent
    agent -->|07 Search* только чтение| parsing
    agent -->|08 Complete task| llm
    gw -->|09 Context · Profile / Append · Remember через outbox| memory
    memory -.->|10 compact асинхронно| llm
    guards -.->|11 task=guard, опционально L3| llm
    llm -->|12 HTTPS| prov
    parsing -->|13 HTTPS retry · breaker| src
    gw -->|14 SQL, ход одной транзакцией| pg
    parsing -->|15 SQL| pg
    memory -->|16 SQL LTM| pg
    memory -->|17 STM| redis
    llm -->|18 кэш · бюджет| redis
```

Номера стрелок совпадают с листом 01 draw.io и показывают порядок в ходе.

**Протоколы.** Снаружи — REST, SSE и MCP (через Gateway). Внутри — только gRPC с контрактами в [`api/proto`](../api/proto);
`session_id`, `trace_id` и общий дедлайн хода (`TURN_DEADLINE_S=25`) передаются в метаданных каждого вызова.
Схема состояния поездки — [`api/schemas/trip_state.schema.json`](../api/schemas/trip_state.schema.json), генерируется из Pydantic-модели агента и
используется для типов фронта.

**Развёртывание.** Docker Compose: 9 долгоживущих сервисов (`web`, `gateway`, `agent`, `parsing`, `llm`, `memory`, `guards`,
`postgres`, `redis`) и два одноразовых (`postgres-init` — роли и схемы, `migrate` — goose up). Наружу опубликован только `web:8080`.

---

## 2. Сервисы и их ответственность

| Сервис | Порт | Хранит | Вызывает | Ключевые решения |
|---|---|---|---|---|
| **web** | 8080 (наружу) | — | gateway | nginx `limit_req`, прокси `/api`, `/stream`, `/mcp`; фронт применяет только состояние сервера |
| **gateway** | 8000 HTTP | схема `gateway`: sessions, messages, carts, orders, trip_states + history, idempotency_keys, outbox, guard_events, пользователи | guards, memory, agent | единственный владелец TripState; ход — одна короткая транзакция с CAS версии; побочные действия (корзина, заказ) только по клику пользователя |
| **agent** | 50051 gRPC | ничего | parsing, llm | LangGraph: `state + событие → новый state`; поток шагов `TurnStream` (Step × N, ровно один Final); изолирован в internal-сети |
| **parsing** | 50052 gRPC (+ MCP 8002 в dev) | схема `parsing`: source_fetch, offer, price_calendar, hotel_region | внешние источники | «сначала в БД»: fetch → offer → чтение; реестр и рейтинг источников; retry, deadline, часовой breaker; очистка текстов источников |
| **llm** | 50053 gRPC | Redis: `llm:cache`, `llm:budget` | провайдер LLM | task routing (parse / explain / answer / compact / guard), каскад fast/strong/check, строгий JSON на выходе, кэш, атомарные бюджеты токенов, breaker |
| **memory** | 50054 gRPC | схема `memory`: users, profiles, trips, preference_events, trip_embeddings (pgvector); Redis `stm:{sid}` | llm (compact) | durable inbox с дедупликацией; STM — 10 реплик + сводка; LTM — профиль и поездки; `SimilarTrips`, `Forget`, `Merge` |
| **guards** | 50055 gRPC | ничего | llm (только L3, опционально) | политика в `policy.yaml`; L1 — общий код `libs/common/sanitize.py`, тот же код выполняет Gateway при деградации |
| **postgres** | 5432 | pgvector/pgvector:pg16 | — | своя схема и непривилегированная роль на сервис; миграции goose (`migrations/<schema>/0000N_*.sql`) |
| **redis** | 6379 | производные данные | — | потеря Redis не ломает ход |

### Почему такое разбиение

1. **Gateway — единственный владелец состояния.** Агент, guards и llm не хранят ничего, поэтому их можно перезапускать
   и масштабировать копиями, не думая о согласованности. Фронт и MCP-клиент присылают *события*, а не state.
2. **Ключи провайдеров только в llm.** Утечка из агента или Gateway не раскрывает ключи; лимиты и кэш в одном месте.
3. **Агент только читает.** У агента нет `DATABASE_URL`, ключей, persistent mounts и внешнего маршрута; сетью он видит только
   parsing и llm. Проверяется скриптом `scripts/check_agent_isolation.py` на реальных соединениях.
4. **Parsing — единственный путь к внешнему миру за данными.** Предложения выдаются только из `parsing.offer` с источником и
   временем получения, поэтому любое число в ответе можно отследить до записи.

---

## 3. Данные и владение

```mermaid
flowchart LR
    subgraph PG[PostgreSQL 16 + pgvector]
      g[(schema gateway<br/>sessions · messages · carts · orders<br/>trip_states + trip_state_history<br/>idempotency_keys · outbox · guard_events)]
      p[(schema parsing<br/>source_fetch · offer<br/>price_calendar · hotel_region)]
      m[(schema memory<br/>users · profiles · trips<br/>preference_events · trip_embeddings)]
    end
    R[(Redis 7<br/>stm:sid:story / summary<br/>llm:cache · llm:budget)]
    Gateway --> g
    Parsing --> p
    Memory --> m
    Memory --> R
    LLM --> R
```

Инварианты (лист 01, блок «Инварианты»):

- **Состояние.** TripState читает и пишет только Gateway: версия +1 на каждый ход, история версий для отката
  (`GET /api/sessions/{id}/state?version=N`). Конфликт версий — один повтор хода на свежем state, затем 409.
- **Данные.** Чужие схемы недоступны: только через gRPC владельца. Redis — производные данные.
  Сырые PII не хранятся: в `messages` и `guard_events` — маска и метки.
- **Миграции.** goose, по каталогу на схему: `migrations/gateway`, `migrations/parsing`, `migrations/memory`.
  `postgres-init` идемпотентно создаёт роли и схемы и на существующем volume.

---

## 4. Путь одного сообщения

![Поток хода](img/04-turn-flow.png)

```mermaid
sequenceDiagram
    autonumber
    participant U as Браузер / MCP
    participant G as Gateway
    participant D as Guards
    participant DB as PostgreSQL gateway
    participant M as Memory
    participant A as Agent
    participant P as Parsing
    participant L as LLM
    U->>G: POST /messages + Idempotency-Key
    G->>DB: ключ уже был?
    alt повтор
        DB-->>G: сохранённый status/body
        G-->>U: тот же ответ
    end
    G->>D: CheckInput(text)
    D-->>G: allow · sanitize(маска) · block
    Note over G,D: block → refusal_text, агент не вызывается, версия не меняется
    G->>DB: SELECT trip_states → state, version v (без блокировки)
    G->>M: Context · Profile (дедлайн 300 мс)
    M-->>G: summary + story + profile | пусто
    G->>A: TurnStream(state, event, context)
    A->>P: Search* (только чтение)
    P-->>A: предложения + sources_used + fetched_at
    A->>L: Complete(parse | explain)
    L-->>A: text, model, tokens, cached
    A-->>G: поток Step × N
    G-->>U: SSE step — только подписи шагов
    A-->>G: Final: messages + новый state + trace
    G->>G: state по JSON Schema
    G->>D: CheckOutput(messages, facts из state)
    D-->>G: allow · sanitize(вырезано) · block
    G->>DB: TX: UPDATE … WHERE version=v; history; messages; guard_events; outbox; idempotency
    alt 0 строк — конфликт
        G->>G: повтор с шага чтения один раз, затем 409 + актуальный state
    end
    G-->>U: 200 {messages, state, version} + SSE final
    G-)M: outbox-воркер: Append · Remember (идемпотентно)
    M-)L: compact, если реплик > 10
```

Детали, которые легко пропустить:

- **Идемпотентность.** `Idempotency-Key` обязателен для сообщений, действий, корзины, checkout и запросов к заказу.
  Короткая lease-резервация до вычисления, сохранённый status/body после коммита. Перекрывающийся ход одной сессии — 429.
- **Блокировки.** БД и row lock не удерживаются во время gRPC-вызовов; защита от гонок — CAS версии в финальной транзакции.
- **SSE.** До CheckOutput уходят только статические подписи шагов, не тексты модели. События пишутся в PostgreSQL;
  writers одной сессии сериализуют выдачу ID вместе с commit, чтобы `Last-Event-ID` не пропустил поздний final. Хранение 24 ч.
- **Outbox.** Стабильные message_id/event_id, повторы с backoff, несколько workers не обгоняют голову одной сессии.
  Memory подтверждает приём после дедуплицируемой записи в inbox.
- **Дедлайн.** Один общий дедлайн хода передаётся во все вызовы; повтор только на одном уровне (повторы провайдера — только в llm).

---

## 5. Защита (guards)

![Guards](img/05-guards.png)

```mermaid
flowchart LR
    subgraph IN[Входной контур · Gateway → CheckInput → agent]
      i0[Событие<br/>текст или клик] --> i1[1 · Нормализация<br/>NFKC, невидимые и bidi<br/>≤ 2000 символов]
      i1 --> i2[2 · L1 правила<br/>PII → маска<br/>карта по Луну → block<br/>инъекции RU/EN]
      i2 --> i3[3 · L2 классификатор<br/>инъекции, токсичность<br/>ONNX на CPU]
      i3 --> i4[4 · L3 судья<br/>llm task=guard<br/>только пограничный score]
      i4 --> i5{Вердикт}
    end
    subgraph OUT[Выходной контур · agent → Gateway → CheckOutput → запись и показ]
      o0[Ответ агента<br/>messages + blocks + state] --> o1[1 · Схема и действия<br/>кнопки из allow-list<br/>нет checkout / pay]
      o1 --> o2[2 · Санитизация<br/>HTML/markdown → текст<br/>https и домены allow-list]
      o2 --> o3[3 · Сверка с фактами<br/>цены, итоги, разницы, даты<br/>booking_url ⊂ facts]
      o3 --> o4[4 · Утечки<br/>canary промпта, PII,<br/>ключи, внутренние хосты]
      o4 --> o5{Вердикт}
    end
```

- **Вход:** `allow / sanitize` — агент получает очищенный текст, в `messages` пишется маскированный;
  `block` — агент не вызывается, версия не меняется, ответ — `refusal_text` из политики.
- **Выход:** фраза без опоры на факты вырезается; пусто → `fallback_text`; `block` — state агента не сохраняется.
  Цены сверяются по `*_rub`, бюджету и попарным разницам с допуском 1 ₽; денежные токены и URL сверяются целиком,
  поэтому обход через «тыс. ₽» и переносы строк закрыт.
- **Ещё два контура:** retrieval (тексты источников очищаются при записи в offer и идут в LLM только как данные в разделителях)
  и tool (агент → parsing только чтение; корзину и заказ меняет только Gateway по клику с Idempotency-Key).
- **Деградация:** guards недоступен → Gateway выполняет L1 из `libs/common/sanitize` (тот же код).
  `GUARDS_FAIL_MODE=open|closed`, по умолчанию open; в трассе `guards=degraded`.
- **Аудит:** `gateway.guard_events` — verdict, labels, rules, score, latency, без исходного текста.
- **Качество** ([METRICS.md](../docs/reports/METRICS.md)): prompt injection P/R/F1 = 0.989 / 0.956 / 0.972 (development-корпус),
  FPR на слепом наборе обычных запросов 1.8 %, p95 классификатора 19.6 мс. Подробнее — [docs/GUARDS.md](../docs/GUARDS.md).

---

## 6. Агент внутри

![Граф агента](img/03-agent-graph.png)

Агент — граф LangGraph без собственного хранилища: получает `state + событие + контекст`, возвращает новый state, блоки
интерфейса и трассу.

1. **Понять** — правила или LLM (`parse`) извлекают слоты; каждое поле помечено источником (слова пользователя / профиль / по умолчанию).
2. **Уточнить** — спрашивает только недостающее, карточками с вариантами.
3. **Состыковать** — дорога + трансфер + отель, проверка времени прилёта, заселения и оплаченных ночей; из ~1188 комбинаций выбирает 3 пакета (выгодно / оптимально / комфорт).
4. **Уложиться** — не влезает в бюджет → пробует соседние даты и честно пишет итог.
5. **Объяснить** — текст только по фактам своего пакета; дальше его проверяет выходной контур guards.

Без ключа LLM агент работает на правилах и шаблонах. Режимы движка: `AGENT_ENGINE=graph|hybrid|free` ([HYBRID.md](../docs/HYBRID.md)).

---

## 7. Отказоустойчивость

![Отказы](img/06-failures.png)

| Отказал | Поведение | Почему так |
|---|---|---|
| llm | разбор на правилах, объяснения по шаблонам | продукт не зависит от доступности модели |
| redis | история из `gateway.messages`, кэш выключен, квоты LLM на реплику | Redis хранит только производные данные |
| memory | ответ без профиля через 300 мс; outbox ждёт и доставляет события | память улучшает ответ, но не нужна для хода |
| guards | локальный L1 (`open`) или безопасный отказ (`closed`), в трассе `degraded` | тот же код L1 в `libs/common` |
| внешний источник | DB-first отдаёт записи с `fetched_at/stale`, затем запасной источник; retry, deadline, breaker | данные помечены датой, а не выдуманы |
| agent | ошибка хода с прежним состоянием, мок не подставляется | честная ошибка лучше фальшивого ответа |
| PostgreSQL | сервисы хранения не готовы, ход недоступен | без хранилища нельзя гарантировать заказы |

Проверено на работающем Compose (`make e2e`): llm, redis, memory, guards и agent останавливались по одному; после
восстановления все сервисы healthy, pending outbox доставлен полностью (0 недоставленных).

---

## 8. Безопасность и приватность

- Наружу только `web:8080`; Gateway доверяет proxy-заголовкам только внутренней сети.
- Пользователь — непрозрачная HttpOnly cookie `odin_user`; аккаунт — токен `t_…`, на сервере хранится только sha256; пароль — scrypt,
  не больше 10 неудачных входов на email за 15 минут. Лимит: 30 ходов/мин на пользователя и один активный ход на сессию.
- Чужие сессии недоступны по ID; ссылка на корзину создаёт свою копию без чужой переписки.
- «Забыть меня» (`DELETE /api/me` → `Memory.Forget`) удаляет данные Gateway/Memory и меняет идентификатор; удаление ждёт начатую доставку outbox,
  чтобы старое событие не восстановило профиль.
- Секреты передаются организаторам только зашифрованными: [`secrets.env.age`](../secrets.env.age), см. [docs/run](../docs/run/README.md#секреты).

---

## 9. Эволюция: от прототипа к платформе

![Эволюция](img/07-evolution.png)

Лист 04 draw.io фиксирует прототип (коммит `bceed1a`): 4 контейнера (`web`, `backend`, `agent`, `travel-mcp`), SQLite и файлы `data/`,
ключ LLM в окружении агента, данные поставщиков без строгого пути «сначала в БД».

| Было | Стало | Что это дало |
|---|---|---|
| backend на SQLite хранит state | Gateway + PostgreSQL, версии TripState, CAS | история, откат, защита от гонок |
| агент по HTTP, ключ LLM внутри | агент по gRPC без состояния и ключей, отдельный llm | изоляция, масштабирование, единые лимиты |
| travel-mcp читает файлы и кэш | parsing DB-first с реестром источников | каждое число имеет источник и время |
| проверки внутри агента | отдельный guards, 2 контура, L1–L3 | защита не зависит от модели |
| памяти нет | memory: STM, LTM, pgvector, Forget | персонализация и право на забвение |
| ручные скрипты схемы | goose-миграции по схемам | воспроизводимый запуск |

Работа шла шестью параллельными треками (llm, parsing, memory, guards, agent, gateway) с независимым ревью каждого и
общей интеграционной веткой. Отчёты — [docs/reports](../docs/reports).
