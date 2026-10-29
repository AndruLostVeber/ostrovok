# Память: ME1–ME2

Трек реализован от `core/1.3-gateway` (`8debdef`) по подтверждённому пользователем исключению: фаза 2 начинается до submission/слияний, `main` не меняется. Внешние proto/JSON-контракты остаются версии 1.

## Короткая память

- Redis `stm:{session_id}:story`: последние 10 реплик `{message_id, role, text, at}` в порядке durable приёма. `summary` — сводка до 600 символов. Все ключи STM живут 7 дней с последней записи/compact.
- `Append` сначала транзакционно пишет PostgreSQL inbox. ACK означает durable приём; повторный `message_id` ничего не перезаписывает. При доступном Redis короткая Lua-операция атомарно добавляет реплику, вытесняет старые и отмечает дедупликацию.
- Фоновый worker восстанавливает недоставленные события из inbox по sequence. Новая запись доставляет предшествующий durable префикс той же сессии под общими блокировками, поэтому конкурентные Append не оставляют пропущенных реплик. Foreground обрабатывает до 100 событий; пока остаётся недоставленный префикс, Context возвращает stale вместо частичной истории.
- Вытесненные реплики уходят в отдельную очередь. До четырёх фоновых compact задач вызывают только `llm.Complete(task=compact)` через gRPC; запрос Append не ждёт LLM. По таймауту/ошибке/none строится шаблон «Решения / Отказы / Пожелания». Сводка не является источником новых фактов.
- Redis lock, token и generation CAS защищают от двух compact workers и от возвращения старой сводки после Reset/Forget. Незавершённая compact очередь повторяется после рестарта.
- `Context` сверяет generation с PostgreSQL. При сбое Redis, потере ключей или ещё не применённом Reset возвращает пустой контекст с `stale=true`; Gateway берёт свою историю. Даже сразу после восстановления Redis старый контекст после Reset не возвращается.
- `Reset` повышает generation и durable ставит очистку STM. При доступном Redis очищает содержимое до ACK; при недоступном Redis старое содержимое скрыто Context и удалится worker после восстановления. LTM при сбросе сессии сохраняется.

Служебные Redis ключи: `seen`, `pending`, `generation`, `compact-lock`. Они имеют тот же префикс сессии и удаляются при Forget. Reset оставляет только новую generation как fence без текста диалога.

## Долгая память

Миграция `memory_003` добавляет в **своей** схеме PostgreSQL `users`, `profiles`, `trips`, `preference_events`, `trip_embeddings vector(64)` и служебную `stm_sessions`. Inbox получает delivery state и sequence; существующие записи сохраняются и могут быть обработаны worker. Расширение pgvector устанавливает имеющийся bootstrap PostgreSQL, сервис не получает superuser.

- `Remember`: один event_id — одно предпочтение и одна inbox-запись, атомарно в одной транзакции. Анонимные события принимаются durable, но не создают общий профиль анонимных пользователей.
- Из `brief` обновляется поездка пользователя/сессии и её embedding. Пустой исторический envelope не обнуляет известный brief/bundle/profile.
- `Profile`: производные частые значения origin_city, adults, children_ages, pets, visas и интересов. Профиль пересчитывается при `action=checkout|closed`. Устойчивый отказ от страны требует двух `rejected` событий; единичный отказ не становится постоянным запретом.
- `budget_level` берётся из явного поля. Когда есть положительные budget_rub/adults/nights, применяется документированная локальная эвристика бюджета на взрослого за ночь: `<12000` — low, `<22000` — mid, иначе high. Это группировка прошлых предпочтений, не оценка актуальных цен.
- `SimilarTrips`: pgvector cosine ranking только внутри user_id, по умолчанию k=3, максимум 20. Вектор — локальный SHA-256 signed feature hashing по именам полей и значениям brief, 64 измерения с нормализацией. Результат воспроизводим, не требует ключей и внешних запросов. Это **лексическое** сходство; качество полноценной семантической модели не заявляется. Пустой brief не возвращает случайные рекомендации.
- `Forget`: под user/session locks удаляет Redis всех известных сессий, затем пользователя и каскадом profile/trips/preferences/embeddings/sessions, а также связанные inbox-записи. Чужие пользователи не затрагиваются. Если Redis недоступен, возвращает `Ack(ok=false)` и откатывает PostgreSQL; ложного подтверждения полного удаления нет. Повтор безопасен.

- `Merge(from_user_id, to_user_id)`: вход в аккаунт. Под locks сначала анонима, затем аккаунта переносит preference_events, trips (с embeddings), stm_sessions и inbox, пересчитывает профиль по общей истории (две отказные сессии от одной страны — анонимная и аккаунтная — дают устойчивый отказ) и удаляет анонима. Миграция `memory_004` хранит алиас `from → to`: поздние Append/Remember со старым id попадают в аккаунт, а не создают анонима заново. Повтор после успеха безопасен, перенос того же анонима в другой аккаунт отклоняется. Forget аккаунта удаляет и его алиасы.

Raw text, payload, SQL-параметры и секреты не логируются. Ошибка хранилища даёт обобщённый UNAVAILABLE, Context — stale. PostgreSQL обязателен для durable ACK; Redis и LLM имеют описанные деградации.

## Payload Remember для Gateway

Внешний `kind`: `chose | rejected | edited | asked`. Поля user_id/session_id/event_id берутся из RPC. Пример обычного payload:

```json
{
  "action": "checkout",
  "brief": {"origin_city": "Москва", "adults": 2, "nights": 7},
  "chosen_bundle": {"id": "balanced"},
  "stage": "checkout"
}
```

`action`: select_bundle, reject_destination, update_brief, checkout, closed. Checkout/closed передаются с `kind=chose`. Для отказов можно передать `country` либо `destination.country`; известный список `brief.disliked_countries` также учитывается. Исторические select_destination/select_bundle/checkout kinds читаются совместимо. События без brief сохраняют предыдущие значения.

**Отмена и admission:** каждая мутация принадлежит отдельному tracked job. Job захватывает admission gate пользователя до постановки SQL worker и сохраняет gate до фактического окончания thread, даже если RPC уже отменён. RPC ожидает job через shield, отмена ставит threading fence. Абсолютный deadline и cancel fence проверяются после получения пула, после PostgreSQL locks и перед commit; ожидание lock ограничено оставшимся RPC deadline через statement_timeout. User lock берётся раньше event lock. Forget использует тот же admission gate и не подтверждает удаление перед завершением старого SQL worker. Close дожидается jobs, не отменяя их futures. Reset может прочитать owner до gate, но повторно проверяет owner/существование под блокировками и никогда не создаёт удалённую сессию заново.

Гарантия admission относится к **одному процессу/реплике Memory**, как в текущем Compose. Для масштабирования Memory требуется общий admission/registration protocol. Долговечная tombstone удалённого user_id не хранится: прямой новый произвольный RPC со старым UID не отвергается навсегда. Gateway после Forget не принимает старый UID и не возобновляет старый outbox.

**Интеграционное условие Forget:** Gateway сериализует свои outbox delivery и Forget одним user lock, дожидается in-flight RPC, удаляет старые сессии/pending outbox и после удаления выдаёт новый user_id. Иначе новый внешний replay после полного удаления inbox способен заново создать профиль; вечная tombstone с удалённым user_id здесь намеренно не хранится.

## Настройки и проверка

| Переменная | Default | Назначение |
|---|---|---|
| MEMORY_DATABASE_URL | DATABASE_URL | PostgreSQL роли memory |
| REDIS_URL | redis://redis:6379/0 | STM, без ретраев в foreground |
| LLM_ADDR | llm:50053 | Единственный сосед для compact, gRPC |
| MEMORY_COMPACT_TIMEOUT_S | 3 | Таймаут compact, 0.1–10 секунд |
| MEMORY_REDIS_PREFIX | пустой | Изоляция тестов, production ключи без префикса |
| MEMORY_TEST_REDIS_URL | redis://redis-test:6379/15 | Настоящий Redis для тестов |

В собранном образе зависимость `redis==5.2.1` установлена через services/memory/requirements.txt. Общие тестовые зависимости и Compose/env подключает координационная ветка, сервис не меняет их сам.

Проверено 29.10.2026 на Docker Linux ARM64, отдельная БД `odin_memory_track`; общий runtime `odin-core11` не менялся. Каждый обычный тест откатывает PostgreSQL-транзакции и чистит только свой уникальный Redis prefix. Отдельный concurrency тест использует настоящие committed-транзакции, уникального пользователя и Forget cleanup.

| «Готово, когда» | Фактическая проверка |
|---|---|
| 15 реплик → story 10 и непустая summary | real Redis, gRPC LLM stub none → шаблон; отдельно production Docker/gRPC: story=10, summary=123 символа |
| повтор Append ничего не меняет | сравнение полного Context, изменённый текст при том же id игнорируется; 45 конкурентных доставок 15 id |
| TTL 7 дней | TTL настоящего story ключа проверен в диапазоне 1..604800 секунд |
| сброс очищает STM | обычный Reset, Reset при Redis outage и Reset во время in-flight LLM; старые данные не возвращаются |
| без Redis stale и durable replay | недоступный TCP endpoint, pending inbox сохранён; восстановление без обгона событий |
| две сессии, во второй origin_city/adults | Remember checkout первой, Append второй, Profile возвращает Москва/2; повторено через настоящий сетевой gRPC в runtime-образе |
| Forget удаляет пользователя полностью | таблицы/inbox/Redis пусты для пользователя; чужой SimilarTrips сохраняется; при Redis outage ACK false и PG rollback |
| SimilarTrips работает через pgvector | реальный SQL cosine ranking, идентичный brief первый, k и user isolation проверены |

Результаты до координационного rebase: **14 memory-тестов** и весь baseline+memory **318 passed in 16.46s**. Production Docker image собран; health SERVING, 15 Append → compact, Profile двух сессий, SimilarTrips, Reset и Forget прошли через сетевой gRPC без внешнего LLM и ключей. Реальный провайдер LLM не проверялся; контракт compact подтверждён gRPC stub, таймаут и fallback покрыты.

Самокритика и исправления: закрыт обгон старого inbox при восстановлении Redis; generation Context закрыла окно старого кэша после Reset outage; compact ограничен четырьмя задачами; ошибки RPC не раскрывают исходный SQL. Контрактные файлы, чужие схемы, main, теги и корпус атак трек не меняет.

Ревью координатора: фоновые compact-вызовы передают user_id/session_id и trace metadata, чтобы квоты и наблюдаемость не смешивали пользователей в анонимную группу. Регрессия проверяет поля RPC и заголовки на реальном gRPC stub.


### Исправления повторного ревью гонок

Нагруженный интеграционный прогон выявил частичный Context (6 реплик вместо 10) после 45 конкурентных доставок. Причина: старший pending event пропускал доставку при наличии младшего, а ACK уже возвращался до фонового worker. Исправлен durable prefix drain; дополнительно Context помечается stale при незавершённом префиксе. Исходный строгий assert «ровно 10 уникальных реплик» сохранён; committed concurrency тест больше не вызывает maintenance перед этим assert.

Отдельное ревью воспроизвело восстановление удалённого пользователя старым to_thread после gRPC deadline. Добавлены admission jobs, cancel/deadline fence и повторная проверка Reset. Регрессии используют **настоящие** PostgreSQL advisory event locks, пул размером 1 и gRPC deadline для Append/Remember; pool cancellation также проверяется для Reset. Forget выполняется и тем же Service, и отдельным Service до разблокировки старого пула. После завершения SQL worker и ещё одного maintenance проверяются все пользовательские PG таблицы, inbox, sessions и Redis — данные отсутствуют.

Проверка исправлений на отдельной `odin_memory_track` и настоящем `redis-test`: **24 passed in 2.40s**. Дополнительный committed stress: **30 раундов × 45 конкурентных доставок = 1350**, каждый Context содержит ровно 10 уникальных реплик, каждый последующий Forget оставляет пустые PG/Redis; **3.15s**. Независимое чтение gate/fence/reset/prefix кода и тестов новых P1/P2 не выявило. Общий runtime и main эти проверки не меняли.
