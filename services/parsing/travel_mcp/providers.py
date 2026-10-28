"""Поставщики отелей: публичный search возвращает request_key, _fetch — внутренний payload.
Данные выдаются только offer_store.read. OSM — реальные названия и демо-цены;
synthetic — воспроизводимый запасной; недокументированный Ostrovok всегда выключен.
Авторитетный порядок и доступность определяет sources.plan_sources.
"""

import json
import os
import random
import zlib
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

from travel_mcp import ostrovok_live, offer_store

MEALS = {"RO": 1.0, "BB": 1.12, "HB": 1.3, "AI": 1.55}
HOTEL_NAMES = [
    "Sun Coast", "Blue Lagoon", "Palm Garden", "Coral Bay", "Old Town Inn", "Sea Breeze",
    "Grand Horizon", "Family Club", "Lotus Garden", "Marina View", "Sunset Bay", "Golden Sand",
]
DEMO_NOTE = "Отель настоящий (OpenStreetMap), цена и наличие — демо"
# во сколько раз ночь дороже «средней по направлению» в зависимости от типа жилья
KIND_K = {"hotel": 1.0, "resort": 1.35, "apartment": 0.8, "guest_house": 0.6, "hostel": 0.35, "motel": 0.55,
          "chalet": 1.1}


def rng(*parts) -> random.Random:
    return random.Random(zlib.crc32("|".join(map(str, parts)).encode()))


class HotelProvider(Protocol):
    """Контракт поставщика: отели с тарифами на весь срок для направления каталога."""

    name: str

    def covers(self, dest: dict) -> bool: ...

    def search(self, dest: dict, check_in: str, nights: int, adults: int, children_ages: list[int],
               context: dict) -> str: ...


def room_name(adults: int, children_ages: list[int]) -> tuple[str, bool]:
    family = len(children_ages) >= 2 or adults + len(children_ages) > 3
    return ("Семейный номер" if family else ("Номер с доп. кроватью" if children_ages else "Стандарт")), family


def rates_for(hotel_id: str, night: float, nights: int, meals: list[str], room: str, check_in: str, tz: str) -> list[dict]:
    """Каждое питание — в двух тарифах: с бесплатной отменой и невозвратный (на 13 % дешевле)."""
    free_until = datetime.combine(date.fromisoformat(check_in) - timedelta(days=3), time(23, 59), ZoneInfo(tz))
    rates = []
    for meal in meals:
        flex = int(night * MEALS[meal] * nights)
        rates.append({"rate_id": f"r_{hotel_id}_{meal}_flex", "room": room, "meal": meal, "cancellation": "free",
                      "free_cancel_until": free_until.isoformat(), "total_rub": flex})
        rates.append({"rate_id": f"r_{hotel_id}_{meal}_nr", "room": room, "meal": meal,
                      "cancellation": "non_refundable", "free_cancel_until": None, "total_rub": int(flex * 0.87)})
    return rates


def price_rng(hotel_id: str, check_in: str, nights: int) -> random.Random | None:
    """Зерно цены на эти даты; None — около 15 % отелей заняты на конкретные даты, выдача не одинаковая."""
    r = rng("hp", hotel_id, check_in, nights)
    return None if r.random() < 0.15 else r


class SyntheticProvider:
    name = "synthetic"

    def covers(self, dest: dict) -> bool:
        return True

    def _fetch(self, dest, check_in, nights, adults, children_ages, context):
        beach = "beach" in dest["tags"]
        occupancy = max(1.0, (adults + 0.5 * len(children_ages)) / 2)
        room, family = room_name(adults, children_ages)
        hotels = []
        for i in range(8):
            r = rng("h", dest["id"], i)  # отель постоянный, от дат зависит только цена
            stars = r.choice([2, 3, 3, 4, 4, 4, 5, 5])
            hotel = {
                "hotel_id": f"h_{dest['id']}_{i:02d}",
                "name": f"{r.choice(HOTEL_NAMES)} {['Hotel', 'Resort', 'Inn', 'Suites'][i % 4]}",
                "stars": stars,
                "rating": round(min(9.8, r.uniform(6.8, 8.2) + (stars - 3) * 0.4), 1),
                "to_beach_m": r.choice([50, 150, 300, 700, 1500]) if beach else None,
                "kids_friendly": r.random() < 0.6,
                "pets_allowed": r.random() < 0.25,
                "adults_only": r.random() < 0.15,
                "checkin_time": r.choice(["14:00", "14:00", "15:00"]),
                "checkout_time": r.choice(["12:00", "12:00", "11:00"]),
                "source": "synthetic",
            }
            if hotel["adults_only"]:
                hotel["kids_friendly"] = False
            if (pr := price_rng(hotel["hotel_id"], check_in, nights)) is None:
                continue
            night = (dest["hotel_night_rub"] * (0.55 + 0.25 * (stars - 2)) * occupancy * (1.15 if family else 1.0)
                     * pr.uniform(0.9, 1.15))
            meals = ["AI", "HB"] if beach and stars >= 4 else ["BB", "RO"]
            hotels.append({**hotel, "tz": dest["tz"],
                           "rates": rates_for(hotel["hotel_id"], night, nights, meals, room, check_in, dest["tz"])})
        return hotels


@lru_cache
def _osm_file(data_dir: str, dest_id: str) -> list[dict] | None:
    path = Path(data_dir) / "hotels" / f"{dest_id}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


class OsmDemoProvider:
    """Настоящие отели из OSM. Что известно из OSM — отдаём как есть; чего в открытых данных нет
    (цена, наличие, питание, правила для детей и животных, если не отмечены) — демо, и это видно в demo_fields."""

    name = "osm"

    def __init__(self, data_dir: Path, districts: dict[str, dict]):
        self.data_dir, self.districts = str(data_dir), districts

    MIN_HOTELS = 8  # меньше — выбор будет фиктивным; тогда направление честно остаётся на генераторе

    def covers(self, dest: dict) -> bool:
        return len(_osm_file(self.data_dir, dest["id"]) or []) >= self.MIN_HOTELS

    def season_k(self, dest: dict, month: int, climate: dict) -> float:
        """Сезонность цены: пляж дорожает с теплом, горы — в лыжный сезон."""
        if "ski" in dest["tags"]:
            return 1.4 if month in (12, 1, 2, 3) else 0.8
        if "beach" in dest["tags"]:
            return 0.7 + 0.6 * min(1.0, max(0.0, (climate["air_max_c"] - 18) / 12))
        return 1.0

    def _fetch(self, dest, check_in, nights, adults, children_ages, context):
        occupancy = max(1.0, (adults + 0.5 * len(children_ages)) / 2)
        room, family = room_name(adults, children_ages)
        season = self.season_k(dest, date.fromisoformat(check_in).month, context["climate"])
        beach = "beach" in dest["tags"]
        hotels = []
        for h in _osm_file(self.data_dir, dest["id"]):
            hotel_id = "osm_" + h["osm"].replace("/", "_")
            if (pr := price_rng(hotel_id, check_in, nights)) is None:
                continue
            r = rng("osm", hotel_id)
            district = self.districts.get(h.get("district")) or {}
            stars = h["stars"] or 0
            demo_fields = ["price", "availability", "meal", "cancellation"]
            pets = h["pets"]
            if pets is None:
                pets, demo_fields = r.random() < 0.2, demo_fields + ["pets_allowed"]
            kids = h["kind"] != "hostel" and ("family" in district.get("tags", []) or h["kind"] in ("resort", "apartment")
                                              or r.random() < 0.5)
            demo_fields.append("kids_friendly")
            name = h["name"]
            adults_only = any(m in name.lower() for m in ("adults only", "18+", "только для взрослых"))
            sea = h["to_beach_m"] if h["to_beach_m"] is not None else h["to_sea_m"]
            # ориентир цены: средняя ночь направления × тип жилья × звёзды × близость к морю × сезон
            star_k = 0.75 + 0.2 * ((stars or 3) - 3)
            sea_k = 1.0 + (0.25 * (1 - min(sea, 1500) / 1500) if sea is not None and beach else 0)
            night = (dest["hotel_night_rub"] * KIND_K.get(h["kind"], 1.0) * star_k * sea_k * season * occupancy
                     * (1.15 if family else 1.0) * pr.uniform(0.9, 1.15))
            if h["kind"] in ("guest_house", "hostel", "apartment", "motel"):
                meals = ["RO"]
            elif stars >= 4 and beach and r.random() < 0.5:
                meals = ["AI", "BB"]
            else:
                meals = ["BB", "HB"] if stars >= 4 else ["BB", "RO"]
            hotels.append({
                "hotel_id": hotel_id, "name": name, "stars": stars, "rating": None,
                "to_beach_m": sea if beach else None, "to_lift_m": h.get("to_lift_m"),
                "kids_friendly": kids and not adults_only, "pets_allowed": pets, "adults_only": adults_only,
                "checkin_time": "14:00", "checkout_time": "12:00",
                "kind": h["kind"], "address": h["address"], "website": h["website"], "phone": h["phone"],
                "wifi": h["wifi"], "lat": h["lat"], "lon": h["lon"],
                "district": district.get("name"), "district_note": district.get("note"),
                "district_tags": district.get("tags", []),
                "osm_url": f"https://www.openstreetmap.org/{h['osm']}",
                "source": "osm", "demo_fields": demo_fields, "price_note": DEMO_NOTE,
                "tz": dest["tz"],
                "rates": rates_for(hotel_id, night, nights, meals, room, check_in, dest["tz"]),
            })
        return hotels


class OstrovokLiveProvider:
    """Публичная выдача Островка: отели, тарифы и цены на эти даты настоящие, со ссылкой на номер.
    Нет сети или города на Островке — None, и отвечает следующий поставщик."""

    name = "ostrovok"

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir

    def covers(self, dest: dict) -> bool:
        return ostrovok_live.enabled()

    def _fetch(self, dest, check_in, nights, adults, children_ages, context):
        key = ostrovok_live.search(self.data_dir,dest,check_in,nights,adults,children_ages)
        return offer_store.read('hotel',key)


class PartnerApiProvider:
    """Заглушка под партнёрский API Островка: поиск по региону на даты и данные отеля.
    Подключение = реализовать search() в формате каталога и выставить HOTELS_SOURCE=partner.
    Агент, проверки состыковок, скоринг и витрина не меняются. Ключа у команды нет — организаторы его не выдают."""

    name = "partner"

    def covers(self, dest: dict) -> bool:
        return False

    def _fetch(self, dest, check_in, nights, adults, children_ages, context):
        raise NotImplementedError("нужен партнёрский доступ к API Островка")


def chain(data_dir: Path, districts: dict[str, dict]) -> list[HotelProvider]:
    """Поставщики по порядку: первый, кто покрывает направление, и отвечает."""
    source = os.getenv("HOTELS_SOURCE", "osm")
    if source == "synthetic":
        return [SyntheticProvider()]
    if source == "partner":
        return [PartnerApiProvider(), OstrovokLiveProvider(data_dir), OsmDemoProvider(data_dir, districts),
                SyntheticProvider()]
    return [OstrovokLiveProvider(data_dir), OsmDemoProvider(data_dir, districts), SyntheticProvider()]


def _stored_search(self, dest, check_in, nights, adults, children_ages, context):
    if self.name=='partner':
        raise NotImplementedError('нужен партнёрский доступ к API Островка')
    params = dict(destination_id=dest['id'],check_in=check_in,nights=nights,adults=adults,
                  children_ages=sorted(children_ages))
    if self.name=='ostrovok':
        return ostrovok_live.search(self.data_dir,dest,check_in,nights,adults,children_ages)
    return offer_store.acquire(offer_store.connect(shared=True),self.name,'hotel',params,
        lambda:self._fetch(dest,check_in,nights,adults,children_ages,context))


for _provider in (SyntheticProvider,OsmDemoProvider,OstrovokLiveProvider,PartnerApiProvider):
    _provider.search = _stored_search
