"""Граф агента на LangGraph. Разбор текста — LLM с откатом на правила (understand.py), данные — из travel-mcp.

Ход: apply_event → (greet | clarify | destinations | options | picked | unclear) → END.
"""

import time
from datetime import date, datetime, time as dtime, timedelta
from itertools import product
from typing import Any, TypedDict
from zoneinfo import ZoneInfo

from langgraph.graph import END, START, StateGraph

from agent import checks, contrast, hints, rules
from agent.answer import answer
from agent.explain import explain
from agent.tools import Tools
from agent.understand import understand

SLOT_BY_QUESTION = {"q_origin": "origin_city", "q_month": "month", "q_nights": "nights"}
# смена этих полей меняет набор подходящих направлений — выбранное направление сбрасываем
DESTINATION_KEYS = {"month", "origin_city", "trip_type", "min_sea_c", "min_air_c", "max_travel_hours",
                    "visa_free_only", "excluded_destinations", "destination_scope"}
# пожелания про место (дайвинг, тусовки) меняют выбор направления; про пакет (всё включено) — только пакеты
PLACE_INTERESTS = {"romantic", "nightlife", "diving", "quiet", "shopping", "food", "culture", "nature"}


def _resets_destination(brief: dict, patch: dict, current: dict | None = None) -> bool:
    added = set(patch.get("interests") or []) - set(brief.get("interests") or [])
    keys = DESTINATION_KEYS & patch.keys()
    if current and patch.get("trip_type") in current.get("tags", []):
        keys.discard("trip_type")  # «тоже у моря» про Сочи — то же место, тип отдыха лишь уточнился
    return bool(keys) or bool(added & PLACE_INTERESTS)
DEFAULTS = {"origin_city": "MOW", "nights": 7}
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


def _merge(brief: dict, patch: dict, assumed: bool = False) -> None:
    for key, value in patch.items():
        brief[key] = value
        if assumed:
            brief["assumptions"] = sorted(set(brief["assumptions"]) | {key})
        elif key in brief["assumptions"]:
            brief["assumptions"] = [a for a in brief["assumptions"] if a != key]
    if brief.get("trip_type") == "beach":
        brief["min_sea_c"] = brief.get("min_sea_c") or 24.0
        brief["min_air_c"] = brief.get("min_air_c") or 25.0
    if patch.get("month") and "date_from" not in patch:
        brief["date_from"] = rules.default_date_from(patch["month"])
        brief["assumptions"] = sorted(set(brief["assumptions"]) | {"date_from"})
    if patch.get("date_from") and brief.get("month") != int(patch["date_from"][5:7]):
        brief["month"] = int(patch["date_from"][5:7])  # дата без месяца (так отвечает LLM) — месяц берём из даты
    if "children_ages" in patch and "adults" not in patch and "adults" not in brief["assumptions"]:
        brief["assumptions"] = sorted(set(brief["assumptions"]) | {"adults"})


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
            gs["guess"] = res.place_guess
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
        _merge(brief, patch)
        _merge(brief, res.assumed, assumed=True)
        hints.apply(brief, patch)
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
            slot = SLOT_BY_QUESTION.get(action.get("question_id"), "")
            value = None
            if kind == "answer_question" and action.get("option_ids"):
                value = action["option_ids"][0]
                value = int(value) if slot in ("month", "nights") else value
            elif kind == "answer_question" and action.get("free_text"):
                res = await understand(action["free_text"], brief, gs["history"])
                gs["trace"].append(res.trace)
                gs["notes"] += res.notes
                value = res.patch.get(slot)
                if slot == "origin_city" and value is None:
                    # ответ «Владивосток» на «Откуда летим?» модель принимает за направление
                    value = rules.parse_text(action["free_text"]).get("origin_city")
                if slot == "month" and value is None and res.patch.get("date_from"):
                    _merge(brief, {"date_from": res.patch["date_from"]})
                    value = int(res.patch["date_from"][5:7])
            if value is None and slot in DEFAULTS:
                _merge(brief, {slot: DEFAULTS[slot]}, assumed=True)
            elif value is not None:
                _merge(brief, {slot: value})
            st["pending_questions"] = [q for q in st["pending_questions"] if q != action.get("question_id")]
        elif kind == "select_destination":
            brief["destination_id"], brief["wanted_destination"] = action.get("destination_id"), None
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
            hints.apply(brief, patch)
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
    return {"type": "brief_summary", "chips": chips}


def _question(slot: str) -> dict:
    if slot == "origin_city":
        return {"type": "question_card", "question_id": "q_origin", "slot": slot, "title": "Откуда летим?",
                "question": "Из какого города начинается поездка?", "mode": "single", "required": True,
                "allow_free_text": True,
                "options": [{"id": code, "label": rules.ORIGIN_NAMES[code]} for code in rules.POPULAR_ORIGINS]}
    if slot == "month":
        today = date.today()
        months = [(today.month + i - 1) % 12 + 1 for i in range(1, 5)]
        return {"type": "question_card", "question_id": "q_month", "slot": slot, "title": "Когда?",
                "question": "В каком месяце хотите поехать?", "mode": "single", "required": True,
                "allow_free_text": True,
                "options": [{"id": str(m), "label": rules.MONTH_TITLES[m]} for m in months]}
    return {"type": "question_card", "question_id": "q_nights", "slot": slot, "title": "Сколько ночей?",
            "question": "На сколько ночей едете?", "mode": "single", "required": True, "allow_free_text": True,
            "options": [{"id": "4", "label": "3–4 ночи"}, {"id": "7", "label": "Неделя"},
                        {"id": "10", "label": "10 ночей"}, {"id": "14", "label": "2 недели"}]}


async def clarify(gs: GraphState) -> GraphState:
    started = time.perf_counter()
    st = gs["state"]
    brief = st["brief"]
    cards = [_question(slot) for slot in brief["missing"][:3]]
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
            date_out=brief.get("date_from"), pets=brief.get("pets", False))
        everything = found["items"] + found["rejected"]
        excluded = set(brief.get("excluded_destinations") or [])
        excluded |= {d["destination_id"] for name in gs.get("exclude_names", []) for d in everything if _name_hit(name, d)}
        return ([d for d in found["items"] if d["destination_id"] not in excluded],
                [r for r in found["rejected"] if r["destination_id"] not in excluded], excluded)

    async with Tools(gs["trace"]) as tools:
        items, rejected_all, excluded = await search(tools)
        if not items and "max_travel_hours" in brief["assumptions"]:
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
            brief["destination_scope"] = None  # места нет среди направлений — ограничение не держим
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
    gs["next"] = "end"
    rejected = [{"destination_id": r["destination_id"], "city": r["city"], "reason": r["reason"]} for r in rejected_all]
    blocks = [_brief_chips(brief), *({"type": "notice", "level": "info", "text": n} for n in notes)]
    if cards:
        text = (f"Вот другие варианты на {rules.MONTH_TITLES[brief['month']].lower()}." if excluded and shown_before
                else f"Вот куда стоит поехать в {month_in}.") + " Выберите направление — соберу варианты с дорогой и отелем."
        blocks.append({"type": "destination_cards", "items": cards, "rejected": rejected})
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


def _assemble(brief: dict, transport: dict, hotels: list[dict], transfers: list[dict]) -> list[dict]:
    """Все сочетания туда × обратно × тариф отеля. Отбрасываются только пакеты с fail.
    Только отель («доберёмся сами») — пакет из одного проживания, без дороги и трансферов."""
    check_in = date.fromisoformat(brief["date_from"])
    check_out = check_in + timedelta(days=brief["nights"])
    has_kids = bool(brief["children_ages"])
    legs = [(None, None)] if _hotel_only(brief) else list(product(transport["outbound"], transport["return"]))
    combos = []
    for (out, back), hotel in product(legs, hotels):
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
    return {"cheapest": cheapest, "balanced": balanced, "comfort": comfort}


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
        why.append("Прямой дневной рейс")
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
    hotels = await tools.call(node, "search_hotels", "отели" + label, destination_id=b["destination_id"],
                              check_in=day, nights=b["nights"], adults=b["adults"],
                              children_ages=b["children_ages"], pets=b.get("pets", False))
    return _assemble(b, transport, _shortlist(hotels, b), transfers)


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
    brief = st["brief"]
    dest_id = brief["destination_id"]
    notes: list[dict] = []
    async with Tools(gs["trace"]) as tools:
        combos = await _combos_for(tools, brief, brief["date_from"])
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
    ex = await explain(_trip_facts(brief, city), {k: _bundle_facts(k, c, brief) for k, c in picks.items()},
                       {k: _explain(k, c, brief) for k, c in picks.items()})
    gs["trace"].append(ex.trace)

    bundles = []
    for label in ("cheapest", "balanced", "comfort"):
        c = picks[label]
        bundles.append({"bundle_id": f"b_{dest_id}_{brief['date_from']}_{label}", "label": label,
                        "title": LABEL_TITLES[label], "total_rub": c["total_rub"], "score": c["score"],
                        "items": c["items"], "checks": c["checks"], "explanation": ex.explanations[label]})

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
    gs["messages"].append({"text": text, "blocks": blocks})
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
    text, trace = await answer(question, st)
    gs["trace"].append(trace)
    gs["messages"].append({"text": text, "blocks": []})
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
