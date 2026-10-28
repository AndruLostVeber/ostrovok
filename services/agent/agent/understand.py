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

from agent import hints, llm, rules, prompts

log = logging.getLogger("agent.understand")
BRIEF_KEYS = ["origin_city", "month", "date_from", "nights", "adults", "children_ages", "pets", "budget_rub",
              "trip_type", "min_sea_c", "min_air_c", "max_travel_hours", "visa_free_only", "interests", "transport", "transport_mode", "visas", "kids_unknown"]
# бюджет «словами» на неделю: взрослый / ребёнок
BUDGET_PER_WEEK = {"low": (65000, 35000), "mid": (120000, 60000)}

PROMPT = """Ты — модуль разбора запросов ассистента по путешествиям. Из сообщения путешественника извлеки параметры поездки и верни ТОЛЬКО JSON-объект, без пояснений и без markdown.

Сегодня {today}. Известные условия и история находятся в отдельном блоке данных.

Правила:
- Включай только поля, которые это сообщение задаёт или меняет. Остальное не пиши. Если ничего нет — верни {{}}.
- origin_city — IATA-код российского города вылета с международным аэропортом: MOW Москва, LED Санкт-Петербург, SVX Екатеринбург, KZN Казань, OVB Новосибирск, AER Сочи, KUF Самара, GOJ Нижний Новгород, VVO Владивосток и другие. Не уверен в коде или город без аэропорта — origin_other с его названием.
- month — номер месяца 1–12. date_from — дата вылета ГГГГ-ММ-ДД, только если названа дата или сдвиг: «на два дня позже» — прибавь 2 дня к известной date_from. Год — ближайший будущий.
- Праздники: «Новый год», «новогодние» — month 12 и date_from 28 декабря; «майские» — month 5 и date_from 1 мая; «8 Марта» — month 3.
- Диапазон дат «с 10 по 17 августа» или «10–17 августа» — date_from первой датой и nights разницей дат (здесь 7). Даты только будущие.
- nights — число ночей: «неделя» = 7, «выходные» = 2, «10 дней» = 9.
- transport — "none", если нужна только гостиница, без дороги («только отель», «доберёмся сами», «билеты уже есть», «на машине»).
- adults — взрослых. children_ages — возрасты детей списком; возраст не назван — children_ages: [] и kids_unknown числом детей без возраста. Никогда не угадывай возраст.
- inferred — список полей, выведенных по смыслу, а не названных явно (медовый месяц: adults 2, inferred ["adults"]).
- transport_mode — any, train (поездом, не люблю летать), flight (только самолёт).
- visas — имеющиеся визы: schengen, us, uk.
- pets — едет питомец (true).
- budget_rub — бюджет на всю поездку на всех, если назван числом: «150 тысяч» = 150000. «Бюджет меньше» — текущий минус 20%.
- budget_level — если бюджет сказан словами: low («недорого», «эконом»), mid, high («не экономим», «без ограничений»).
- trip_type — beach (море, пляж, купаться, остров, понырять, снорклинг), city (город, экскурсии, еда), mountains (горы, лыжи, походы) или any.
- min_sea_c, min_air_c — только если названа температура воды или воздуха.
- max_travel_hours — «без долгих перелётов» = 6, «недалеко» = 4, «не больше N часов» = N.
- visa_free_only — true, если просят без визы.
- destination — город, страна или регион, если человек называет место («давай Хургаду», «покажи лучше Дубай», «в Татарстан», «на Красное море», «в Юго-Восточную Азию»). Пиши как сказано, не заменяй регион городом.
- change_destination — "country", если просит другую страну («давай другую страну»); "place", если просто другое место («не нравится, что ещё есть?»).
- exclude — список городов или стран, которые человек не хочет («только не Египет», «кроме Турции»).
- pick — если человек просит сразу выбрать или забронировать вариант: "cheapest" («бронируй самое дешёвое»), "balanced" («давай оптимальный»), "comfort" («берём самый комфортный»). «Самое дешёвое» здесь — выбор варианта, а не бюджет.
- question — true, если человек спрашивает о предложенных вариантах и ничего не меняет («а там шумно?», «питание включено?», «виза нужна?»).
- interests — пожелания списком, только из этих: romantic (медовый месяц, романтика), nightlife (тусовки, клубы), diving (снорклинг, нырять), quiet (тихо, спокойно), shopping, food (вкусная еда), culture (экскурсии, музеи), nature (природа), all_inclusive («всё включено»), direct_flight (без пересадок), beachfront (первая линия у моря), near_lift (отель у подъёмника, у склона), flexible (планы могут поменяться), seniors (с пожилыми родителями, с бабушкой).

Пример. Сообщение: «Хотим с женой и сыном 8 лет к морю в мае на неделю, тысяч за 200, без визы»
Ответ: {{"adults": 2, "children_ages": [8], "trip_type": "beach", "month": 5, "nights": 7, "budget_rub": 200000, "visa_free_only": true}}

Пример. Известно date_from 2026-11-14. Сообщение: «а если на три дня позже и с нами собака?»
Ответ: {{"date_from": "2026-11-17", "pets": true}}

Пример. Сообщение: «медовый месяц, хотим понырять, только не Египет»
Ответ: {{"interests": ["romantic", "diving"], "exclude": ["Египет"]}}

Пример. Сообщение: «а там шумно?»
Ответ: {{"question": true}}"""


class Understood(BaseModel):
    model_config = ConfigDict(extra="forbid")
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
    place_guess: str | None = None  # только правила: «в турцию» с маленькой буквы — проверит каталог
    change_destination: Literal["country", "place"] | None = None
    exclude: list[str] | None = None
    interests: list[str] | None = None
    transport: Literal["included", "none"] | None = None
    pick: Literal["cheapest", "balanced", "comfort"] | None = None
    question: bool | None = None
    transport_mode: Literal["any", "flight", "train"] | None = None
    visas: list[Literal["schengen", "us", "uk"]] | None = None
    kids_unknown: int | None = Field(None, ge=0, le=10)
    inferred: list[str] = []

    @field_validator("transport", mode="before")
    @classmethod
    def known_transport(cls, v):
        return v if v in ("included", "none") else None  # «train», «car» — не режим «только отель»

    @field_validator("date_from")
    @classmethod
    def not_in_past(cls, v: date | None) -> date | None:
        # модель ставит текущий год: «10 августа» в октябре — это следующий август
        if v is not None and v < date.today():
            try:
                return v.replace(year=v.year + 1)
            except ValueError:  # 29 февраля
                return v.replace(year=v.year + 1, day=28)
        return v

    @field_validator("interests")
    @classmethod
    def known_interests(cls, v: list[str] | None) -> list[str] | None:
        return hints.clean(v) or None

    @field_validator("change_destination", mode="before")
    @classmethod
    def change_flag(cls, v):
        return "place" if v is True else (None if v is False else v)

    @field_validator("origin_city")
    @classmethod
    def known_origin(cls, v: str | None) -> str | None:
        if not v:
            return None
        return v.upper() if v.upper() in rules.ORIGIN_NAMES else rules.origin_code(v)  # модель могла дать название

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
    place_guess: str | None = None                    # «в турцию» — место, если найдётся в каталоге целиком
    change_destination: str | None = None             # "country" | "place"
    exclude: list[str] = field(default_factory=list)
    pick: str | None = None                           # «сразу бронируй самое дешёвое» → cheapest
    question: bool = False                            # вопрос о вариантах, а не новые условия
    cheaper: bool = False                             # «а можно подешевле?» — сдвинуть цену вниз
    trace: dict = field(default_factory=dict)
    inferred: list[str] = field(default_factory=list)


async def _ask_llm(text: str, brief: dict, history: list[dict]) -> Understood:
    known = {k: brief.get(k) for k in BRIEF_KEYS if brief.get(k) not in (None, [], False, "included")}
    messages = [("system", prompts.system(PROMPT.format(today=date.today().isoformat()))),
                ("human", prompts.data_block("Известные условия", known) + "\n" + prompts.memory_block() + "\n" +
                 prompts.data_block("Последние реплики", history[-4:]) + "\n" + prompts.data_block("Сообщение", text))]
    raw = await llm.complete(messages, task="parse", json_schema=Understood.model_json_schema(),
                             prompt_version="agent-parse-v2", temperature=0.0)
    return Understood.model_validate(llm.extract_json(raw))


def _from_rules(text: str, brief: dict) -> Understood:
    data = rules.parse_text(text)
    shift = rules.parse_shift(text)
    if "days" in shift and brief.get("date_from"):
        data["date_from"] = (date.fromisoformat(brief["date_from"]) + timedelta(days=shift["days"])).isoformat()
    if "budget_k" in shift and brief.get("budget_rub"):
        data["budget_rub"] = int(brief["budget_rub"] * shift["budget_k"])
    data.update(rules.parse_redirect(text))
    if found := hints.from_text(text):
        data["interests"] = found
    if pick := rules.parse_pick(text):
        data["pick"] = pick
        if pick == "cheapest":
            data.pop("budget_level", None)  # «самое дешёвое» — выбор варианта, а не бюджет
    data["question"] = rules.is_question(text)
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
    llm.reset_metadata()
    source, error = "rules", None
    if llm.mode() != "none":
        try:
            u = await _ask_llm(text, brief, history)
            source = "llm"
            # страховка: явные слова-маркеры («с бабушкой», «понырять») словарь ловит надёжнее модели
            if extra := hints.from_text(text):
                u.interests = hints.clean([*(u.interests or []), *extra])
            # месяц, названный словом, правила находят надёжно; модель иногда его теряет («в Казань ... в ноябре»)
            by_rules = rules.parse_text(text)
            if u.month is None and u.date_from is None and (month := by_rules.get("month")):
                u.month = month
            if "nights" in by_rules and "date_from" in by_rules:
                # диапазон «с 10 по 17 августа» правила считают точно: дата заезда, ночи, ближайший будущий год
                u.date_from, u.nights = date.fromisoformat(by_rules["date_from"]), by_rules["nights"]
                u.month = by_rules["month"]
            # «только отель» — только по явным словам: «без самолёта, на поезде» модель тоже читает как «без дороги»
            u.transport = "none" if by_rules.get("transport") == "none" else None
            if u.pick and not rules.has_pick_verb(text):
                # «а можно отель подешевле?» модель читает как «бронируй самое дешёвое» — без глагола это не выбор
                u.pick = None
            u.pick = u.pick or rules.parse_pick(text)
            u.question = bool(u.question) or rules.is_question(text)
            if u.pick == "cheapest" and u.budget_rub is None:
                u.budget_level = None  # «бронируй самое дешёвое» — не «недорого»
        except Exception as exc:  # сеть, лимит, мусор в ответе — не роняем ход
            error = type(exc).__name__
            log.warning("LLM-разбор не удался, беру правила: %s", error)
            u = _from_rules(text, brief)
    else:
        u = _from_rules(text, brief)

    # Возраст 7 не может появиться из модели по умолчанию. Для остальных возрастов
    # также требуется явное число в сообщении; число детей не является их возрастом.
    by_rules = rules.parse_text(text)
    explicit_numbers = {int(v) for v in re.findall(r"\b\d{1,2}\b", text)}
    explicit_numbers |= {number for word, number in rules.WORD_NUM.items() if re.search(rf"\b{word}\b", text.lower())}
    if u.children_ages and (any(age not in explicit_numbers for age in u.children_ages) or by_rules.get("kids_unknown", 0) > 0):
        if "children_ages" in by_rules or brief.get("kids_unknown", 0):
            u.children_ages = by_rules.get("children_ages", [])
            u.kids_unknown = by_rules.get("kids_unknown", brief.get("kids_unknown", 0))
        else:
            u.children_ages = u.kids_unknown = None
    for key in ("kids_unknown", "transport_mode", "visas"):
        if key in by_rules:
            setattr(u, key, by_rules[key])
    if by_rules.get("inferred"):
        u.adults = u.adults or by_rules["adults"]
        u.inferred = list(set(u.inferred) | set(by_rules["inferred"]))
    data = u.model_dump(exclude_none=True)
    inferred = data.pop("inferred", [])
    res = Result(destination=data.pop("destination", None), place_guess=data.pop("place_guess", None),
                 change_destination=data.pop("change_destination", None),
                 exclude=data.pop("exclude", []), pick=data.pop("pick", None), question=bool(data.pop("question", False)),
                 cheaper=rules.parse_cheaper(text) and "budget_rub" not in data)
    if res.cheaper and res.pick == "cheapest":
        res.pick = None  # «давай подешевле» — сдвиг цены; «бронируй самое дешёвое» сюда не попадает: там нет «дешевле»
    if "interests" in data:  # пожелания копятся: «и чтобы тихо» не стирает «дайвинг»
        data["interests"] = hints.clean([*(brief.get("interests") or []), *data["interests"]])
    if other := data.pop("origin_other", None):
        if code := rules.origin_code(other):
            data.setdefault("origin_city", code)
        else:
            res.notes.append(f"Из города «{other}» международных рейсов нет — выберите ближайший город с аэропортом.")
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
    res.inferred = [k for k in inferred if k in data]

    extra = ([f"другое направление ({res.change_destination})"] if res.change_destination else []) + \
        ([f"исключить {', '.join(res.exclude)}"] if res.exclude else []) + \
        ([f"выбрать {res.destination}"] if res.destination else []) + \
        ([f"сразу взять {res.pick}"] if res.pick else []) + (["подешевле"] if res.cheaper else []) + \
        (["вопрос"] if res.question else [])
    found = ", ".join([*data, *res.assumed, *extra]) or "ничего нового"
    summary = f"{'LLM' if source == 'llm' else 'правила'}: {found}" + (f" (LLM недоступен: {error})" if error else "")
    res.trace = {"node": "parse", "tool": "llm" if source == "llm" else None, "summary": summary,
                 "status": "ok", "duration_ms": int((time.perf_counter() - started) * 1000), **llm.completion_metadata()}
    return res
