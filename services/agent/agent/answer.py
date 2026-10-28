"""Ответы на вопросы по ходу («а там шумно?», «виза нужна?») — только по фактам с экрана.

Контекст — то, что пользователь сейчас видит: карточки направлений, три пакета или корзина.
LLM отвечает 1–3 предложениями; числа сверяются с фактами, иначе — шаблонный ответ по ключевым словам.
Чего нет в данных, того агент не придумывает: так и говорит.
"""

import json
import logging
import re
import time

from agent import llm, prompts
from common.facts import _allowed, invented_numbers

log = logging.getLogger("agent.answer")
TAG_NAMES = {
    "nightlife": "много баров и клубов, бывает шумно", "family": "много семейных отелей", "romantic": "романтичное место",
    "diving": "хороший снорклинг и дайвинг", "all_inclusive": "распространено «всё включено»", "culture": "много экскурсий",
    "food": "славится кухней", "nature": "красивая природа", "shopping": "хороший шопинг", "budget": "недорогое",
    "ski": "горнолыжный курорт", "beach": "пляжный отдых", "city": "городской отдых", "mountains": "горы",
}
MEALS = {"AI": "всё включено", "HB": "завтрак и ужин", "BB": "завтраки", "RO": "без питания"}

PROMPT = """Ты — консультант по путешествиям. Ответь на вопрос путешественника 1–3 короткими предложениями.
Опирайся ТОЛЬКО на факты ниже. Не придумывай цифры, названия и удобства.
Если в фактах нет ответа — честно скажи, что таких данных нет, и подскажи, что можно сделать (например, уточнить в отеле после брони).
Пиши по-русски, просто, без markdown и без восклицательных знаков."""


def _destination_facts(c: dict) -> dict:
    cl, tr = c["climate"], c.get("travel") or {}
    return {"город": c["city"], "страна": c["country"], "воздух_днём": cl["air_max_c"], "вода": cl["sea_c"],
            "дождливых_дней_в_месяц": cl["rainy_days"], "дорога_ч": tr.get("hours", "добираетесь сами"),
            "пересадок": tr.get("stops"), "виза": c["visa"].get("note") or c["visa"]["regime"],
            "особенности": [TAG_NAMES[t] for t in c.get("tags", []) if t in TAG_NAMES],
            "чем_хорошо": c.get("why", []), "предупреждения": c.get("warnings", []), "цена_от_руб": c["price_from_rub"]}


def _bundle_facts(b: dict) -> dict:
    items = {i["kind"]: i for i in b["items"]}
    h = items["hotel"]["details"]
    out, back = items.get("outbound"), items.get("return")  # нет — только отель, дорогу человек берёт на себя

    def _baggage_text(d: dict) -> str:
        # у рейсов из кэша Travelpayouts признака багажа нет — честнее сказать, что данных нет
        if "baggage" in (d.get("demo_fields") or []):
            return "нет данных"
        return "есть" if d.get("baggage") else "нет"

    def flight_price(s: dict | None) -> str:
        d = (s or {}).get("details") or {}
        if not s:
            return "добираетесь сами"
        if d.get("source") == "aviasales":
            return "настоящая: рейс из кэша Aviasales"
        if d.get("source") == "aviasales_calendar":
            return f"{d.get('price_note')}; время и авиакомпания — ориентир"
        return "синтетическая"

    def seg(s: dict) -> str:
        d = s["details"]
        return (f"{s['start_at'][5:10]} {s['start_at'][11:16]} → {s['end_at'][11:16]}, в пути {d['duration_min'] // 60} ч "
                f"{d['duration_min'] % 60} мин, пересадок {d['stops']}, "
                f"багаж {_baggage_text(d)}")

    return {"вариант": b["title"], "цена_всего_руб": b["total_rub"], "отель": items["hotel"]["title"],
            "цена": {"ostrovok": "Островок", "osm": "демо"}.get(h.get("source"), "синтетическая"),
            "цена_перелёта": flight_price(out),
            "рейтинг": h.get("rating") if h.get("rating") is not None else "оценок гостей в открытых данных нет",
            "питание": MEALS.get(h.get("meal"), h.get("meal")), "номер": h.get("room"),
            "до_пляжа_м": h.get("to_beach_m"), "до_подъёмника_м": h.get("to_lift_m"), "район": h.get("district"),
            "о_районе": h.get("district_note"), "адрес": h.get("address"), "сайт_отеля": h.get("website"),
            "для_детей": h.get("kids_friendly"),
            "отмена": "бесплатная" if h.get("cancellation") == "free" else "невозвратный тариф",
            "туда": seg(out) if out else "добираетесь сами", "обратно": seg(back) if back else "добираетесь сами",
            "трансфер": (f"{items['transfer_in']['details'].get('duration_min')} мин, {items['transfer_in']['price_rub']} руб"
                         if "transfer_in" in items else "нет"),
            "проверки": [c["message"] for c in b["checks"]]}


def context(state: dict) -> dict:
    brief, cards = state["brief"], state.get("destinations") or []
    chosen = next((c for c in cards if c["destination_id"] == brief.get("destination_id")), None)
    if state.get("bundles"):
        facts = {"варианты": [_bundle_facts(b) for b in state["bundles"]]}
        if chosen:
            facts["направление"] = _destination_facts(chosen)
        if state.get("selected_bundle_id"):
            facts["в_корзине"] = next((b["title"] for b in state["bundles"]
                                       if b["bundle_id"] == state["selected_bundle_id"]), None)
        return facts
    return {"направления": [_destination_facts(c) for c in cards]}


# ключевые слова → функция-ответ по фактам; первая подходящая
def _rule_answer(question: str, facts: dict) -> str:
    q = question.lower().replace("ё", "е")
    dests = facts.get("направления") or ([facts["направление"]] if "направление" in facts else [])
    variants = facts.get("варианты", [])
    if re.search(r"шум|тих|клуб|бар|вечерин|тусов", q):
        if not dests:
            return "Данных о шуме у отелей нет. Можно уточнить у отеля после брони."
        parts = [f"{d['город']}: {'много баров и клубов — бывает шумно' if any('шумно' in x for x in d['особенности']) else 'место скорее спокойное, ночной жизни немного'}"
                 for d in dests]
        return "; ".join(parts) + ". О шуме в конкретном отеле данных нет."
    if re.search(r"виз", q) and dests:
        return "; ".join(f"{d['город']}: {d['виза']}" for d in dests) + "."
    if re.search(r"погод|вод[аеуы]|температур|тепл|холодн|дожд", q) and dests:
        return "; ".join(f"{d['город']}: воздух днём около {d['воздух_днём']:.0f}°"
                         + (f", вода {d['вода']:.0f}°" if d["вода"] is not None else "")
                         + f", дождливых дней ~{d['дождливых_дней_в_месяц']:.0f}" for d in dests) + " — это средние за этот месяц."
    if re.search(r"питан|ед[аеуы]\b|завтрак|ужин|вс[её] включ", q) and variants:
        return "; ".join(f"{v['вариант']}: {v['питание']}" for v in variants) + "."
    if re.search(r"лет[еи]|перел|дорог|в пути|час", q):
        if variants:
            return "; ".join(f"{v['вариант']}: туда {v['туда']}" for v in variants) + "."
        if dests:
            return "; ".join(f"{d['город']}: ~{d['дорога_ч']:.0f} ч в пути" if isinstance(d["дорога_ч"], (int, float))
                             else f"{d['город']}: дорогу вы берёте на себя" for d in dests) + "."
    if re.search(r"дет|ребен|малыш", q) and variants:
        return "; ".join(f"{v['вариант']}: отель {'подходит детям' if v['для_детей'] else 'не ориентирован на детей'}"
                         for v in variants) + "."
    if re.search(r"отмен|вернуть|возврат", q) and variants:
        return "; ".join(f"{v['вариант']}: {v['отмена']}" for v in variants) + "."
    if re.search(r"пляж|море далеко|до моря", q) and variants:
        return "; ".join(f"{v['вариант']}: до пляжа {v['до_пляжа_м']} м" for v in variants if v["до_пляжа_м"] is not None) + "."
    if re.search(r"подъемник|склон|канатк|трасс", q) and variants:
        near = [v for v in variants if v["до_подъёмника_м"] is not None]
        if near:
            return "; ".join(f"{v['вариант']}: до подъёмника {v['до_подъёмника_м']} м" for v in near) + "."
    if re.search(r"район|где наход|адрес|располож", q) and variants:
        return "; ".join(f"{v['вариант']}: {v['район'] or 'район не размечен'}"
                         + (f" — {v['о_районе']}" if v["о_районе"] else "")
                         + (f", {v['адрес']}" if v["адрес"] else "") for v in variants) + "."
    if re.search(r"отзыв|рейтинг|оценк", q) and variants and any(isinstance(v["рейтинг"], (int, float)) for v in variants):
        return "; ".join(f"{v['отель']}: оценка гостей {v['рейтинг']} из 10" for v in variants
                         if isinstance(v["рейтинг"], (int, float))) + " — по отзывам на Островке."
    if re.search(r"отзыв|рейтинг|оценк", q) and variants:
        return ("Оценок гостей в открытых данных нет — не выдумываю их. Есть звёзды, если отель их указал в OpenStreetMap, "
                "расстояние до моря или подъёмника и сайт отеля.")
    if re.search(r"цен|стоим|дорог|реальн", q) and variants and (
            any(v["цена"] in ("демо", "Островок") for v in variants)
            or any("Aviasales" in v["цена_перелёта"] for v in variants)):
        parts = []
        if any("Aviasales" in v["цена_перелёта"] for v in variants):
            parts.append("Цены перелётов — с Aviasales: минимальная цена на вашу дату, у самого дешёвого рейса она "
                         "ровно такая, остальные — оценка за более удобное время. Кнопка «Посмотреть билеты» "
                         "откроет поиск на эту дату.")
        if any(v["цена"] == "Островок" for v in variants):
            parts.append("Цены отелей — настоящие, из выдачи Островка на ваши даты и состав гостей: самый дешёвый "
                         "тариф отеля, с его питанием и условиями отмены. Ссылка «Номер на Островке» откроет этот "
                         "номер на сайте.")
        if any(v["цена"] == "демо" for v in variants):
            parts.append("Отели настоящие, из OpenStreetMap, а цены и наличие — демо: открытых данных о них нет. "
                         "При подключении к инвентарю Островка на их место встанут настоящие.")
        return " ".join(parts)
    if re.search(r"багаж|чемодан", q) and variants:
        def _bag(leg: str) -> str:
            if "багаж нет данных" in leg:  # настоящий рейс: признака багажа в источнике нет
                return "по багажу данных нет, проверьте по ссылке у рейса"
            return "багаж включён" if "багаж есть" in leg else "багаж не включён"

        return "; ".join(f"{v['вариант']}: {_bag(v['туда'])}" for v in variants) + "."
    return ("В данных о вариантах ответа на это нет. Могу поменять условия поиска или подобрать другие варианты — "
            "напишите, что важно.")


async def answer(question: str, state: dict) -> tuple[str, dict, str]:
    started = time.perf_counter()
    llm.reset_metadata()
    facts = context(state)
    fallback = _rule_answer(question, facts)
    text, source, note = None, None, ""
    if llm.mode() != "none":
        facts_text = json.dumps(facts, ensure_ascii=False)
        try:
            raw = await llm.complete([("system", prompts.system(PROMPT)), ("human", prompts.data_block("Факты", facts) + "\n" + prompts.memory_block() + "\n" + prompts.data_block("Вопрос", question))],
                                     task="answer", json_schema="", prompt_version="agent-answer-v2", temperature=0.0)
            raw = re.sub(r"[*#_`]", "", raw).strip()
            bad = invented_numbers(raw, _allowed(facts_text))
            if raw and not bad:
                text, source = raw, "llm"
            else:
                note = f", числа не из фактов: {sorted(bad)[:3]}" if bad else ", пустой ответ"
        except Exception as exc:
            note = f", LLM недоступен: {type(exc).__name__}"
            log.warning("ответ на вопрос через LLM не удался: %s", type(exc).__name__)
    if text is None:
        text, source = fallback, "rules"
    trace = {"node": "answer", "tool": "llm" if source == "llm" else None,
             "summary": f"ответ по фактам ({'LLM' if source == 'llm' else 'шаблон'}{note})", "status": "ok",
             "duration_ms": int((time.perf_counter() - started) * 1000), **llm.completion_metadata()}
    return text, trace, fallback
