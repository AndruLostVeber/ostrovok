Основной транспорт — `api/proto/agent.proto`, примеры записываются через gRPC. HTTP ниже оставлен на время перехода при `TRANSPORT=http`.

# Формат входа и выхода агента

Схема — [`api/agent.yaml`](../../../api/agent.yaml), общие сущности — [`api/openapi.yaml`](../../../api/openapi.yaml). Pydantic-зеркало — [`services/agent/agent/schemas.py`](../agent/schemas.py).

Агент **без состояния**: на каждый ход получает событие и текущее состояние поездки, возвращает новые сообщения, новое состояние и трассу шагов. Хранит всё бэкенд.

```
POST /agent/turn
вход:  { session_id, event: {kind: start|message|action, text?, action?}, state: TripState, history[], profile{} }
выход: { messages: [{text, blocks[]}], state: TripState, trace: [TraceStep], llm_mode }

POST /agent/validate
вход:  { bundle: BundleCard, brief: TripBrief }
выход: { ok, checks: [ConnectionCheck] }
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

Перезаписать после правок агента (`make dev` должен быть запущен):

```bash
python services/agent/scripts/record_examples.py
```

Скрипт заодно копирует ходы в `services/gateway/app/mocks/` — оттуда отвечает мок-агент бэкенда. Проверить соответствие схемам:

```bash
python scripts/check_contracts.py
```
