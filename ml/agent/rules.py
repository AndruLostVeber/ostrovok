"""Разбор запроса на правилах — режим без LLM и бейзлайн. LLM-разбор потом заменит parse_text,
но патч брифа останется тем же форматом."""

import re
from datetime import date, timedelta

MONTHS = {
    "январ": 1, "феврал": 2, "март": 3, "апрел": 4, "мае": 5, "мая": 5, "май": 5, "июн": 6, "июл": 7,
    "август": 8, "сентябр": 9, "октябр": 10, "ноябр": 11, "декабр": 12,
}
MONTH_TITLES = ["", "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль", "Август", "Сентябрь",
                "Октябрь", "Ноябрь", "Декабрь"]
MONTH_NAMES = ["", "январе", "феврале", "марте", "апреле", "мае", "июне", "июле", "августе", "сентябре",
               "октябре", "ноябре", "декабре"]
ORIGINS = {
    "москв": "MOW", "питер": "LED", "петербург": "LED", "спб": "LED", "екатеринбург": "SVX",
    "казан": "KZN", "новосибирск": "OVB",
}
ORIGIN_NAMES = {"MOW": "Москва", "LED": "Санкт-Петербург", "SVX": "Екатеринбург", "KZN": "Казань",
                "OVB": "Новосибирск"}
WORD_NUM = {"один": 1, "одну": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5, "шесть": 6,
            "семь": 7, "десять": 10}
REQUIRED = ["origin_city", "month", "nights"]


def _num(token: str) -> int | None:
    return int(token) if token.isdigit() else WORD_NUM.get(token)


def parse_text(text: str) -> dict:
    """Текст → патч брифа. Возвращает только найденные поля."""
    t = text.lower().replace("ё", "е")
    patch: dict = {}

    for stem, month in MONTHS.items():
        if re.search(rf"\b{stem}", t):
            patch["month"] = month
            break
    for stem, code in ORIGINS.items():
        if re.search(rf"\bиз\s+{stem}", t) or re.fullmatch(rf"\s*{stem}\w*\s*", t):
            patch["origin_city"] = code
            break

    if m := re.search(r"(\d+|\w+)\s*(ноч|дн|день|дней|суток)", t):
        if (n := _num(m.group(1))) and "позже" not in t and "раньше" not in t:
            patch["nights"] = n
    if re.search(r"\bнедел[юяиь]", t):  # «на неделю», «неделя», «недельку»
        patch["nights"] = 7
    if re.search(r"на\s+две\s+недел|на\s+2\s+недел", t):
        patch["nights"] = 14
    if "выходн" in t:
        patch["nights"] = 2

    if re.search(r"ребен|ребён|\bдет(и|ьми|ей)\b|сын|доч|малыш", t):
        ages = [int(a) for m in re.finditer(r"((?:\d{1,2}\s*(?:,|и)\s*)*\d{1,2})\s*(?:лет|год)", t)
                for a in re.findall(r"\d{1,2}", m.group(1)) if int(a) < 18]  # «3 и 9 лет» → [3, 9]
        patch["children_ages"] = ages or [7]
    if re.search(r"\bодин\b|\bодна\b|соло|в одиночку", t):
        patch["adults"] = 1
    elif re.search(r"вдвоем|с женой|с мужем|с девушкой|с парнем|с подругой|с другом", t):
        patch["adults"] = 2
    elif "втроем" in t:
        patch["adults"] = 3
    if re.search(r"собак|кошк|\bпес\b|питом", t):
        patch["pets"] = True

    if m := re.search(r"(\d[\d\s]{1,9})\s*(тыс|к\b|000|₽|руб)", t):
        value = int(re.sub(r"\s", "", m.group(1)))
        patch["budget_rub"] = value * 1000 if m.group(2) in ("тыс", "к") or value < 1000 else value
    elif re.search(r"недорог|бюджетн|дешев|эконом", t):
        patch["budget_level"] = "low"
    elif re.search(r"без ограничен|не эконом|роскош|люкс", t):
        patch["budget_level"] = "high"

    if re.search(r"мор|пляж|купат|остров|загора|нырят|снорк|дайв", t):
        patch["trip_type"] = "beach"
    elif re.search(r"гор[аыу]|лыж|поход", t):
        patch["trip_type"] = "mountains"
    elif re.search(r"город|экскурс|музе|гастро", t):
        patch["trip_type"] = "city"

    if re.search(r"без\s+долг\w*\s+перел|недалеко|не\s+далеко", t):
        patch["max_travel_hours"] = 6
    if m := re.search(r"не\s+(?:больше|дольше)\s+(\d+)\s*час", t):
        patch["max_travel_hours"] = int(m.group(1))
    if "без виз" in t:
        patch["visa_free_only"] = True
    return patch


def parse_shift(text: str) -> dict:
    """Пересборка: «на два дня позже», «бюджет меньше». Возвращает {"days": n} / {"budget_k": k}."""
    t = text.lower().replace("ё", "е")
    out = {}
    if m := re.search(r"на\s+(\d+|\w+)\s+(?:дн\w*|день)\s+(позже|раньше)", t):
        if n := _num(m.group(1)):
            out["days"] = n if m.group(2) == "позже" else -n
    if re.search(r"бюджет\w*\s+(?:по)?(?:меньше|ниже)|(?:по)?меньше\s+бюджет|подешевле|дешевле", t):
        out["budget_k"] = 0.8
    return out


def parse_redirect(text: str) -> dict:
    """Смена направления: «давай другую страну», «только не Египет», «покажи лучше Дубай»."""
    t = text.lower().replace("ё", "е")
    out: dict = {}
    if re.search(r"друг\w*\s+стран", t):
        out["change_destination"] = "country"
    elif re.search(r"друг\w*\s+(?:направлен|мест)|что[- ]?(?:то|нибудь)\s+друг|не нрав", t):
        out["change_destination"] = "place"
    if excluded := re.findall(r"(?:кроме|только не|не хочу в|но не)\s+([а-я-]{4,})", t):
        out["exclude"] = excluded
    m = re.search(r"(?:давай|покажи|лучше)\s+(?:лучше\s+|в\s+|на\s+)?([а-я-]{4,})", t)
    if m and not m.group(1).startswith(("друг", "что")):
        out["destination"] = m.group(1)
    # «В Сочи в июле», «хочу в Красную Поляну» — место с большой буквы после «в/на»; месяц с большой буквы — не место
    elif (m := re.search(r"(?:^|\s)(?:[Вв]о?|[Нн]а)\s+([А-ЯЁ][а-яё-]{2,})", text)) and not m.group(1).lower().startswith(
            tuple(MONTHS)):
        out["destination"] = m.group(1).lower()
    return out


PICK_VERBS = r"брон|оформ|бери|берём|берем|возьм|выбира|покупа|давай|хочу|оплач"
PICKS = [("cheapest", r"(?:сам\w*|подешевле)\s+(?:дешев|выгодн|бюджетн)|самый дешёвый|подешевле"),
         ("balanced", r"оптимальн|сбалансир"),
         ("comfort", r"комфортн\w*\s+вариант|сам\w*\s+комфортн|\bкомфортн(?:ый|ое|ую)\b|подороже|премиум")]
QUESTION_START = (r"^(?:а\s+)?(?:там|есть ли|можно ли|сколько|какая|какой|какие|какое|нужна ли|нужен ли|нужно ли|"
                  r"будет ли|правда ли|насколько|далеко ли|почему|а что с|что с)\b")


def parse_pick(text: str) -> str | None:
    """«сразу бронируй самое дешёвое» → cheapest. Нужен глагол выбора, иначе «комфортно с детьми» — не выбор."""
    t = text.lower().replace("ё", "е")
    if not re.search(PICK_VERBS, t):
        return None
    return next((label for label, pattern in PICKS if re.search(pattern.replace("ё", "е"), t)), None)


def is_question(text: str) -> bool:
    t = text.lower().strip().replace("ё", "е")
    return t.endswith("?") or bool(re.search(QUESTION_START, t))


def default_date_from(month: int, today: date | None = None) -> str:
    """Вторая суббота месяца в ближайшем будущем."""
    today = today or date.today()
    year = today.year if month > today.month else today.year + 1
    first = date(year, month, 1)
    first_sat = first + timedelta(days=(5 - first.weekday()) % 7)
    return (first_sat + timedelta(days=7)).isoformat()


def missing_slots(brief: dict) -> list[str]:
    return [slot for slot in REQUIRED if not brief.get(slot)]
