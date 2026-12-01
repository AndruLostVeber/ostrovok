"""Граф агента на LangGraph. Разбор текста — LLM с откатом на правила (understand.py), данные — из travel-mcp.

Ход: apply_event → (greet | clarify | destinations | options | picked | unclear) → END.
"""

import re
import time
from datetime import date, datetime, time as dtime, timedelta
from itertools import product
from typing import Any, TypedDict
from zoneinfo import ZoneInfo

from langgraph.graph import END, START, StateGraph

from agent import checks, contrast, hints, rules, transport as transport_choice
from agent.answer import answer
from agent.explain import explain
from agent.tools import Tools
from agent.understand import understand

SLOT_BY_QUESTION = {"q_origin": "origin_city", "q_where": "where", "q_month": "month", "q_nights": "nights",
                    "q_adults": "adults", "q_children": "children_ages", "q_budget": "budget_rub", "q_visa": "visa"}
# смена этих полей меняет набор подходящих направлений — выбранное направление сбрасываем
DESTINATION_KEYS = {"month", "origin_city", "trip_type", "min_sea_c", "min_air_c", "max_travel_hours",
                    "visa_free_only", "visas", "excluded_destinations", "destination_scope"}
# пожелания про место (дайвинг, тусовки) меняют выбор направления; про пакет (всё включено) — только пакеты
PLACE_INTERESTS = {"romantic", "nightlife", "diving", "quiet", "shopping", "food", "culture", "nature"}


def _resets_destination(brief: dict, patch: dict, current: dict | None = None) -> bool:
    added = set(patch.get("interests") or []) - set(brief.get("interests") or [])
    keys = DESTINATION_KEYS & patch.keys()
    if current and patch.get("trip_type") in current.get("tags", []):
        keys.discard("trip_type")  # «тоже у моря» про Сочи — то же место, тип отдыха лишь уточнился
    return bool(keys) or bool(added & PLACE_INTERESTS)
DEFAULTS = {"origin_city": "MOW", "where": "any", "month": (date.today().month % 12) + 1, "nights": 7,
            "adults": 2, "children_ages": [], "budget_rub": None, "visa": False}
MEAL_SCORE = {"AI": 1.0, "HB": 0.7, "BB": 0.4, "RO": 0.0}
MEAL_NAMES = {"AI": "всё включено", "HB": "завтрак и ужин", "BB": "завтраки", "RO": "без питания"}
LABEL_TITLES = {"cheapest": "Самый выгодный", "balanced": "Оптимальный", "comfort": "Комфортный"}


class GraphState(TypedDict):
    state: dict[str, Any]
    event: dict[str, Any]
    messages: list[dict[str, Any]]
    trace: list[dict[str, Any]]
    next: str
    replan: bool
    history: list[dict[str, Any]]
    notes: list[str]  # служебные замечания пользователю — main.py добавит их плашками
    want: str | None  # «покажи лучше Дубай» — узел направлений попробует выбрать это место
    guess: str | None  # «хочу в турцию» — место, только если каталог узнал его целиком
    question: str | None  # «а там шумно?» — узел ответов ответит по фактам с экрана
    exclude_names: list[str]  # «только не Египет» — узел направлений переведёт в id


def _step(gs: GraphState, node: str, summary: str, started: float, tool: str | None = None) -> None:
    gs["trace"].append({"node": node, "tool": tool, "summary": summary, "status": "ok",
                        "duration_ms": int((time.perf_counter() - started) * 1000)})


def _merge(brief: dict, patch: dict, assumed: bool = False, source: str | None = None) -> None:
    previous_type = brief.get("trip_type")
    provenance = source or ("default" if assumed else "user")
    sources = brief.setdefault("sources", {})
    assumptions = set(brief.setdefault("assumptions", []))
    for key, value in patch.items():
        brief[key] = value
        sources[key] = provenance
        if provenance in ("default", "inferred", "profile"):
            assumptions.add(key)
        else:
            assumptions.discard(key)
    if previous_type == "beach" and "trip_type" in patch and patch["trip_type"] != "beach":
        for key in ("min_sea_c", "min_air_c"):
            if sources.get(key) in ("default", "inferred", "profile"):
                brief[key] = None
                sources.pop(key, None)
                assumptions.discard(key)
    if brief.get("trip_type") == "beach":
        for key, value in (("min_sea_c", 24.0), ("min_air_c", 25.0)):
            if brief.get(key) is None:
                brief[key], sources[key] = value, "default"
                assumptions.add(key)
    if patch.get("month") and "date_from" not in patch:
        brief["date_from"] = rules.default_date_from(patch["month"])
        sources["date_from"] = "default"
        assumptions.add("date_from")
    if patch.get("date_from") and brief.get("month") != int(patch["date_from"][5:7]):
        brief["month"] = int(patch["date_from"][5:7])
        sources["month"] = provenance
    brief["assumptions"] = sorted(assumptions)


def _apply_hints(brief: dict, patch: dict):
    before = {key: brief.get(key) for key in ("trip_type", "min_sea_c", "min_air_c", "max_travel_hours", "weights", "interests")}
    hints.apply(brief, patch)
    for key, value in before.items():
        if brief.get(key) != value:
            brief.setdefault("sources", {})[key] = "inferred"


def _question_patch(slot: str, res) -> dict:
    """Карточка принимает только свой слот, даже если свободный текст содержит другие условия."""
    if slot == "origin_city" and res.patch.get("transport") == "none":
        return {"transport": "none"}
    if slot == "where":
        if res.destination or res.place_guess:
            return {"destination_scope": res.destination or res.place_guess}
        if "trip_type" in res.patch:
            return {"trip_type": res.patch["trip_type"]}
        place_interests = [i for i in res.patch.get("interests", []) if i in PLACE_INTERESTS]
        return {"interests": place_interests} if place_interests else {}
    if slot == "visa":
        return {k: res.patch[k] for k in ("visas", "visa_free_only") if k in res.patch}
    if slot == "children_ages":
        return {k: res.patch[k] for k in ("children_ages", "kids_unknown") if k in res.patch}
    if slot == "month" and res.patch.get("date_from"):
        return {"month": int(res.patch["date_from"][5:7])}
    return {slot: res.patch[slot]} if slot in res.patch else {}


def _children_answer(brief: dict, patch: dict, text: str) -> dict:
    """Частичный ответ про возраст не меняет уже названное число детей.

    Во время уточнения возрастов «ребёнку 5 лет» — один ответ из нескольких,
    а kids_unknown=0 от локального разбора этой фразы не описывает всю семью.
    Полный список либо явная поправка состава заменяют прежние значения.
    """
    if not patch:
        return patch
    ages = patch.get("children_ages") or []
    known = brief.get("children_ages") or []
    unknown = brief.get("kids_unknown", 0)
    total = len(known) + unknown
    folded = text.lower().replace("ё", "е")
    corrected = bool(re.search(r"поправ|исправ|на\s+самом\s+деле|вместо|только\s+(?:один|одна|одного|\d+)\s+реб|"
                               r"без\s+дет|детей\s+нет|нет\s+детей|только\s+взросл", folded))
    declared_count = bool(re.search(r"\b(?:один|одна|одного|два|двое|двух|двумя|три|трое|трех|тремя|"
                                    r"четыре|четверо|четырех|четырьмя|\d+)\s+(?:дет|реб)", folded))
    if not unknown or corrected or ages and (len(ages) >= total or declared_count):
        return patch
    if ages:
        return {"children_ages": [*known, *ages], "kids_unknown": max(0, unknown - len(ages))}
    # Повторное указание числа детей без возраста также не стирает известные возраста.
    return {"children_ages": list(known), "kids_unknown": max(unknown, patch.get("kids_unknown", 0) - len(known))}


def _age_list(text: str) -> list[int]:
    """Краткий ответ на вопрос о возрасте; произвольные числа из фразы не берём."""
    token = rf"(?:\d{{1,2}}|{'|'.join(rules.WORD_NUM)})"
    match = re.fullmatch(rf"\s*({token}(?:\s*(?:,|и)\s*{token})*)\s*(?:лет|года?)?[.!]?\s*",
                         text.lower().replace("ё", "е"))
    if not match:
        return []
    ages = [rules._num(value) for value in re.findall(token, match.group(1))]
    return ages if all(age is not None and 0 <= age < 18 for age in ages) else []


CHEAPER_K = 0.85  # «подешевле» — потолок на 15 % ниже оптимального варианта на экране (или бюджета)


def _cheaper_budget(st: dict, brief: dict) -> int | None:
    shown = next((b["total_rub"] for b in st.get("bundles") or [] if b["label"] == "balanced"), None)
    bases = [x for x in (shown, brief.get("budget_rub")) if x]
    return int(min(bases) * CHEAPER_K) // 1000 * 1000 if bases else None


def _match_destination(text: str, cards: list[dict]) -> str | None:
    """«Давай Хургаду» → HRG. По стране — только если в выдаче она одна."""
    if by_id := [c for c in cards if c["destination_id"] == text.strip().upper()]:
        return by_id[0]["destination_id"]
    t = text.lower()
    by_city = [c for c in cards if c["city"].lower()[:4] in t]
    if by_city:
        return by_city[0]["destination_id"]
    by_country = [c for c in cards if c["country"].lower()[:5] in t]
    return by_country[0]["destination_id"] if len(by_country) == 1 else None


# ---------- узлы ----------

async def apply_event(gs: GraphState) -> GraphState:
    started = time.perf_counter()
    st, ev = gs["state"], gs["event"]
    brief = st["brief"]
    gs["replan"] = False

    if ev["kind"] == "start":
        gs["next"] = "greet"
        return gs

    if ev["kind"] == "message":
        text = ev.get("text") or ""
        if st.get("bundles") and contrast.asks_why_not(text):
            # «а почему не Звезда?» — вопрос о выборе, а не новое место: иначе модель примет отель за направление
            gs["question"] = text
            gs["next"] = "answer"
            return gs
        res = await understand(text, brief, gs["history"])
        gs["trace"].append(res.trace)
        gs["notes"] += res.notes
        patch = dict(res.patch)
        if "q_children" in st.get("pending_questions", []) and brief.get("kids_unknown"):
            child_patch = {k: patch[k] for k in ("children_ages", "kids_unknown") if k in patch}
            if ages := _age_list(text):
                child_patch = {"children_ages": ages, "kids_unknown": 0}
                patch.pop("adults", None)  # «один» здесь — возраст, а не одиночная поездка.
            if child_patch:
                patch.update(_children_answer(brief, child_patch, text))
        redirect = bool(res.change_destination or res.exclude)
        picked = _match_destination(res.destination or text, st.get("destinations", []))
        if redirect:
            # «давай другую страну» — текущее направление (или всю страну, или показанные) уходит в исключения
            current = next((d for d in st.get("destinations", []) if d["destination_id"] == brief.get("destination_id")), None)
            excluded = set(brief.get("excluded_destinations") or [])
            if res.change_destination and current:
                excluded.add(current["destination_id"])
                if res.change_destination == "country":
                    gs["exclude_names"].append(current["country"])
            elif res.change_destination:
                excluded |= {d["destination_id"] for d in st.get("destinations", [])}
            gs["exclude_names"] += res.exclude
            brief["excluded_destinations"] = sorted(excluded)
            brief["destination_id"] = brief["wanted_destination"] = None
            if res.change_destination:  # «другую страну» — названное место больше не держим
                brief["destination_scope"] = None
            elif res.destination:  # «в Египет, только не Шарм» — страна названа, город из неё убран
                gs["want"] = brief["wanted_destination"] = brief["destination_scope"] = res.destination
        elif res.destination and not (picked and st["stage"] == "destinations"):
            # места нет на экране — узел направлений поищет его в каталоге. Запоминаем в брифе:
            # «В Сочи с 10 по 17 августа» без города вылета сначала уточнит его, и Сочи не должен потеряться
            gs["want"] = brief["wanted_destination"] = brief["destination_scope"] = res.destination
            brief["destination_id"] = None
        elif res.place_guess and not redirect and not picked and not brief.get("destination_scope"):
            gs["guess"] = brief["place_guess"] = res.place_guess
            brief.setdefault("sources", {})["place_guess"] = "inferred"
        if res.destination:
            brief.setdefault("sources", {})["destination_scope"] = "user"
        if redirect:
            brief.setdefault("sources", {})["excluded_destinations"] = "user"
        current = next((d for d in st.get("destinations") or [] if d["destination_id"] == brief.get("destination_id")),
                       None)
        if _resets_destination(brief, {**patch, **res.assumed}, current):
            brief["destination_id"] = None
        elif picked and st["stage"] == "destinations" and not redirect:
            patch["destination_id"] = picked
        # «подешевле» при показанных вариантах — потолок ниже «Оптимального»; до вариантов это просто «недорого»
        cheaper = _cheaper_budget(st, brief) if res.cheaper and st.get("bundles") else None
        if cheaper:
            res.assumed["budget_rub"] = cheaper
        _merge(brief, {k: v for k, v in patch.items() if k not in res.inferred})
        _merge(brief, {k: v for k, v in patch.items() if k in res.inferred}, source="inferred")
        _merge(brief, res.assumed, assumed=True)
        _apply_hints(brief, patch)
        if res.pick:
            st["auto_pick"] = res.pick  # доведём до корзины, как только будут пакеты — даже после уточнений
        changed = bool(patch or res.assumed or redirect or gs.get("want") or cheaper)
        gs["replan"] = changed and bool(brief.get("destination_id")) and "destination_id" not in patch
        if res.pick and not changed and st.get("bundles") and st["stage"] in ("options", "cart"):
            st["selected_bundle_id"] = next(b["bundle_id"] for b in st["bundles"] if b["label"] == res.pick)
            st["auto_pick"] = None
            gs["next"] = "picked"
            return gs
        if res.question and not changed and not res.pick:
            gs["question"] = text
            gs["next"] = "answer"
            return gs
        if not changed and not res.pick and st["stage"] != "brief":
            gs["next"] = "unclear"
            return gs

    if ev["kind"] == "action":
        action = ev.get("action") or {}
        kind = action.get("type")
        if kind in ("answer_question", "skip_question"):
            question_id = action.get("question_id")
            slot = SLOT_BY_QUESTION.get(question_id)
            patch = {}
            skipped = kind == "skip_question"
            if slot and not skipped and action.get("option_ids"):
                value = action["option_ids"][0]
                if slot in ("month", "nights", "adults", "budget_rub"):
                    if value.isdigit():
                        patch[slot] = int(value)
                elif slot == "origin_city":
                    patch = {"transport": "none"} if value == "hotel_only" else {slot: value}
                elif slot == "where" and value in ("beach", "city", "mountains", "any"):
                    patch = {"trip_type": value}
                elif slot == "children_ages" and value == "none":
                    patch = {"children_ages": [], "kids_unknown": 0}
                elif slot == "visa":
                    patch = {"visa_free_only": value == "free", "visas": [v for v in action["option_ids"] if v in ("schengen", "us", "uk")]}
            elif slot and not skipped and action.get("free_text"):
                text = action["free_text"]
                res = await understand(text, brief, gs["history"])
                gs["trace"].append(res.trace)
                gs["notes"] += res.notes
                patch = _question_patch(slot, res)
                if slot == "origin_city" and not patch and (origin := rules.parse_text(text).get("origin_city")):
                    patch = {slot: origin}
                if slot in ("adults", "nights") and not patch:
                    if number := rules._num(text.lower().strip()):
                        patch = {slot: number}
                if slot == "children_ages" and not patch.get("children_ages"):
                    ages = _age_list(text)
                    if ages:
                        patch = {"children_ages": ages, "kids_unknown": max(0, brief.get("kids_unknown", 0) - len(ages))}
                if slot == "children_ages":
                    patch = _children_answer(brief, patch, text)
            if slot and skipped:
                value = DEFAULTS[slot]
                patch = ({"trip_type": value} if slot == "where" else {"visa_free_only": value} if slot == "visa"
                         else {"children_ages": [], "kids_unknown": 0} if slot == "children_ages" else {slot: value})
                _merge(brief, patch, assumed=True)
            elif patch:
                if _resets_destination(brief, patch):
                    brief["destination_id"] = None
                _merge(brief, patch)
                _apply_hints(brief, patch)
                gs["replan"] = bool(brief.get("destination_id"))
            if patch:
                st["pending_questions"] = [q for q in st["pending_questions"] if q != question_id]
        elif kind == "select_destination":
            _merge(brief, {"destination_id": action.get("destination_id")})
            brief["wanted_destination"] = None
        elif kind == "select_bundle":
            st["selected_bundle_id"] = action.get("bundle_id")
            gs["next"] = "picked"
            return gs
        elif kind == "update_brief":
            patch = action.get("patch") or {}
            if _resets_destination(brief, patch):
                brief["destination_id"] = None
            _merge(brief, patch)
            if "interests" in patch:
                brief["interests"] = hints.clean(brief["interests"])
            _apply_hints(brief, patch)
            gs["replan"] = bool(brief.get("destination_id"))
        elif kind == "reset":
            gs["state"] = {"version":gs["state"].get("version",0),"stage": "brief", "brief": {"adults": 2, "children_ages": [], "pets": False,
                                                       "trip_type": "any", "assumptions": [], "missing": []},
                           "destinations": [], "bundles": [], "pending_questions": []}
            gs["next"] = "greet"
            return gs
        _step(gs, "parse", f"действие {kind}", started)

    brief["missing"] = rules.missing_slots(brief)
    if brief["missing"]:
        gs["next"] = "clarify"
    elif not brief.get("destination_id"):
        gs["next"] = "destinations"
    else:
        gs["next"] = "options"
    return gs


async def unclear(gs: GraphState) -> GraphState:
    tips = {"destinations": "Выберите направление выше или поменяйте условия: «в декабре», «без визы», «вода от 26»",
            "options": "Выберите вариант или поменяйте условия: «на два дня позже», «бюджет до 200 тысяч», "
                       "«с нами собака»",
            "cart": "Оформите заказ в корзине или поменяйте условия — пересоберу варианты"}
    stage = gs["state"]["stage"]
    gs["messages"].append({"text": f"Не нашёл в сообщении новых условий. {tips.get(stage, 'Уточните запрос')}.",
                           "blocks": []})
    return gs


async def greet(gs: GraphState) -> GraphState:
    gs["messages"].append({"text": "Привет! Опишите поездку своими словами: куда хочется, когда, с кем и "
                                   "сколько готовы потратить. Можно совсем размыто — «к тёплому морю в ноябре».",
                           "blocks": []})
    return gs


def _brief_chips(brief: dict) -> dict:
    a = set(brief["assumptions"])
    chips = []
    if brief.get("trip_type") == "beach":
        chips.append({"slot": "trip_type", "label": f"Пляж: вода от {brief['min_sea_c']:.0f}°, "
                                                    f"воздух от {brief['min_air_c']:.0f}°", "assumed": False})
    if brief.get("month"):
        chips.append({"slot": "month", "label": rules.MONTH_TITLES[brief["month"]], "assumed": False})
    if brief.get("date_from"):
        when = "Заезд" if brief.get("transport") == "none" else "Вылет"
        chips.append({"slot": "date_from", "label": f"{when} {date.fromisoformat(brief['date_from']):%d.%m}",
                      "assumed": "date_from" in a})
    if brief.get("transport") == "none":
        chips.append({"slot": "transport", "label": "Только отель", "assumed": "transport" in a})
    elif brief.get("origin_city"):
        chips.append({"slot": "origin_city", "label": f"Из: {rules.ORIGIN_NAMES.get(brief['origin_city'])}",
                      "assumed": "origin_city" in a})
    if brief.get("transport_mode", "any") != "any" and brief.get("transport") != "none":
        chips.append({"slot": "transport_mode", "label": "Поездом" if brief["transport_mode"] == "train" else "Самолётом", "assumed": False})
    if brief.get("visas"):
        names = {"schengen": "шенген", "us": "США", "uk": "Великобритании"}
        chips.append({"slot": "visas", "label": "Есть виза: " + ", ".join(names[v] for v in brief["visas"]), "assumed": False})
    if brief.get("visa_free_only"):
        chips.append({"slot": "visa_free_only", "label": "Только без визы", "assumed": False})
    if brief.get("nights"):
        chips.append({"slot": "nights", "label": f"{brief['nights']} ночей", "assumed": "nights" in a})
    kids = brief.get("children_ages") or []
    who = f"{brief['adults']} взр." + (f" + дети: {', '.join(map(str, kids))} лет" if kids else "")
    chips.append({"slot": "travellers", "label": who, "assumed": "adults" in a})
    if brief.get("budget_rub"):
        chips.append({"slot": "budget_rub", "label": f"До {brief['budget_rub']:,} ₽".replace(",", " "),
                      "assumed": "budget_rub" in a})
    if brief.get("max_travel_hours"):
        chips.append({"slot": "max_travel_hours", "label": f"Дорога до {brief['max_travel_hours']:.0f} ч",
                      "assumed": "max_travel_hours" in a})
    if brief.get("pets"):
        chips.append({"slot": "pets", "label": "С питомцем", "assumed": False})
    if brief.get("interests"):
        chips.append({"slot": "interests", "label": ", ".join(hints.labels(brief["interests"])), "assumed": False})
    if brief.get("excluded_destinations"):
        n = len(brief["excluded_destinations"])
        chips.append({"slot": "excluded_destinations", "label": f"Исключено направлений: {n}", "assumed": False})
    for chip in chips:
        key = "adults" if chip["slot"] == "travellers" else chip["slot"]
        source = brief.get("sources", {}).get(key, "default" if chip["assumed"] or key == "adults" else "user")
        chip["source"] = source
        chip["assumed"] = source != "user"
    return {"type": "brief_summary", "chips": chips}


def _question(slot: str) -> dict:
    """До трёх карточек; бюджет и визы всегда можно пропустить."""
    ids = {v: k for k, v in SLOT_BY_QUESTION.items()}
    variants = {
        "origin_city": ("Откуда едем?", "Из какого города начинается поездка?", [(c, rules.ORIGIN_NAMES[c]) for c in rules.POPULAR_ORIGINS[:5]] + [("hotel_only", "Только отель")]),
        "where": ("Куда хочется?", "Назовите место или выберите тип отдыха", [("beach", "К морю"), ("city", "Город и экскурсии"), ("mountains", "В горы"), ("any", "Любое место")]),
        "month": ("Когда?", "В каком месяце хотите поехать?", [(str((date.today().month + i - 1) % 12 + 1), rules.MONTH_TITLES[(date.today().month + i - 1) % 12 + 1]) for i in range(1, 5)]),
        "nights": ("Сколько ночей?", "На сколько ночей едете?", [("4", "3–4 ночи"), ("7", "Неделя"), ("10", "10 ночей"), ("14", "2 недели")]),
        "adults": ("Сколько взрослых?", "Сколько взрослых поедет?", [("1", "Один"), ("2", "Двое"), ("3", "Трое"), ("4", "Четверо")]),
        "children_ages": ("Возраст детей", "Напишите возраст каждого ребёнка текстом, например: 4 и 9 лет", [("none", "Без детей")]),
        "budget_rub": ("Какой бюджет?", "Бюджет на всю поездку на всех? Можно пропустить", [("100000", "До 100 000 ₽"), ("200000", "До 200 000 ₽"), ("300000", "До 300 000 ₽")]),
        "visa": ("Есть виза?", "Рассмотреть страны с визой или только без визы? Можно пропустить", [("any", "Рассмотреть все"), ("free", "Только без визы"), ("schengen", "Есть шенген"), ("us", "Есть виза США"), ("uk", "Есть виза Великобритании")]),
    }
    title, question, options = variants[slot]
    return {"type": "question_card", "question_id": ids[slot], "slot": slot, "title": title,
            "question": question, "mode": "single", "required": slot not in ("budget_rub", "visa"),
            "allow_free_text": True, "options": [{"id": ident, "label": label} for ident, label in options]}


def _optional_questions(brief: dict, items: list[dict]) -> list[dict]:
    asked = set(brief.get("asked") or [])
    slots = []
    if brief.get("budget_rub") is None and "budget_rub" not in asked and "budget_rub" not in brief.get("sources", {}):
        slots.append("budget_rub")
    named = any(brief.get(k) for k in ("destination_scope", "destination_id", "wanted_destination", "place_guess"))
    if not named and not brief.get("visas") and not brief.get("visa_free_only") and "visa" not in asked and \
            "visa_free_only" not in brief.get("sources", {}) and any(d.get("visa", {}).get("regime") in ("visa", "evisa") for d in items):
        slots.append("visa")
    brief["asked"] = sorted(asked | set(slots))
    return [_question(slot) for slot in slots][:3]


async def clarify(gs: GraphState) -> GraphState:
    started = time.perf_counter()
    st = gs["state"]
    brief = st["brief"]
    slots = list(brief["missing"])
    if brief.get("kids_unknown") and "children_ages" in slots:
        slots.remove("children_ages")
        slots.insert(0, "children_ages")
    cards = [_question(slot) for slot in slots[:3]]
    st["pending_questions"] = [c["question_id"] for c in cards]
    st["stage"] = "brief"
    gs["messages"].append({"text": "Почти всё понятно. Ответьте на пару коротких вопросов — и подберу варианты.",
                           "blocks": [_brief_chips(brief), *cards]})
    _step(gs, "clarify", f"не хватает: {', '.join(brief['missing'])}", started)
    return gs


def _norm(text: str) -> list[str]:
    return text.lower().replace("ё", "е").replace("«", "").replace("»", "").split()


def _word_hit(word: str, name: str) -> bool:
    """Одно слово с поправкой на падеж: «Татарстане» ~ «татарстан», «Турцию» ~ «турция», «Азию» ~ «азия».
    Окончание — до двух букв, длина почти та же: «Краснодарский» не «красная», «Красное» не «краснодарский»."""
    if len(name) < 4:
        return word == name
    return word.startswith(name[:max(3, len(name) - 2)]) and abs(len(word) - len(name)) <= 3


def _place_names(d: dict) -> list[str]:
    return [d["city"], d.get("country", ""), *(d.get("regions") or []), *(d.get("aliases") or [])]


def _matched_name(name: str, d: dict, whole: bool = False) -> str | None:
    """Каким своим названием место откликнулось на слова пользователя — город, страна, регион или синоним.
    Слова сравниваются по порядку: «Красное море» — это Хургада и Шарм, а не Красная Поляна;
    одно слово «Красную» подходит к обоим — пусть покажутся оба. whole — название целиком, для догадок
    с маленькой буквы: «в большой отель» не должно найти «большой сочи»."""
    words = _norm(name)
    if not words:
        return None
    for full in _place_names(d):
        tokens = _norm(full)
        if tokens and all(_word_hit(w, t) for w, t in zip(words, tokens)) and (
                len(words) == len(tokens) if whole else len(words) <= len(tokens)):
            return full
    return None


def _name_hit(name: str, d: dict, whole: bool = False) -> bool:
    """«Египта», «в Хургаду», «Татарстан» → совпадение с городом, страной, регионом или синонимом из каталога:
    падежи не мешают. LLM иногда отвечает кодом — «AER», а пользователь — латиницей или по-разговорному:
    «Sochi», «Эмираты», «Роза Хутор», «Кубань»."""
    if name.strip().upper() == d.get("destination_id"):
        return True
    return _matched_name(name, d, whole) is not None


def _scope_label(scope: str, hit: dict) -> str:
    """Как назвать ограничение в панели: «в Россию» → «Россия», «в Татарстан» → «Татарстан», «в Адлер» → «Сочи»."""
    found = _matched_name(scope, hit)
    if found in (hit.get("country"), *(hit.get("regions") or [])):
        return found
    return hit["city"]


async def destinations(gs: GraphState) -> GraphState:
    started = time.perf_counter()
    st = gs["state"]
    brief = st["brief"]
    notes = []

    async def search(tools: Tools) -> tuple[list[dict], list[dict], set[str]]:
        found = await tools.call(
            "destinations", "search_destinations", f"направления на {rules.MONTH_NAMES[brief['month']]}",
            month=brief["month"], origin_id=None if _hotel_only(brief) else brief["origin_city"],
            trip_type=brief["trip_type"],
            min_sea_c=brief.get("min_sea_c"), min_air_c=brief.get("min_air_c"),
            max_travel_hours=brief.get("max_travel_hours"), visa_free_only=brief.get("visa_free_only", False),
            nights=brief["nights"], adults=brief["adults"], children=len(brief["children_ages"]), limit=40,
            date_out=brief.get("date_from"), pets=brief.get("pets", False),
            **({"visas": brief["visas"]} if brief.get("visas") else {}))
        everything = found["items"] + found["rejected"]
        excluded = set(brief.get("excluded_destinations") or [])
        excluded |= {d["destination_id"] for name in gs.get("exclude_names", []) for d in everything if _name_hit(name, d)}
        return ([d for d in found["items"] if d["destination_id"] not in excluded],
                [r for r in found["rejected"] if r["destination_id"] not in excluded], excluded)

    async with Tools(gs["trace"]) as tools:
        items, rejected_all, excluded = await search(tools)
        if (not items and "max_travel_hours" in brief["assumptions"]
                and brief.get("sources", {}).get("max_travel_hours") != "user"):
            # лимит дороги агент принял сам (дети, пожилые) — он мягкий: снимаем его, а не условия пользователя
            limit = brief["max_travel_hours"]
            brief["max_travel_hours"] = None
            brief["assumptions"] = [a for a in brief["assumptions"] if a != "max_travel_hours"]
            items, rejected_all, excluded = await search(tools)
            notes.append(f"С детьми или пожилыми стараюсь держать дорогу до {limit:.0f} ч, но таких вариантов нет — "
                         "показываю те, что дальше.")
    found = {"items": items}
    brief["excluded_destinations"] = sorted(excluded)
    want = gs.get("want") or brief.get("wanted_destination")
    brief["wanted_destination"] = None  # место разобрано: выбрано, не подошло или его нет в каталоге
    scoped = False
    if (guess := gs.get("guess")) and not brief.get("destination_scope") and any(
            _name_hit(guess, d, whole=True) for d in items + rejected_all):
        brief["destination_scope"] = guess  # «хочу в турцию» узнали — дальше как с «В Турцию»
    scope = brief.get("destination_scope")
    if scope and len(_norm(scope)) > 1 and not any(_name_hit(scope, d) for d in items + rejected_all):
        scope = _norm(scope)[0]  # «В Сочи Новый год» — второе слово с большой буквы оказалось не частью названия
    if scope:
        if any(_name_hit(scope, d) for d in items + rejected_all):
            # «в Сочи», «в Турцию» — только этот город или города этой страны, чужие не подмешиваем
            scoped = True
            items = [d for d in items if _name_hit(scope, d)]
            rejected_all = [r for r in rejected_all if _name_hit(scope, r)]
            # «в Россию» → «Россия», «в Адлер» → «Сочи»: в панели условий — именем из каталога, не падежом
            brief["destination_scope"] = _scope_label(scope, (items + rejected_all)[0])
            found = {"items": items}
        else:
            brief["destination_scope"] = brief["place_guess"] = None  # места нет среди направлений — ограничение не держим
            if want:
                notes.append(f"«{want[0].upper()}{want[1:]}» пока нет в каталоге — показываю, что подходит под ваши условия.")
    if scoped and len(items) == 1:  # «покажи лучше Дубай» или страна с одним подходящим городом — сразу пакеты
        chosen = items[0]
        brief["destination_id"] = chosen["destination_id"]
        st["destinations"] = [_destination_card(chosen, items, brief)]
        _step(gs, "destinations", f"выбрано по просьбе: {chosen['city']}", started)
        gs["next"] = "options"
        return gs
    if scoped and not items:
        notes += [f"{r['city']} сейчас не подходит: {r['reason']}." for r in rejected_all[:4]]

    items.sort(key=lambda d: (-hints.destination_score(d, brief), d["climate"]["rainy_days"] > 15, d["est_total_rub"]))
    eligible_items = list(items)
    items = items[:5 if scoped else 3]  # в названной стране показываем все её города, а не первые три
    _step(gs, "destinations", f"подходит {len(found['items'])}, исключено {len(excluded)}"
                              f"{', снят принятый лимит дороги' if notes and 'дорогу до' in notes[0] else ''}, "
                              f"пожелания: {', '.join(brief.get('interests') or []) or 'нет'}", started)
    if st.get("auto_pick") and items:
        # «сразу бронируй самое дешёвое» — берём лучшее направление и идём к пакетам без остановки
        brief["destination_id"] = items[0]["destination_id"]
        st["destinations"] = [_destination_card(d, items, brief) for d in items]
        gs["next"] = "options"
        return gs
    month_in = rules.MONTH_NAMES[brief["month"]]
    shown_before = bool(st.get("destinations"))  # «другие варианты» — только если уже что-то показывали
    cards = [_destination_card(d, items, brief) for d in items]
    st["destinations"], st["stage"] = cards, "destinations"
    # Необязательные карточки спрашиваем один раз, но ещё не отвеченная остаётся
    # действительной после первого ответа стопки. Уточнённые обязательные закрываем.
    st["pending_questions"] = [q for q in st.get("pending_questions", []) if
        q == "q_budget" and brief.get("budget_rub") is None and "budget_rub" not in brief.get("sources", {}) or
        q == "q_visa" and not brief.get("visas") and "visa_free_only" not in brief.get("sources", {})]
    gs["next"] = "end"
    rejected = [{"destination_id": r["destination_id"], "city": r["city"], "reason": r["reason"]} for r in rejected_all]
    blocks = [_brief_chips(brief), *({"type": "notice", "level": "info", "text": n} for n in notes)]
    if cards:
        text = (f"Вот другие варианты на {rules.MONTH_TITLES[brief['month']].lower()}." if excluded and shown_before
                else f"Вот куда стоит поехать в {month_in}.") + " Выберите направление — соберу варианты с дорогой и отелем."
        blocks.append({"type": "destination_cards", "items": cards, "rejected": rejected})
        optional = _optional_questions(brief, eligible_items)
        blocks.extend(optional)
        st["pending_questions"] = list(dict.fromkeys([*st["pending_questions"], *[q["question_id"] for q in optional]]))
    else:
        text = "Под все условия ничего не нашлось. Можно ослабить фильтры — например, порог температуры воды."
        if scoped:
            text += " Или назвать другое место — ищу только там, куда вы просили."
        elif excluded:
            text += " Или вернуть исключённые направления в панели условий."
        if rejected and not scoped:  # для названного места причины уже в заметках
            reasons = "; ".join(f"{r['city']} — {r['reason']}" for r in rejected[:4])
            blocks.append({"type": "notice", "level": "info", "text": f"Ближе всего подошли: {reasons}"})
    gs["messages"].append({"text": text, "blocks": blocks})
    return gs


def _destination_card(d: dict, items: list[dict], brief: dict) -> dict:
    c = d["climate"]
    warnings = []
    if c["rainy_days"] > 12:
        warnings.append(f"Сезон дождей: ~{c['rainy_days']:.0f} дождливых дней в месяц")
    if brief.get("budget_rub") and d["est_total_rub"] > brief["budget_rub"] * 1.15:
        warnings.append("Ориентир дороже бюджета")
    if d["visa"]["regime"] in ("evisa", "visa"):
        warnings.append(d["visa"]["note"])
    if "quiet" in (brief.get("interests") or []) and "nightlife" in d["tags"]:
        warnings.append("Бывает шумно — много баров и клубов")
    return {"destination_id": d["destination_id"], "city": d["city"], "country": d["country"],
            "why": _destination_reasons(d, items, brief), "warnings": warnings, "climate": c,
            "travel": d["travel"], "price_from_rub": d["est_total_rub"], "visa": d["visa"], "tags": d["tags"]}


def _destination_reasons(d: dict, items: list[dict], brief: dict) -> list[str]:
    """Чем направление выделяется среди найденных. Цифры климата и дороги интерфейс показывает сам."""
    c, tr, tags = d["climate"], d["travel"], d["tags"]
    reasons = hints.destination_reasons(d, brief)  # сначала — ответ на пожелания пользователя
    seas = [i["climate"]["sea_c"] for i in items if i["climate"]["sea_c"] is not None]
    if c["sea_c"] is not None and len(items) > 1 and c["sea_c"] == max(seas):
        reasons.append("Самое тёплое море из подходящих")
    if tr and len(items) > 1 and tr["hours"] == min(i["travel"]["hours"] for i in items):
        reasons.append("Ближе всех" + (" — без пересадок" if tr["stops"] == 0 else ""))
    if len(items) > 1 and d["est_total_rub"] == min(i["est_total_rub"] for i in items):
        reasons.append("Дешевле остальных вариантов")
    if c["rainy_days"] <= 3:
        reasons.append("Почти без дождей в этом месяце")
    if brief.get("children_ages") and "family" in tags:
        reasons.append("Много семейных отелей")
    if "all_inclusive" in tags:
        reasons.append("Распространено «всё включено»")
    if "diving" in tags:
        reasons.append("Хороший снорклинг и дайвинг")
    if d["visa"]["regime"] in ("none", "free"):
        reasons.append("Виза не нужна")
    elif d["visa"]["regime"] == "held":
        reasons.insert(0, d["visa"].get("note") or "Подойдёт ваша действующая виза")
    return list(dict.fromkeys(reasons))[:4] or ["Подходит по климату и дороге"]


def _item(kind: str, ref_id: str, title: str, start: str, end: str, price: int, details: dict) -> dict:
    return {"kind": kind, "ref_id": ref_id, "title": title, "start_at": start, "end_at": end,
            "price_rub": price, "details": details}


# что ещё знаем про настоящий рейс из Aviasales — витрина показывает перевозчика и ссылку на билет
SEGMENT_EXTRA = ("source", "carrier", "booking_url", "found_at", "demo_fields", "price_note")


def _segment_details(seg: dict) -> dict:
    return {"mode": seg["kind"], "stops": seg["stops"], "baggage": seg["baggage"],
            "duration_min": seg["duration_min"], "via": seg.get("via"), "layover_min": seg.get("layover_min", 0),
            **{k: seg[k] for k in SEGMENT_EXTRA if seg.get(k) is not None}}


# что ещё знаем про настоящий отель (Островок, OpenStreetMap) — витрина показывает адрес, район, сайт и ссылки
HOTEL_PRICE = {"ostrovok": "настоящие: выдача Островка на эти даты", "osm": "демо"}
HOTEL_EXTRA = ("kind", "address", "website", "osm_url", "district", "district_note", "to_lift_m", "source",
               "price_note", "demo_fields", "booking_url")


def _hotel_title(hotel: dict) -> str:
    return hotel["name"] + (f" {hotel['stars']}★" if hotel["stars"] else "")


def _hotel_only(brief: dict) -> bool:
    return brief.get("transport") == "none"


def _assemble(brief: dict, transport: dict, hotels: list[dict], transfers: list[dict], *, pairs=None) -> list[dict]:
    """Все сочетания туда × обратно × тариф отеля. Отбрасываются только пакеты с fail.
    Только отель («доберёмся сами») — пакет из одного проживания, без дороги и трансферов."""
    has_kids = bool(brief["children_ages"])
    legs = [(None, None)] if _hotel_only(brief) else (pairs if pairs is not None else transport_choice.allowed_legs(transport, brief))
    combos = []
    for (out, back), hotel in product(legs, hotels):
        check_in = date.fromisoformat(brief["date_from"])
        if out and out["kind"] == "train":
            check_in = max(check_in, datetime.fromisoformat(out["arrive_at"]).date())
        check_out = check_in + timedelta(days=brief["nights"])
        tz = datetime.fromisoformat(out["arrive_at"]).tzinfo if out else ZoneInfo(hotel["tz"])
        for rate in hotel["rates"]:
            h_start = datetime.combine(check_in, dtime.fromisoformat(hotel["checkin_time"]), tz).isoformat()
            h_end = datetime.combine(check_out, dtime.fromisoformat(hotel["checkout_time"]), tz).isoformat()
            stay = _item("hotel", rate["rate_id"], _hotel_title(hotel), h_start, h_end,
                         rate["total_rub"], {"hotel_id": hotel["hotel_id"], "stars": hotel["stars"],
                                             "rating": hotel["rating"], "meal": rate["meal"], "room": rate["room"],
                                             "cancellation": rate["cancellation"],
                                             "free_cancel_until": rate.get("free_cancel_until"),
                                             "to_beach_m": hotel["to_beach_m"], "kids_friendly": hotel["kids_friendly"],
                                             "checkin_time": hotel["checkin_time"],
                                             "checkout_time": hotel["checkout_time"],
                                             **{k: hotel[k] for k in HOTEL_EXTRA if hotel.get(k) is not None}})
            if out is None:
                items = [stay]
            else:
                transfer = next(t for t in transfers if t["kind"] == ("taxi" if has_kids or hotel["stars"] >= 4
                                                                      else "shuttle"))
                items = [
                    _item("outbound", out["id"], f"{'Рейс' if out['kind'] == 'flight' else 'Поезд'} туда",
                          out["depart_at"], out["arrive_at"], out["price_rub"], _segment_details(out)),
                    _item("transfer_in", transfer["transfer_id"], f"Трансфер ({transfer['kind']})", out["arrive_at"],
                          out["arrive_at"], transfer["price_rub"], {"duration_min": transfer["duration_min"]}),
                    stay,
                    _item("transfer_out", transfer["transfer_id"], f"Трансфер ({transfer['kind']})",
                          back["depart_at"], back["depart_at"], transfer["price_rub"],
                          {"duration_min": transfer["duration_min"]}),
                    _item("return", back["id"], f"{'Рейс' if back['kind'] == 'flight' else 'Поезд'} обратно",
                          back["depart_at"], back["arrive_at"], back["price_rub"], _segment_details(back)),
                ]
            result = checks.check_bundle(items, has_kids)
            if any(c["status"] == "fail" for c in result):
                continue
            combos.append({"items": items, "checks": result, "total_rub": sum(i["price_rub"] for i in items),
                           "hotel": hotel, "rate": rate, "out": out, "back": back})
    return combos


def _road_hours(combo: dict) -> float:
    return sum(seg["duration_min"] for seg in (combo["out"], combo["back"]) if seg) / 60


# Штрафы за неудобства. С детьми ночной прилёт и долгое ожидание заселения — почти всегда плохой выбор.
CHECK_PENALTY = {"night_arrival": (0.08, 0.3), "arrival_vs_checkin": (0.08, 0.2), "checkout_vs_departure": (0.08, 0.12)}
NOT_FOR_KIDS_PENALTY = 0.25
OVER_BUDGET_K = 0.6  # 20 % сверх бюджета — минус 0.12, вдвое дороже — минус 0.6
MIXED_MODES_PENALTY = 0.15  # туда самолётом, обратно сутки поездом — так не планируют, если поезд не просили


def _penalty(combo: dict, brief: dict) -> float:
    kids, sensitive = bool(brief.get("children_ages")), hints.sensitive(brief)
    interests = brief.get("interests") or []
    penalty = sum(CHECK_PENALTY.get(c["code"], (0.05, 0.05))[sensitive] for c in combo["checks"] if c["status"] == "warn")
    if kids and not combo["hotel"]["kids_friendly"]:
        penalty += NOT_FOR_KIDS_PENALTY
    out, back = combo["out"], combo["back"]
    if out and back and out["kind"] != back["kind"]:
        penalty += MIXED_MODES_PENALTY
    if "direct_flight" in interests and out:
        penalty += 0.15 * ((out["stops"] > 0) + (back["stops"] > 0))
    if "romantic" in interests and not kids and combo["hotel"]["adults_only"]:
        penalty -= 0.1  # отель только для взрослых — плюс для медового месяца
    budget = brief.get("budget_rub")
    if budget and combo["total_rub"] > budget:
        penalty += OVER_BUDGET_K * (combo["total_rub"] - budget) / budget
    return penalty


def _score(combo: dict, lo: int, hi: int, brief: dict) -> float:
    w = brief.get("weights") or {}
    price = 1 - (combo["total_rub"] - lo) / max(1, hi - lo)
    travel = max(0.0, 1 - _road_hours(combo) / 30)
    meal = MEAL_SCORE[combo["rate"]["meal"]] if brief.get("trip_type") == "beach" else 0.5
    cancel = 1.0 if combo["rate"]["cancellation"] == "free" else 0.0
    score = (w.get("price", .35) * price + w.get("travel_time", .2) * travel + w.get("meal", .1) * meal
             + w.get("cancellation", .1) * cancel + w.get("location", .15) * _location(combo["hotel"], brief))
    return round(score + _district_fit(combo["hotel"], brief) - _penalty(combo, brief), 3)


def _location(hotel: dict, brief: dict) -> float:
    """0..1: в горах — близость подъёмника, у моря — близость пляжа, иначе — оценка гостей, если она есть."""
    lift, beach_m = hotel.get("to_lift_m"), hotel["to_beach_m"]
    if lift is not None and brief.get("trip_type") == "mountains":
        return 1 - min(lift, 3000) / 3000
    if beach_m is not None:
        return 1 - min(beach_m, 1500) / 1500
    return (hotel["rating"] or 7.0) / 10


DISTRICT_FIT = 0.06  # за каждое совпадение пожелания с характером района, не больше двух


def _district_fit(hotel: dict, brief: dict) -> float:
    """Район под запрос: с детьми — семейные Адлер и Сириус, «тусовки» — центр, «тихо» — Хоста или Дагомыс."""
    tags = set(hotel.get("district_tags") or [])
    wanted = set(brief.get("interests") or []) | ({"family"} if brief.get("children_ages") else set())
    if brief.get("trip_type") == "mountains":
        wanted.add("ski")
    return DISTRICT_FIT * min(2, len(tags & wanted))


def _comfort(combo: dict, brief: dict) -> float:
    hotel, rate = combo["hotel"], combo["rate"]
    # у настоящих отелей из OSM нет оценок гостей — считаем по звёздам и расположению, оценку не выдумываем
    quality = hotel["rating"] / 2 if hotel["rating"] is not None else 3.5 + 2 * _location(hotel, brief)
    baggage = combo["out"]["baggage"] if combo["out"] else 1
    # комфорт — это и дорога: сутки в поезде обратно не делают вариант «комфортным», даже с пятью звёздами
    return (hotel["stars"] + quality + MEAL_SCORE[rate["meal"]] * 2 + (rate["cancellation"] == "free") + baggage
            - _road_hours(combo) / 8 - 4 * _penalty(dict(combo, total_rub=0), brief))  # бюджет тут не штрафуем


def _prefer(pool: list[dict], *filters) -> list[dict]:
    """Сужает выбор фильтрами по очереди, пока что-то остаётся: «лучше в бюджете, но если нет — что есть»."""
    for f in filters:
        narrowed = [c for c in pool if f(c)]
        if narrowed:
            pool = narrowed
    return pool


def pick_bundles(combos: list[dict], brief: dict) -> dict[str, dict]:
    lo, hi = min(c["total_rub"] for c in combos), max(c["total_rub"] for c in combos)
    for c in combos:
        c["score"] = _score(c, lo, hi, brief)
        c["comfort"] = _comfort(c, brief)
    kids, budget = bool(brief.get("children_ages")), brief.get("budget_rub")
    for_kids = (lambda c: c["hotel"]["kids_friendly"]) if kids else (lambda c: True)
    no_night = ((lambda c: not any(ch["code"] == "night_arrival" for ch in c["checks"]))
                if hints.sensitive(brief) else (lambda c: True))

    no_warn = lambda c: all(ch["status"] == "ok" for ch in c["checks"])  # noqa: E731

    def other_hotel(*taken):  # три варианта — три разных отеля, если есть из чего выбрать
        ids = {c["hotel"]["hotel_id"] for c in taken}
        return lambda c: c["hotel"]["hotel_id"] not in ids

    cheapest = min(combos, key=lambda c: c["total_rub"])
    rest = [c for c in combos if c is not cheapest] or combos
    balanced = max(_prefer(rest, for_kids, no_night, lambda c: not budget or c["total_rub"] <= budget,
                           other_hotel(cheapest)),
                   key=lambda c: c["score"])
    # «Комфортный» обязан быть комфортнее «Оптимального» — иначе метка врёт
    others = [c for c in rest if c is not balanced] or rest
    better = [c for c in others if c["comfort"] > balanced["comfort"]] or others
    comfort = max(_prefer(better, for_kids, no_night, no_warn, lambda c: not budget or c["total_rub"] <= budget * 1.3,
                          other_hotel(cheapest, balanced)),
                  key=lambda c: (c["comfort"], -c["total_rub"]))
    picks = {"cheapest": cheapest, "balanced": balanced, "comfort": comfort}
    available = {c["out"]["kind"] for c in combos if c.get("out")}
    shown = {c["out"]["kind"] for c in picks.values() if c.get("out")}
    if available == {"flight", "train"} and len(shown) < 2:
        missing = (available - shown).pop()
        pool = [c for c in combos if c["out"]["kind"] == missing]
        balanced = max(_prefer(pool, for_kids, no_night, lambda c: not budget or c["total_rub"] <= budget,
                              other_hotel(cheapest)), key=lambda c: c["score"])
        rest = [c for c in combos if c is not cheapest and c is not balanced] or combos
        better = [c for c in rest if c["comfort"] > balanced["comfort"]] or rest
        comfort = max(_prefer(better, for_kids, no_night, no_warn, lambda c: not budget or c["total_rub"] <= budget * 1.3,
                              other_hotel(cheapest, balanced)), key=lambda c: (c["comfort"], -c["total_rub"]))
        picks.update(balanced=balanced, comfort=comfort)
    return picks


WEIGHT_NAMES = {"price": "цена", "travel_time": "время в пути", "location": "близость к пляжу", "meal": "питание",
                "cancellation": "гибкая отмена", "weather": "погода"}


def _trip_facts(brief: dict, city: str) -> dict:
    kids = brief.get("children_ages") or []
    weights = brief.get("weights") or {}
    top = sorted(weights, key=lambda k: -weights[k])[:2] if weights else ["price", "travel_time"]
    return {"кто": f"{brief['adults']} взрослых" + (f", дети: {', '.join(map(str, kids))} лет" if kids else ""),
            "питомец": bool(brief.get("pets")), "направление": city, "ночей": brief["nights"],
            "бюджет_руб": brief.get("budget_rub") or "не задан", "важнее_всего": [WEIGHT_NAMES.get(k, k) for k in top],
            "пожелания": hints.labels(brief.get("interests") or []) or "нет"}


def _baggage_unknown(seg: dict) -> bool:
    """У рейсов из кэша Travelpayouts признака багажа нет — не выдаём незнание за «без багажа»."""
    return "baggage" in (seg.get("demo_fields") or [])


def _segment_facts(seg: dict) -> dict:
    dep, arr = datetime.fromisoformat(seg["depart_at"]), datetime.fromisoformat(seg["arrive_at"])
    facts = {"вид": "рейс" if seg["kind"] == "flight" else "поезд", "отправление": f"{dep:%d.%m %H:%M}",
             "прибытие": f"{arr:%H:%M}", "в_пути": f"{seg['duration_min'] // 60} ч {seg['duration_min'] % 60} мин",
             "пересадок": seg["stops"],
             "багаж": "нет данных" if _baggage_unknown(seg) else ("включён" if seg["baggage"] else "нет")}
    if seg["stops"]:
        facts["ожидание_пересадки"] = f"{seg.get('layover_min', 0) // 60} ч"
    return facts


def _bundle_facts(label: str, combo: dict, brief: dict) -> dict:
    hotel, rate = combo["hotel"], combo["rate"]
    budget = brief.get("budget_rub")
    cancel = "невозвратный тариф"
    if rate["cancellation"] == "free":
        until = rate.get("free_cancel_until")
        cancel = "бесплатная отмена" + (f" до {datetime.fromisoformat(until):%d.%m}" if until else "")
    return {
        "название": LABEL_TITLES[label],
        "цена_всего_руб": combo["total_rub"],
        "сверх_бюджета_руб": max(0, combo["total_rub"] - budget) if budget else 0,
        "туда": _segment_facts(combo["out"]) if combo["out"] else "добираются сами",
        "обратно": _segment_facts(combo["back"]) if combo["back"] else "добираются сами",
        "отель": {"название": hotel["name"], "звёзд": hotel["stars"] or "не указаны",
                  "оценка_гостей": hotel["rating"] if hotel["rating"] is not None else "нет данных",
                  "питание": MEAL_NAMES[rate["meal"]], "номер": rate["room"], "до_пляжа_м": hotel["to_beach_m"],
                  "до_подъёмника_м": hotel.get("to_lift_m"), "район": hotel.get("district"),
                  "о_районе": hotel.get("district_note"),
                  "подходит_детям": hotel["kids_friendly"], "отмена": cancel},
        "цены": HOTEL_PRICE.get(hotel.get("source"), "синтетические"),
        "предупреждения": [c["message"] for c in combo["checks"] if c["status"] != "ok"],
    }


def _explain(label: str, combo: dict, brief: dict) -> dict:
    hotel, rate, out = combo["hotel"], combo["rate"], combo["out"]
    why = [{"cheapest": "Минимальная цена среди вариантов, где всё стыкуется",
            "balanced": "Лучший баланс цены и удобства по вашим приоритетам",
            "comfort": "Лучший отель и питание из найденных"}[label]]
    if rate["meal"] in ("AI", "HB"):
        why.append(f"{MEAL_NAMES[rate['meal']].capitalize()} — не думать о еде")
    if hotel["to_beach_m"] is not None and hotel["to_beach_m"] <= 300:
        why.append(f"Море в {hotel['to_beach_m']} м от отеля")
    if hotel.get("to_lift_m") is not None and hotel["to_lift_m"] <= 700 and brief.get("trip_type") == "mountains":
        why.append(f"Подъёмник в {hotel['to_lift_m']} м — на склон пешком")
    if _district_fit(hotel, brief) and hotel.get("district"):
        why.append(f"Район {hotel['district']}: {hotel['district_note'][0].lower()}{hotel['district_note'][1:]}")
    if hotel["rating"] is not None and hotel["rating"] >= 8.5:
        why.append(f"Высокий рейтинг гостей — {hotel['rating']}")
    if brief.get("children_ages") and hotel["kids_friendly"]:
        # у отелей из OSM это оценка по типу жилья и району, а не отметка самого отеля — так и говорим
        why.append("Подходит семье — по типу жилья и району" if "kids_friendly" in (hotel.get("demo_fields") or [])
                   else "Отель для семей с детьми")
    if "romantic" in (brief.get("interests") or []) and hotel["adults_only"]:
        why.append("Отель только для взрослых — тихо и романтично")
    if out and out["stops"] == 0 and 7 <= datetime.fromisoformat(out["depart_at"]).hour <= 20:
        why.append("Прямой дневной поезд" if out["kind"] == "train" else "Прямой дневной рейс")
    if rate["cancellation"] == "free":
        why.append("Бесплатная отмена")
    tradeoffs = []
    if rate["cancellation"] == "non_refundable":
        tradeoffs.append("Невозвратный тариф — дешевле, но деньги не вернуть")
    if out and not out["baggage"] and not _baggage_unknown(out):
        tradeoffs.append("Тариф без багажа")
    if hotel["to_beach_m"] and hotel["to_beach_m"] > 500:
        tradeoffs.append("Далеко от пляжа")
    if hotel.get("to_lift_m") and hotel["to_lift_m"] > 1500 and brief.get("trip_type") == "mountains":
        tradeoffs.append(f"До подъёмника {hotel['to_lift_m'] / 1000:.1f} км — нужен автобус или такси".replace(".", ","))
    if 0 < hotel["stars"] <= 3:
        tradeoffs.append("Простой отель")
    elif hotel.get("kind") in ("guest_house", "hostel"):
        tradeoffs.append("Гостевой дом — проще отеля, обычно без питания")
    if out and out["stops"]:
        tradeoffs.append(f"Пересадка, ожидание {out.get('layover_min', 0) // 60} ч")
    back = combo["back"]
    if out and back and out["kind"] != back["kind"]:
        tradeoffs.append(f"Обратно {'поездом' if back['kind'] == 'train' else 'самолётом'} — "
                         f"{back['duration_min'] // 60} ч в пути")
    if brief.get("children_ages") and not hotel["kids_friendly"]:
        tradeoffs.append("Отель не ориентирован на детей")
    risks = [c["message"] for c in combo["checks"] if c["status"] == "warn"]
    if brief.get("budget_rub") and combo["total_rub"] > brief["budget_rub"]:
        risks.append(f"Выше бюджета на {combo['total_rub'] - brief['budget_rub']:,} ₽".replace(",", " "))
    return {"why": why, "tradeoffs": tradeoffs, "risks": risks}


SHORTLIST, CHEAPEST_KEPT = 60, 12


def _shortlist(hotels: list[dict], brief: dict) -> list[dict]:
    """В подробной локации сотни отелей — пакеты собираем из самых дешёвых и самых подходящих по району,
    расположению и звёздам: перебор всех сочетаний с рейсами занял бы секунды без пользы."""
    if len(hotels) <= SHORTLIST:
        return hotels
    by_price = sorted(hotels, key=lambda h: min(r["total_rub"] for r in h["rates"]))
    fit = sorted(hotels, key=lambda h: -(_district_fit(h, brief) * 10 + _location(h, brief) + h["stars"] * 0.2
                                         + (h["kids_friendly"] and bool(brief.get("children_ages")))))
    picked = {h["hotel_id"]: h for h in by_price[:CHEAPEST_KEPT]}
    for h in fit:
        if len(picked) >= SHORTLIST:
            break
        picked.setdefault(h["hotel_id"], h)
    return list(picked.values())


async def _combos_for(tools: Tools, brief: dict, day: str, node: str = "options") -> list[dict]:
    """Все состыкованные пакеты на дату заезда day: рейсы, отели, трансферы из parsing → сборка и проверки."""
    b = dict(brief, date_from=day)
    label = "" if day == brief["date_from"] else f" на {date.fromisoformat(day):%d.%m}"
    transport, transfers = {"outbound": [], "return": []}, []
    if not _hotel_only(b):  # «доберёмся сами» — дорогу и трансферы не ищем
        transport = await tools.call(node, "search_transport", "рейсы и поезда" + label, origin_id=b["origin_city"],
                                     destination_id=b["destination_id"], date_out=day, nights=b["nights"],
                                     adults=b["adults"], children=len(b["children_ages"]))
        transfers = await tools.call(node, "search_transfers", "трансферы", destination_id=b["destination_id"])
    if _hotel_only(b):
        groups = {day: [(None, None)]}
    else:
        # date_out всегда остаётся датой отправления. Ночной поезд не съедает
        # оплаченную ночь: отель на дату приезда, обратный сегмент после всех ночей.
        start = date.fromisoformat(day)
        shifts = {max(0, (datetime.fromisoformat(s["arrive_at"]).date() - start).days)
                  for s in transport["outbound"] if s["kind"] == "train" and b.get("transport_mode") != "flight" and
                  (b.get("transport_mode") == "train" or transport_choice._eligible([s], b))}
        for shift in sorted(shifts - {0}):
            shifted = await tools.call(node, "search_transport", f"возврат после {b['nights']} ночей в отеле",
                origin_id=b["origin_city"], destination_id=b["destination_id"], date_out=day,
                nights=b["nights"] + shift, adults=b["adults"], children=len(b["children_ages"]))
            transport["return"] += shifted["return"]
        pairs = transport_choice.allowed_legs(transport, b)
        groups = {}
        for out, back in pairs:
            hotel_day = max(start, datetime.fromisoformat(out["arrive_at"]).date()).isoformat() if out["kind"] == "train" else day
            groups.setdefault(hotel_day, []).append((out, back))
    combos = []
    for hotel_day, pairs in groups.items():
        hotels = await tools.call(node, "search_hotels", "отели" + label, destination_id=b["destination_id"],
                                  check_in=hotel_day, nights=b["nights"], adults=b["adults"],
                                  children_ages=b["children_ages"], pets=b.get("pets", False))
        combos += _assemble(b, transport, _shortlist(hotels, b), transfers, pairs=pairs)
    return combos


FIT_SHIFTS = (1, -1, 2, -2, 3, -3)  # насколько агент сам двигает даты, чтобы уложиться в бюджет


def _road_rub(combo: dict) -> int:
    return sum(i["price_rub"] for i in combo["items"] if i["kind"] != "hotel")


async def _fit_budget(tools: Tools, brief: dict, picks: dict) -> dict | None:
    """«Оптимальный» дороже бюджета → агент сам перебирает соседние даты (рейсы и тарифы отелей на них)
    и ищет дату, где «Оптимальный» укладывается. Ближайший сдвиг важнее, при равном — лучшая оценка."""
    budget, start = brief["budget_rub"], date.fromisoformat(brief["date_from"])
    found = []
    for shift in FIT_SHIFTS:
        day = start + timedelta(days=shift)
        if day < date.today() + timedelta(days=3) or day.month != start.month:
            continue  # «в ноябре» должно остаться ноябрём
        combos = await _combos_for(tools, brief, day.isoformat(), node="budget_fit")
        if not combos:
            continue
        shifted = dict(brief, date_from=day.isoformat())
        alt = pick_bundles(combos, shifted)
        if alt["balanced"]["total_rub"] <= budget:
            found.append((abs(shift), -alt["balanced"]["score"], shift, day, alt))
    if not found:
        return None
    _, _, shift, day, alt = min(found, key=lambda f: f[:2])
    old, new = picks["balanced"], alt["balanced"]
    parts = []
    for name, before, after in (("дорога", _road_rub(old), _road_rub(new)),
                                ("отель", old["rate"]["total_rub"], new["rate"]["total_rub"])):
        if after != before:
            parts.append(f"{name} {'−' if after < before else '+'}{abs(after - before):,} ₽".replace(",", " "))
    return {"shift": shift, "day": day, "picks": alt, "old": old["total_rub"], "new": new["total_rub"],
            "parts": ", ".join(parts), "tried": len(FIT_SHIFTS)}


def _rub(n: int) -> str:
    return f"{n:,} ₽".replace(",", " ")


def _days(n: int) -> str:
    return f"{n} {'день' if n == 1 else 'дня' if n < 5 else 'дней'}"


async def options(gs: GraphState) -> GraphState:
    st = gs["state"]
    st["pending_questions"] = []
    brief = st["brief"]
    dest_id = brief["destination_id"]
    notes: list[dict] = []
    async with Tools(gs["trace"]) as tools:
        combos = await _combos_for(tools, brief, brief["date_from"])
        if (not combos and not _hotel_only(brief) and brief.get("max_travel_hours")
                and "max_travel_hours" in brief["assumptions"]
                and brief.get("sources", {}).get("max_travel_hours") != "user"):
            # Карточка направления может оценивать перелёт, а человек выбрать
            # поезд. Сначала ищем короткую дорогу, затем ослабляем только своё
            # допущение, если реальные плечи не дали ни одного пакета.
            limit = brief["max_travel_hours"]
            relaxed = await _combos_for(tools, dict(brief, max_travel_hours=None), brief["date_from"])
            if relaxed:
                combos = relaxed
                brief["max_travel_hours"] = None
                brief["assumptions"] = [a for a in brief["assumptions"] if a != "max_travel_hours"]
                notes.append({"type": "notice", "level": "info",
                              "text": f"Старался подобрать дорогу до {limit:.0f} ч, но таких состыкованных "
                                      "вариантов нет — снял своё допущение и показываю более долгую дорогу."})
        started = time.perf_counter()
        picks = pick_bundles(combos, brief) if combos else None
        fit = None
        if picks and brief.get("budget_rub") and picks["balanced"]["total_rub"] > brief["budget_rub"]:
            fit = await _fit_budget(tools, brief, picks)
            _step(gs, "budget_fit", f"«Оптимальный» дороже бюджета — проверил соседние даты: "
                                    + (f"на {fit['day']:%d.%m} укладывается ({_rub(fit['new'])})" if fit
                                       else "в бюджет не укладывается"), started)

    started = time.perf_counter()
    previous = {b["label"]: b for b in st.get("bundles", [])}
    if not combos:
        st["bundles"], st["stage"] = [], "options"
        gs["messages"].append({"text": "Не получилось собрать ни одного состыкованного варианта на эти даты. "
                                       "Попробуйте сдвинуть даты или выбрать другое направление.", "blocks": []})
        return gs

    if fit and "date_from" in brief["assumptions"]:
        # дату агент выбрал сам — двигает её сам и говорит об этом
        brief["date_from"], picks = fit["day"].isoformat(), fit["picks"]
        notes.append({"type": "notice", "level": "info",
                      "text": f"Сдвинул вылет на {fit['day']:%d.%m}: так «Оптимальный» укладывается в бюджет — "
                              f"{_rub(fit['new'])} вместо {_rub(fit['old'])}"
                              + (f" ({fit['parts']})" if fit["parts"] else "") + "."})
    elif fit:
        # дату назвал пользователь — не трогаем, только предлагаем
        later = "позже" if fit["shift"] > 0 else "раньше"
        notes.append({"type": "notice", "level": "info",
                      "text": f"Если поехать на {_days(abs(fit['shift']))} {later} ({fit['day']:%d.%m}), «Оптимальный» "
                              f"уложится в бюджет: {_rub(fit['new'])} вместо {_rub(fit['old'])}"
                              + (f" ({fit['parts']})" if fit["parts"] else "")
                              + f". Напишите «на {_days(abs(fit['shift']))} {later}» — пересоберу."})
    _step(gs, "options", f"собрано {len(combos)} состыкованных пакетов, выбрано 3", started)
    city = next((d["city"] for d in st["destinations"] if d["destination_id"] == dest_id), dest_id)
    templates = {k: _explain(k, c, brief) for k, c in picks.items()}
    ex = await explain(_trip_facts(brief, city), {k: _bundle_facts(k, c, brief) for k, c in picks.items()},
                       templates)
    gs["trace"].append(ex.trace)

    bundles = []
    for label in ("cheapest", "balanced", "comfort"):
        c = picks[label]
        bundles.append({"bundle_id": f"b_{dest_id}_{brief['date_from']}_{label}", "label": label,
                        "title": LABEL_TITLES[label], "total_rub": c["total_rub"], "score": c["score"],
                        "items": c["items"], "checks": c["checks"], "explanation": ex.explanations[label]})

    by_mode = {c["out"]["kind"]: label for label, c in picks.items() if c.get("out")}
    if {"train", "flight"} <= by_mode.keys():
        train_label, plane_label = by_mode["train"], by_mode["flight"]
        train_bundle = next(b for b in bundles if b["label"] == train_label)
        plane_bundle = next(b for b in bundles if b["label"] == plane_label)
        reason = transport_choice.comparison(train_bundle, plane_bundle)
        train_bundle["explanation"]["why"].append(reason)
        templates[train_label]["why"].append(reason)
    blocks: list[dict] = [_brief_chips(brief), *notes]
    if gs["replan"] and previous:
        changes = []
        for b in bundles:
            old = previous.get(b["label"])
            if old and old["total_rub"] != b["total_rub"]:
                changes.append({"field": b["label"], "label": b["title"],
                                "before": f"{old['total_rub']:,} ₽".replace(",", " "),
                                "after": f"{b['total_rub']:,} ₽".replace(",", " ")})
        blocks.append({"type": "plan_diff", "changes": changes})
    blocks.append({"type": "bundle_comparison", "items": bundles})
    st["bundles"], st["stage"], st["selected_bundle_id"] = bundles, "options", None
    text = (f"Пересобрал варианты, направление то же — {city}." if gs["replan"]
            else f"{city}: подобрал три отеля на ваши даты, дорогу вы берёте на себя." if _hotel_only(brief)
            else f"{city}: собрал три варианта, дорога, трансфер и отель уже состыкованы.")
    fallback_text = text + " " + "; ".join(f"{LABEL_TITLES[k]}: {templates[k]['why'][0]}" for k in templates)
    if ex.summary:
        text += f" {ex.summary}"
    if any(c["hotel"].get("source") == "ostrovok" for c in picks.values()):
        text += " Отели и цены — живая выдача Островка на ваши даты, у каждого отеля ссылка на номер."
    if any(c["hotel"].get("source") == "osm" for c in picks.values()):
        text += " Отели настоящие (OpenStreetMap), а цены и наличие — демо: открытых данных о них нет."
    if pick := st.get("auto_pick"):
        chosen = next(b for b in bundles if b["label"] == pick)
        st["selected_bundle_id"], st["stage"], st["auto_pick"] = chosen["bundle_id"], "cart", None
        text += f" Как вы просили, {_in_cart(chosen)}"
    gs["messages"].append({"text": text, "blocks": blocks, "fallback_text": fallback_text})
    return gs


def _in_cart(bundle: dict) -> str:
    price = f"{bundle['total_rub']:,}".replace(",", " ")
    return (f"положил «{bundle['title']}» за {price} ₽ в корзину. Оплачиваю только после вашего подтверждения — "
            "проверьте и нажмите «Оплатить».")


async def picked(gs: GraphState) -> GraphState:
    st = gs["state"]
    bundle = next((b for b in st["bundles"] if b["bundle_id"] == st["selected_bundle_id"]), None)
    if bundle is None:
        gs["messages"].append({"text": "Не нашёл этот вариант — выберите из предложенных.", "blocks": []})
        return gs
    st["stage"] = "cart"
    gs["messages"].append({"text": _in_cart(bundle)[0].upper() + _in_cart(bundle)[1:], "blocks": []})
    return gs


async def answer_question(gs: GraphState) -> GraphState:
    st, question = gs["state"], gs["question"] or ""
    brief = st["brief"]
    if st.get("bundles") and contrast.asks_why_not(question):
        started = time.perf_counter()
        async with Tools(gs["trace"]) as tools:
            hotels = await tools.call("answer", "search_hotels", "все отели направления — сравнить с выбранным",
                                      destination_id=brief["destination_id"], check_in=brief["date_from"],
                                      nights=brief["nights"], adults=brief["adults"],
                                      children_ages=brief["children_ages"], pets=brief.get("pets", False))
        if text := contrast.why_not(question, st["bundles"], hotels, brief.get("trip_type") == "mountains"):
            _step(gs, "answer", "сравнил названный отель с «Оптимальным» по данным", started)
            gs["messages"].append({"text": text, "blocks": []})
            return gs
    text, trace, fallback = await answer(question, st)
    gs["trace"].append(trace)
    gs["messages"].append({"text": text, "blocks": [], "fallback_text": fallback})
    return gs


def _route(gs: GraphState) -> str:
    return gs["next"]


def build_graph():
    g = StateGraph(GraphState)
    nodes = {"greet": greet, "clarify": clarify, "destinations": destinations, "options": options,
             "picked": picked, "unclear": unclear, "answer": answer_question}
    g.add_node("apply_event", apply_event)
    for name, fn in nodes.items():
        g.add_node(name, fn)
        if name != "destinations":
            g.add_edge(name, END)
    # «покажи лучше Дубай»: узел направлений выбрал место сам — сразу собираем пакеты
    g.add_conditional_edges("destinations", lambda gs: gs["next"], {"options": "options", "end": END})
    g.add_edge(START, "apply_event")
    g.add_conditional_edges("apply_event", _route, {n: n for n in nodes})
    return g.compile()


GRAPH = build_graph()
