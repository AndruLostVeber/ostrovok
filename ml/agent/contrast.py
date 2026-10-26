"""«А почему не отель X?» — контрастное объяснение по данным, без LLM.

Агент находит названный отель среди всех отелей направления на эти даты и сравнивает его с «Оптимальным»:
цена проживания, расстояние до моря или подъёмника, звёзды, район, питание, отмена, подходит ли семье.
Чего в данных нет, того не говорит.
"""

import re

ASKS = re.compile(r"почему\s+(?:не|нет)\b|чем\s+(?:хуже|плох)|а\s+как\s+же|а\s+что\s+(?:насч[её]т|с)\s+отел", re.I)
GENERIC = {"отель", "hotel", "гостиница", "гостевой", "дом", "апарт", "апартаменты", "resort", "курорт", "мини",
           "мини-отель", "the", "spa", "спа", "and", "парк", "park", "inn", "house", "хаус", "вилла", "villa"}
MEALS = {"AI": "всё включено", "HB": "завтрак и ужин", "BB": "завтраки", "RO": "без питания"}


def asks_why_not(text: str) -> bool:
    return bool(ASKS.search(text))


def _words(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[a-zа-яё0-9-]{4,}", text.lower().replace("ё", "е")) if w not in GENERIC}


def find_hotel(question: str, hotels: list[dict]) -> dict | None:
    """Отель, больше всего слов названия которого есть в вопросе (по основе: «Звезды» = «Звезда»)."""
    asked = _words(question)
    scored = [(len(_words(h["name"]) & asked), h) for h in hotels]
    best = max(scored, key=lambda s: s[0], default=(0, None))
    return best[1] if best[0] else None


def _rub(n: int) -> str:
    return f"{n:,} ₽".replace(",", " ")


def why_not(question: str, bundles: list[dict], hotels: list[dict], mountains: bool) -> str | None:
    hotel = find_hotel(question, hotels)
    if hotel is None:
        return None
    for b in bundles:
        stay = next(i for i in b["items"] if i["kind"] == "hotel")
        if stay["details"].get("hotel_id") == hotel["hotel_id"]:
            return f"«{hotel['name']}» уже есть среди вариантов — это «{b['title']}»."
    best = next(b for b in bundles if b["label"] == "balanced")
    chosen = next(i for i in best["items"] if i["kind"] == "hotel")
    d = chosen["details"]
    rate = min(hotel["rates"], key=lambda r: r["total_rub"])
    diffs = []
    cheaper = rate["total_rub"] - chosen["price_rub"]
    diffs.append(f"проживание {_rub(rate['total_rub'])} против {_rub(chosen['price_rub'])}"
                 + (f" (дороже на {_rub(cheaper)})" if cheaper > 0 else f" (дешевле на {_rub(-cheaper)})" if cheaper else ""))
    key, label = ("to_lift_m", "подъёмника") if mountains else ("to_beach_m", "моря")
    if hotel.get(key) is not None and d.get(key) is not None and hotel[key] != d[key]:
        diffs.append(f"до {label} {hotel[key]} м против {d[key]} м")
    if hotel["stars"] != (d.get("stars") or 0) and (hotel["stars"] or d.get("stars")):
        diffs.append(f"звёзд {hotel['stars'] or 'не указано'} против {d.get('stars') or 'не указано'}")
    if hotel.get("district") and hotel.get("district") != d.get("district"):
        diffs.append(f"район {hotel['district']} против {d.get('district')}")
    if rate["meal"] != d.get("meal"):
        diffs.append(f"питание: {MEALS[rate['meal']]} против {MEALS.get(d.get('meal'), d.get('meal'))}")
    if rate["cancellation"] != d.get("cancellation"):
        diffs.append("отмена: " + ("бесплатная" if rate["cancellation"] == "free" else "невозвратный тариф")
                     + " против " + ("бесплатной" if d.get("cancellation") == "free" else "невозвратного"))
    return (f"«{hotel['name']}» тоже был в поиске, но «Оптимальный» ({chosen['title']}) по вашим условиям лучше: "
            + "; ".join(diffs) + ". Цены — демо.")
