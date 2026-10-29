# Выполнение плана «О!дин запрос»

Основание: пользовательский `PROMPT_ODIN_ZAPROS_v2.md`, приложенная схема в `docs/architecture.drawio`.
Исходная точка: `main`, `bceed1a`. Исходная проверка 28.10.2026: `make test` — **246 passed in 3.63s**.
Пользовательский `odin-zapros-architecture-target.drawio` не изменяется.

## Рубежи

1. Фундамент реализует координатор последовательно: 1.1 сервисы и контракты → 1.2 PostgreSQL → 1.3 версии, guards, outbox.
2. Фаза 2 реализована в шести отдельных подсессиях и ветках; исправления проверены независимым ревью. Подробности — reports/PHASE2.md.
3. В `main` нет `submission`: слияние туда запрещено до S1–S4. Тег нельзя создавать для обхода этого ограничения.
4. Пользователь явно разрешил начать фазу 2 от core/1.3@8debdef до submission и слияния фундамента. Это исключение не разрешает менять main или создавать тег.
5. Треки: llm, parsing, guards, memory, agent, gateway; отдельные `track/*`, worktree и PR. Контракты замораживаются перед запуском треков.
6. Интеграция: llm → parsing → guards → memory → agent → gateway; тесты и сценарий после каждого.

## Этапы и проверка

| Этап | Ветка | Состояние | Приёмка |
|---|---|---|---|
| Исходный прогон | main | Проверено | 246 тестов, сеть источников выключена |
| 1.1 | core/1.1-services | Проверено, [отчёт](reports/1.1-services.md) | 9 healthy, 261 тест, gRPC/схема/TypeScript, браузер и REST/MCP до корзины без ключей |
| 1.2 | core/1.2-postgres | Проверено, [отчёт](reports/1.2-postgres.md) | Миграции, роли, кэш, перенос данных, рестарт |
| 1.3 | core/1.3-gateway | Проверено локально, [отчёт](reports/1.3-gateway.md) | Конкуренция, идемпотентность, история, деградация guards/memory |
| Фаза 2 | track/* | Проверена, [отчёт](reports/PHASE2.md) | PR5–12 CI success на последних SHA, 534 теста, runtime без ключей |
| Фаза 3 | core/3-integration | Реализована и проверена, [отчёт](reports/PHASE3.md) | Последовательная приёмка, gRPC-only, 564 теста, 12 E2E, 14 frontend, примеры и независимое полное ревью; CI в PR ветки |

## Ограничения внешней сдачи

S1 — запуск на другой машине; S3 — видео собственным голосом и публичная ссылка; S4 — тег после проверки сдачи.
`origin` указывает на личный репозиторий, а CASE требует репозиторий организаторов: нужен подтверждённый destination.
Корпуса атак guards не попадают в репозиторий сдачи без ответа организаторов. Пользователь подтвердил отсутствие этих условий; `submission` не создаётся, main не меняется.

## Источники

Парсер Островка (`ostrovok_live`) и календарь `tickets-api.aviasales.ru` (`aviasales_live`) удалены из кода
вместе с таблицами `price_calendar` и `hotel_region` (goose `parsing/00003`) и флагами `HOTELS_LIVE`/`FLIGHTS_LIVE`.
Под инвентарь Островка остаётся `PartnerApiProvider`.
Документированный Travelpayouts Data API подключается отдельно (`TRAVELPAYOUTS_LIVE=on`, токен); его цены — кэш, наличие не гарантируется.

Основания: [Aviasales, п. 2.2/2.4](https://www.aviasales.ru/terms-of-use),
[Travelpayouts Data API](https://support.travelpayouts.com/hc/en-us/articles/203956163-Aviasales-Data-API),
[требования доступа](https://support.travelpayouts.com/hc/en-us/articles/203956083-Requirements-for-Aviasales-data-API-access),
[лимиты](https://support.travelpayouts.com/hc/en-us/articles/205895848-What-are-the-restrictions-on-API-requests).

## Отчёты

Каждый этап получает фактический отчёт: сделанное, файлы, тесты/число зелёных, проверка интерфейса, невыполненные пункты и причины.
Статус «готово» ставится только после проверки условий приёмки. Текущая реализация не является завершением всего плана.

28.10.2026 пользователь явно разрешил публикацию трёх веток в `AndruLostVeber/ostrovok` и создание PR без слияния. Ветки опубликованы, PR созданы как draft:

- [#1 — сервисы и gRPC](https://github.com/AndruLostVeber/ostrovok/pull/1): `core/1.1-services` → `main`.
- [#2 — PostgreSQL](https://github.com/AndruLostVeber/ostrovok/pull/2): `core/1.2-postgres` → `core/1.1-services`.
- [#3 — атомарный Gateway](https://github.com/AndruLostVeber/ostrovok/pull/3): `core/1.3-gateway` → `core/1.2-postgres`.

Ранее автоматическая проверка отклоняла неподтверждённый push; после прямого разрешения пользователя публикация выполнена. `main` не изменён, слияний нет.

Фундамент 1.1–1.3 принят локально после независимых ревью и исправлений. После отдельного ревью трёх PR:
265/274/302 теста по веткам,9healthy, typecheck/contracts, REST/MCP и браузер до корзины;
сбои guards/memory и SSE/restart проверены. [Замечания и исправления PR](reports/PR_REVIEW.md).
Описания stacked PR: [PR_DESCRIPTIONS.md](reports/PR_DESCRIPTIONS.md). Внешняя сдача и слияние фундамента остаются незакрытыми пунктами.

29.10 выполнен [аудит оставшихся пунктов](reports/REMAINING.md): закрыты изоляция сети агента
и очистка HTML/Markdown в общем L1, исправлены настройки/команды и обновлены документы.
Текущий полный набор core/1.3: **306 passed**; 45/45 обычных eval-сценариев без LLM.
Подготовлен отдельный CI-прогон исходного main на Linux/AMD64 с безопасным env;
он не заменяет буквальный S1 окончательного сдаваемого SHA. [Что требуется от участника](SUBMISSION.md).
