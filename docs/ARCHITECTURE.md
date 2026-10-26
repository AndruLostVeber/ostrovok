# Архитектура: агент-планировщик поездок «О!дин запрос»

Связанные документы: [CASE.md](CASE.md) — разбор кейса и решения; [MCP_TOOLS.md](MCP_TOOLS.md) — инструменты MCP-сервера; [../api/openapi.yaml](../api/openapi.yaml) — API для интерфейса; [../api/agent.yaml](../api/agent.yaml) — вход и выход агента.

## Ключевые решения

1. **Четыре сервиса, у каждого одна работа:**
   - `web` — интерфейс, единственный открытый порт 8080;
   - `backend` — сессии, корзина, заказы, API для интерфейса;
   - `agent` — мозг на LangGraph;
   - `travel-mcp` — MCP-сервер с инструментами поиска: направления, климат, отели, транспорт, трансферы, визы.
2. **Агент — граф LangGraph, инструменты он получает по MCP.** Узлы графа:
   - понять запрос;
   - уточнить;
   - подобрать направления;
   - найти и собрать пакеты;
   - проверить состыковки;
   - объяснить.

   Каждый поиск — вызов инструмента MCP-сервера. Источник данных можно заменить внутри MCP-сервера, не трогая агента.
3. **LLM пишет текст, решения принимает код.** GigaChat (через `langchain-gigachat`) переводит свободный текст в бриф поездки и пишет объяснения. Фильтры, проверка состыковок, скоринг и выбор следующего узла детерминированы. Цифры всегда берутся из инструментов, а не из модели.
4. **«Тёплое море» значит тёплое и море, и воздух.** Для пляжного отдыха жёсткий фильтр по выбранному месяцу: вода не ниже 24 °C и воздух днём не ниже 25 °C (пороги лежат в брифе и правятся). Погода настоящая: средние значения за этот месяц по последним трём годам, из Open-Meteo:
   - воздух и осадки — Archive API;
   - температура воды — Marine API.

   Нормы заранее собраны в `data/climate.json`. Агент не зависит от сети и отвечает быстро. Если поездка ближе чем через 14 дней, можно добавить живой прогноз.
5. **Уточнения — карточками с вариантами ответа.** Агент спрашивает только то, без чего нельзя искать. За ход — не больше трёх карточек, каждая — один вопрос с кнопками и полем «свой вариант». Необязательные карточки можно пропустить, тогда агент берёт значение по умолчанию и показывает его в брифе.
6. **LLM-провайдер выбирается переменной `LLM_PROVIDER`:**
   - `gigachat` — сейчас основной;
   - `openai` — любой OpenAI-совместимый (`OPENAI_BASE_URL`, `OPENAI_MODEL`);
   - `none` — правила и шаблоны, путь до покупки проходит и без LLM.

   Сколько вызовов идёт одновременно, задаёт `LLM_CONCURRENCY` (семафор): 1 для личного ключа GigaChat — он отвечает 429 на параллельные запросы, 4 для OpenAI-совместимых.
7. **Отели — настоящие, из открытых данных. Цены — демо. Островок не скрапим.**
   - Данных и API Островка организаторы не дают и прямо просили сайт не скрапить. Живой скрапинг к тому же может не сработать у жюри, поэтому решение на нём не держится.
   - Отели берём из OpenStreetMap (лицензия ODbL), и они лежат в репозитории (`data/hotels/<ID>.json`). Поэтому для запуска сеть не нужна.
   - Что известно про отель наверняка: название, тип, звёзды (если отмечены), адрес, координаты, сайт. Расстояния до моря и до подъёмника считаем сами по геометрии OSM.
   - Цен, наличия, питания и отзывов в открытых данных нет. Цены, наличие и питание достраиваются с пометкой «демо»: в интерфейсе, в ответах агента и в поле `demo_fields`. Оценок гостей не выдумываем.
8. **Одна подробная локация — Большой Сочи.** Побережье разбито на 6 районов (Лазаревское, Дагомыс, Центр, Хоста, Адлер, Сириус), Красная Поляна — на 3 (село, Эсто-Садок и Горки Город, Роза Хутор). У каждого района есть характер (`family`, `quiet`, `nightlife`, `ski`…), и агент сопоставляет его с пожеланиями: «с детьми» → Адлер или Сириус, «лыжи» → отель у подъёмника.
   - Остальные 26 направлений нужны для выбора места по климату. Отели в них тоже из OSM, но без районов.
   - Новая локация добавляется записью в `data/seed/locations.json` и командой `python data/build_hotels.py <ID>`.
9. **Отели приходят через интерфейс поставщика** (`mcp/travel_mcp/providers.py`), и агенту всё равно, откуда они. Сейчас поставщиков три:
   - `OsmDemoProvider` — OSM с демо-ценами;
   - `SyntheticProvider` — генератор для тестов;
   - `PartnerApiProvider` — заглушка под инвентарь Островка.

   Порядок выбирает `HOTELS_SOURCE`. Как это встраивается в существующую систему, описано в разделе «Встраивание в продукт».
10. **Главное — отель.** Перелёты, поезда и трансферы синтетические, с пометкой «демо». Они нужны для проверки состыковок (ночной прилёт, ожидание заселения), но в скоринге и объяснениях на первом месте отель и его расположение. «Только отель, доберёмся сами» (`brief.transport = "none"`) — пакет из одного проживания: город вылета не спрашивается, дорога и трансферы не ищутся.
11. **Агент сам укладывает в бюджет.** Если «Оптимальный» дороже бюджета, агент перебирает соседние даты (±1–3 дня в пределах месяца): на каждую зовёт `search_transport` и `search_hotels`, собирает и проверяет пакеты заново. Дату, которую он выбрал сам, он сдвигает и пишет, на чём сэкономил («дорога −7 714 ₽, отель −16 301 ₽»). Дату, которую назвал пользователь, не трогает — только предлагает. Это цикл «план → инструменты → проверка» поверх графа.
12. **Решение агента — только по явной просьбе.** «Бронируй самое дешёвое» кладёт вариант в корзину, «а можно подешевле?» — снижает потолок цены на 15 % от «Оптимального» и пересобирает. Флаг выбора от LLM принимается только вместе с глаголом действия в тексте.

---

## 1. Компонентная схема

```mermaid
flowchart LR
    USER["Путешественник / жюри<br/>(браузер)"]

    subgraph WEB["web · nginx :8080"]
        UI["Интерфейс планировщика<br/>чат, карточки-вопросы, план, сравнение, корзина"]
    end

    subgraph BE["backend · FastAPI :8000"]
        API["API сессий поездки<br/>/api/*, /health"]
        STATE["Хранитель сессий<br/>бриф, история, пакеты"]
        CART["Корзина и имитация оплаты<br/>заказ, действия после покупки"]
        MOCKA["Мок-агент<br/>заготовленные ответы по контракту"]
    end

    subgraph AG["agent · LangGraph + FastAPI :8001"]
        ROUTER["Маршрутизатор хода<br/>какой узел запускать"]
        PARSE["Разбор запроса<br/>текст → бриф / патч брифа"]
        CLARIFY["Уточнитель<br/>карточки-вопросы с вариантами"]
        DEST["Подбор направлений<br/>море+воздух, бюджет, дорога, визы"]
        RANK["Сборщик пакетов<br/>состыковки + скоринг + 3 варианта"]
        EXPL["Объяснитель<br/>почему / чем пожертвовали / риски"]
        LLMG["LLM-шлюз<br/>очередь 1 запрос, ретраи 429, режим none"]
    end

    subgraph MCP["travel-mcp · FastMCP :8002/mcp"]
        T_DEST["search_destinations"]
        T_CLIM["get_climate"]
        T_SUP["search_transport / search_hotels /<br/>search_transfers"]
        T_VISA["get_visa_rule"]
    end

    CLIM[("data/climate.json<br/>нормы воздух/вода/осадки<br/>по месяцам")]
    SEED[("data/seed/*.json<br/>направления, города вылета,<br/>визы, параметры генерации")]
    DB[("SQLite backend<br/>сессии, корзины, заказы")]
    GIGA(["GigaChat API"])
    OM(["Open-Meteo<br/>Archive + Marine"])
    EVAL["Набор тестовых запросов<br/>и замер метрик"]

    USER -->|"текст, клики по карточкам, выбрать, оплатить"| UI
    UI -->|"REST: messages, actions, cart, checkout"| API
    API -->|"новые сообщения, состояние, трасса шагов"| UI
    API <-->|"чтение/запись сессии"| STATE
    STATE --> DB
    API -->|"событие хода + состояние поездки"| ROUTER
    ROUTER -->|"сообщения с блоками, новое состояние, трасса"| API
    API -.->|"если агент недоступен или AGENT_MODE=mock"| MOCKA
    API -->|"в корзину, оформить"| CART
    CART -->|"пакет → повторная проверка состыковок"| RANK
    CART --> DB

    ROUTER --> PARSE
    ROUTER --> CLARIFY
    ROUTER --> DEST
    ROUTER --> RANK
    RANK --> EXPL
    PARSE -->|"сообщение + пример брифа"| LLMG
    EXPL -->|"факты о пакете → текст"| LLMG
    LLMG -->|"chat completions, OAuth"| GIGA

    DEST -->|"MCP: месяц, тип отдыха, пороги, откуда"| T_DEST
    T_DEST -->|"кандидаты: климат, часы в пути, цена от, виза"| DEST
    RANK -->|"MCP: даты, состав, животные"| T_SUP
    T_SUP -->|"рейсы/ЖД с TZ, тарифы отелей, трансферы"| RANK
    T_DEST --> T_CLIM
    T_DEST --> T_VISA
    T_CLIM --> CLIM
    T_SUP --> SEED
    T_DEST --> SEED

    OM -->|"сборка норм скриптом data/build_climate.py"| CLIM
    EVAL -->|"тестовые запросы через /api"| API
```

**Почему так.**
- Инструменты вынесены в MCP-сервер. Агент на LangGraph видит их как обычные инструменты и не знает, откуда данные. Синтетику можно заменить на реальный API или добавить провайдера, не трогая граф.
- Климат собирается заранее одним скриптом, поэтому подбор направлений мгновенный и работает без сети у жюри.
- Мок-агент живёт в бэкенде: интерфейс разрабатывается и работает, даже если агент упал или ещё не готов.

**Риски.**
- Вызовы идут в обе стороны: backend → agent → travel-mcp. Нужны таймауты на каждом звене, и ошибка инструмента не должна валить ход: агент честно пишет, что поиск не удался.
- GigaChat отвечает около 6–7 с, все запросы стоят в одной очереди. Больше двух вызовов LLM за ход делать нельзя.
- Пороги воды и воздуха спорные: зимой в Египте вода 22–23 °C. Пороги должны быть видны в брифе и правиться, а близкие к порогу направления — показываться с пометкой «прохладнее, чем просили».

---

## 2. Поток данных

```mermaid
flowchart TB
    subgraph S1["1 · Загрузка"]
        G1["Open-Meteo Archive + Marine:<br/>дневные t воздуха, осадки, t воды<br/>за 3 последних года"]
        G2["Seed: 25–30 направлений с координатами,<br/>TZ, тегами; города вылета; визовые правила"]
        G3["Сообщение или клик пользователя"]
    end

    subgraph S2["2 · Очистка и нормализация"]
        N1["Климатические нормы по месяцам:<br/>средн. макс. воздуха, средн. t воды,<br/>дней с осадками > 1 мм"]
        N2["Генерация предложений поставщиков:<br/>цены в RUB, время ISO 8601 с TZ,<br/>единая модель предложения"]
        N3["Бриф поездки: откуда, когда, ночей, кто,<br/>бюджет, тип отдыха, пороги климата,<br/>ограничения, допущения"]
    end

    subgraph S3["3 · Признаки"]
        F1["Жёсткие: месяц, море ≥ порога И воздух ≥ порога,<br/>макс. часов в пути, визы, животные/дети,<br/>бюджет + 15%"]
        F2["Веса: цена, отмена, питание, расположение,<br/>время в пути, погода"]
        F3["Признаки пакета: итог в RUB, часы в пути,<br/>пересадки, гибкость отмены, питание,<br/>до пляжа, детям/животным, виза"]
    end

    subgraph S4["4 · Логика агента (LangGraph)"]
        L0["Не хватает обязательного слота?<br/>→ карточки-вопросы"]
        L1["Фильтр направлений → топ-3 с причинами"]
        L2["Сборка пакетов: туда + трансфер + отель<br/>+ трансфер + обратно"]
        L3["Состыковки: прилёт vs заселение,<br/>выезд vs вылет, буфер на трансфер"]
        L4["Скоринг по весам → дешёвый /<br/>сбалансированный / комфортный"]
    end

    subgraph S5["5 · Выдача"]
        O1["Карточки направлений: вода, воздух,<br/>часы в пути, цена от, виза"]
        O2["Сравнение пакетов: почему,<br/>чем пожертвовали, риски"]
        O3["Корзина → имитация оплаты → заказ"]
        O4["Пересборка: патч брифа →<br/>перезапуск только затронутых узлов → разница"]
    end

    G1 --> N1
    G2 --> N2
    G3 --> N3
    N3 --> L0
    L0 -->|"ответ на карточку"| N3
    N3 --> F1
    N3 --> F2
    N1 --> F1
    N2 --> F3
    F1 --> L1
    F2 --> L1
    L1 --> O1
    O1 -->|"выбор направления"| L2
    F3 --> L2
    L2 --> L3
    L3 -->|"только состыкованные"| L4
    F2 --> L4
    L4 --> O2
    O2 -->|"выбор пакета"| O3
    O2 -->|"поменял условия"| O4
    O4 -->|"патч брифа"| N3
```

**Почему так.**
- Климат и предложения нормализуются до агента. Агент работает с одной моделью «предложение»: цена в рублях, время с часовым поясом.
- Море и воздух — два отдельных жёстких условия. Ровно этого просили: тёплый климат при холодном море пляжным отдыхом не считается.
- Карточки-вопросы стоят в начале логики и возвращают ответ в бриф. Поэтому вопрос задаётся только тогда, когда без ответа нельзя искать.

**Риски.**
- Средние за три года не равны погоде в конкретный день. В карточке пишем «обычно в ноябре», а не «будет».
- Marine API для точек вдали от воды возвращает пустые значения. Координаты пляжных направлений должны лежать у берега, и это проверяется при сборке норм.
- Синтетические предложения легко сделать слишком удобными. В генератор нужно заложить конфликты: ночные прилёты, невозвратные тарифы, дешёвые рейсы с длинной пересадкой.

---

## 3. Главный сценарий демо

```mermaid
sequenceDiagram
    actor U as Путешественник
    participant UI as Интерфейс
    participant BE as Бэкенд
    participant AG as Агент (LangGraph)
    participant LLM as GigaChat
    participant MCP as travel-mcp

    U->>UI: "Хочу к тёплому морю в ноябре, недорого, с ребёнком 5 лет"
    UI->>BE: POST /api/sessions/{id}/messages
    BE->>AG: POST /agent/turn (событие message, состояние)
    AG->>LLM: разбор запроса по примеру брифа
    LLM-->>AG: пляж, ноябрь, 1 ребёнок 5 лет, бюджет низкий
    AG-->>BE: 2 карточки-вопроса (откуда вылет, сколько ночей) + бриф с допущениями
    BE-->>UI: карточки с кнопками
    U->>UI: нажимает "Москва" и "7 ночей"
    UI->>BE: POST /api/sessions/{id}/actions (answer_question)
    BE->>AG: POST /agent/turn (событие action)
    AG->>MCP: search_destinations(ноябрь, пляж, вода от 24, воздух от 25)
    MCP-->>AG: кандидаты с климатом, часами в пути, ценой, визой
    AG->>LLM: короткие причины для топ-3
    AG-->>BE: 3 направления
    BE-->>UI: карточки направлений
    U->>UI: выбирает направление
    UI->>BE: POST /actions (select_destination)
    BE->>AG: POST /agent/turn
    AG->>MCP: search_transport, search_hotels, search_transfers
    MCP-->>AG: предложения
    AG->>AG: сборка пакетов, состыковки, скоринг
    AG->>LLM: объяснение трёх пакетов
    AG-->>BE: 3 пакета с плюсами, компромиссами, рисками
    BE-->>UI: сравнение
    U->>UI: "А если на два дня позже?"
    UI->>BE: POST /messages
    BE->>AG: POST /agent/turn
    AG->>AG: патч брифа (даты +2), направление сохраняется
    AG->>MCP: повторный поиск только транспорта и отелей
    AG-->>BE: новые пакеты + блок plan_diff
    BE-->>UI: что изменилось
    U->>UI: "В корзину", "Оплатить"
    UI->>BE: POST /cart, POST /checkout
    BE->>AG: POST /agent/validate
    AG-->>BE: состыковки в порядке
    BE-->>UI: заказ оформлен (имитация)
```

**Почему так.**
- Сценарий закрывает все шесть основных задач кейса на одном видео.
- Уточнение — это две карточки с кнопками вместо анкеты.
- Пересборка перезапускает только поиск.
- Клик и текст сходятся в один `/agent/turn`, поэтому логика одна.

**Риски.**
- В сценарии четыре–пять вызовов GigaChat по 6–7 с, поэтому в интерфейсе нужен индикатор шагов.
- Жюри может написать всё одним сообщением или перескочить шаг («бронируй самое дешёвое»). Маршрутизатор должен уметь пропускать узлы.

---

## 4. Схема сущностей

```mermaid
erDiagram
    SESSION ||--o{ MESSAGE : "содержит"
    SESSION ||--|| TRIP_BRIEF : "текущий бриф"
    SESSION ||--o{ QUESTION_CARD : "заданные вопросы"
    SESSION ||--o{ AGENT_STEP : "трасса"
    SESSION ||--o{ BUNDLE : "предложенные пакеты"
    SESSION ||--o| CART : "корзина"
    CART ||--o| ORDER : "оформлена в"
    ORDER ||--o{ POST_PURCHASE_REQUEST : "после покупки"

    DESTINATION ||--|{ CLIMATE_NORM : "по месяцам"
    DESTINATION }o--|| VISA_RULE : "страна"
    DESTINATION ||--o{ HOTEL : "в городе"
    HOTEL ||--o{ ROOM_RATE : "тарифы"
    ORIGIN_CITY ||--o{ TRANSPORT_SEGMENT : "вылет"
    DESTINATION ||--o{ TRANSPORT_SEGMENT : "прибытие"
    DESTINATION ||--o{ TRANSFER : "от аэропорта/вокзала"

    BUNDLE ||--o{ BUNDLE_ITEM : "состоит из"
    BUNDLE_ITEM }o--o| ROOM_RATE : "отель"
    BUNDLE_ITEM }o--o| TRANSPORT_SEGMENT : "дорога"
    BUNDLE_ITEM }o--o| TRANSFER : "трансфер"

    SESSION {
        string id PK
        string stage "brief, destinations, options, cart, ordered"
        string llm_mode "gigachat, openai, none"
        datetime created_at
    }
    MESSAGE {
        string id PK
        string session_id FK
        string role "user, agent"
        text text
        json blocks "карточки, сравнение, diff"
    }
    TRIP_BRIEF {
        string session_id PK
        string origin_city
        int month
        date date_from
        int nights
        int adults
        json children_ages
        bool pets
        int budget_rub
        string trip_type "beach, city, mountains, any"
        float min_sea_c
        float min_air_c
        json constraints "макс. часов в пути, пересадки, без визы"
        json weights "цена, отмена, питание, ..."
        json assumptions "что принято по умолчанию"
        string destination_id FK
    }
    QUESTION_CARD {
        string question_id PK
        string session_id FK
        string slot "origin_city, nights, ..."
        bool required
        json options
        json answer
    }
    AGENT_STEP {
        string id PK
        string session_id FK
        string node "parse, clarify, destinations, ..."
        string tool "MCP-инструмент или llm"
        string status "ok, error, skipped"
        int duration_ms
    }
    ORIGIN_CITY {
        string id PK
        string name
        string iata
        string tz
        float lat
        float lon
    }
    DESTINATION {
        string id PK
        string city
        string country
        string iata
        string tz "Europe/Istanbul"
        float lat
        float lon
        json tags "beach, family, city, ..."
        int price_level "1..3"
    }
    CLIMATE_NORM {
        string destination_id FK
        int month
        float air_max_c
        float sea_c "null если не у моря"
        float rainy_days
        string source "open-meteo 2023-2025"
    }
    VISA_RULE {
        string country PK
        string regime "free, on_arrival, evisa, visa"
        int max_days
        string note
    }
    HOTEL {
        string id PK
        string destination_id FK
        string name
        int stars
        float rating
        int to_beach_m
        bool kids_friendly
        bool pets_allowed
        bool adults_only
        string checkin_time
        string checkout_time
    }
    ROOM_RATE {
        string id PK
        string hotel_id FK
        string meal "RO, BB, HB, AI"
        string cancellation "free, non_refundable"
        int price_per_night_rub
        int capacity
    }
    TRANSPORT_SEGMENT {
        string id PK
        string kind "flight, train"
        string origin_id FK
        string destination_id FK
        datetime depart_at "с TZ"
        datetime arrive_at "с TZ"
        int stops
        int price_rub
    }
    TRANSFER {
        string id PK
        string destination_id FK
        string kind "taxi, shuttle"
        int duration_min
        int price_rub
    }
    BUNDLE {
        string id PK
        string session_id FK
        string label "cheapest, balanced, comfort"
        int total_rub
        float score
        json explanation "почему, компромиссы, риски"
        json checks "результаты проверки состыковок"
    }
    BUNDLE_ITEM {
        string id PK
        string bundle_id FK
        string kind "outbound, transfer_in, hotel, transfer_out, return"
        string ref_id
        int price_rub
    }
    CART {
        string id PK
        string session_id FK
        string bundle_id FK
        int total_rub
    }
    ORDER {
        string id PK
        string cart_id FK
        string status "paid_mock, change_requested, cancelled"
        datetime created_at
    }
    POST_PURCHASE_REQUEST {
        string id PK
        string order_id FK
        string kind "early_checkin, change_dates, add_transfer"
        string status "pending, confirmed, rejected"
    }
```

**Почему так.**
- Каталог и климат — это файлы MCP-сервера, только для чтения. Сессии, корзины и заказы — SQLite бэкенда. У каждой части один хозяин.
- Бриф — одна запись на сессию. Пересборка — это патч брифа, а не новая запись.
- Пороги воды и воздуха лежат прямо в брифе: пользователь видит, по какому правилу отсеяли направления, и может его поменять.
- Атрибуты отеля `adults_only`, `pets_allowed` и `kids_friendly` нужны для истории «рекомендовать отель тем, кому он подходит».

**Риски.**
- Демо-цены и синтетические предложения генерируются на лету с фиксированным зерном. Повторный поиск с теми же параметрами должен давать те же id, иначе корзина «теряет» отель. Зерно считаем от параметров запроса.
- Время транспорта хранится со смещением TZ. Сравнение «наивного» времени молча ломает проверку состыковок, поэтому нужны тесты на ночной прилёт.
- Корзина привязана к одному пакету. Собирать поездку из частей разных пакетов по этой схеме нельзя.

---

## 5. Компоненты по владельцам

Сейчас всё делает один человек, по этапам: общая настройка → бэкенд и интерфейс → агент. Дорожки оставлены, чтобы второй участник мог подключиться и сразу понять, что его.

```mermaid
flowchart LR
    USER["Путешественник / жюри"]

    subgraph WEB["web · nginx :8080"]
        UI["Интерфейс планировщика"]
    end

    subgraph BE["backend · FastAPI"]
        API["API сессий поездки"]
        STATE["Хранитель сессий"]
        CART["Корзина и имитация оплаты"]
        MOCKA["Мок-агент"]
    end

    subgraph AG["agent · LangGraph"]
        ROUTER["Маршрутизатор хода"]
        PARSE["Разбор запроса"]
        CLARIFY["Уточнитель"]
        DEST["Подбор направлений"]
        RANK["Сборщик пакетов"]
        EXPL["Объяснитель"]
        LLMG["LLM-шлюз"]
    end

    subgraph MCP["travel-mcp · FastMCP"]
        T_DEST["search_destinations"]
        T_CLIM["get_climate"]
        T_SUP["search_transport / hotels / transfers"]
        T_VISA["get_visa_rule"]
    end

    CLIM[("climate.json")]
    SEED[("seed/*.json")]
    DB[("SQLite backend")]
    EVAL["Тестовые запросы и метрики"]
    CONTRACT["Контракты: openapi.yaml,<br/>agent.yaml, MCP_TOOLS.md"]
    GIGA(["GigaChat API"])
    OM(["Open-Meteo"])

    USER -->|"сообщения, клики"| UI
    UI -->|"REST /api"| API
    API <--> STATE
    STATE --> DB
    API -->|"событие + состояние"| ROUTER
    ROUTER -->|"сообщения, состояние, трасса"| API
    API -.-> MOCKA
    API --> CART
    CART --> DB
    CART -->|"проверка состыковок"| RANK
    ROUTER --> PARSE
    ROUTER --> CLARIFY
    ROUTER --> DEST
    ROUTER --> RANK
    RANK --> EXPL
    PARSE --> LLMG
    EXPL --> LLMG
    LLMG --> GIGA
    DEST -->|"MCP"| T_DEST
    RANK -->|"MCP"| T_SUP
    T_DEST --> T_CLIM
    T_DEST --> T_VISA
    T_CLIM --> CLIM
    T_SUP --> SEED
    OM -->|"build_climate.py"| CLIM
    EVAL --> API
    CONTRACT -.-> API
    CONTRACT -.-> ROUTER
    CONTRACT -.-> T_DEST

    classDef trackA fill:#dbeafe,stroke:#1d4ed8,color:#0b1f4d
    classDef trackB fill:#dcfce7,stroke:#15803d,color:#0b3d1c
    classDef shared fill:#fef3c7,stroke:#b45309,color:#4a2a05
    classDef external fill:#f3f4f6,stroke:#6b7280,color:#1f2937,stroke-dasharray: 4 3

    class ROUTER,PARSE,CLARIFY,DEST,RANK,EXPL,LLMG,CLIM,EVAL trackA
    class UI,API,STATE,CART,MOCKA,DB,T_DEST,T_CLIM,T_SUP,T_VISA,SEED trackB
    class CONTRACT shared
    class USER,GIGA,OM external
```

Легенда: синий — **дорожка А** (агент, климат, метрики), зелёный — **дорожка Б** (бэкенд, интерфейс, MCP-сервер, Docker), жёлтый — контракты (меняются только по согласованию), серый — внешнее.

**Почему так.**
- MCP-сервер у дорожки Б: это поставщик данных, такой же, как бэкенд.
- Климатические нормы у А: от них напрямую зависит главный фильтр агента, и А решает, какие пороги и направления нужны.
- Контракты общие. Их меняют только с согласия обоих.

**Риски.**
- Пока человек один, этапы идут последовательно. Если бэкенд с интерфейсом затянутся, на агента останется меньше двух дней. Фриз на этапы закреплён в `TASKS.md`.
- У дорожки Б больше поверхности: интерфейс, MCP-сервер, Docker. Если подключится второй человек, ему лучше отдать интерфейс.

---

## Как подключаем GigaChat

- `langchain-gigachat` поверх SDK `gigachat`, scope `GIGACHAT_API_PERS`. OAuth-токен SDK обновляет сам.
- Переменные в `.env`:
  - `LLM_PROVIDER=gigachat`
  - `GIGACHAT_CREDENTIALS` — ключ, не коммитим
  - `GIGACHAT_SCOPE`
  - `GIGACHAT_MODEL`
  - `GIGACHAT_CA_BUNDLE`
- Корневой сертификат Russian Trusted Root CA публичный и лежит в `ml/certs/`. Без него все хосты Сбера отвечают `CERTIFICATE_VERIFY_FAILED`.
- Одна очередь на все вызовы: личный ключ держит один запрос за раз. На 429 ответ приходит без Retry-After, поэтому пауза и повтор, максимум 3 раза. Дальше — режим `none` только для этого хода.
- Структурированный ответ просим по примеру готового объекта, а не по JSON Schema (на голую схему GigaChat возвращает саму схему). Ответ проверяем Pydantic, при ошибке один раз переспрашиваем.
- Потом можно перейти на OpenAI-совместимый провайдер: `LLM_PROVIDER=openai` + `OPENAI_BASE_URL` / `OPENAI_API_KEY` / `OPENAI_MODEL`.

---

## Встраивание в продукт

Решение собрано из независимых блоков, и каждый можно взять отдельно.

| Блок | Контракт | Что меняется при встраивании в Островок |
|---|---|---|
| Агент (`ml/agent`) | `POST /agent/turn`, без состояния: вход — событие и состояние поездки, выход — сообщения и новое состояние ([api/agent.yaml](../api/agent.yaml)) | Ничего. Состояние хранит вызывающая сторона: наш бэкенд или их сервис сессий |
| Агент как MCP-инструмент | `plan_trip(message, state)` и `select(state, …)` на `/mcp` ([docs/MCP_TOOLS.md](MCP_TOOLS.md#агент-как-mcp-сервер)) | Ничего: их ассистент или чужой агент подключает планировщик одним MCP-сервером, без нашей витрины и бэкенда |
| LLM | `LLM_PROVIDER=gigachat` или `openai` (любое OpenAI-совместимое API), `none` — правила | Меняется переменными окружения; `LLM_CONCURRENCY` — сколько вызовов параллельно |
| Поставщики данных (`travel-mcp`) | MCP-инструменты ([docs/MCP_TOOLS.md](MCP_TOOLS.md)): `search_hotels`, `search_destinations`, `get_climate`… | В `providers.py` реализуется `PartnerApiProvider.search()` поверх их инвентаря и включается `HOTELS_SOURCE=partner`. Формат отеля тот же, поэтому агент, проверки и витрина не меняются |
| Блоки ответа | `question_card`, `destination_cards`, `bundle_comparison`, `plan_diff`, `notice` ([api/openapi.yaml](../api/openapi.yaml)) | Их витрина рисует те же блоки своими компонентами. Наша витрина — один из клиентов |
| Бэкенд (`backend`) | Сессии, корзина, имитация оплаты | Заменяется их корзиной и оплатой. Агенту нужен только `/agent/turn` |

**Новая локация.** Пишем запись в `data/seed/locations.json` с границами и, если нужно, районами с характером. Затем `python data/build_hotels.py <ID>` собирает отели из OSM с расстояниями до моря и подъёмников, а `python data/build_climate.py` — климат. Код агента не меняется.

**Что настоящее, а что демо.**
- Настоящее: климат (Open-Meteo), отели и их расположение (OpenStreetMap), визовые правила (справочно).
- Демо: цены, наличие, питание и тарифы отелей; перелёты, поезда и трансферы.

Каждый отель несёт `source` и `demo_fields`, так что интерфейс и агент не выдают демо за факт.
