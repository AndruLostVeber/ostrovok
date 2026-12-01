Транспорт — `api/proto/agent.proto`; HTTP-вход агента удалён. Примеры записываются через настоящий gRPC.

# Формат входа и выхода агента

Схема — [`api/agent.yaml`](../../../api/agent.yaml), общие сущности — [`api/openapi.yaml`](../../../api/openapi.yaml). Pydantic-зеркало — [`services/agent/agent/schemas.py`](../agent/schemas.py).

Агент **без состояния**: получает событие и состояние поездки, возвращает шаги и один итог.
Gateway хранит состояние, проверяет итог гвардами и назначает новую версию.
`api/agent.yaml` описывает развёрнутые JSON-примеры для проверки, wire-контракт — proto.

```
Agent.TurnStream(TurnRequest)
вход: session_id, user_id, state_version, state_json, event_json, context_json, schema_version
поток: Step* → Final {state_json, messages_json, trace_json, llm_mode, schema_version}

Agent.Validate(ValidateRequest {state_json, schema_version})
выход: {ok, problems[], checks_json}
```

Блоки сообщений (`blocks[].type`):

| Блок | Когда | Что рисует интерфейс |
|---|---|---|
| `brief_summary` | почти каждый ход | чипсы брифа; пунктирные (`assumed: true`) агент принял по умолчанию |
| `question_card` | не хватает обязательного слота | карточка-вопрос с кнопками, «свой вариант», «пропустить» |
| `destination_cards` | подобраны направления | вода, воздух, дорога, виза, цена, предупреждения |
| `bundle_comparison` | собраны пакеты | 3 пакета: почему, чем пожертвовали, риски, состыковки |
| `plan_diff` | пересборка | что изменилось в ценах |
| `notice` | ошибки, отсеянные варианты | плашка info / warn / error |

## Примеры

`examples/` — настоящие ходы агента по демо-сценарию: старт → запрос → два ответа на карточки → выбор направления → «а если на два дня позже?» → выбор пакета. Каждый файл — `{"request": ..., "response": ...}`.

- `turn_start.json` — приветствие
- `turn_clarify.json` — разбор запроса, две карточки-вопроса
- `turn_answer_origin.json` — ответ на одну карточку, вторая ещё ждёт
- `turn_destinations.json` — три направления и отсеянные с причинами
- `turn_options.json` — три пакета с проверкой состыковок
- `turn_replan.json` — пересборка с `plan_diff`
- `turn_select_bundle.json` — выбор пакета, стадия `cart`
- `validate.json` — проверка состыковок перед оплатой

Перезаписать после правок агента (обычный Compose должен быть запущен):

```bash
make examples
```

Для другого проекта: `make examples COMPOSE_PROJECT_NAME=odin-e2e`. Скрипт также копирует
ходы в `services/gateway/app/mocks/` для явного `AGENT_MODE=mock`. Проверить схемы:

```bash
make contracts
```
