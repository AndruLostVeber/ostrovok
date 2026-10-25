"""Понимание сообщения: LLM переводит текст в патч брифа, правила — запасной путь.

Возвращаем только то, что сообщение задаёт или меняет. Бюджет словами («недорого») превращается
в число по умолчанию и помечается как допущение — пользователь видит его пунктиром и может поправить.
"""

import json
import logging
import math
import re
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from agent import llm, rules

log = logging.getLogger("agent.understand")
BRIEF_KEYS = ["origin_city", "month", "date_from", "nights", "adults", "children_ages", "pets", "budget_rub",
              "trip_type", "min_sea_c", "min_air_c", "max_travel_hours", "visa_free_only"]
# бюджет «словами» на неделю: взрослый / ребёнок
BUDGET_PER_WEEK = {"low": (65000, 35000), "mid": (120000, 60000)}

PROMPT = """Ты — модуль разбора запросов ассистента по путешествиям. Из сообщения путешественника извлеки параметры поездки и верни ТОЛЬКО JSON-объект, без пояснений и без markdown.

Сегодня {today}. Уже известные условия поездки: {brief}.
Последние реплики диалога:
{history}

Правила:
- Включай только поля, которые это сообщение задаёт или меняет. Остальное не пиши. Если ничего нет — верни {{}}.
- origin_city — код города вылета: MOW Москва, LED Санкт-Петербург, SVX Екатеринбург, KZN Казань, OVB Новосибирск. Другой город вылета — origin_other с его названием.
- month — номер месяца 1–12. date_from — дата вылета ГГГГ-ММ-ДД, только если названа дата или сдвиг: «на два дня позже» — прибавь 2 дня к известной date_from. Год — ближайший будущий.
- nights — число ночей: «неделя» = 7, «выходные» = 2, «10 дней» = 9.
- adults — взрослых. children_ages — возрасты детей списком; возраст не назван — 7.
- pets — едет питомец (true).
- budget_rub — бюджет на всю поездку на всех, если назван числом: «150 тысяч» = 150000. «Бюджет меньше» — текущий минус 20%.
- budget_level — если бюджет сказан словами: low («недорого», «эконом»), mid, high («не экономим», «без ограничений»).
- trip_type — beach (море, пляж, купаться, остров), city (город, экскурсии, еда), mountains (горы, лыжи, походы) или any.
- min_sea_c, min_air_c — только если названа температура воды или воздуха.
- max_travel_hours — «без долгих перелётов» = 6, «недалеко» = 4, «не больше N часов» = N.
- visa_free_only — true, если просят без визы.
- destination — город или страна, если человек выбирает конкретное место («давай Хургаду»).

Пример. Сообщение: «Хотим с женой и сыном 8 лет к морю в мае на неделю, тысяч за 200, без визы»
Ответ: {{"adults": 2, "children_ages": [8], "trip_type": "beach", "month": 5, "nights": 7, "budget_rub": 200000, "visa_free_only": true}}

Пример. Известно date_from 2026-11-14. Сообщение: «а если на три дня позже и с нами собака?»
Ответ: {{"date_from": "2026-11-17", "pets": true}}"""


class Understood(BaseModel):
    model_config = ConfigDict(extra="ignore")
    origin_city: str | None = None
    origin_other: str | None = None
    month: int | None = Field(None, ge=1, le=12)
    date_from: date | None = None
    nights: int | None = Field(None, ge=1, le=30)
    adults: int | None = Field(None, ge=1, le=10)
    children_ages: list[int] | None = None
    pets: bool | None = None
    budget_rub: int | None = Field(None, ge=1000)
    budget_level: Literal["low", "mid", "high"] | None = None
    trip_type: Literal["beach", "city", "mountains", "any"] | None = None
    min_sea_c: float | None = Field(None, ge=10, le=35)
    min_air_c: float | None = Field(None, ge=-30, le=45)
    max_travel_hours: float | None = Field(None, gt=0, le=48)
    visa_free_only: bool | None = None
    destination: str | None = None

    @field_validator("origin_city")
    @classmethod
    def known_origin(cls, v: str | None) -> str | None:
        return v.upper() if v and v.upper() in rules.ORIGIN_NAMES else None

    @field_validator("children_ages")
    @classmethod
    def ages(cls, v: list[int] | None) -> list[int] | None:
        return [a for a in v if 0 <= a <= 17] if v is not None else None


@dataclass
class Result:
    patch: dict = field(default_factory=dict)       # явно сказанное
    assumed: dict = field(default_factory=dict)     # принято по умолчанию
    notes: list[str] = field(default_factory=list)  # что сказать пользователю
    destination: str | None = None
    trace: dict = field(default_factory=dict)


def _extract_json(text: str) -> dict:
    text = re.sub(r"```(?:json)?", "", text).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("в ответе нет JSON-объекта")
    data = json.loads(text[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("ожидался объект")
    if "properties" in data and "type" in data:  # GigaChat иногда возвращает схему вместо значения
        raise ValueError("вернул схему вместо значений")
    return data


async def _ask_llm(text: str, brief: dict, history: list[dict]) -> Understood:
    known = {k: brief.get(k) for k in BRIEF_KEYS if brief.get(k) not in (None, [], False)}
    lines = "\n".join(f"{'Пользователь' if h['role'] == 'user' else 'Агент'}: {h['text'][:200]}" for h in history[-4:])
    system = PROMPT.format(today=date.today().isoformat(), brief=json.dumps(known, ensure_ascii=False),
                           history=lines or "—")
    messages = [("system", system), ("human", f"Сообщение: «{text}»\nОтвет:")]
    raw = await llm.complete(messages)
    try:
        return Understood.model_validate(_extract_json(raw))
    except (ValueError, ValidationError) as exc:
        log.info("переспрашиваю LLM: %s | ответ: %s", exc, raw[:200])
        messages += [("ai", raw), ("human", f"Ответ не подошёл: {str(exc)[:200]}. Верни только JSON-объект по правилам.")]
        return Understood.model_validate(_extract_json(await llm.complete(messages)))


def _from_rules(text: str, brief: dict) -> Understood:
    data = rules.parse_text(text)
    shift = rules.parse_shift(text)
    if "days" in shift and brief.get("date_from"):
        data["date_from"] = (date.fromisoformat(brief["date_from"]) + timedelta(days=shift["days"])).isoformat()
    if "budget_k" in shift and brief.get("budget_rub"):
        data["budget_rub"] = int(brief["budget_rub"] * shift["budget_k"])
    return Understood.model_validate(data)


def _budget_for(level: str, brief: dict, u: Understood) -> int | None:
    if level == "high":
        return None
    adult, child = BUDGET_PER_WEEK[level]
    adults = u.adults or brief.get("adults") or 2
    kids = len(u.children_ages if u.children_ages is not None else brief.get("children_ages") or [])
    nights = u.nights or brief.get("nights") or 7
    return math.ceil((adult * adults + child * kids) * max(nights, 4) / 7 / 10000) * 10000  # потолок — вверх


async def understand(text: str, brief: dict, history: list[dict]) -> Result:
    started = time.perf_counter()
    source, error = "rules", None
    if llm.mode() != "none":
        try:
            u = await _ask_llm(text, brief, history)
            source = "llm"
        except Exception as exc:  # сеть, лимит, мусор в ответе — не роняем ход
            error = f"{type(exc).__name__}: {exc}"[:200]
            log.warning("LLM-разбор не удался, беру правила: %s", error)
            u = _from_rules(text, brief)
    else:
        u = _from_rules(text, brief)

    data = u.model_dump(exclude_none=True)
    res = Result(destination=data.pop("destination", None))
    if other := data.pop("origin_other", None):
        res.notes.append(f"Вылет из города «{other}» пока не поддерживаю — выберите один из списка.")
    if level := data.pop("budget_level", None):
        if "budget_rub" not in data:
            budget = _budget_for(level, brief, u)
            if budget:
                res.assumed["budget_rub"] = budget
            else:
                data["budget_rub"] = None
    if isinstance(data.get("date_from"), date):
        data["date_from"] = data["date_from"].isoformat()
    res.patch = data

    found = ", ".join([*data, *res.assumed]) or "ничего нового"
    summary = f"{'LLM' if source == 'llm' else 'правила'}: {found}" + (f" (LLM недоступен: {error})" if error else "")
    res.trace = {"node": "parse", "tool": "llm" if source == "llm" else None, "summary": summary,
                 "status": "ok", "duration_ms": int((time.perf_counter() - started) * 1000)}
    return res
