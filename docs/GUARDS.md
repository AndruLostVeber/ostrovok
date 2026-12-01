# Гварды фундамента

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

Политика — `services/guards/policy.yaml`, версия `foundation-4`. `actions` задаёт действие
для card/injection/pii; allowed_hosts — точные имена хостов, не суффиксы доменов.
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

L2 ONNX, L3 LLM, проверки facts/canary/ключей/внутренних хостов и метрики качества
относятся к GD1–GD3 фазы 2. В фундаменте `facts` уже есть в контракте, но полный GD2
ещё не реализован. Нельзя заявлять precision/recall или p95 L1+L2 до соответствующего прогона.
