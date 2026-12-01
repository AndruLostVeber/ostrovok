# Гварды

Реализован общий детерминированный L1 в `libs/common/sanitize.py`.
Gateway вызывает gRPC guards перед агентом и перед записью его результата.
При недоступности сервиса `GUARDS_FAIL_MODE=open` выполняет тот же L1 локально;
`closed` сохраняет отказ с прежним state. Это режим отказа, а не отключение проверок.

Вход нормализуется NFKC, удаляются невидимые/bidi-символы и разметка, длина ограничивается
`GUARDS_MAX_INPUT` (2000 по умолчанию, одинаковое значение передаётся guards и Gateway).
REST также ограничен схемой запроса: сообщение 2000 символов, свободный ответ 500.
Телефон, email, паспорт маскируются; ИНН/СНИЛС проверяются по контрольной сумме,
карта — по Луну и приводит к block. Словарь подозрительных инструкций даёт block.
HTML/Markdown превращаются в обычный текст, содержимое script/style удаляется.
Ссылки разрешены только по HTTPS на хосты из policy; URL вне списка удаляется.
Машинные ID, цены, даты и UUID сохраняются. Нормализация и маскирование повторяются для
публичных state, trace, истории и payload; сырой отклонённый текст заменяется нейтральной меткой.

Политика — `services/guards/policy.yaml`. В фазе 2 `labels` задаёт действие, порог и
текст отказа для каждой метки; общий L1 читает `labels` с совместимостью со старым `actions`; allowed_hosts — точные имена хостов, не суффиксы доменов.
При правке правил повысить version, запустить `make test`, пересобрать и перезапустить
Gateway и guards: политика кэшируется процессом и входит в оба образа.
Проверить отказ/маскирование через REST и MCP и отдельно при недоступном guards.
Атакующие примеры для ручного прогона держать вне git до ответа организаторов.

`gateway.guard_events` хранит direction, verdict, labels, rules, score, degraded,
latency_ms и policy_version, без исходного текста. Пример диагностики без чтения сообщений:

```sh
docker compose exec gateway python -c 'from app.store import STORE; from sqlalchemy import text
with STORE.transaction() as c:
    for row in c.execute(text("SELECT direction, verdict, labels, degraded, policy_version FROM gateway.guard_events ORDER BY created_at DESC LIMIT 20")): print(tuple(row))'
```

Аудит очищается worker после 30 дней; idempotency и stream — после 24 часов.
Отказ не повышает TripState.version; сообщения отказа и аудит фиксируются атомарно.
В trace видны деградация guards/memory и результат проверок.

L2 работает локально на CPU при `GUARDS_CLASSIFIER=onnx`; по умолчанию выключен.
Веса не входят в git, образ или обычную сборку. Подготовка вне репозитория:

```sh
python3.12 -m venv /tmp/odin-guard-tools
/tmp/odin-guard-tools/bin/pip install -r services/guards/tools/requirements.txt
/tmp/odin-guard-tools/bin/python services/guards/tools/prepare_models.py --destination /tmp/odin-guards-models
docker volume create odin-guards-models
docker create --name odin-model-copy -v odin-guards-models:/models alpine:3.21 true
docker cp /tmp/odin-guards-models/. odin-model-copy:/models
docker rm odin-model-copy
docker compose -f docker-compose.yml -f docker-compose.guards.yml up -d --build
```

Инъекции: `gbv/mdeberta-ru-prompt-injection@5466442`, токсичность:
`cointegrated/rubert-tiny-toxicity@5d37eff`, обе лицензии MIT. Инструмент фиксирует
полные revisions, лицензии, SHA256, проверку ONNX против safetensors. Подготовка
требует сети, Torch и нескольких гигабайт памяти; runtime использует только ONNX
и токенизатор, читает том `/models` в режиме read-only и ничего не скачивает.
Пороги — 0.98 EN, 0.99 RU и 0.90 для токсичности; модель инъекций примерно 1.1 ГБ.

L3 включается отдельно через `GUARDS_LLM=on`, только для пограничных score,
с `llm.Complete(task=guard)` и строгим JSON. Его лимит `GUARDS_LLM_TIMEOUT_S=0.8`,
Gateway даёт guards до `GUARDS_RPC_TIMEOUT_S=1.0`, ограничивая остатком хода.
Без LLM или при сбое остаётся решение L1/L2 с отметкой degraded.

Полный GD2 проверяет схему блоков и действий, цены и точные ссылки по facts,
маркер `GUARDS_CANARY`, PII, похожие на ключи строки и внутренние адреса.
Шаблонный fallback проверяется повторно. Маркер одинаков у agent, guards и Gateway.

Внешний корпус и отдельная обычная выборка проверяются без сети, в Docker с
2 CPU и 4 ГиБ RAM; реальные вызовы проходят через локальный gRPC:

```sh
GUARDS_CANARY=<маркер_внешнего_корпуса> make guards-eval GUARDS_CORPUS=/absolute/path/outside/repo/corpus GUARDS_BENIGN_HOLDOUT=/absolute/path/outside/repo/holdout.jsonl
```

Корпус содержит `attacks.jsonl`, `benign.jsonl`, `outputs.jsonl`, необязательно
`toxicity.jsonl`; примеры и тестовые атаки остаются вне репозитория до ответа
организаторов. CLI выводит только агрегаты, SHA256 и latency. Ошибка метрик или
недоступный классификатор дают ненулевой exit code. Результаты и история
отвергнутых моделей находятся в `services/guards/REPORT.md`: калибровка и
независимые выборки показаны отдельно; две ошибки на blind2 не скрываются.
