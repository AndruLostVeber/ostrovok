"""Каталог поставщиков: настоящие климатические нормы и отели (OpenStreetMap) + демо-цены,
синтетические рейсы и трансферы. Отели приходят от поставщиков (providers.py).

Генерация детерминирована: зерно считается от аргументов поиска, поэтому повторный поиск
даёт те же id и цены (корзина не «теряет» отель).
"""

import json
import math
import os
import threading
import random
import zlib
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from travel_mcp import aviasales_live, flights, ostrovok_live, providers

DATA_DIR = Path(os.getenv("DATA_DIR", Path(__file__).resolve().parents[2] / "data"))
BEACH_DEFAULTS = {"min_sea_c": 24.0, "min_air_c": 25.0}
VISA_FREE = {"none", "free", "on_arrival"}
NEAR_KM = 200  # ближе — это поездка на машине, а не перелёт


@lru_cache
def _load(name: str):
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


def destinations() -> dict[str, dict]:
    return {d["id"]: d for d in _load("seed/destinations.json")}


def origins() -> dict[str, dict]:
    return {o["id"]: o for o in _load("seed/origins.json")}


def _rng(*parts) -> random.Random:
    return random.Random(zlib.crc32("|".join(map(str, parts)).encode()))


def _km(a: dict, b: dict) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a["lat"], a["lon"], b["lat"], b["lon"]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def get_climate(destination_id: str, month: int) -> dict:
    data = _load("climate.json")
    norm = data["destinations"][destination_id][str(month)]
    return {"month": month, **norm, "source": data["source"]}


def get_visa_rule(country_code: str) -> dict:
    rule = _load("seed/visa.json").get(country_code)
    return rule or {"regime": "visa", "max_days": None, "note": "Нет данных — уточнить"}


def _flight_hours(origin: dict, dest: dict) -> tuple[float, int]:
    hours = _km(origin, dest) / 800 + 0.6
    stops = 0 if dest["direct"] else 1
    if stops:
        hours += 3.5
    return round(hours, 1), stops


def _ticket_rub(origin: dict, dest: dict) -> int:
    return int(4500 + _km(origin, dest) * 5.5)


def _default_day(month: int) -> date:
    """Вторая суббота месяца в ближайшем будущем — как у агента, если пользователь не назвал дату."""
    today = date.today()
    for year in (today.year, today.year + 1):
        first = date(year, month, 1)
        second_sat = first + timedelta(days=(5 - first.weekday()) % 7 + 7)
        if second_sat >= today + timedelta(days=3):
            return second_sat
    return second_sat


def _arrives_in_time(seg: dict, day: date) -> bool:
    """В день заезда или ночью до 6 утра — первая ночь в отеле не пропадает."""
    arrive = datetime.fromisoformat(seg["arrive_at"])
    return arrive.date() == day or (arrive.date() == day + timedelta(days=1) and arrive.hour < 6)


def min_trip_price(origin_id: str | None, destination_id: str, day: date, nights: int, adults: int,
                   children: int = 0, pets: bool = False) -> int | None:
    """Честное «от»: самый дешёвый рейс туда и обратно + самый дешёвый тариф + трансферы на эти даты.
    Рейсы, прибывающие на день позже заезда, не считаем — агент такие пакеты не собирает.
    Без города вылета («только отель») — только проживание."""
    hotels = search_hotels(destination_id, day.isoformat(), nights, adults, [7] * children, pets)
    if not hotels:
        return None
    stay = min(r["total_rub"] for h in hotels for r in h["rates"])
    if origin_id is None:
        return stay
    transport = search_transport(origin_id, destination_id, day.isoformat(), nights, adults, children)
    arrive_ok = [s for s in transport["outbound"] if _arrives_in_time(s, day)]
    if not arrive_ok or not transport["return"]:
        return None
    transfer = min(t["price_rub"] for t in search_transfers(destination_id))
    return min(s["price_rub"] for s in arrive_ok) + min(s["price_rub"] for s in transport["return"]) + stay + 2 * transfer


def search_destinations(month: int, origin_id: str | None, trip_type: str = "any", min_sea_c: float | None = None,
                        min_air_c: float | None = None, max_travel_hours: float | None = None,
                        visa_free_only: bool = False, nights: int = 7, adults: int = 2, children: int = 0,
                        limit: int = 10, date_out: str | None = None, pets: bool = False) -> dict:
    origin = origins()[origin_id] if origin_id else None  # None — только отель, дорога не нужна
    if trip_type == "beach":
        min_sea_c = BEACH_DEFAULTS["min_sea_c"] if min_sea_c is None else min_sea_c
        min_air_c = BEACH_DEFAULTS["min_air_c"] if min_air_c is None else min_air_c
    pax = adults + 0.75 * children

    day = date.fromisoformat(date_out) if date_out else _default_day(month)
    air_job = None
    if origin and flights.source() != "synthetic":
        # цены Aviasales на месяц туда и обратно — разом и параллельно, а не по запросу на направление
        air = aviasales_live.airport
        routes = [r for d in destinations().values() for r in (
            (air(origin), air(d), day), (air(d), air(origin), day + timedelta(days=nights)))]
        # с токеном Travelpayouts — ещё и конкретные рейсы с ссылками на билеты, тоже параллельно
        air_job = threading.Thread(target=lambda: (aviasales_live.prefetch(DATA_DIR, routes),
                                                   flights.prefetch(DATA_DIR, routes)))
        air_job.start()
    if air_job:
        air_job.join()
    # отели Островка: на карточках — только то, что уже в кэше; показанные города дозапрашиваем в фоне
    with ostrovok_live.without_waiting():
        found = _rank_destinations(month, origin, origin_id, trip_type, min_sea_c, min_air_c, max_travel_hours,
                                   visa_free_only, nights, adults, children, limit, day, pets, pax)
    if os.getenv("HOTELS_SOURCE", "osm") != "synthetic":
        dests = destinations()
        ostrovok_live.prefetch(DATA_DIR, [(dests[i["destination_id"]], day.isoformat(), nights, adults, [7] * children)
                                          for i in found["items"][:5]], budget_s=0)
    return found


def _rank_destinations(month, origin, origin_id, trip_type, min_sea_c, min_air_c, max_travel_hours,
                       visa_free_only, nights, adults, children, limit, day, pets, pax) -> dict:
    items, rejected = [], []
    for dest in destinations().values():
        if origin and (dest["id"] == origin_id or _km(origin, dest) < NEAR_KM):  # из Сочи на Поляну не летают
            continue
        climate = get_climate(dest["id"], month)
        visa = get_visa_rule(dest["country_code"])
        hours, stops = _flight_hours(origin, dest) if origin else (None, None)
        reasons = []
        if trip_type != "any" and trip_type not in dest["tags"]:
            continue
        if min_sea_c is not None and (climate["sea_c"] is None or climate["sea_c"] < min_sea_c):
            reasons.append(f"вода {climate['sea_c']} °C — ниже {min_sea_c} °C" if climate["sea_c"] is not None else "нет моря")
        if min_air_c is not None and climate["air_max_c"] < min_air_c:
            reasons.append(f"воздух {climate['air_max_c']} °C — ниже {min_air_c} °C")
        if max_travel_hours is not None and hours is not None and hours > max_travel_hours:
            reasons.append(f"дорога {hours} ч — дольше {max_travel_hours} ч")
        if visa_free_only and visa["regime"] not in VISA_FREE:
            reasons.append("нужна виза заранее")
        if reasons:
            rejected.append({"destination_id": dest["id"], "city": dest["city"], "country": dest["country"],
                             "aliases": dest.get("aliases", []), "regions": dest.get("regions", []),
                             "reason": "; ".join(reasons)})
            continue
        est_total = min_trip_price(origin_id, dest["id"], day, nights, adults, children, pets)
        if est_total is None:  # на эти даты нет отелей или рейсов — грубая оценка по справочнику
            est_total = int(dest["hotel_night_rub"] * nights * max(1.0, pax / 2)
                            + (2 * _ticket_rub(origin, dest) * pax if origin else 0))
        items.append({
            "destination_id": dest["id"], "city": dest["city"], "country": dest["country"], "tags": dest["tags"],
            "aliases": dest.get("aliases", []), "regions": dest.get("regions", []), "climate": climate,
            "travel": {"mode": "flight", "hours": hours, "stops": stops} if origin else None,
            "visa": visa, "price_level": dest["price_level"], "est_total_rub": est_total,
        })
    items.sort(key=lambda d: (d["climate"]["rainy_days"] > 15, d["est_total_rub"]))
    return {"items": items[:limit], "rejected": rejected}


def _segment(kind: str, seg_id: str, carrier: str, depart: datetime, minutes: int, to_tz: str,
             stops: int, price: int, baggage: bool, via: str | None = None, layover_min: int = 0) -> dict:
    arrive = (depart + timedelta(minutes=minutes)).astimezone(ZoneInfo(to_tz))
    return {"id": seg_id, "kind": kind, "carrier": carrier, "depart_at": depart.isoformat(),
            "arrive_at": arrive.isoformat(), "duration_min": minutes, "stops": stops,
            "price_rub": price, "baggage": baggage, "via": via, "layover_min": layover_min}


# три типовых рейса: ночной дешёвый без багажа, дневной, вечерний подороже.
# Для рейсов с пересадкой дешёвый ждёт дольше всех — классический компромисс «цена против времени».
FLIGHT_SLOTS = [(2, 0.8, False, 420), (11, 1.0, True, 180), (19, 1.15, True, 120)]


def _one_way(origin: dict, dest: dict, day: date, pax: float, forward: bool) -> list[dict]:
    src, dst = (origin, dest) if forward else (dest, origin)
    hours, stops = _flight_hours(origin, dest)
    base = _ticket_rub(origin, dest)

    # настоящие рейсы, если они собраны на этот маршрут и дату (data/build_flights.py)
    real = flights.segments(DATA_DIR, src, dst, day, pax, fallback_min=int(hours * 60))
    if real:
        return real + _trains(origin, dest, src, dst, day, pax)
    if flights.source() == "aviasales":
        return []  # режим «только реальные»: не подменяем их генератором молча

    # нет рейсов в БД — берём минимальную цену дня из календаря Aviasales (без токена, aviasales_live.py)
    live = (aviasales_live.price(DATA_DIR, aviasales_live.airport(src), aviasales_live.airport(dst), day)
            if flights.source() != "synthetic" else None)
    cheapest_k = min(k for _, k, _, _ in FLIGHT_SLOTS)
    rng = _rng("fl", src["id"], dst["id"], day.isoformat())
    out = []
    for i, (dep_hour, price_k, baggage, layover) in enumerate(FLIGHT_SLOTS):
        depart = datetime.combine(day, time(dep_hour, rng.choice([0, 15, 30, 45])), ZoneInfo(src["tz"]))
        layover_min = layover if stops else 0
        minutes = int((hours - (3.5 if stops else 0)) * 60 + rng.randint(-20, 40) + layover_min)
        price = int(base * price_k * pax * rng.uniform(0.92, 1.1))
        if live:
            price = int(live * price_k / cheapest_k * pax)  # самый дешёвый слот — ровно цена Aviasales
        seg_id = f"fl_{src['id']}_{dst['id']}_{day:%Y%m%d}_{i}"
        seg = _segment("flight", seg_id, "Синтетик Эйр", depart, minutes, dst["tz"], stops, price, baggage,
                       via="IST" if stops else None, layover_min=layover_min)
        seg["booking_url"] = flights.booking_url({}, src, dst, day, int(pax))
        if live:
            exact = price_k == cheapest_k
            seg.update(source="aviasales_calendar", demo_fields=["depart_at", "carrier", "baggage"],
                       price_note="минимальная цена Aviasales на эту дату" if exact else
                       f"оценка: минимум Aviasales на дату × {price_k / cheapest_k:.2f} за удобное время".replace(".", ","))
        out.append(seg)
    out += _trains(origin, dest, src, dst, day, pax, rng)
    return out


def _trains(origin: dict, dest: dict, src: dict, dst: dict, day: date, pax: float,
            rng: random.Random | None = None) -> list[dict]:
    """Поезда — синтетика и там, где рейсы настоящие: открытого API с ценами РЖД у нас нет."""
    train_hours = dest["train_hours"].get(origin["id"])
    if not train_hours:
        return []
    rng = rng or _rng("tr", src["id"], dst["id"], day.isoformat())
    depart = datetime.combine(day, time(rng.choice([8, 16, 22]), 10), ZoneInfo(src["tz"]))
    price = int((3500 + train_hours * 250) * pax)
    seg_id = f"tr_{src['id']}_{dst['id']}_{day:%Y%m%d}"
    return [_segment("train", seg_id, "РЖД (синтетика)", depart, int(train_hours * 60), dst["tz"], 0, price, True)]


def search_transport(origin_id: str, destination_id: str, date_out: str, nights: int,
                     adults: int, children: int = 0) -> dict:
    origin, dest = origins()[origin_id], destinations()[destination_id]
    day = date.fromisoformat(date_out)
    pax = adults + 0.75 * children
    return {
        "outbound": _one_way(origin, dest, day, pax, forward=True),
        "return": _one_way(origin, dest, day + timedelta(days=nights), pax, forward=False),
    }


def search_hotels(destination_id: str, check_in: str, nights: int, adults: int,
                  children_ages: list[int] | None = None, pets: bool = False) -> list[dict]:
    """Отели первого поставщика, который покрывает направление и ответил (providers.chain),
    без неподходящих по составу."""
    dest = destinations()[destination_id]
    children_ages = children_ages or []
    context = {"climate": get_climate(destination_id, date.fromisoformat(check_in).month)}
    hotels = next(found for p in providers.chain(DATA_DIR, districts()) if p.covers(dest)
                  and (found := p.search(dest, check_in, nights, adults, children_ages, context)) is not None)
    return [h for h in hotels if not (children_ages and h["adults_only"]) and not (pets and not h["pets_allowed"])]


def districts() -> dict[str, dict]:
    """Районы подробных локаций (Большой Сочи, Красная Поляна) — из data/seed/locations.json."""
    cfg = _load("seed/locations.json")
    return {d["id"]: d for v in cfg.values() if isinstance(v, dict) for d in v.get("districts", [])}


def search_transfers(destination_id: str) -> list[dict]:
    rng = _rng("tr", destination_id)
    minutes = rng.choice([20, 30, 45, 60])
    return [
        {"transfer_id": f"tr_{destination_id}_taxi", "kind": "taxi", "duration_min": minutes,
         "price_rub": int(1200 + minutes * 45)},
        {"transfer_id": f"tr_{destination_id}_shuttle", "kind": "shuttle", "duration_min": int(minutes * 1.8),
         "price_rub": int(500 + minutes * 12)},
    ]
