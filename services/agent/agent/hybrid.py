"""Гибридный агент: свобода в выборе пути, рельсы на выходе (docs/HYBRID.md).

Модель сама решает, что спросить, где искать, какие варианты показать и как их назвать. Код:
- держит факты — цены и состыковки считаются при сборке пакета из id предложений;
- проверяет показ — карточки и пакеты, нарушающие бриф (часы в пути, виза, исключения, «тёплое море»,
  названное место), и подписи, расходящиеся с данными пакета, возвращаются модели с причиной;
- ограничивает шаги — повтор того же вызова, лишние поиски, лимит шагов; исчерпала лимит — ход доделывает граф.

AGENT_ENGINE=hybrid — всё включено; AGENT_ENGINE=free — те же инструменты без проверок и без plan_options
(свободный агент F1 из ml/eval/FREEDOM_REPORT.md на этой архитектуре — для сравнения).
"""

import json
import re
import time
from datetime import date
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from agent import llm, prompts
from agent.graph import (MEAL_NAMES, _assemble, _brief_chips, _combos_for, _destination_card, _in_cart, _name_hit,
                         pick_bundles)
from agent.tools import Tools

MAX_STEPS = 8
MAX_DESTINATION_SEARCHES = 2
VISA_OK = {"none", "free", "on_arrival"}
BRIEF_ENUMS = {"transport": {"included", "none"}, "trip_type": {"beach", "city", "mountains", "any"}}
DATA_TOOLS = {"search_destinations", "get_climate", "get_visa_rule", "search_transport", "search_hotels", "list_origins"}

PROMPT = """Ты — агент Островка: ведёшь путешественника от идеи поездки до корзины. Сегодня {today}.
Сам решай, что спросить, где искать и что показать. Цены, отели, рейсы и погоду бери только из инструментов, пакет поездки собирай только инструментами сборки. Ход заканчивается, когда ты вызываешь ask_user, show_destinations, show_options или add_to_cart либо отвечаешь текстом.
Что понял о поездке, записывай через update_brief; что принял сам, а человек не говорил, перечисли ещё и в assumed — пользователь увидит это как допущение.{extra}

Принципы:
- Спрашивай только то, без чего нельзя искать, не больше трёх вопросов за раз и с готовыми вариантами ответа. Остальное прими по умолчанию и скажи, что принял.
- «Тёплое море» — тёплые и вода (от 24 °C), и воздух (от 25 °C).
- Если место не названо, предложи 2–4 направления: почему именно оно, погода, сколько в пути, цена «от», виза.
- Показывай 2–3 пакета, которые действительно различаются (цена, отель, удобство дороги). У каждого — почему подходит, чем пожертвовали, какие риски.
- Сравнивай не только цену: отмена, питание, расположение, время в пути, состыковка прилёта и заселения.
- Новые условия («на два дня позже», «бюджет меньше», «с собакой») — пересобери план, не начиная разговор заново.
- В корзину кладёшь только по явной просьбе. Если чего-то нет в каталоге, честно скажи и предложи ближайшее."""

MACRO = """
plan_options — самый быстрый путь к вариантам: сам находит рейсы, отели и трансферы, собирает и проверяет 4–5 разных пакетов. search_hotels и build_bundle — когда нужно что-то особенное."""

GUARDS = """
Показ проверяет код. Карточка или пакет, которые нарушают бриф (часы в пути, виза, исключённые страны, названное место, «тёплое море»), и подпись, которая расходится с данными пакета, вернутся с причиной — поправь и покажи снова."""


# ---------- аргументы инструментов ----------

class Question(BaseModel):
    question: str
    options: list[str] = Field(description="2–5 готовых вариантов ответа")


class DestinationPick(BaseModel):
    destination_id: str
    why: list[str] = Field(description="1–4 коротких причины, почему подходит этому путешественнику")


class BundlePick(BaseModel):
    bundle_id: str
    title: str = Field(description="Короткое имя варианта, например «Дешевле всего»")
    why: list[str]
    tradeoffs: list[str] = Field(description="Чем пришлось пожертвовать")
    risks: list[str] = []


class AskArgs(BaseModel):
    message: str = Field(description="Текст пользователю перед вопросами")
    questions: list[Question]


class ShowDestinationsArgs(BaseModel):
    message: str
    items: list[DestinationPick]


class ShowOptionsArgs(BaseModel):
    message: str
    items: list[BundlePick]


class CartArgs(BaseModel):
    bundle_id: str
    message: str


class SearchDestinationsArgs(BaseModel):
    month: int = Field(ge=1, le=12)
    origin_id: str | None = Field(None, description="IATA-код города вылета (MOW, LED, KZN…); null — только отель")
    trip_type: str = Field("any", description="beach | city | mountains | any")
    min_sea_c: float | None = None
    min_air_c: float | None = None
    max_travel_hours: float | None = None
    visa_free_only: bool = False
    nights: int = 7
    adults: int = 2
    children: int = 0
    date_out: str | None = Field(None, description="ГГГГ-ММ-ДД, если дата известна")


class ClimateArgs(BaseModel):
    destination_id: str
    month: int


class VisaArgs(BaseModel):
    country_code: str = Field(description="Код страны, например TR, EG, AE")


class TransportArgs(BaseModel):
    origin_id: str
    destination_id: str
    date_out: str = Field(description="ГГГГ-ММ-ДД")
    nights: int
    adults: int
    children: int = 0


class HotelsArgs(BaseModel):
    destination_id: str
    check_in: str = Field(description="ГГГГ-ММ-ДД")
    nights: int
    adults: int
    children_ages: list[int] = []
    pets: bool = False
    sort: str = Field("price", description="price | beach (ближе к морю) | stars | lift (ближе к подъёмнику)")
    district: str | None = Field(None, description="Только этот район, если у направления есть районы")
    limit: int = Field(10, le=20)


class PlanArgs(BaseModel):
    destination_id: str
    date_from: str = Field(description="ГГГГ-ММ-ДД — дата вылета или заезда")
    nights: int
    adults: int = 2
    children_ages: list[int] = []
    pets: bool = False
    origin_id: str | None = Field(None, description="IATA-код города вылета; null — только отель, без дороги")


class BundleArgs(BaseModel):
    rate_id: str = Field(description="Тариф отеля из search_hotels")
    outbound_id: str | None = Field(None, description="Рейс или поезд туда из search_transport; без него — только отель")
    return_id: str | None = None


class BriefArgs(BaseModel):
    origin_city: str | None = None
    month: int | None = Field(None, ge=1, le=12)
    date_from: str | None = None
    nights: int | None = Field(None, ge=1, le=30)
    adults: int | None = Field(None, ge=1)
    children_ages: list[int] | None = None
    pets: bool | None = None
    budget_rub: int | None = None
    trip_type: str | None = Field(None, description="beach | city | mountains | any")
    min_sea_c: float | None = None
    min_air_c: float | None = None
    max_travel_hours: float | None = Field(None, description="Лимит часов в пути в одну сторону, если просили")
    visa_free_only: bool | None = None
    transport: str | None = Field(None, description="none — только отель, дорогу не ищем")
    destination_scope: str | None = Field(None, description="Город, страна или регион, если человек назвал место")
    exclude: list[str] | None = Field(None, description="Страны или города, которые человек не хочет")
    assumed: list[str] = Field([], description="Какие из полей выше ты принял сам, а человек не говорил")


class Empty(BaseModel):
    pass


def _schema(model: type[BaseModel]) -> dict:
    """JSON-схема без $ref и anyOf-null: так её одинаково понимают GigaChat и OpenAI."""
    raw = model.model_json_schema()
    defs = raw.pop("$defs", {})

    def inline(x):
        if isinstance(x, list):
            return [inline(v) for v in x]
        if not isinstance(x, dict):
            return x
        if "$ref" in x:
            return inline(defs[x["$ref"].split("/")[-1]])
        if "anyOf" in x:
            kinds = [k for k in x["anyOf"] if k.get("type") != "null"]
            if len(kinds) == 1:
                rest = {k: v for k, v in x.items() if k != "anyOf" and not (k in ("title", "default") and not isinstance(v, dict))}
                return inline({**kinds[0], **rest})
        # «title» как подпись схемы убираем, а свойство с именем title — нет
        return {k: inline(v) for k, v in x.items() if not (k in ("title", "default") and not isinstance(v, dict))}

    return inline(raw)


# ---------- проверки на выходе ----------

def destination_problems(d: dict, brief: dict, origin_known: bool) -> list[str]:
    city, out = d["city"], []
    tr, limit = d.get("travel"), brief.get("max_travel_hours")
    if limit and tr and tr["hours"] > limit:
        out.append(f"{city}: {tr['hours']} ч в пути, а лимит {limit:g} ч")
    if brief.get("visa_free_only") and d["visa"]["regime"] not in VISA_OK:
        out.append(f"{city}: нужна виза, а просили без визы")
    for name in brief.get("excluded_destinations") or []:
        if name.upper() == d["destination_id"] or _name_hit(name, d):
            out.append(f"{city}: «{name}» человек исключил")
    if (scope := brief.get("destination_scope")) and not _name_hit(scope, d):
        out.append(f"{city}: человек назвал «{scope}»")
    if brief.get("trip_type") == "beach":
        sea, air = d["climate"].get("sea_c"), d["climate"].get("air_max_c")
        if sea is None or sea < (brief.get("min_sea_c") or 24) or air < (brief.get("min_air_c") or 25):
            out.append(f"{city}: вода {sea} °C, воздух {air} °C — не «тёплое море»")
    if brief.get("transport") != "none" and not origin_known:
        out.append(f"{city}: цена «от» найдена без города вылета — это только отель; ищи с origin_id")
    return out


def bundle_problems(combo: dict, d: dict | None, brief: dict) -> list[str]:
    out = []
    limit = brief.get("max_travel_hours")
    for seg in (combo.get("out"), combo.get("back")):
        if seg and limit and seg["duration_min"] / 60 > limit + 0.25:
            out.append(f"дорога {seg['duration_min'] / 60:.1f} ч, а лимит {limit:g} ч")
            break
    if d:
        out += [p for p in destination_problems(d, brief, True) if "цена «от»" not in p and " ч в пути" not in p]
    return out


NUM = r"(\d[\d\s  ]*(?:[.,]\d+)?)"


def _num(raw: str) -> float:
    return float(re.sub(r"[\s  ]", "", raw).replace(",", "."))


def claim_problems(text: str, combo: dict, known_rub: set[int]) -> list[str]:
    """Подпись или строка объяснения против фактов пакета. Ловим то, что модель путала в прогонах."""
    t, hotel, rate = text.lower(), combo["hotel"], combo["rate"]
    out_seg, back = combo.get("out"), combo.get("back")
    bad = []
    if re.search(r"гибк|бесплатн\w* отмен|отмена бесплатн|free cancel", t) and rate["cancellation"] != "free" \
            and not re.search(r"(без|нет)\s+(гибк|бесплатн)|невозврат", t):
        bad.append(f"«{text}»: тариф невозвратный")
    if re.search(r"вс[её] включено|all.?inclusive", t) and rate["meal"] != "AI" and not re.search(r"(не|без)\s+«?вс", t):
        bad.append(f"«{text}»: питание {MEAL_NAMES[rate['meal']]}, не всё включено")
    if re.search(r"завтрак", t) and rate["meal"] == "RO" and not re.search(r"(без|нет)\s+завтрак", t):
        bad.append(f"«{text}»: в тарифе нет питания")
    if out_seg and re.search(r"прям|без пересад", t) and (out_seg["stops"] or (back and back["stops"])) \
            and not re.search(r"не прям|с пересад", t):
        bad.append(f"«{text}»: в дороге есть пересадка")
    for m in re.finditer(r"(\d)\s*(?:\*|★|-?зв[её]зд)", t):
        if hotel["stars"] and int(m.group(1)) != hotel["stars"] and not re.search(r"не\s+" + m.group(1), t):
            bad.append(f"«{text}»: у отеля {hotel['stars']}★")
    distances = [x for x in (hotel.get("to_beach_m"), hotel.get("to_lift_m")) if x is not None]
    for m in re.finditer(NUM + r"\s*(км|м)\b", t):
        meters = _num(m.group(1)) * (1000 if m.group(2) == "км" else 1)
        if meters >= 20 and not any(abs(meters - x) <= max(60, 0.2 * x) for x in distances):
            bad.append(f"«{text}»: в данных до моря {hotel.get('to_beach_m')} м"
                       + (f", до подъёмника {hotel['to_lift_m']} м" if hotel.get("to_lift_m") is not None else ""))
    for m in re.finditer(NUM + r"\s*(?:₽|руб|тыс)", t):
        rub = _num(m.group(1)) * (1000 if "тыс" in t[m.end() - 3:m.end() + 3] and _num(m.group(1)) < 10000 else 1)
        if rub >= 500 and not any(abs(rub - k) <= max(1000, 0.01 * k) for k in known_rub):
            bad.append(f"«{text}»: суммы {int(rub)} ₽ нет в данных пакета")
    return bad


# ---------- ход ----------

def _state_view(st: dict) -> dict:
    brief = {k: v for k, v in st["brief"].items()
             if v not in (None, [], {}, False, "", "any", "included", 0)
             and k not in ("weights", "missing", "asked", "summary")}
    return {"этап": st["stage"], "бриф": brief,
            "направления_на_экране": [{"id": d["destination_id"], "город": d["city"]} for d in st["destinations"]],
            "пакеты_на_экране": [{"bundle_id": b["bundle_id"], "название": b["title"], "цена_руб": b["total_rub"]}
                                 for b in st["bundles"]]}


def _compact_hotel(h: dict) -> dict:
    rates = sorted(h["rates"], key=lambda r: r["total_rub"])[:4]
    return {"hotel_id": h["hotel_id"], "name": h["name"], "stars": h["stars"], "kind": h.get("kind"),
            "district": h.get("district"), "to_beach_m": h["to_beach_m"], "to_lift_m": h.get("to_lift_m"),
            "kids_friendly": h["kids_friendly"], "rating": h["rating"],
            "rates": [{"rate_id": r["rate_id"], "meal": r["meal"], "room": r["room"], "cancellation": r["cancellation"],
                       "total_rub": r["total_rub"]} for r in rates]}


def _seg_facts(s: dict | None) -> dict | str:
    if not s:
        return "добираются сами"
    return {"вид": s["kind"], "вылет": s["depart_at"], "прибытие": s["arrive_at"],
            "в_пути_ч": round(s["duration_min"] / 60, 1), "пересадок": s["stops"], "багаж": s.get("baggage")}


def _combo_facts(bundle_id: str, combo: dict, brief: dict) -> dict:
    hotel, rate = combo["hotel"], combo["rate"]
    budget = brief.get("budget_rub")
    return {"bundle_id": bundle_id, "total_rub": combo["total_rub"],
            "over_budget_rub": max(0, combo["total_rub"] - budget) if budget else 0,
            "туда": _seg_facts(combo.get("out")), "обратно": _seg_facts(combo.get("back")),
            "отель": {"название": hotel["name"], "звёзд": hotel["stars"], "район": hotel.get("district"),
                      "до_моря_м": hotel["to_beach_m"], "до_подъёмника_м": hotel.get("to_lift_m"),
                      "детям": hotel["kids_friendly"], "питание": MEAL_NAMES[rate["meal"]],
                      "отмена": "бесплатная" if rate["cancellation"] == "free" else "невозвратный тариф",
                      "цена_отеля_руб": rate["total_rub"]},
            "предупреждения": [c["message"] for c in combo["checks"] if c["status"] != "ok"]}


class HybridTurn:
    def __init__(self, state: dict, history: list[dict], trace: list, guards: bool, macro: bool):
        self.st, self.history, self.trace, self.guards, self.macro = state, history, trace, guards, macro
        self.brief = state["brief"]
        self.messages_out: list[dict] = []
        self.done = False
        self.found: dict[str, tuple[dict, bool]] = {d["destination_id"]: (d, True) for d in state["destinations"]}
        self.segments: dict[str, tuple[dict, dict]] = {}
        self.hotels: dict[str, tuple[dict, dict, dict]] = {}
        self.built: dict[str, tuple[dict, dict]] = {}  # bundle_id → (combo, контекст сборки)
        self.calls: dict[str, Any] = {}
        self.destination_searches = 0
        self.rejections = 0

    async def _mcp(self, name: str, summary: str, **args):
        async with Tools(self.trace) as tools:
            return await tools.call("hybrid", name, summary, **args)

    def _note_brief(self, patch: dict, assumed: set[str] = frozenset(), source: str = "user") -> None:
        for k, v in patch.items():
            if v is None or (k in BRIEF_ENUMS and v not in BRIEF_ENUMS[k]):
                continue
            self.brief[k] = v
            mark = "inferred" if k in assumed or source != "user" else "user"
            if self.brief.get("sources", {}).get(k) == "user" and mark != "user":
                continue  # сказанное человеком не перетираем допущением
            self.brief.setdefault("sources", {})[k] = mark
            assumptions = set(self.brief.get("assumptions") or [])
            self.brief["assumptions"] = sorted(assumptions | {k} if mark != "user" else assumptions - {k})
        if patch.get("date_from"):
            self.brief["month"] = int(str(patch["date_from"])[5:7])
        if self.brief.get("trip_type") == "beach":
            self.brief["min_sea_c"] = self.brief.get("min_sea_c") or 24.0
            self.brief["min_air_c"] = self.brief.get("min_air_c") or 25.0

    # --- данные ---

    async def search_destinations(self, **a) -> dict:
        self.destination_searches += 1
        if self.guards and self.destination_searches > MAX_DESTINATION_SEARCHES:
            return {"error": "Направления в этом ходе уже искались дважды. Покажи найденное или спроси пользователя."}
        res = await self._mcp("search_destinations", "направления", limit=12, pets=bool(self.brief.get("pets")), **a)
        for d in res["items"]:
            self.found[d["destination_id"]] = (d, bool(a.get("origin_id")))
        items = []
        for d in res["items"]:
            item = {"destination_id": d["destination_id"], "city": d["city"], "country": d["country"], "tags": d["tags"],
                    "climate": {k: d["climate"].get(k) for k in ("air_max_c", "sea_c", "rainy_days")},
                    "travel": d["travel"], "visa": d["visa"]["regime"], "est_total_rub": d["est_total_rub"]}
            if self.guards and (problems := destination_problems(d, self.brief, bool(a.get("origin_id")))):
                item["не_подходит"] = problems  # видно сразу, чтобы не показывать заведомо отказное
            items.append(item)
        return {"items": items, "rejected": [{"destination_id": r["destination_id"], "city": r["city"],
                                              "reason": r["reason"]} for r in res["rejected"][:8]]}

    async def get_climate(self, **a) -> dict:
        return await self._mcp("get_climate", "климат", **a)

    async def get_visa_rule(self, **a) -> dict:
        return await self._mcp("get_visa_rule", "виза", **a)

    async def list_origins(self) -> list:
        return await self._mcp("list_origins", "города вылета")

    async def search_transport(self, **a) -> dict:
        res = await self._mcp("search_transport", "рейсы и поезда", **a)
        out = {}
        for leg in ("outbound", "return"):
            segs = sorted(res[leg], key=lambda s: s["price_rub"])[:6]
            for s in segs:
                self.segments[s["id"]] = (s, a)
            out[leg] = [{k: s.get(k) for k in ("id", "kind", "carrier", "depart_at", "arrive_at", "duration_min",
                                               "stops", "baggage", "price_rub")} for s in segs]
        return out

    async def search_hotels(self, sort: str = "price", district: str | None = None, limit: int = 10, **a) -> dict:
        hotels = await self._mcp("search_hotels", "отели", **a)
        pool = [h for h in hotels if not district or district.lower() in (h.get("district") or "").lower()]
        key = {"beach": lambda h: h["to_beach_m"] if h["to_beach_m"] is not None else 10 ** 6,
               "lift": lambda h: h.get("to_lift_m") if h.get("to_lift_m") is not None else 10 ** 6,
               "stars": lambda h: -(h["stars"] or 0)}.get(sort, lambda h: min(r["total_rub"] for r in h["rates"]))
        pool.sort(key=key)
        for h in pool[:limit]:
            for r in h["rates"]:
                self.hotels[r["rate_id"]] = (h, r, a)
        districts: dict[str, int] = {}
        for h in hotels:
            if h.get("district"):
                districts[h["district"]] = districts.get(h["district"], 0) + 1
        return {"total_found": len(hotels), "districts": districts, "hotels": [_compact_hotel(h) for h in pool[:limit]]}

    # --- сборка ---

    def _trip(self, destination_id: str, date_from: str, nights: int, adults: int, children_ages: list[int],
              pets: bool, origin_id: str | None) -> dict:
        return {**self.brief, "destination_id": destination_id, "date_from": date_from, "nights": nights,
                "adults": adults, "children_ages": children_ages, "pets": pets, "origin_city": origin_id,
                "transport": "included" if origin_id else "none"}

    def _remember(self, combo: dict, trip: dict) -> str:
        bundle_id = f"hb_{trip['destination_id']}_{trip['date_from']}_{len(self.built) + 1}"
        self.built[bundle_id] = (combo, trip)
        fields = {k: trip[k] for k in ("destination_id", "date_from", "nights", "adults", "children_ages", "pets",
                                       "transport")}
        if trip.get("origin_city"):
            fields["origin_city"] = trip["origin_city"]
        self._note_brief({k: v for k, v in fields.items() if k not in self.brief.get("sources", {})
                          or self.brief.get(k) in (None, [])}, source="inferred")
        self._note_brief({k: v for k, v in fields.items() if k in ("destination_id", "date_from")}, source="inferred")
        return bundle_id

    async def plan_options(self, **a) -> dict:
        if not a.get("origin_id") and self.brief.get("transport") != "none":
            if not self.brief.get("origin_city"):
                return {"error": "нужен город вылета (origin_id) — или запиши transport=none, если человеку нужен только отель"}
            a["origin_id"] = self.brief["origin_city"]
        trip = self._trip(a["destination_id"], a["date_from"], a["nights"], a.get("adults", 2),
                          a.get("children_ages") or [], a.get("pets", False), a.get("origin_id"))
        async with Tools(self.trace) as tools:
            combos = await _combos_for(tools, trip, trip["date_from"], node="hybrid")
        if not combos:
            return {"error": "на эти даты ничего не состыковалось — сдвинь даты или выбери другое место"}
        picks = list(pick_bundles(combos, trip).values())
        taken = {c["hotel"]["hotel_id"] for c in picks}
        extra = [min((c for c in combos if c["hotel"]["hotel_id"] not in taken and c["hotel"]["to_beach_m"] is not None),
                     key=lambda c: (c["hotel"]["to_beach_m"], c["total_rub"]), default=None),
                 max((c for c in combos if c["hotel"]["hotel_id"] not in taken),
                     key=lambda c: ({"AI": 3, "HB": 2, "BB": 1}.get(c["rate"]["meal"], 0), c["rate"]["cancellation"] == "free",
                                    -c["total_rub"]), default=None)]
        unique, seen = [], set()
        for c in [*picks, *extra]:
            if c is not None and id(c) not in seen:
                seen.add(id(c))
                unique.append(c)
        return {"candidates": [_combo_facts(self._remember(c, trip), c, trip) for c in unique],
                "note": "Выбери 2–3 различающихся и покажи через show_options со своими названиями и объяснениями."}

    async def build_bundle(self, rate_id: str, outbound_id: str | None = None, return_id: str | None = None) -> dict:
        if rate_id not in self.hotels:
            return {"error": f"тариф {rate_id} не найден — сначала search_hotels в этом ходе"}
        hotel, rate, ctx = self.hotels[rate_id]
        pairs, origin = [(None, None)], None
        if outbound_id or return_id:
            if outbound_id not in self.segments or return_id not in self.segments:
                return {"error": "рейс туда или обратно не найден — сначала search_transport в этом ходе"}
            pairs, origin = [(self.segments[outbound_id][0], self.segments[return_id][0])], self.segments[outbound_id][1]["origin_id"]
        trip = self._trip(ctx["destination_id"], ctx["check_in"], ctx["nights"], ctx["adults"],
                          ctx.get("children_ages") or [], ctx.get("pets", False), origin)
        transfers = await self._mcp("search_transfers", "трансферы", destination_id=trip["destination_id"]) if origin else []
        combos = _assemble(trip, {"outbound": [], "return": []}, [{**hotel, "rates": [rate]}], transfers,
                           pairs=None if not origin else pairs)
        if not combos:
            return {"error": "пакет не стыкуется (проверка состыковок не прошла) — возьми другие рейсы или даты"}
        return _combo_facts(self._remember(combos[0], trip), combos[0], trip)

    def update_brief(self, assumed: list[str] | None = None, exclude: list[str] | None = None, **a) -> dict:
        if exclude:
            a["excluded_destinations"] = sorted(set(self.brief.get("excluded_destinations") or []) | set(exclude))
        self._note_brief(a, set(assumed or []))
        return {"ok": True}

    # --- что видит пользователь ---

    def ask_user(self, message: str, questions: list) -> dict:
        cards = []
        for n, q in enumerate(questions[:3], 1):
            cards.append({"type": "question_card", "question_id": f"hq{n}", "slot": "free", "title": q["question"],
                          "question": q["question"], "mode": "single", "required": False, "allow_free_text": True,
                          "options": [{"id": f"o{i}", "label": o} for i, o in enumerate(q["options"][:5], 1)]})
        self.st["pending_questions"] = [f"{c['question_id']}|{c['title']}|" + "|".join(o["label"] for o in c["options"])
                                        for c in cards]
        self._show(message, [_chips(self.brief), *cards])
        return {"ok": True}

    async def show_destinations(self, message: str, items: list) -> dict:
        cards, problems, unknown = [], [], []
        for it in items:
            if it["destination_id"] not in self.found:
                unknown.append(it["destination_id"])
                continue
            d, origin_known = self.found[it["destination_id"]]
            issues = destination_problems(d, self.brief, origin_known) if self.guards and "est_total_rub" in d else []
            if issues:
                problems += issues
                continue
            card = _destination_card(d, [x for x, _ in self.found.values() if "est_total_rub" in x], self.brief) \
                if "est_total_rub" in d else dict(d)
            card["why"] = it["why"][:4]
            cards.append(card)
        if not cards:
            self.rejections += 1
            return {"error": "показать нечего", "отказы": problems,
                    "неизвестные_id": unknown, "hint": "найди другие направления или поправь бриф, если человек согласен"}
        self.st["destinations"], self.st["stage"] = cards, "destinations"
        blocks = [_chips(self.brief), {"type": "destination_cards", "items": cards}]
        if problems:
            self.rejections += 1
            blocks.insert(1, {"type": "notice", "level": "info", "text": "Не показал: " + "; ".join(problems)})
        self._show(message, blocks)
        return {"ok": True}

    async def show_options(self, message: str, items: list) -> dict:
        chosen = [(self.built[it["bundle_id"]], it) for it in items if it["bundle_id"] in self.built]
        if not chosen:
            return {"error": "ни одного bundle_id из plan_options или build_bundle"}
        known = {int(i["price_rub"]) for (c, _), _ in chosen for i in c["items"]}
        totals = [c["total_rub"] for (c, _), _ in chosen]
        budget = self.brief.get("budget_rub")
        known |= set(totals) | {abs(a - b) for a in totals for b in totals} | \
            ({budget, *(abs(t - budget) for t in totals)} if budget else set())
        problems, bundles = [], []
        for (combo, trip), it in sorted(chosen, key=lambda x: x[0][0]["total_rub"]):
            if self.guards:
                d = self.found.get(trip["destination_id"], (None, True))[0]
                issues = bundle_problems(combo, d if d and "est_total_rub" in d else None, self.brief)
                lines = [it["title"], *it["why"], *it["tradeoffs"], *(it.get("risks") or [])]
                issues += [p for line in lines for p in claim_problems(line, combo, known)]
                if issues:
                    problems += [f"{it['bundle_id']}: {p}" for p in issues]
                    continue
            risks = list(it.get("risks") or [])
            if budget and combo["total_rub"] > budget and not any("бюджет" in r.lower() for r in risks):
                risks.append(f"Выше бюджета на {combo['total_rub'] - budget:,} ₽".replace(",", " "))
            bundles.append({"bundle_id": it["bundle_id"], "label": "", "title": it["title"],
                            "total_rub": combo["total_rub"], "score": float(combo.get("score") or 0),
                            "items": combo["items"], "checks": combo["checks"],
                            "explanation": {"why": it["why"], "tradeoffs": it["tradeoffs"], "risks": risks}})
        if problems and (not bundles or self.rejections == 0):
            self.rejections += 1
            return {"error": "показ не прошёл проверку", "проблемы": problems,
                    "hint": "исправь подписи по фактам пакета или выбери другие пакеты и вызови show_options снова"}
        labels = ["cheapest", "balanced", "comfort"] if len(bundles) >= 3 else ["cheapest", "comfort"][:len(bundles)]
        for b, label in zip(bundles, labels + ["comfort"] * 5):
            b["label"] = label
        self.st["bundles"], self.st["stage"], self.st["selected_bundle_id"] = bundles, "options", None
        fallback = "Собрал варианты: " + "; ".join(f"{b['title']} — {b['total_rub']:,} ₽".replace(",", " ")
                                                  for b in bundles)
        self._show(message, [_chips(self.brief), {"type": "bundle_comparison", "items": bundles}], fallback)
        return {"ok": True}

    def add_to_cart(self, bundle_id: str, message: str) -> dict:
        bundle = next((b for b in self.st["bundles"] if b["bundle_id"] == bundle_id), None)
        if bundle is None:
            return {"error": "этого пакета нет на экране — сначала show_options"}
        self.st["selected_bundle_id"], self.st["stage"] = bundle_id, "cart"
        self._show(message or _in_cart(bundle), [])
        return {"ok": True}

    def _show(self, text: str, blocks: list[dict], fallback: str | None = None) -> None:
        self.messages_out.append({"text": text, "blocks": blocks, "fallback_text": fallback or text})
        self.done = True

    def tools(self) -> dict[str, tuple[Any, type[BaseModel], str]]:
        spec = {
            "list_origins": (self.list_origins, Empty, "Города вылета, которые знает каталог (IATA-коды)."),
            "search_destinations": (self.search_destinations, SearchDestinationsArgs,
                                    "Направления каталога под месяц и тип отдыха: климат, часы в пути, цена «от», виза. "
                                    "Для beach фильтрует по воде и воздуху. Отсеянные — в rejected с причиной."),
            "get_climate": (self.get_climate, ClimateArgs, "Средняя погода направления в месяце: воздух, вода, дожди."),
            "get_visa_rule": (self.get_visa_rule, VisaArgs, "Визовый режим для паспорта РФ."),
            "search_transport": (self.search_transport, TransportArgs, "Рейсы и поезда туда и обратно, цена за всех."),
            "search_hotels": (self.search_hotels, HotelsArgs, "Отели направления с тарифами на весь срок."),
            "build_bundle": (self.build_bundle, BundleArgs,
                             "Собрать пакет из тарифа отеля и (если нужна дорога) рейсов туда и обратно. Код проверит "
                             "состыковки и посчитает итог. Показывать можно только пакеты с bundle_id."),
            "update_brief": (self.update_brief, BriefArgs, "Записать, что известно о поездке, — пользователь видит бриф."),
            "ask_user": (self.ask_user, AskArgs, "Задать пользователю вопросы карточками. Заканчивает ход."),
            "show_destinations": (self.show_destinations, ShowDestinationsArgs,
                                  "Показать направления карточками со своими причинами. Заканчивает ход."),
            "show_options": (self.show_options, ShowOptionsArgs,
                             "Показать собранные пакеты для сравнения с объяснением. Заканчивает ход."),
            "add_to_cart": (self.add_to_cart, CartArgs, "Положить показанный пакет в корзину. Заканчивает ход."),
        }
        if self.macro:
            spec["plan_options"] = (self.plan_options, PlanArgs,
                                    "Быстро найти рейсы, отели и трансферы и собрать 4–5 разных проверенных пакетов "
                                    "на направление и даты. Возвращает их факты и bundle_id.")
        return spec

    async def run(self, user_text: str) -> bool:
        """True — ход завершён моделью; False — лимит шагов, ход доделает граф."""
        extra = (MACRO if self.macro else "") + (GUARDS if self.guards else "")
        system = prompts.system(PROMPT.format(today=date.today().isoformat(), extra=extra) + "\n\n" +
                                prompts.data_block("Что на экране и в брифе", _state_view(self.st)))
        msgs: list[dict] = [{"role": "system", "content": system}]
        for h in self.history[-8:]:
            msgs.append({"role": "user" if h["role"] == "user" else "ai", "content": h["text"]})
        msgs.append({"role": "user", "content": user_text})
        spec = self.tools()
        schemas = [{"type": "function", "function": {"name": name, "description": desc, "parameters": _schema(model)}}
                   for name, (_, model, desc) in spec.items()]
        for step in range(MAX_STEPS if self.guards else 14):
            started = time.perf_counter()
            text, calls = await llm.act(msgs, schemas)
            meta = llm.completion_metadata()
            self.trace.append({"node": "hybrid", "tool": "llm", "status": "ok", "model": meta.get("model"),
                               "tokens_in": meta.get("tokens_in", 0), "tokens_out": meta.get("tokens_out", 0),
                               "summary": f"шаг {step + 1}: " + (", ".join(c["name"] for c in calls) or "ответ текстом"),
                               "duration_ms": int((time.perf_counter() - started) * 1000)})
            msgs.append({"role": "ai", "content": text, "tool_calls": calls})
            if not calls:
                self._show(text or "Готово.", [])
                return True
            for call in calls:
                result = await self._call(spec, call)
                msgs.append({"role": "tool", "tool_call_id": call["id"],
                             "content": prompts.data_block(f"Результат {call['name']}", result)})
            if self.done:
                return True
        self.trace.append({"node": "hybrid", "tool": None, "status": "error", "summary": "лимит шагов", "duration_ms": 0})
        return False

    async def _call(self, spec: dict, call: dict) -> Any:
        name, started = call["name"], time.perf_counter()
        key = name + json.dumps(call["args"], sort_keys=True, ensure_ascii=False, default=str)
        if self.guards and key in self.calls and name in DATA_TOOLS:
            result = {"repeat": True, "hint": "Этот вызов уже был в этом ходе — результат выше. Двигайся дальше.",
                      "result": self.calls[key]}
        elif name not in spec:
            result = {"error": f"нет инструмента {name}"}
        else:
            fn, model, _ = spec[name]
            try:
                args = model.model_validate(call["args"]).model_dump(exclude_none=True)
                result = fn(**args)
                if hasattr(result, "__await__"):
                    result = await result
            except ValidationError as exc:
                result = {"error": "неверные аргументы: " + "; ".join(e["msg"] for e in exc.errors()[:3])}
            except Exception as exc:  # инструмент упал — модель узнает об этом, ход не роняем
                result = {"error": f"{type(exc).__name__}: инструмент не ответил"}
        if isinstance(result, dict) and result.get("error") and key in self.calls:
            result["hint"] = "Этот вызов с теми же аргументами уже не сработал. Поменяй аргументы или подход."
        self.calls[key] = result
        if name not in DATA_TOOLS:
            status = "error" if isinstance(result, dict) and result.get("error") else "ok"
            self.trace.append({"node": "hybrid", "tool": name, "status": status,
                               "summary": (json.dumps(result.get("проблемы") or result.get("отказы") or result["error"],
                                                      ensure_ascii=False) if status == "error"
                                           else json.dumps(call["args"], ensure_ascii=False))[:220],
                               "duration_ms": int((time.perf_counter() - started) * 1000)})
        return result


def _chips(brief: dict) -> dict:
    try:
        return _brief_chips(brief)
    except Exception:  # модель могла не заполнить поля, которые ждут чипы
        return {"type": "brief_summary", "chips": []}


def _event_text(st: dict, ev: dict) -> str:
    if ev["kind"] == "message":
        return ev.get("text") or ""
    action = ev.get("action") or {}
    kind = action.get("type")
    if kind in ("answer_question", "skip_question"):
        card = next((q.split("|") for q in st.get("pending_questions", []) if q.startswith(f"{action.get('question_id')}|")), None)
        title = card[1] if card else action.get("question_id")
        if kind == "skip_question":
            return f"На вопрос «{title}» не отвечаю — решай сам."
        labels = [card[1 + int(o[1:])] for o in action.get("option_ids") or [] if card and o[1:].isdigit()
                  and 1 + int(o[1:]) < len(card)]
        return f"Ответ на «{title}»: {', '.join(labels) or action.get('free_text') or action.get('option_ids')}"
    if kind == "select_destination":
        city = next((d["city"] for d in st["destinations"] if d["destination_id"] == action.get("destination_id")),
                    action.get("destination_id"))
        return f"Выбираю направление: {city} ({action.get('destination_id')})."
    if kind == "update_brief":
        return f"Поменял условия: {json.dumps(action.get('patch') or {}, ensure_ascii=False)}"
    return f"Действие: {json.dumps(action, ensure_ascii=False)}"


async def turn(state: dict, event: dict, history: list[dict], trace: list, *, guards: bool, macro: bool,
               fallback) -> tuple[list[dict], dict] | None:
    """Ход гибрида: (сообщения, состояние). None — модель не уложилась, ход доделывает граф (fallback)."""
    action = event.get("action") or {}
    if event["kind"] == "start":
        return [{"text": "Привет! Опишите поездку своими словами: куда хочется, когда, с кем и сколько готовы "
                         "потратить. Можно совсем размыто — «к тёплому морю в ноябре».", "blocks": []}], state
    if event["kind"] == "action" and action.get("type") == "select_bundle":
        bundle = next((b for b in state["bundles"] if b["bundle_id"] == action.get("bundle_id")), None)
        if bundle:  # клик по варианту — корзина без модели, как у графа
            state["selected_bundle_id"], state["stage"] = bundle["bundle_id"], "cart"
            return [{"text": _in_cart(bundle)[0].upper() + _in_cart(bundle)[1:], "blocks": []}], state
    original = json.loads(json.dumps(state))
    ht = HybridTurn(state, history, trace, guards, macro)
    try:
        finished = await ht.run(_event_text(state, event))
    except Exception as exc:  # LLM или gRPC недоступны — граф справится правилами
        trace.append({"node": "hybrid", "tool": None, "status": "error", "summary": f"модель: {type(exc).__name__}",
                      "duration_ms": 0})
        finished = False
    if finished:
        return ht.messages_out, ht.st
    if guards:
        trace.append({"node": "hybrid", "tool": None, "status": "ok", "summary": "ход доделывает граф", "duration_ms": 0})
        return await fallback(original)
    return [{"text": "Не успел собрать ответ за отведённые шаги — уточните, пожалуйста, запрос.", "blocks": []}], ht.st
