# Данные и источники

[← Документация](../README.md) · [Архитектура](../../architect/README.md#3-данные-и-владение)

| Источник | Статус |
|---|---|
| OpenStreetMap / Overpass | настоящие отели: названия, адреса, координаты; цены и наличие — демо, помечены `demo_fields` |
| Open-Meteo | климатические нормы 2023–2025, собраны заранее в `data/` |
| seed / synthetic | перелёты по умолчанию, поезда и трансферы — детерминированная синтетика |
| Travelpayouts Data API | документированный кэш цен, `TRAVELPAYOUTS_LIVE=on` + `AVIASALES_TOKEN` |
| PartnerApiProvider | заготовка под партнёрский API Островка |
| Скрапинг Островка, календарь Aviasales | удалены из кода |

**Путь данных:** parsing работает «сначала в БД»: fetch → `parsing.offer` → чтение; каждое предложение с источником и временем получения.

**Хранилища:** PostgreSQL 16 + pgvector (схемы `gateway`, `parsing`, `memory`), Redis 7 для производных данных.
Миграции — goose, [migrations/README.md](../../migrations/README.md). Подробный обзор источников — [SOURCES.md](../reports/SOURCES.md).
