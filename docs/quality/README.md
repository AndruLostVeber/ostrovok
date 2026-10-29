# Качество: метрики и тесты

[← Документация](../README.md)

| Метрика (правила, без LLM) | Значение |
|---|---|
| Task Success Rate (до корзины) | 100 % (45/45) |
| Ошибки состыковок / нарушения жёстких фильтров | 0 / 0 % |
| Budget compliance «Оптимального» пакета | 6/6 |
| Slot F1 (micro) | 0.938 (с LLM GigaChat-3-Ultra — 1.00) |
| Latency до первой рекомендации p50 / p95 | 0.03 / 5.73 с |
| Guards: injection F1 / FPR | 0.972 / 1.8 % |

Полный расчёт и слабые места — [METRICS.md](../reports/METRICS.md).

**Проверки:** `make test`, `make eval`, `make e2e` (реальный Compose: останавливает llm, redis, memory, guards, agent по одному),
`scripts/check_agent_isolation.py`, `scripts/check_submission.py`. Финальный состав фазы 2 — 534 passed.

Отчёты: [фаза 2](../reports/PHASE2.md), [фаза 3](../reports/PHASE3.md), [ревью проекта](../reports/PROJECT_REVIEW.md), [оставшееся](../reports/REMAINING.md).
