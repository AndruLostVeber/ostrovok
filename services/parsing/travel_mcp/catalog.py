"""Каталог поставщиков: настоящие климатические нормы и отели (OpenStreetMap) + демо-цены,
синтетические рейсы и трансферы. Отели приходят от поставщиков (providers.py).

Генерация детерминирована: зерно считается от аргументов поиска, поэтому повторный поиск
даёт те же id и цены (корзина не «теряет» отель).
"""

import json
import contextvars
import math
import os
import threading
import random
import zlib
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from travel_mcp import aviasales_live, flights, ostrovok_live, providers, offer_store, sources

DATA_DIR = Path(os.getenv("DATA_DIR", Path(__file__).resolve().parents[3] / "data"))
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


@offer_store.tracked
def search_destinations(month: int, origin_id: str | None, trip_type: str = "any", min_sea_c: float | None = None,
                        min_air_c: float | None = None, max_travel_hours: float | None = None,
                        visa_free_only: bool = False, nights: int = 7, adults: int = 2, children: int = 0,
                        limit: int = 10, date_out: str | None = None, pets: bool = False,
                        visas: list[str] | None = None) -> dict:
    if visas is not None and (not isinstance(visas,list) or any(visa not in {"schengen","us","uk"} for visa in visas)):
        raise ValueError("неизвестный вид имеющейся визы")
    held_visas = set(visas or [])
    origin = origins()[origin_id] if origin_id else None  # None — только отель, дорога не нужна
    if trip_type == "beach":
        min_sea_c = BEACH_DEFAULTS["min_sea_c"] if min_sea_c is None else min_sea_c
        min_air_c = BEACH_DEFAULTS["min_air_c"] if min_air_c is None else min_air_c
    pax = adults + 0.75 * children

    day = date.fromisoformat(date_out) if date_out else _default_day(month)
    air_job = None
    if origin and flights.live_enabled():
        # Prefetch — тот же план, что и интерактивный поиск, а не обход ranking/breaker.
        air=aviasales_live.airport
        routes=[]
        for dest in destinations().values():
            for src,dst,journey_day in ((origin,dest,day),(dest,origin,day+timedelta(days=nights))):
                planned=sources.plan_sources('flight',dst,src)
                if any(item.id=='travelpayouts' for item in planned):
                    routes.append((air(src),air(dst),journey_day))
        if routes:
            ctx=contextvars.copy_context()
            air_job=threading.Thread(target=lambda:ctx.run(flights.prefetch,DATA_DIR,routes))
            air_job.start()
    if air_job:
        air_job.join()
    # отели Островка: на карточках — только то, что уже в кэше; показанные города дозапрашиваем в фоне
    with ostrovok_live.without_waiting():
        found = _rank_destinations(month, origin, origin_id, trip_type, min_sea_c, min_air_c, max_travel_hours,
                                   visa_free_only, nights, adults, children, limit, day, pets, pax, held_visas)
    if os.getenv("HOTELS_SOURCE", "osm") != "synthetic":
        dests = destinations()
        ostrovok_live.prefetch(DATA_DIR, [(dests[i["destination_id"]], day.isoformat(), nights, adults, [7] * children)
                                          for i in found["items"][:5]], budget_s=0)
    return found


def _rank_destinations(month, origin, origin_id, trip_type, min_sea_c, min_air_c, max_travel_hours,
                       visa_free_only, nights, adults, children, limit, day, pets, pax, held_visas=None) -> dict:
    items, rejected = [], []
    for dest in destinations().values():
        if origin and (dest["id"] == origin_id or _km(origin, dest) < NEAR_KM):  # из Сочи на Поляну не летают
            continue
        climate = get_climate(dest["id"], month)
        visa = get_visa_rule(dest["country_code"])
        if set(visa.get("accepts",[])) & (held_visas or set()):
            # Условия применимости визы остаются в справочной заметке.
            visa = {**visa,"regime":"held","note":"Есть подходящая виза. "+visa["note"]}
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
        if visa_free_only and visa["regime"] not in VISA_FREE | {"held"}:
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




def _trains(origin: dict, dest: dict, src: dict, dst: dict, day: date, pax: float,
            rng: random.Random | None = None) -> list[dict]:
    """Поезда — синтетика и там, где рейсы настоящие: открытого API с ценами РЖД у нас нет."""
    train_hours = dest["train_hours"].get(origin["id"])
    if not train_hours:
        return []
    from travel_mcp.trains import booking_url
    # Общая демо-модель для всех маршрутов: базовый плацкарт + стоимость часа пути.
    # Короткие рейсы имеют утренний и ночной слот; первый приезжает в день заезда.
    slots = (8,20) if train_hours<=12 else (8,)
    out=[]
    for index,hour in enumerate(slots):
        depart=datetime.combine(day,time(hour,10),ZoneInfo(src['tz']))
        price=int((1200+train_hours*120)*pax*(1.12 if hour==20 else 1.0))
        segment=_segment('train',f"tr_{src['id']}_{dst['id']}_{day:%Y%m%d}_{index}",
            'РЖД (синтетика)',depart,int(train_hours*60),dst['tz'],0,price,True)
        segment.update(source='synthetic',booking_url=booking_url(src,dst,day),
            demo_fields=['price','availability','depart_at','carrier'],
            price_note='Расчётный поезд: расписание и цена — демо')
        out.append(segment)
    return out



@offer_store.tracked
def search_transport(origin_id: str, destination_id: str, date_out: str, nights: int,
                     adults: int, children: int = 0) -> dict:
    origin, dest = origins()[origin_id], destinations()[destination_id]
    day = date.fromisoformat(date_out)
    pax = adults + 0.75 * children
    result = {}
    store = offer_store.connect(shared=True)
    for direction,journey_day,forward in [('outbound',day,True),('return',day+timedelta(days=nights),False)]:
        src,dst = (origin,dest) if forward else (dest,origin)
        params = dict(origin_id=src['id'],destination_id=dst['id'],day=journey_day.isoformat(),pax=pax)
        segments = []
        for definition in sources.plan_sources('flight',dst,src,store):
            if definition.id=='travelpayouts' and offer_store.circuit_open('travelpayouts','flight',store):
                continue
            if flights.source()=='aviasales' and definition.id=='synthetic':
                continue  # явно выбранный режим только реальных билетов
            def fetch(definition=definition):
                if definition.id=='travelpayouts':
                    return flights.segments(DATA_DIR,src,dst,journey_day,pax,int(_flight_hours(origin,dest)[0]*60))
                return _synthetic_flights(origin,dest,src,dst,journey_day,pax)
            key = offer_store.acquire(store,definition.id,'flight',params,fetch)
            segments = offer_store.read('flight',key,store) or []
            if segments:
                break
        train_key = offer_store.acquire(store,'synthetic','train',{**params,'generator_version':2},
            lambda:_trains(origin,dest,src,dst,journey_day,pax))
        result[direction] = segments+(offer_store.read('train',train_key,store) or [])
    return result


def _synthetic_flights(origin,dest,src,dst,day,pax):
    hours,stops = _flight_hours(origin,dest)
    base = _ticket_rub(origin,dest)
    generator = _rng('fl',src['id'],dst['id'],day.isoformat())
    out=[]
    for index,(dep_hour,price_k,baggage,layover) in enumerate(FLIGHT_SLOTS):
        depart = datetime.combine(day,time(dep_hour,generator.choice([0,15,30,45])),ZoneInfo(src['tz']))
        layover_min = layover if stops else 0
        minutes = int((hours-(3.5 if stops else 0))*60+generator.randint(-20,40)+layover_min)
        price = int(base*price_k*pax*generator.uniform(.92,1.1))
        item = _segment('flight',f"fl_{src['id']}_{dst['id']}_{day:%Y%m%d}_{index}",
            'Синтетик Эйр',depart,minutes,dst['tz'],stops,price,baggage,
            via='IST' if stops else None,layover_min=layover_min)
        item.update(source='synthetic',demo_fields=['price','availability','depart_at','carrier','baggage'],
            booking_url=flights.booking_url({},src,dst,day,int(pax)))
        out.append(item)
    return out



@offer_store.tracked
def search_hotels(destination_id: str, check_in: str, nights: int, adults: int,
                  children_ages: list[int] | None = None, pets: bool = False) -> list[dict]:
    """Отели первого поставщика, который покрывает направление и ответил (providers.chain),
    без неподходящих по составу."""
    dest = destinations()[destination_id]
    children_ages = children_ages or []
    context = {"climate": get_climate(destination_id, date.fromisoformat(check_in).month)}
    implementations = {p.name:p for p in providers.chain(DATA_DIR,districts())}
    implementations.setdefault('synthetic',providers.SyntheticProvider())
    hotels = []
    for definition in sources.plan_sources('hotel',dest):
        provider = implementations.get(definition.id)
        if provider is None:
            continue
        key = provider.search(dest,check_in,nights,adults,children_ages,context)
        hotels = offer_store.read('hotel',key) or []
        if hotels:
            break
    return [h for h in hotels if not (children_ages and h['adults_only']) and not (pets and not h['pets_allowed'])]



def districts() -> dict[str, dict]:
    """Районы подробных локаций (Большой Сочи, Красная Поляна) — из data/seed/locations.json."""
    cfg = _load("seed/locations.json")
    return {d["id"]: d for v in cfg.values() if isinstance(v, dict) for d in v.get("districts", [])}


def _raw_transfers(destination_id: str) -> list[dict]:
    rng = _rng("tr", destination_id)
    minutes = rng.choice([20, 30, 45, 60])
    return [
        {"transfer_id": f"tr_{destination_id}_taxi", "kind": "taxi", "duration_min": minutes,
         "price_rub": int(1200 + minutes * 45)},
        {"transfer_id": f"tr_{destination_id}_shuttle", "kind": "shuttle", "duration_min": int(minutes * 1.8),
         "price_rub": int(500 + minutes * 12)},
    ]


def search_transfers(destination_id: str) -> list[dict]:
    store = offer_store.connect(shared=True)
    key = offer_store.acquire(store,'synthetic','transfer',{'destination_id':destination_id},
        lambda:[dict(item,source='synthetic') for item in _raw_transfers(destination_id)])
    return offer_store.read('transfer',key,store) or []
