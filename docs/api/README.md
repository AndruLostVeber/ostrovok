# API: REST, SSE, MCP

[← Документация](../README.md) · [Архитектура](../../architect/README.md#4-путь-одного-сообщения)

Все внешние входы обслуживает Gateway за nginx (`web:8080`). Внутри — gRPC, контракты в [api/proto](../../api/proto).

| Маршрут | Назначение |
|---|---|
| `GET /health` | `{"status":"ok"}` |
| `POST /api/sessions` | новая поездка (принимает `Idempotency-Key`) |
| `POST /api/sessions/{id}/messages` | ход агента; `Idempotency-Key` обязателен |
| `GET /api/sessions/{id}/state?version=N` | исторический снимок TripState |
| `GET /api/sessions/{id}/stream` | SSE: step / final, `Last-Event-ID`, хранение 24 ч |
| `GET /api/sessions` | поездки пользователя |
| `POST /api/sessions/share` | ссылка на копию корзины |
| корзина, checkout, заказ | только по явному действию пользователя, с `Idempotency-Key` |
| `POST /api/auth/register`, `POST /api/auth/login` | аккаунт: перенос анонимных поездок и профиля |
| `GET /api/me`, `DELETE /api/me` | что агент помнит; «Забыть меня» |
| `/mcp` | внешний MCP: `plan_trip`, `select` по `session_id`, state хранится у нас |

Правила: повтор с тем же ключом возвращает тот же status/body; перекрывающийся ход сессии — 429; конфликт версии — 409 с актуальным state.

Инструменты каталога (parsing) — [MCP_TOOLS.md](../MCP_TOOLS.md). Схема состояния — [trip_state.schema.json](../../api/schemas/trip_state.schema.json).
