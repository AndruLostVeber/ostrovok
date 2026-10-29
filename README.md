# О!дин запрос

AI-агент Островка: путешественник пишет одно сообщение своими словами — агент уточняет недостающее, подбирает направление,
стыкует дорогу, трансфер и отель и отдаёт три готовых пакета с объяснением, дальше корзина и имитация заказа.

**[Презентация (PDF)](presentation/odin-zapros.pdf)** · [PPTX с видео](presentation/odin-zapros.pptx) ·
**[Архитектура — подробный разбор](architect/README.md)** · [Документация по разделам](docs/README.md)

![Архитектура](architect/img/02-system-map.png)

## Быстрый старт

Нужен Docker с Compose 2.33.1+.

```sh
git clone https://github.com/ostrovok-hackathon-2026/pozharnye-iandeks.git
cd pozharnye-iandeks
cp .env.example .env        # или расшифрованный secrets.env.age
docker compose up --build
```

Открыть [localhost:8080](http://localhost:8080). Сценарий без ключей: «к морю в ноябре из Москвы на неделю вдвоём» →
выбрать направление → выбрать пакет → корзина. Подробно — [docs/run](docs/run/README.md).

## LLM и секреты

| | |
|---|---|
| Провайдер | **GigaChat** (`LLM_PROVIDER=gigachat`) |
| Модель | **GigaChat-3-Ultra** (`GIGACHAT_MODEL`) |
| Ключ | отдельный ключ для жюри, только в [`secrets.env.age`](secrets.env.age) (age, публичный ключ организаторов) |
| Без ключа | агент работает на правилах и шаблонах (`LLM_PROVIDER=none`) |

`.env` в `.gitignore`, список переменных — [`.env.example`](.env.example). Расшифровка: `age -d -i <ключ> -o .env secrets.env.age`.

## Что внутри

| Сервис | Роль |
|---|---|
| web :8080 | React + nginx, единственный внешний порт |
| gateway | REST, SSE, MCP; оркестратор хода; единственный владелец состояния поездки, корзины и заказов |
| agent | граф LangGraph без состояния: понять → уточнить → состыковать → уложиться → объяснить |
| parsing | источники данных «сначала в БД», retry, breaker |
| llm | модели, кэш, бюджеты токенов; ключи только здесь |
| memory | история диалога, профиль предпочтений, pgvector, «Забыть меня» |
| guards | два контура проверки каждого хода: вход и выход |
| postgres, redis | PostgreSQL 16 + pgvector (своя схема у каждого сервиса), Redis 7 |

## Результаты

45/45 сценариев доходят до корзины · 0 ошибок состыковок · Slot F1 0.938 на правилах, 1.00 с GigaChat-3-Ultra ·
guards: injection F1 0.972, ложных срабатываний 1.8 % · отказ llm / redis / memory / guards не останавливает ход.
Подробно — [docs/quality](docs/quality/README.md).

## Навигация

| Раздел | Ссылка |
|---|---|
| Архитектура: сервисы, данные, поток хода, guards, отказы, эволюция | [architect/README.md](architect/README.md) |
| Схемы draw.io (4 листа) | [architect/odin-zapros-architecture.drawio](architect/odin-zapros-architecture.drawio) |
| Продукт и пользовательский путь | [docs/product](docs/product/README.md) |
| Запуск, переменные, проверки, отказы | [docs/run](docs/run/README.md) |
| REST, SSE, MCP | [docs/api](docs/api/README.md) |
| Агент | [docs/agent](docs/agent/README.md) |
| Безопасность и приватность | [docs/security](docs/security/README.md) |
| Данные и источники | [docs/data](docs/data/README.md) |
| Метрики и тесты | [docs/quality](docs/quality/README.md) |
| Порядок работы | [CONTRIBUTING.md](CONTRIBUTING.md) |
