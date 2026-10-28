# MCP-сервер `travel-mcp`: инструменты

FastMCP, транспорт streamable HTTP: `http://travel-mcp:8002/mcp` внутри docker-сети. Проверка живости — `GET /health`.
Это контракт между агентом и поставщиком данных. Новые необязательные поля добавлять можно, переименовывать и удалять — только по согласованию.

## Общие правила

- Цены в рублях, целые, **за всех путешественников** и весь срок, если не сказано иное.
- Время — ISO 8601 **со смещением часового пояса места** (`2026-11-14T09:40:00+03:00`).
- Направления и города вылета задаются кодами IATA: `MOW`, `AYT`, `HRG`.
- Генерация детерминирована: одинаковые аргументы дают одинаковые id и цены.
- Погода — средние за 2023–2025 по Open-Meteo. Отели — OpenStreetMap, их цены и наличие — демо. Рейсы и трансферы — синтетика. Происхождение видно в полях `source` и `demo_fields`.

## Инструменты

### `list_origins()`
Города вылета, которые знает каталог: 52 российских города с действующим международным аэропортом.
```json
[{"id": "MOW", "name": "Москва", "tz": "Europe/Moscow"}]
```

### `search_destinations(month, origin_id, trip_type="any", min_sea_c=null, min_air_c=null, max_travel_hours=null, visa_free_only=false, nights=7, adults=2, children=0, limit=10)`
`nights`, `adults`, `children`, `pets` и `date_out` нужны для ориентира цены `est_total_rub`: это реальный минимум на эти даты — самый дешёвый рейс туда (из тех, что не прибывают на день позже заезда) и обратно, самый дешёвый тариф подходящего отеля и трансферы. Без `date_out` берётся вторая суббота месяца. Если на даты нет отелей или рейсов — грубая оценка по справочнику.
Направления, которые проходят жёсткие фильтры по климату выбранного месяца, дороге и визам. Отсеянные возвращаются отдельно с причиной: агент объясняет, почему чего-то нет.
Для `trip_type="beach"` пороги по умолчанию: `min_sea_c=24`, `min_air_c=25`. Направление проходит, только если тёплые **и вода, и воздух**.
`origin_id=null` — «только отель»: дорога не нужна, `travel` = `null`, `est_total_rub` — только проживание, лимит дороги не применяется. Направления ближе 200 км от города вылета не возвращаются (из Сочи на Красную Поляну не летают). `aliases` — латинские и разговорные названия («sochi», «адлер», «эмират»): агент сверяет с ними то, что назвал пользователь.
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

**Откуда рейс.** Если на маршрут и дату собраны настоящие цены (`data/flights/`, собирает `data/build_flights.py` из Travelpayouts), отдаются они: у сегмента `source: "aviasales"`, `carrier` — код авиакомпании, `found_at` — когда цена найдена. Признака багажа в кэше Travelpayouts нет, поэтому `baggage: false` и оно указано в `demo_fields`. Где данных нет — генератор, как и раньше, без поля `source`. Поезда синтетические всегда. Режим переключается переменной `FLIGHTS_SOURCE`: `auto` (по умолчанию) | `synthetic` | `aviasales`.

### Что генератор делает специально (для проверки агента)
- Ночной дешёвый рейс без багажа, дневной и вечерний — дороже.
- Около 15 % отелей заняты на конкретные даты: при сдвиге дат выдача меняется.
- Каждый тариф есть в двух вариантах: с бесплатной отменой и невозвратный (на 13 % дешевле).
- С двумя и более детьми или если гостей больше трёх — семейный номер (дороже на 15 %).
- Отели `adults_only` не выдаются, если едут дети; без `pets_allowed` — если едет питомец.

### `search_hotels(destination_id, check_in, nights, adults, children_ages=[], pets=false)`
Отели с тарифами. Отели, которые не подходят по составу (`adults_only` при детях, животные без `pets_allowed`), не возвращаются.

Отели отдаёт первый поставщик, который покрывает направление (`mcp/travel_mcp/providers.py`, переменная `HOTELS_SOURCE`).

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

## Агент как MCP-сервер

Сам агент тоже отдаёт инструменты по MCP — чтобы чужая система или чужой агент вызывали планировщик целиком, а не собирали его из `search_*`. Адрес: `http://localhost:8080/mcp` (витрина проксирует на `agent:8001/mcp`). Сервер без состояния: состояние поездки приходит в ответе, вызывающий передаёт его в следующий вызов. Оплаты нет — заказ оформляет система-хозяин.

### `plan_trip(message, state=null)`
Один ход: слова путешественника → вопросы, направления или три проверенных варианта.
```json
{
  "reply": "Сочи: подобрал три отеля на ваши даты, дорогу вы берёте на себя. …",
  "stage": "options",
  "notices": [],
  "bundles": [
    {"bundle_id": "b_AER_2027-08-10_balanced", "label": "balanced", "total_rub": 52550, "hotel": "Black Sea 2★",
     "district": "Хоста и Мацеста", "to_beach_m": 96, "meal": "BB", "check_in": "2027-08-10T14:00:00+03:00",
     "check_out": "2027-08-17T12:00:00+03:00", "with_transport": false,
     "why": ["…"], "tradeoffs": ["…"], "risks": []}
  ],
  "state": {"stage": "options", "brief": {"…": "…"}, "bundles": ["…"]}
}
```
Вместо `bundles` бывают `questions` (`question_id`, `question`, `options`) — ответ можно прислать следующим `plan_trip` своими словами — или `destinations` (`destination_id`, `city`, `country`, `price_from_rub`, `why`, `warnings`).

### `select(state, destination_id=null, bundle_id=null)`
Выбрать направление — агент соберёт три варианта; или вариант — он попадёт в корзину (`stage: "cart"`).
