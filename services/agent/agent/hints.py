"""Скрытые требования: пожелания из запроса → ранжирование направлений, веса сравнения, допущения.

Словарь закрытый: LLM выбирает из него, правила — запасной путь. Всё выведенное видно пользователю
(чипсы, пунктирные поля в панели) и правится.
"""

import re

# id → (подпись, теги направлений из seed, причина в карточке направления)
INTERESTS = {
    "romantic": ("Романтика", ["romantic"], "Романтичное место"),
    "nightlife": ("Ночная жизнь", ["nightlife"], "Есть ночная жизнь и бары"),
    "diving": ("Снорклинг и дайвинг", ["diving"], "Хороший снорклинг и дайвинг"),
    "quiet": ("Спокойный отдых", [], None),
    "shopping": ("Шопинг", ["shopping"], "Хороший шопинг"),
    "food": ("Гастрономия", ["food"], "Славится кухней"),
    "culture": ("Экскурсии", ["culture"], "Много экскурсий и музеев"),
    "nature": ("Природа", ["nature"], "Красивая природа"),
    "all_inclusive": ("Всё включено", ["all_inclusive"], "Распространено «всё включено»"),
    "direct_flight": ("Без пересадок", [], None),
    "beachfront": ("У самого моря", [], None),
    "near_lift": ("Рядом с подъёмником", ["ski"], "Отели у подъёмников"),
    "flexible": ("Гибкая отмена", [], None),
    "seniors": ("С пожилыми", [], None),
}

RULES = [
    (r"романт|медов|годовщин", "romantic"),
    (r"тусов|ночн\w*\s+жизн|клуб|вечеринк", "nightlife"),
    (r"дайв|снорк|нырят|кораллы|с маской", "diving"),
    (r"\bтих|спокойн|без шума|уедин", "quiet"),
    (r"шопинг|по магазинам|торгов\w* центр", "shopping"),
    (r"\bед[аыу]\b|гастро|вкусн|ресторан", "food"),
    (r"экскурс|музе|истори|архитектур", "culture"),
    (r"природ|джунгл|водопад", "nature"),
    (r"вс[её] включено|ультра", "all_inclusive"),
    (r"без пересад|прям\w* рейс", "direct_flight"),
    (r"перв\w* лини|у самого моря|рядом с пляж", "beachfront"),
    (r"подъемник|у склон|к склону|ski.?in", "near_lift"),
    (r"гибк|могут поменяться|вдруг не получится|возможност\w* отмен", "flexible"),
    (r"пожил|бабушк|дедушк|с родител|т[её]щ|свекр|пенсион", "seniors"),
]

DEFAULT_WEIGHTS = {"price": 0.35, "travel_time": 0.2, "location": 0.15, "meal": 0.1, "cancellation": 0.1, "weather": 0.1}
WEIGHT_SHIFTS = {
    "seniors": {"travel_time": 0.15, "location": 0.05},
    "all_inclusive": {"meal": 0.2},
    "beachfront": {"location": 0.2},
    "near_lift": {"location": 0.2},
    "flexible": {"cancellation": 0.2},
    "direct_flight": {"travel_time": 0.15},
    "romantic": {"location": 0.1, "meal": 0.05},
}
KIDS_SHIFT = {"travel_time": 0.1, "location": 0.05}
SENSITIVE_MAX_HOURS = 8  # с маленькими детьми и пожилыми — дорога не дольше 8 ч по умолчанию
SEA_INTERESTS = {"diving", "beachfront"}  # без моря эти пожелания не исполнить


def from_text(text: str) -> list[str]:
    t = text.lower().replace("ё", "е")
    return [interest for pattern, interest in RULES if re.search(pattern.replace("ё", "е"), t)]


def clean(values: list[str] | None) -> list[str]:
    return [v for v in dict.fromkeys(values or []) if v in INTERESTS]


def sensitive(brief: dict) -> bool:
    """Кому тяжело ночью и в долгой дороге: детям до 12 и пожилым."""
    return any(a < 12 for a in brief.get("children_ages") or []) or "seniors" in (brief.get("interests") or [])


def weights_for(brief: dict) -> dict:
    w = dict(DEFAULT_WEIGHTS)
    shifts = [WEIGHT_SHIFTS[i] for i in brief.get("interests") or [] if i in WEIGHT_SHIFTS]
    if brief.get("children_ages"):
        shifts.append(KIDS_SHIFT)
    for shift in shifts:
        for k, v in shift.items():
            w[k] += v
    total = sum(w.values())
    return {k: round(v / total, 2) for k, v in w.items()}


def user_set_weights(brief: dict) -> bool:
    w = brief.get("weights")
    return bool(w) and "weights" not in brief.get("assumptions", []) and \
        any(abs(w.get(k, v) - v) > 1e-6 for k, v in DEFAULT_WEIGHTS.items())


def apply(brief: dict, patch: dict) -> list[str]:
    """Выводит допущения из пожеланий. Вызывается после слияния патча; возвращает изменённые поля."""
    changed = []
    interests = brief.get("interests") or []
    if (brief.get("trip_type") == "mountains" or "near_lift" in interests) and SEA_INTERESTS & set(interests):
        # «отель у подъёмника»: модель из закрытого словаря иногда берёт ближайшее — «у самого моря». В горах моря нет
        brief["interests"] = [i for i in interests if i not in SEA_INTERESTS] + (
            [] if "near_lift" in interests or brief.get("trip_type") != "mountains" else ["near_lift"])
        changed.append("interests")
    if brief.get("trip_type", "any") == "any" and SEA_INTERESTS & set(brief.get("interests") or []):
        # «понырять с маской» без слова «море» — это всё равно пляжный отдых: тёплыми должны быть вода и воздух
        brief["trip_type"] = "beach"
        brief["min_sea_c"] = brief.get("min_sea_c") or 24.0
        brief["min_air_c"] = brief.get("min_air_c") or 25.0
        brief["assumptions"] = sorted(set(brief["assumptions"]) | {"trip_type"})
        changed.append("trip_type")
    triggers = "children_ages" in patch or "seniors" in (patch.get("interests") or [])
    if triggers and sensitive(brief) and brief.get("max_travel_hours") is None:
        brief["max_travel_hours"] = SENSITIVE_MAX_HOURS
        brief["assumptions"] = sorted(set(brief["assumptions"]) | {"max_travel_hours"})
        changed.append("max_travel_hours")
    if ("interests" in patch or "children_ages" in patch) and not user_set_weights(brief):
        brief["weights"] = weights_for(brief)
        brief["assumptions"] = sorted(set(brief["assumptions"]) | {"weights"})
        changed.append("weights")
    return changed


def destination_score(item: dict, brief: dict) -> float:
    """Насколько направление отвечает пожеланиям. Больше — лучше."""
    interests, tags = brief.get("interests") or [], set(item["tags"])
    score = sum(1.0 for i in interests if set(INTERESTS[i][1]) & tags)
    if "quiet" in interests and "nightlife" in tags:
        score -= 1.0
    if brief.get("children_ages") and "family" in tags:
        score += 0.5
    travel = item.get("travel")  # None — только отель, дорогу не ищем
    if sensitive(brief) and travel:
        score -= travel["hours"] / 20
    if "direct_flight" in interests and travel and travel["stops"]:
        score -= 1.0
    return score


def destination_reasons(item: dict, brief: dict) -> list[str]:
    tags = set(item["tags"])
    return [INTERESTS[i][2] for i in brief.get("interests") or [] if INTERESTS[i][2] and set(INTERESTS[i][1]) & tags]


def labels(interests: list[str]) -> list[str]:
    return [INTERESTS[i][0] for i in interests if i in INTERESTS]
