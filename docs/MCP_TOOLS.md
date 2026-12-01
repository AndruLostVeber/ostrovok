# Внешний MCP Gateway

Единый внешний endpoint `/mcp` проходит через web → Gateway. Состояние поездки хранится на сервере.

- `plan_trip(message, idempotency_key, session_id?)`: новое сообщение; без session_id новая сессия. Возвращает session_id, version, reply, stage, карточки и state для просмотра.
- `select(session_id, idempotency_key, destination_id?, bundle_id?, version?)`: выбрать один объект из последнего ответа.

Клиент не передаёт state. Инструменты меняют сессию и не помечены read-only. Оплата доступна только REST Gateway по явному действию.

Внутренние инструменты parsing обслуживаются gRPC из `api/proto/parsing.proto`.
MCP parsing на 8002 доступен только через профиль dev для диагностики. Вызовы поиска сохраняют прежние параметры.
`SearchDestinations` принимает имеющиеся `visas` в Query и JSON: schengen/us/uk;
подходящая имеющаяся виза даёт regime=held. `SearchTransport` возвращает flight/train;
`transport_mode=any|flight|train` хранится в брифе и фильтрует/ранжирует пакеты в Agent.
Все результаты прочитаны из parsing.offer; `sources_used` содержит source/live/stale/fetched_at/attempts,
а Result.fetched_at — минимальное время использованных записей. Live не означает гарантию наличия.
SourceStats возвращает семидневный рейтинг, число измерений и breaker; accuracy без подтверждения цены — unknown=0.5.

## Форматы инструментов каталога


FastMCP, транспорт streamable HTTP: `http://parsing-mcp:8002/mcp` внутри docker-сети. Проверка живости — `GET /health`.
Контракт agent → parsing — gRPC, `api/proto/parsing.proto`. Этот MCP — диагностический интерфейс
того же каталога в профиле dev. Изменения контракта проходят через координатора.

## Общие правила

- Цены в рублях, целые, **за всех путешественников** и весь срок, если не сказано иное.
- Время — ISO 8601 **со смещением часового пояса места** (`2026-11-14T09:40:00+03:00`).
- Направления и города вылета задаются кодами IATA: `MOW`, `AYT`, `HRG`.
- Генерация детерминирована: одинаковые аргументы дают одинаковые id и цены.
- Погода — средние за 2023–2025 по Open-Meteo. Отели — OpenStreetMap с демо-ценами. Скрапинг Островка выключен по условиям кейса. Рейсы — синтетика либо подготовленный кэш Travelpayouts; трансферы синтетические. Происхождение видно в полях `source` и `demo_fields`.

## Инструменты

### `list_origins()`
Города вылета, которые знает каталог: 52 российских города с действующим международным аэропортом.
```json
[{"id": "MOW", "name": "Москва", "tz": "Europe/Moscow"}]
```

### `search_destinations(month, origin_id, trip_type="any", min_sea_c=null, min_air_c=null, max_travel_hours=null, visa_free_only=false, nights=7, adults=2, children=0, pets=false, date_out=null, limit=10, visas=[])`
`nights`, `adults`, `children`, `pets` и `date_out` нужны для ориентира цены `est_total_rub`: это реальный минимум на эти даты — самый дешёвый рейс туда (из тех, что не прибывают на день позже заезда) и обратно, самый дешёвый тариф подходящего отеля и трансферы. Без `date_out` берётся вторая суббота месяца. Если на даты нет отелей или рейсов — грубая оценка по справочнику.
Направления, которые проходят жёсткие фильтры по климату выбранного месяца, дороге и визам. Отсеянные возвращаются отдельно с причиной: агент объясняет, почему чего-то нет.
Для `trip_type="beach"` пороги по умолчанию: `min_sea_c=24`, `min_air_c=25`. Направление проходит, только если тёплые **и вода, и воздух**.
`origin_id=null` — «только отель»: дорога не нужна, `travel` = `null`, `est_total_rub` — только проживание, лимит дороги не применяется. Направления ближе 200 км от города вылета не возвращаются (из Сочи на Красную Поляну не летают). `regions` — как место называют в целом («Татарстан», «Красное море», «Кубань», «Юго-Восточная Азия»), `aliases` — курорты рядом, латинские и разговорные названия («sochi», «адлер», «эмираты», «роза хутор»). Агент сверяет с ними то, что назвал пользователь, с поправкой на падеж: «в Татарстан» — это Казань, «на Красное море» — Хургада и Шарм-эль-Шейх.
```json
{
  "items": [
    {
      "destination_id": "HRG", "city": "Хургада", "country": "Египет", "tags": ["beach", "family"], "aliases": ["hurghada"],
      "climate": {"month": 11, "air_max_c": 28.4, "sea_c": 26.1, "rainy_days": 0.0, "source": "open-meteo 2023-2025"},
      "travel": {"mode": "flight", "hours": 5.2, "stops": 0},
      "visa": {"regime": "on_arrival", "max_days": 30, "note": "Виза по прилёту"},
      "price_level": 1,
      "est_total_rub": 142000
    }
  ],
  "rejected": [
    {"destination_id": "AER", "city": "Сочи", "country": "Россия", "reason": "вода 17.0 °C — ниже 24.0 °C"}
  ]
}
```

### `get_climate(destination_id, month)`
```json
{"month": 11, "air_max_c": 24.8, "sea_c": 23.6, "rainy_days": 3.1, "source": "open-meteo 2023-2025"}
```

### `search_transport(origin_id, destination_id, date_out, nights, adults, children=0)`
Варианты туда и обратно. `kind` — `flight` или `train`; поезд есть только там, где он реально ходит.
```json
{
  "outbound": [
    {"id": "fl_MOW_HRG_20261114_0", "kind": "flight", "carrier": "Синтетик Эйр", "depart_at": "2026-11-14T05:10:00+03:00",
     "arrive_at": "2026-11-14T09:20:00+02:00", "duration_min": 310, "stops": 0, "price_rub": 61200, "baggage": true,
     "via": null, "layover_min": 0}
  ],
  "return": []
}
```
У рейсов с пересадкой `via` — код города пересадки, `layover_min` — ожидание. Самый дешёвый рейс с пересадкой ждёт дольше всех.

**Откуда рейс.** Если на маршрут и дату собраны настоящие цены (`data/flights/`, собирает `data/build_flights.py` из Travelpayouts), отдаются они: у сегмента `source: "aviasales"`, `carrier` — код авиакомпании, `found_at` — когда цена найдена. Признака багажа в кэше Travelpayouts нет, поэтому `baggage: false` и оно указано в `demo_fields`. Где данных нет — генератор, как и раньше, без поля `source`. Где рейсов из кэша нет, но календарь Aviasales знает минимальную цену на дату, у сегментов `source: "aviasales_calendar"`: самый дешёвый стоит ровно эту цену, остальные — оценка, пояснение в `price_note`; время и перевозчик — ориентир (`demo_fields`). У каждого рейса есть `booking_url` — ссылка на поиск Aviasales. Календарь по умолчанию выключен (`FLIGHTS_LIVE=off`), т.к. разрешение на этот endpoint не подтверждено. Поезда синтетические всегда. Режим переключается переменной `FLIGHTS_SOURCE`: `auto` (по умолчанию) | `synthetic` | `aviasales`.

### Что генератор делает специально (для проверки агента)
- Ночной дешёвый рейс без багажа, дневной и вечерний — дороже.
- Около 15 % отелей заняты на конкретные даты: при сдвиге дат выдача меняется.
- Каждый тариф есть в двух вариантах: с бесплатной отменой и невозвратный (на 13 % дешевле).
- С двумя и более детьми или если гостей больше трёх — семейный номер (дороже на 15 %).
- Отели `adults_only` не выдаются, если едут дети; без `pets_allowed` — если едет питомец.

### `search_hotels(destination_id, check_in, nights, adults, children_ages=[], pets=false)`
Отели с тарифами. Отели, которые не подходят по составу (`adults_only` при детях, животные без `pets_allowed`), не возвращаются.

Источники планируются реестром/рейтингом (`services/parsing/travel_mcp/sources.py`): первые SOURCES_TOP_N
доступных primary и обязательный запасной в конце. `HOTELS_SOURCE` ограничивает доступные источники.
Предложения всегда читаются из БД; при сетевом сбое могут быть возвращены старые с явным stale/fetched_at.

**Островок выключен.** `HOTELS_LIVE=off` в Python и compose; сайт не скрапится. Сохранённый парсер проверяется только на подменённой сети. Для разрешённого инвентаря предназначен `PartnerApiProvider`.

**`osm`, по умолчанию.** Настоящие отели из OpenStreetMap, файлы `data/hotels/<ID>.json` собирает `data/build_hotels.py`.
- Из OSM берутся `name`, `kind`, `stars` (0 — если не отмечены), `address`, `website`, `lat`/`lon` и `osm_url` — ссылка на объект на карте.
- По геометрии OSM посчитаны `to_beach_m` (до моря или пляжа) и `to_lift_m` (до подъёмника, в горах).
- В подробной локации (Большой Сочи) есть `district`, `district_note` и `district_tags`: характер района, который агент сопоставляет с пожеланиями.
- `rating` = `null`: оценок гостей в открытых данных нет.
- Цены, наличие, питание и тарифы — демо, их список в `demo_fields`. Цена считается от средней ночи направления с учётом типа жилья, звёзд, близости к морю и сезона.
- `source` = `"osm"`.

**`synthetic`.** Генератор, описанный выше. На него переходим, если по направлению нет собранных данных. Тесты агента тоже работают на нём.

**`partner`.** Место под инвентарь Островка (`PartnerApiProvider`): формат тот же. Без доступа поставщик пропускается.

Пример ответа генератора:
```json
[
  {
    "hotel_id": "h_HRG_03", "name": "Coral Garden Resort", "stars": 4, "rating": 8.6, "to_beach_m": 150,
    "kids_friendly": true, "pets_allowed": false, "adults_only": false,
    "checkin_time": "14:00", "checkout_time": "12:00",
    "rates": [
      {"rate_id": "r_HRG_03_AI_flex", "room": "Семейный номер", "meal": "AI", "cancellation": "free",
       "free_cancel_until": "2026-11-11T23:59:00+02:00", "total_rub": 98000}
    ]
  }
]
```

### `search_transfers(destination_id)`
```json
[{"transfer_id": "tr_HRG_taxi", "kind": "taxi", "duration_min": 25, "price_rub": 2400}]
```

### `get_visa_rule(country)`
```json
{"regime": "on_arrival", "max_days": 30, "note": "Виза по прилёту, справочно — проверить перед поездкой"}
```

---
