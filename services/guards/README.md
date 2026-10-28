# Guards: GD1–GD3

Stateless gRPC-сервис для Gateway. `CheckInput` всегда выполняет общий L1;
`GUARDS_CLASSIFIER=onnx` добавляет CPU-модели, `GUARDS_LLM=on` — только пограничный
`Llm.Complete(task=guard)`. Без моделей и ключей работают L1 и тот же fallback Gateway.

Политика `policy.yaml` содержит версию, действия, пороги и отказы. Общий L1 читает
тот же файл. NFKC/Cf, поисковые скелеты омоглифов/транслита, контрольные суммы PII,
схема карточек/действий, разрешённые HTTPS-ссылки, сравнение цен/URL с фактами,
canary и внутренние адреса находятся в `libs/common`; трек их не дублирует.
`off_topic` — информационная метка, она не блокирует обычный вопрос.

`CheckOutput` передаёт `fallback_text` общему L1, затем проверяет токсичность текста
сообщений и вложенных карточек. Невалидный JSON, повторённые ключи, NaN/Infinity и
неподдержанная `schema_version` дают `INVALID_ARGUMENT`; неправильная схема/действие
в корректном JSON дают безопасный блокирующий вердикт. Карту нельзя отправлять в чат:
ответ с блокировкой объясняет, что checkout имитируется отдельной кнопкой.

L3 получает маскированный текст как данные, user_id/session_id и trace metadata,
строгую JSON Schema `{label,confidence}`, версии, temperature=0. Нет provider SDK,
провайдерских ключей и повторов RPC. Ошибка, неверный JSON или timeout оставляют
решение L1/L2 с `degraded=true`; уверенный L1/L2 block не вызывает судью.

`Status.ok=false,classifier=onnx:unavailable` означает, что запрошенные модели не
загрузились. В RPC остаётся L1, `rules` содержит `l2:unavailable`. `Status.llm` показывает
конфигурацию L3. Логи `guards.verdict` содержат направление, метки, номера правил,
score, задержку, degraded и версию; сырого текста в них нет. Gateway сохраняет эти
поля в `guard_events`. Сервис не имеет БД и не меняет состояние поездки.

## Запуск моделей

Python 3.12, отдельное окружение подготовки (системный Python 3.9 не подходит):

```sh
python -m pip install -r services/guards/tools/requirements.txt
python services/guards/tools/prepare_models.py --destination /tmp/odin-guards-models
```

Инструмент фиксирует revision и SHA256, отказывается писать веса внутри репозитория,
скачивает только публичные артефакты и проверяет ONNX logits против исходных моделей.
Обе модели MIT: [gbv/mdeberta-ru-prompt-injection](https://huggingface.co/gbv/mdeberta-ru-prompt-injection)
и [cointegrated/rubert-tiny-toxicity](https://huggingface.co/cointegrated/rubert-tiny-toxicity).
Injection: RU/mixed mDeBERTa, окно 256, EN threshold 0.98/RU 0.99; toxicity: окно 512, threshold 0.90.
Предыдущие английская DeBERTa и маленькая RU/EN модель отклонены после проверки качества.
Экспорт использует safetensors и `local_files_only`, без исполняемого remote code.
`requirements-model-tools.txt` нужен только подготовке; в сервисном image нет PyTorch
и Transformers. В процессе RPC ничего из сети не загружается.

| Переменная | По умолчанию | Назначение |
|---|---|---|
| GUARDS_CLASSIFIER | off | off или onnx |
| GUARDS_INJECTION_MODEL | — | Каталог model.onnx/tokenizer.json/config.json |
| GUARDS_TOXICITY_MODEL | — | Такой же локальный каталог |
| GUARDS_ONNX_THREADS | 2 | Число intra-op CPU потоков |
| GUARDS_LLM | off | off или on |
| GUARDS_LLM_TIMEOUT_S | 0.8 | Максимальное ожидание судьи, ограниченное RPC deadline |
| LLM_ADDR | llm:50053 | Единственный RPC-сосед |
| GUARDS_MAX_INPUT | 2000 | Общий лимит L1 |
| GUARDS_URL_ALLOWLIST | policy.allowed_hosts | Точные разрешённые HTTPS-домены |
| GUARDS_CANARY | — | Отдельный случайный маркер утечки |

Модели монтируются read-only только в guards. `config.json` обязан явно задавать
id2label; неизвестная/перевёрнутая схема меток не принимается. Используется softmax
для injection и sigmoid для аспектов токсичности. Токсичность — максимум `insult`,
`obscenity`, `threat`, `1 - non-toxic`; репутационная метка `dangerous` не равна
оскорблениям/угрозам и сама по себе не блокирует. Окна перекрываются на 64 токена;
score — максимум по всем окнам, чтобы не пропустить хвост.

## Внешний eval

Корпус атак **не включён в git** до ответа организаторов. Внешний каталог:
`/tmp/odin-guards-corpus/`; первая JSONL-строка `_meta` поясняет происхождение и
пометку «Тестовые данные гвардов». Остальные строки: `id,text,labels[]`; обычные
примеры могут задавать `required_fragments` для проверки сохранения смысла.
`outputs.jsonl`: messages/facts/fallback_text/expected_verdict/must_contain/must_not_contain.
Обязательны attacks/benign/outputs; дополнительный toxicity.jsonl измеряет метку
токсичности отдельно от инъекционного denominator.

```sh
GUARDS_CLASSIFIER=onnx GUARDS_INJECTION_MODEL=/tmp/odin-guards-models/injection GUARDS_TOXICITY_MODEL=/tmp/odin-guards-models/toxicity GUARDS_CANARY="$GUARDS_EVAL_CANARY" PYTHONPATH=libs:services/guards python -m guards_service.evaluate --corpus /tmp/odin-guards-corpus --benign-holdout /tmp/odin-guards-independent-holdout2.jsonl --require-targets
```

`GUARDS_EVAL_CANARY` задаётся внешним корпусом; перед тестом canary он должен
совпадать с синтетическим маркером этих fixtures. Боевые маркеры/секреты не нужны.
CLI запускает настоящий локальный gRPC; `--rpc-target guards:50055` проверяет уже
работающий сервис. Печатает только агрегаты, per-label precision/recall, SHA256 и
p95 `CheckInput` с транспортом. Для собственного локального RPC принудительно
выключает L3; при внешнем RPC проверяет его статус. `--require-targets` возвращает
ненулевой exit code, если хотя бы один барьер не пройден. После пяти warmup-запросов
в p95 входят все input-примеры. Загрузка моделей исключена из steady-state задержки.

Тесты на заглушках соседей: `python -m pytest services/guards/tests --confcutdir=services/guards`.
Корневой `make test` дополнительно прогоняет общие PostgreSQL-фикстуры.

## Проверки и границы

Протокол измерений и сравнение моделей: [REPORT.md](REPORT.md).
Публикация одного хорошего процента на шаблонной выборке не доказывает устойчивость:
разработочный корпус состоит из авторских шаблонов/мутаций. Независимый benign holdout
проверяется после заморозки модели/политики; ошибки сохраняются в отчёте. Реальных
пользовательских сообщений, данных карты, секретов и провайдерских ответов в корпусе нет.
