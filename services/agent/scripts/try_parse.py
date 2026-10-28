"""Живой прогон разбора на настоящем LLM: что модель вытаскивает из разных формулировок.

Запуск в контейнере агента (там ключ и сертификат):
    docker compose exec -T agent python - < services/agent/scripts/try_parse.py
"""

import asyncio
import json
import time

from agent import llm
from agent.understand import understand

EMPTY = {"adults": 2, "children_ages": [], "pets": False, "trip_type": "any", "assumptions": [], "missing": []}
PLANNED = dict(EMPTY, origin_city="MOW", month=11, date_from="2026-11-14", nights=7, trip_type="beach",
               budget_rub=200000, children_ages=[5])
CASES = [
    ("Хочу к тёплому морю в ноябре, недорого, с ребёнком 5 лет, без долгих перелётов", EMPTY),
    ("Из Питера вдвоём на майские куда-нибудь, но без визы", EMPTY),
    ("Отпуск в феврале, 10 дней, жена и двое детей 3 и 9 лет, бюджет до 400к", EMPTY),
    ("куда-нибудь в горы в январе, я один, вылет из Екб", EMPTY),
    ("хотим на море с собакой в сентябре", EMPTY),
    ("Из Самары в Турцию в июне", EMPTY),
    ("поедем втроём с тёщей, ей 70", EMPTY),
    ("чтобы вода была не меньше 27 и лететь не больше 5 часов", PLANNED),
    ("а если на два дня позже?", PLANNED),
    ("бюджет поменьше", PLANNED),
    ("давай Хургаду", PLANNED),
    ("спасибо!", PLANNED),
]


async def main() -> None:
    print(f"LLM: {llm.mode()} / {llm.model_name()}")
    for text, brief in CASES:
        started = time.perf_counter()
        res = await understand(text, dict(brief), [])
        out = {**res.patch, **{f"~{k}": v for k, v in res.assumed.items()}}
        if res.destination:
            out["destination"] = res.destination
        if res.notes:
            out["notes"] = res.notes
        src = "LLM" if res.trace["tool"] == "llm" else "ПРАВИЛА"
        print(f"{time.perf_counter() - started:5.1f} с {src:7} «{text}»\n        → {json.dumps(out, ensure_ascii=False)}")


asyncio.run(main())
