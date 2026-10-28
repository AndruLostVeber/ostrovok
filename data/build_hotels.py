"""Настоящие отели из OpenStreetMap для направлений каталога.

    python data/build_hotels.py            # все направления
    python data/build_hotels.py AER KRP    # только эти
    python data/build_hotels.py --missing  # только те, для которых файла ещё нет

Берём из OSM (лицензия ODbL, © участники OpenStreetMap) то, что про отель известно наверняка:
название, тип, звёзды (если отмечены), адрес, координаты, сайт, телефон, Wi-Fi, доступность для колясок.
Считаем сами по геометрии OSM: расстояние до моря (береговая линия), до пляжа и до подъёмника.
Цены, наличие номеров, питание и отзывов нет в открытых данных — их достраивает travel-mcp
с пометкой «демо» (services/parsing/travel_mcp/providers.py).

Результат — data/hotels/<ID>.json: строка на отель, читаемый diff. Агенту сеть не нужна.
Новая локация = запись в data/seed/locations.json (необязательно) + этот скрипт.
"""

import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "hotels"
OVERPASS = os.getenv("OVERPASS_URL", "https://overpass-api.de/api/interpreter")
UA = "odin-zapros-hackathon/0.1 (open data build script)"  # заголовки HTTP — только латиница
KINDS = ("hotel", "resort", "apartment", "guest_house", "hostel", "motel", "chalet")
DEFAULT_RADIUS_KM, DEFAULT_MAX = 12, 40
NEAR_M = 6000  # дальше считаем, что моря/подъёмника «рядом нет»


def overpass(query: str) -> list[dict]:
    for attempt in range(4):
        try:
            req = urllib.request.Request(OVERPASS, data=urllib.parse.urlencode({"data": query}).encode(),
                                         headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=300) as resp:
                return json.load(resp)["elements"]
        except (OSError, TimeoutError) as e:  # публичный Overpass бывает перегружен — ждём и пробуем снова
            print(f"  overpass: {e!r}, повтор {attempt + 1}", file=sys.stderr)
            time.sleep(20 * (attempt + 1))
    raise RuntimeError("Overpass не ответил")


def bbox_of(dest: dict, cfg: dict) -> tuple[float, float, float, float]:
    if "bbox" in cfg:
        return tuple(cfg["bbox"])
    r = cfg.get("radius_km", DEFAULT_RADIUS_KM)
    dlat = r / 111.0
    dlon = r / (111.0 * math.cos(math.radians(dest["lat"])))
    return dest["lat"] - dlat, dest["lon"] - dlon, dest["lat"] + dlat, dest["lon"] + dlon


def widen(b: tuple, km: float) -> tuple:
    d = km / 111.0
    return b[0] - d, b[1] - d * 1.4, b[2] + d, b[3] + d * 1.4


def meters(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371000 * 2 * math.asin(math.sqrt(h))


class Points:
    """Точки геометрии (берег, пляжи, станции) в сетке ~1 км — быстрый поиск ближайшей."""

    def __init__(self, pts: list[tuple[float, float]]):
        self.cells: dict[tuple[int, int], list] = {}
        for p in pts:
            self.cells.setdefault((int(p[0] * 100), int(p[1] * 100)), []).append(p)

    def nearest(self, p: tuple[float, float], reach: int = 6) -> int | None:
        cx, cy = int(p[0] * 100), int(p[1] * 100)
        best = None
        for dx in range(-reach, reach + 1):
            for dy in range(-reach * 2, reach * 2 + 1):  # по долготе градус короче — смотрим шире
                for q in self.cells.get((cx + dx, cy + dy), ()):
                    m = meters(p, q)
                    best = m if best is None or m < best else best
        return round(best) if best is not None and best <= NEAR_M else None


def geometry_points(elements: list[dict]) -> list[tuple[float, float]]:
    pts = []
    for e in elements:
        if "geometry" in e:
            pts += [(g["lat"], g["lon"]) for g in e["geometry"] if g]
        elif "lat" in e:
            pts.append((e["lat"], e["lon"]))
        elif "center" in e:
            pts.append((e["center"]["lat"], e["center"]["lon"]))
        for m in e.get("members", []):
            pts += [(g["lat"], g["lon"]) for g in m.get("geometry", []) if g]
    return pts


def address(t: dict) -> str | None:
    street = " ".join(x for x in (t.get("addr:street"), t.get("addr:housenumber")) if x)
    parts = [x for x in (street, t.get("addr:suburb") or t.get("addr:city")) if x]
    return ", ".join(parts) or None


def stars(t: dict) -> int | None:
    raw = (t.get("stars") or "").strip().rstrip("S").split(".")[0]
    return int(raw) if raw.isdigit() and 1 <= int(raw) <= 5 else None


def hotel_record(e: dict, sea: Points, beach: Points, lifts: Points | None, districts: list[dict]) -> dict:
    t = e["tags"]
    p = (e["lat"], e["lon"]) if "lat" in e else (e["center"]["lat"], e["center"]["lon"])
    rec = {
        "osm": f"{e['type']}/{e['id']}",
        "name": t.get("name:ru") or t["name"],
        "kind": t["tourism"],
        "stars": stars(t),
        "lat": round(p[0], 6), "lon": round(p[1], 6),
        "address": address(t),
        "website": t.get("website") or t.get("contact:website"),
        "phone": t.get("phone") or t.get("contact:phone"),
        "rooms": int(t["rooms"]) if t.get("rooms", "").isdigit() else None,
        "wifi": t.get("internet_access") in ("wlan", "yes", "wifi") or None,
        "wheelchair": t.get("wheelchair") if t.get("wheelchair") in ("yes", "limited", "no") else None,
        "pets": {"yes": True, "no": False}.get(t.get("pets") or t.get("dog")),
        "to_sea_m": sea.nearest(p),
        "to_beach_m": beach.nearest(p),
    }
    if lifts is not None:
        rec["to_lift_m"] = lifts.nearest(p)
    if districts:
        rec["district"] = min(districts, key=lambda d: meters(p, (d["lat"], d["lon"])))["id"]
    return rec


def rank(rec: dict) -> tuple:
    """Кого брать, когда мест больше лимита: отели со звёздами, сайтом и адресом — первыми."""
    return (-(rec["stars"] is not None) * 3 - (rec["kind"] in ("hotel", "resort")) * 2 - bool(rec["website"])
            - bool(rec["address"]), rec["osm"])


def build(dest: dict, cfg: dict) -> list[dict]:
    b = bbox_of(dest, cfg)
    w = widen(b, 3)
    bb, wb = ",".join(f"{x:.4f}" for x in b), ",".join(f"{x:.4f}" for x in w)
    ski = "ski" in dest["tags"] or "mountains" in dest["tags"]
    hotels = overpass(f'[out:json][timeout:240];nwr["tourism"~"^({"|".join(KINDS)})$"]["name"]({bb});out center tags;')
    shore = overpass(f'[out:json][timeout:240];way["natural"="coastline"]({wb});out geom;') if dest.get("sea_lat") else []
    beaches = overpass(f'[out:json][timeout:240];nwr["natural"="beach"]({wb});out geom;') if dest.get("sea_lat") else []
    lifts = overpass(f'[out:json][timeout:240];nwr["aerialway"="station"]({wb});out center;') if ski else None
    sea, beach = Points(geometry_points(shore)), Points(geometry_points(beaches))
    lift_pts = Points(geometry_points(lifts)) if lifts is not None else None
    districts = cfg.get("districts", [])
    recs = sorted((hotel_record(e, sea, beach, lift_pts, districts) for e in hotels), key=rank)
    seen, unique = set(), []
    for r in recs:  # один отель бывает и точкой, и контуром здания
        key = (r["name"].lower(), round(r["lat"], 3), round(r["lon"], 3))
        if key not in seen:
            seen.add(key)
            unique.append(r)
    limit = cfg.get("max_hotels", DEFAULT_MAX)
    if districts:  # подробная локация: каждый район представлен, а не только центр
        per = cfg.get("per_district", limit // len(districts))
        picked = [r for d in districts for r in [x for x in unique if x["district"] == d["id"]][:per]]
        unique = sorted(picked, key=rank)[:limit]
    return unique[:limit]


def main() -> None:
    dests = {d["id"]: d for d in json.loads((ROOT / "data/seed/destinations.json").read_text(encoding="utf-8"))}
    cfgs = json.loads((ROOT / "data/seed/locations.json").read_text(encoding="utf-8"))
    OUT.mkdir(exist_ok=True)
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    for did in args or list(dests):
        if "--missing" in sys.argv and (OUT / f"{did}.json").exists():
            continue  # дособрать то, что не успело: публичный Overpass медленный
        hotels = build(dests[did], cfgs.get(did, {}))
        lines = ",\n".join("  " + json.dumps(h, ensure_ascii=False) for h in hotels)
        (OUT / f"{did}.json").write_text(f"[\n{lines}\n]\n", encoding="utf-8")
        sea = [h["to_sea_m"] for h in hotels if h["to_sea_m"] is not None]
        print(f"{did} {dests[did]['city']}: {len(hotels)} отелей, звёзды у {sum(h['stars'] is not None for h in hotels)}, "
              f"до моря медиана {sorted(sea)[len(sea) // 2] if sea else '—'} м")
        time.sleep(3)  # бережём публичный Overpass


if __name__ == "__main__":
    main()
