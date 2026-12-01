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
# города вылета — российские города с действующим международным аэропортом (южные, закрытые с 2022 года, не берём).
# Код — IATA города, основа — регулярка начала слова в любом падеже («из Самары», «Нижний Новгород»).
# Координаты и часовые пояса — в data/seed/origins.json у MCP; тест сверяет, что списки совпадают.
ORIGIN_TABLE = [
    ("MOW", "Москва", r"москв"), ("LED", "Санкт-Петербург", r"санкт|питер|петербург|спб"),
    ("ABA", "Абакан", r"абакан"), ("ARH", "Архангельск", r"архангельск"), ("ASF", "Астрахань", r"астрахан"),
    ("BAX", "Барнаул", r"барнаул"), ("BQS", "Благовещенск", r"благовещенск"), ("VVO", "Владивосток", r"владивосток"),
    ("OGZ", "Владикавказ", r"владикавказ"), ("VOG", "Волгоград", r"волгоград"), ("GRV", "Грозный", r"грозн"),
    ("SVX", "Екатеринбург", r"екатеринбург|екб"), ("IJK", "Ижевск", r"ижевск"), ("IKT", "Иркутск", r"иркутск"),
    ("KZN", "Казань", r"казан"), ("KGD", "Калининград", r"калининград"), ("KEJ", "Кемерово", r"кемеров"),
    ("KJA", "Красноярск", r"красноярск"), ("GDX", "Магадан", r"магадан"), ("MQF", "Магнитогорск", r"магнитогорск"),
    ("MCX", "Махачкала", r"махачкал"), ("MRV", "Минеральные Воды", r"минеральн\w*\s+вод|минвод"),
    ("MMK", "Мурманск", r"мурманск"), ("NBC", "Набережные Челны", r"набережн\w*\s+челн|нижнекамск"),
    ("NAL", "Нальчик", r"нальчик"), ("NJC", "Нижневартовск", r"нижневартовск"),
    ("GOJ", "Нижний Новгород", r"нижн\w*\s+новгород"), ("NOZ", "Новокузнецк", r"новокузнецк"),
    ("OVB", "Новосибирск", r"новосибирск"), ("OMS", "Омск", r"омск"), ("REN", "Оренбург", r"оренбург"),
    ("PEE", "Пермь", r"перм"), ("PES", "Петрозаводск", r"петрозаводск"),
    ("PKC", "Петропавловск-Камчатский", r"петропавловск|камчат"), ("KUF", "Самара", r"самар"),
    ("GSV", "Саратов", r"саратов"), ("AER", "Сочи", r"сочи"), ("STW", "Ставрополь", r"ставропол"),
    ("SGC", "Сургут", r"сургут"), ("TOF", "Томск", r"томск"), ("TJM", "Тюмень", r"тюмен"),
    ("UUD", "Улан-Удэ", r"улан"), ("ULV", "Ульяновск", r"ульяновск"), ("UFA", "Уфа", r"уф[аыеу]\b"),
    ("KHV", "Хабаровск", r"хабаровск"), ("HMA", "Ханты-Мансийск", r"ханты"), ("CSY", "Чебоксары", r"чебоксар"),
    ("CEK", "Челябинск", r"челябинск"), ("HTA", "Чита", r"чит[аыеу]\b"),
    ("UUS", "Южно-Сахалинск", r"южно|сахалин"), ("YKS", "Якутск", r"якутск"), ("IAR", "Ярославль", r"ярославл"),
]
ORIGINS = {stem: code for code, _, stem in ORIGIN_TABLE}
ORIGIN_NAMES = {code: name for code, name, _ in ORIGIN_TABLE}
POPULAR_ORIGINS = ["MOW", "LED", "SVX", "KZN", "OVB", "AER"]  # варианты на карточке вопроса, остальные — текстом
WORD_NUM = {"один": 1, "одну": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5, "шесть": 6,
            "семь": 7, "восемь": 8, "девять": 9, "десять": 10, "двое": 2, "трое": 3, "четверо": 4}
CHILD_NUM = {**WORD_NUM, "одна": 1, "одного": 1, "двумя": 2, "двух": 2,
             "тремя": 3, "трех": 3, "четырьмя": 4, "четырех": 4}
REQUIRED = ["origin_city", "where", "month", "nights", "adults", "children_ages"]
PLACE_INTERESTS = {"romantic", "nightlife", "diving", "quiet", "shopping", "food", "culture", "nature"}


def _num(token: str) -> int | None:
    return int(token) if token.isdigit() else WORD_NUM.get(token)


def origin_code(name: str) -> str | None:
    """Название города в любом падеже («Самары», «Нижний Новгород») → код города вылета или None."""
    t = name.lower().replace("ё", "е").strip()
    return next((code for stem, code in ORIGINS.items() if re.match(rf"(?:{stem})", t)), None)


def parse_text(text: str) -> dict:
    """Текст → патч брифа. Возвращает только найденные поля."""
    t = text.lower().replace("ё", "е")
    patch: dict = {}

    for stem, month in MONTHS.items():
        if re.search(rf"\b{stem}", t):
            patch["month"] = month
            break
    for stem, code in ORIGINS.items():
        if re.search(rf"\bиз\s+(?:{stem})", t) or re.fullmatch(rf"\s*(?:{stem})[\w-]*\s*", t):
            patch["origin_city"] = code
            break

    if m := re.search(r"(\d+|\w+)\s*(ноч\w*|дн\w*|день|суток)", t):
        if (n := _num(m.group(1))) and "позже" not in t and "раньше" not in t:
            patch["nights"] = max(1, n-1) if m.group(2).startswith(("дн", "день")) else n
    if re.search(r"\bнедел[юяиь]", t):  # «на неделю», «неделя», «недельку»
        patch["nights"] = 7
    if re.search(r"на\s+две\s+недел|на\s+2\s+недел", t):
        patch["nights"] = 14
    if "выходн" in t:
        patch["nights"] = 2

    if re.search(r"ребен|ребён|\bдет(и|ьми|ей)\b|сын|доч|малыш", t):
        ages = [int(a) for m in re.finditer(r"((?:\d{1,2}\s*(?:,|и)\s*)*\d{1,2})\s*(?:лет|год)", t)
                for a in re.findall(r"\d{1,2}", m.group(1)) if int(a) < 18]  # «3 и 9 лет» → [3, 9]
        if not ages:
            number = "|".join(WORD_NUM)
            groups = re.findall(rf"((?:(?:{number})\s*(?:,|и)\s*)*(?:{number}))\s*(?:лет|год)", t)
            ages = [WORD_NUM[a] for group in groups for a in re.findall(rf"\b(?:{number})\b", group)]
        patch["children_ages"] = ages
        count = 1
        if m := re.search(rf"\b({'|'.join(CHILD_NUM)}|\d+)\s+(?:дет|ребен)", t):
            count = int(m.group(1)) if m.group(1).isdigit() else CHILD_NUM[m.group(1)]
        patch["kids_unknown"] = max(0, count - len(ages))
    if re.search(r"без\s+дет|детей\s+нет|нет\s+детей|только\s+взросл", t):
        patch["children_ages"], patch["kids_unknown"] = [], 0
    if re.fullmatch(r"\s*(?:один|одна)[.!]?\s*", t) or re.search(
            r"\bсоло\b|в одиночку|\b(?:я|еду|поеду|лечу|полечу|путешествую|отдыхаю|отдохнуть|поехать)\s+(?:один|одна)\b", t):
        patch["adults"] = 1
    elif re.search(r"вдвоем|с женой|с мужем|с девушкой|с парнем|с подругой|с другом", t):
        patch["adults"] = 2
    elif "втроем" in t:
        patch["adults"] = 3
    if m := re.search(r"(\d+|один|два|двое|три|трое|четыре)\s+взросл", t):
        patch["adults"] = {"двое": 2, "трое": 3}.get(m.group(1), _num(m.group(1))) or 2
    if re.search(r"медов\w*\s+месяц", t) and "adults" not in patch:
        patch["adults"] = 2
        patch["inferred"] = ["adults"]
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
    held = []
    if re.search(r"(?:есть|имеется|действующ|открыт|с\s+визой).*шенген|шенген.*(?:есть|действует|открыт)", t):
        held.append("schengen")
    if re.search(r"(?:есть|имеется|действующ|открыт).*виз.*(?:сша|америк)", t):
        held.append("us")
    if re.search(r"(?:есть|имеется|действующ|открыт).*виз.*(?:британ|англи)", t):
        held.append("uk")
    if held or re.search(r"виз\w*\s+нет|нет\s+виз", t):
        patch["visas"] = held
    if re.search(r"поезд(?:ом|е)?\b|не\s+люблю\s+летать|без\s+самолет", t):
        patch["transport_mode"] = "train"
    elif re.search(r"самолет(?:ом)?\b|только\s+перелет", t):
        patch["transport_mode"] = "flight"
    if HOTEL_ONLY.search(t):
        patch["transport"] = "none"
    patch.update(parse_dates(t))
    return patch


# «только отель», «доберёмся сами», «без перелёта» — дорогу не ищем
HOTEL_ONLY = re.compile(r"только\s+(?:отел|гостиниц|жиль|прожива)|доберемся\s+сам|добираемся\s+сам|приедем\s+сам|"
                        r"на\s+(?:своей\s+)?машин|без\s+(?:перелет|билет|дорог)|билеты\s+(?:уже\s+)?есть|"
                        r"нужн\w*\s+(?:только\s+)?(?:отель|гостиниц)\b(?!.*(?:перел|рейс|билет))")
_MONTH_RE = "|".join(sorted(MONTHS, key=len, reverse=True))
_RANGES = [re.compile(rf"\bс\s+(\d{{1,2}})(?:\s+({_MONTH_RE})\w*)?\s+(?:по|до)\s+(\d{{1,2}})\s+({_MONTH_RE})"),
           re.compile(rf"\b(\d{{1,2}})(?:\s+({_MONTH_RE})\w*)?\s*[-–—]\s*(\d{{1,2}})\s+({_MONTH_RE})")]


def _future(day: int, month: int, today: date) -> date | None:
    for year in (today.year, today.year + 1):
        try:
            d = date(year, month, day)
        except ValueError:
            return None
        if d >= today:
            return d
    return None


def parse_dates(t: str, today: date | None = None) -> dict:
    """«с 10 по 17 августа», «10–17 августа», «с 28 декабря по 8 января» → дата заезда, ночи и месяц."""
    today = today or date.today()
    m = next((m for r in _RANGES if (m := r.search(t))), None)
    if not m:
        return {}
    end_month = MONTHS[m.group(4)]
    start_month = MONTHS[m.group(2)] if m.group(2) else end_month
    start = _future(int(m.group(1)), start_month, today)
    if start is None:
        return {}
    try:
        end = date(start.year + (end_month < start_month), end_month, int(m.group(3)))
    except ValueError:
        return {}
    nights = (end - start).days
    if not 1 <= nights <= 30:
        return {}
    return {"date_from": start.isoformat(), "nights": nights, "month": start.month}


def parse_shift(text: str) -> dict:
    """Пересборка: «на два дня позже», «бюджет меньше». Возвращает {"days": n} / {"budget_k": k}."""
    t = text.lower().replace("ё", "е")
    out = {}
    if m := re.search(r"на\s+(\d+|\w+)\s+(?:дн\w*|день)\s+(позже|раньше)", t):
        if n := _num(m.group(1)):
            out["days"] = n if m.group(2) == "позже" else -n
    if re.search(r"бюджет\w*\s+(?:по)?(?:меньше|ниже)|(?:по)?меньше\s+бюджет", t):
        out["budget_k"] = 0.8
    return out


def parse_cheaper(text: str) -> bool:
    """«а можно подешевле?» — просьба сдвинуть цену вниз, а не выбор самого дешёвого варианта."""
    t = text.lower().replace("ё", "е")
    return bool(re.search(r"подешевле|дешевле|бюджетнее|не так дорог|слишком дорог|сэкономить", t))


# второе слово названия места: «Красное море», «Краснодарский край», «Юго-Восточная Азия», «Горная Шория»
GEO_NOUN = r"(?:мор|кра[йяе]|побереж|полян|област|остров|ази|океан|восток|запад|столиц|республик|шори|хутор|ривьер|залив)[а-яё]*"
PLACE = rf"[А-ЯЁ][а-яё-]{{2,}}(?:\s+(?:[А-ЯЁ][а-яё-]{{2,}}|{GEO_NOUN}))?"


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
    if m and not m.group(1).startswith(("друг", "что", *MONTHS)):  # «а лучше в сентябре» — это дата, не место
        out["destination"] = m.group(1)
    # «В Сочи в июле», «хочу в Красную Поляну», «в Татарстан» — место с большой буквы после «в/на»;
    # месяц с большой буквы — не место
    elif (m := re.search(rf"(?:^|\s)(?:[Вв]о?|[Нн]а)\s+({PLACE})", text)) and not m.group(1).lower().startswith(
            tuple(MONTHS)):
        out["destination"] = m.group(1).lower()
    # «хочу в турцию», «на красное море» — с маленькой буквы это только догадка: узел направлений возьмёт её,
    # если она совпала с каталогом целиком, и промолчит, если нет («в отпуск», «на неделю»)
    elif m := re.search(rf"(?:^|\s)(?:во?|на)\s+([а-яё-]{{4,}}(?:\s+{GEO_NOUN})?)", t):
        if not m.group(1).startswith((*MONTHS, "отпуск", "недел", "отдых", "путешеств", "выходн")):
            out["place_guess"] = m.group(1)
    return out


PICK_VERBS = r"брон|оформ|бери|берём|берем|возьм|выбира|покупа|давай|хочу|оплач"
# «подешевле» и «подороже» — сдвиг цены (parse_cheaper), а не выбор варианта
PICKS = [("cheapest", r"сам\w*\s+(?:дешев|выгодн|бюджетн)"),
         ("balanced", r"оптимальн|сбалансир"),
         ("comfort", r"комфортн\w*\s+вариант|сам\w*\s+комфортн|\bкомфортн(?:ый|ое|ую)\b|премиум")]
QUESTION_START = (r"^(?:а\s+)?(?:там|есть ли|можно ли|сколько|какая|какой|какие|какое|нужна ли|нужен ли|нужно ли|"
                  r"будет ли|правда ли|насколько|далеко ли|почему|а что с|что с)\b")


def has_pick_verb(text: str) -> bool:
    return bool(re.search(PICK_VERBS, text.lower().replace("ё", "е")))


def parse_pick(text: str) -> str | None:
    """«сразу бронируй самое дешёвое» → cheapest. Нужен глагол выбора, иначе «комфортно с детьми» — не выбор."""
    t = text.lower().replace("ё", "е")
    if not has_pick_verb(t):
        return None
    return next((label for label, pattern in PICKS if re.search(pattern.replace("ё", "е"), t)), None)


def is_question(text: str) -> bool:
    t = text.lower().strip().replace("ё", "е")
    return t.endswith("?") or bool(re.search(QUESTION_START, t))


def default_date_from(month: int, today: date | None = None) -> str:
    """Вторая суббота месяца в ближайшем будущем: «в октябре» в начале октября — этот октябрь, в конце — следующий."""
    today = today or date.today()
    for year in (today.year, today.year + 1):
        first = date(year, month, 1)
        second_sat = first + timedelta(days=(5 - first.weekday()) % 7 + 7)
        if second_sat >= today + timedelta(days=3):  # пара дней на сборы
            return second_sat.isoformat()
    return second_sat.isoformat()


def missing_slots(brief: dict) -> list[str]:
    """Служебные дефолты состава не заменяют ответ путешественника."""
    hotel_only = brief.get("transport") == "none"
    sources = brief.get("sources") or {}
    where = any(brief.get(k) for k in ("destination_scope", "wanted_destination", "place_guess", "destination_id")) or \
        brief.get("trip_type", "any") != "any" or "trip_type" in sources or \
        bool(PLACE_INTERESTS & set(brief.get("interests") or [])) or bool(brief.get("excluded_destinations"))
    filled = {"origin_city": hotel_only or bool(brief.get("origin_city")), "where": where,
              "month": bool(brief.get("month")), "nights": bool(brief.get("nights")),
              "adults": "adults" in sources, "children_ages": not brief.get("kids_unknown", 0)}
    return [slot for slot in REQUIRED if not filled[slot]]
