"""Живые цены отелей Островка без ключа: та же выдача, что сайт показывает на странице города.

ostrovok.ru/api/site/multicomplete.json — регион города (один раз, навсегда в SQLite);
ostrovok.ru/hotel/search/v2/site/serp — первая страница выдачи на даты и состав гостей: отель,
звёзды, рейтинг, расстояние до пляжа, самый дешёвый тариф с питанием, условиями отмены и ценой за весь срок.
Эндпоинты публичные, но не документированы — могут поменяться; тогда работают OSM и генератор.

Один поиск — один запрос, результат в SQLite на 6 часов: повторный запрос и корзина видят
те же отели и цены. Экран направлений в сеть не ходит (without_waiting): берёт только то, что уже
в кэше, остальное считает по запасному поставщику, а показанные города дозапрашивает в фоне (prefetch),
чтобы к выбору направления выдача была готова. Параллельно — не больше WORKERS запросов: на десятке
одновременных сайт начинает отвечать по 15 секунд. Неудачный ответ не запоминается.
HOTELS_LIVE=off — не ходить в сеть (тесты, офлайн-демо).
"""

import contextvars
import json
import logging
import os
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from travel_mcp import flight_store

log = logging.getLogger("travel_mcp.ostrovok_live")

SITE = "https://ostrovok.ru"
TIMEOUT_S = 15
WORKERS = 4
MAX_AGE_HOURS = 6
USER_AGENT = "odin-zapros/1.0 (hackathon prototype)"
# питание Островка → коды каталога
MEALS = (("all-inclusive", "AI"), ("full-board", "HB"), ("half-board", "HB"), ("dinner", "HB"), ("breakfast", "BB"))
KINDS = {"Hotel": "hotel", "Resort": "resort", "Apartment": "apartment", "Guesthouse": "guest_house",
         "Hostel": "hostel", "Mini-hotel": "hotel", "Apart-hotel": "apartment", "Villa": "chalet", "Cottage": "chalet"}
SKIP_REGION_TYPES = ("Country", "Airport", "Point of Interest", "Street", "Railway Station", "Metro Station")
PRICE_NOTE = "цена Островка на эти даты"

_lock = threading.Lock()
_memory: dict[str, list[dict] | None] = {}
_pending: dict[str, Future] = {}  # поиски, которые prefetch ещё ведёт в фоне
_pool = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="ostrovok")
_no_wait = contextvars.ContextVar("ostrovok_no_wait", default=False)
_conn: sqlite3.Connection | None = None


@contextmanager
def without_waiting():
    """Внутри search() в сеть не ходит и фоновый поиск не ждёт: только память и БД, иначе None —
    и отвечает следующий поставщик."""
    token = _no_wait.set(True)
    try:
        yield
    finally:
        _no_wait.reset(token)


def enabled() -> bool:
    return os.getenv("HOTELS_LIVE", "off").lower() not in ("off", "0", "false", "no")


def _db(data_dir: Path) -> sqlite3.Connection | None:
    global _conn
    if _conn is None:
        try:
            _conn = flight_store.connect(data_dir)
        except sqlite3.Error as e:
            log.warning("отели Островка: БД недоступна (%s), держим только в памяти", e)
    return _conn


def reset_cache() -> None:
    """Для тестов: забыть память и подключение."""
    global _conn
    with _lock:
        _memory.clear()
        _pending.clear()
        if _conn is not None:
            _conn.close()
        _conn = None


def _get_json(url: str, body: dict | None = None) -> dict | None:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={
        "User-Agent": USER_AGENT, "Accept": "application/json", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            return json.loads(resp.read())
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
        log.info("Островок %s: %s", url.split("?")[0], e)
        return None


def find_region(dest: dict) -> dict | None | bool:
    """Город каталога → регион Островка. False — сеть подвела (не запоминаем)."""
    data = _get_json(f"{SITE}/api/site/multicomplete.json?"
                     + urllib.parse.urlencode({"query": dest["city"], "locale": "ru"}))
    if data is None:
        return False
    fit = [r for r in data.get("regions") or []
           if r.get("country_code") == dest["country_code"] and r.get("type") not in SKIP_REGION_TYPES]
    # «Шарм-эль-Шейх» подсказка может начать с Дахаба — точное совпадение названия важнее порядка
    fit.sort(key=lambda r: (r.get("name") or "").lower() != dest["city"].lower())
    return {"id": fit[0]["id"], "slug": fit[0]["slug"]} if fit else None


def region(data_dir: Path, dest: dict) -> dict | None:
    if dest.get("ostrovok_region"):
        return dest["ostrovok_region"]
    with _lock:
        conn = _db(data_dir)
        known = flight_store.load_region(conn, dest["id"]) if conn else False
    if known is not False:
        return known
    if not enabled():
        return None
    found = find_region(dest)
    if found is False:
        return None
    with _lock:
        if conn:
            flight_store.save_region(conn, dest["id"], found)
    return found


def _paxes(adults: int, children_ages: list[int]) -> list[dict]:
    room = {"adults": max(1, adults)}
    if children_ages:
        room["children"] = list(children_ages)
    return [room]


def _guests(adults: int, children_ages: list[int]) -> str:
    """Состав в адресе страницы отеля: 2 взрослых и дети 5 и 7 лет — «2and5.7»."""
    return f"{max(1, adults)}" + (f"and{'.'.join(map(str, children_ages))}" if children_ages else "")


def fetch(region_id: int, check_in: str, nights: int, adults: int, children_ages: list[int]) -> list[dict] | None:
    """Сырые отели первой страницы выдачи. None — сеть или API подвели."""
    check_out = (date.fromisoformat(check_in) + timedelta(days=nights)).isoformat()
    data = _get_json(f"{SITE}/hotel/search/v2/site/serp", {"page": 1, "session_params": {
        "arrival_date": check_in, "departure_date": check_out, "currency": "RUB", "language": "ru",
        "paxes": _paxes(adults, children_ages), "region_id": region_id}})
    if data is None or data.get("error"):
        return None
    return data.get("hotels") or []


def _meal(rate: dict) -> str:
    values = " ".join(rate.get("meal") or [])
    return next((code for key, code in MEALS if key in values), "RO")


def _amount(rate: dict) -> int | None:
    for p in (rate.get("payment_options") or {}).get("payment_types") or []:
        try:
            return int(round(float(p["show_amount"])))
        except (KeyError, TypeError, ValueError):
            continue
    return None


def hotel_url(slug: str, master_id: int, ota_id: str, check_in: str, nights: int, adults: int,
              children_ages: list[int], room: str | None = None) -> str:
    d_in = date.fromisoformat(check_in)
    d_out = d_in + timedelta(days=nights)
    q = {"dates": f"{d_in:%d.%m.%Y}-{d_out:%d.%m.%Y}", "guests": _guests(adults, children_ages)}
    if room:
        q["room"] = room
    return f"{SITE}/hotel/{slug}/mid{master_id}/{ota_id}/?{urllib.parse.urlencode(q, safe='.')}"


def parse(raw: list[dict], dest: dict, check_in: str, nights: int, adults: int,
          children_ages: list[int]) -> list[dict]:
    """Выдача Островка → отели каталога (формат search_hotels). Чего в выдаче нет — в demo_fields."""
    beach = "beach" in dest["tags"]
    hotels = []
    for h in raw:
        vm = h.get("static_vm") or {}
        ota_id = h.get("ota_hotel_id") or vm.get("otahotel_id")
        if not ota_id or not h.get("rates"):
            continue
        hotel_id = f"ost_{ota_id}"
        filters = set(vm.get("serp_filters") or [])
        name = vm.get("name") or ota_id
        adults_only = any(m in name.lower() for m in ("adults only", "18+", "только для взрослых"))
        beaches = vm.get("nearest_beaches") or []
        rates, seen = [], set()
        for rate in sorted(h["rates"], key=lambda r: _amount(r) or 10**9):
            total = _amount(rate)
            if total is None:
                continue
            meal = _meal(rate)
            until = (rate.get("cancellation_info") or {}).get("free_cancellation_before")
            cancellation = "free" if until else "non_refundable"
            if (meal, cancellation) in seen:
                continue
            seen.add((meal, cancellation))
            rates.append({
                "rate_id": f"r_{hotel_id}_{meal}_{'flex' if until else 'nr'}", "room": rate.get("room_name") or "Номер",
                "meal": meal, "cancellation": cancellation,
                "free_cancel_until": (datetime.fromisoformat(until.replace("Z", "+00:00"))
                                      .astimezone(ZoneInfo(dest["tz"])).isoformat() if until else None),
                "total_rub": total, "room_hash": rate.get("shash")})
        if not rates:
            continue
        slug = vm.get("region_catalog_slug") or (dest.get("ostrovok_region") or {}).get("slug", "")
        rating = (vm.get("rating") or {}).get("total") or vm.get("rating_total")
        hotels.append({
            "hotel_id": hotel_id, "name": name, "stars": int((vm.get("star_rating") or 0) / 10),
            "rating": round(float(rating), 1) if rating else None,
            "to_beach_m": int(beaches[0]["distance"]) if beach and beaches and beaches[0].get("distance") else None,
            "kids_friendly": "has_kids" in filters and not adults_only, "pets_allowed": "has_pets" in filters,
            "adults_only": adults_only, "checkin_time": "14:00", "checkout_time": "12:00",
            "kind": KINDS.get(vm.get("kind"), "hotel"), "address": vm.get("address"),
            "lat": vm.get("latitude"), "lon": vm.get("longitude"),
            "source": "ostrovok", "demo_fields": ["checkin_time", "checkout_time"], "price_note": PRICE_NOTE,
            "booking_url": hotel_url(slug, h.get("master_id") or vm.get("master_id"), ota_id, check_in, nights,
                                     adults, children_ages, rates[0]["room_hash"]),
            "tz": dest["tz"], "rates": rates,
        })
    return hotels


def _key(dest_id: str, check_in: str, nights: int, adults: int, children_ages: list[int]) -> str:
    return f"{dest_id}|{check_in}|{nights}|{adults}|{','.join(map(str, sorted(children_ages)))}"


def search(data_dir: Path, dest: dict, check_in: str, nights: int, adults: int,
           children_ages: list[int]) -> list[dict] | None:
    """Отели с ценами Островка из памяти, БД или сети. None — живых цен нет, берём следующего поставщика."""
    key = _key(dest["id"], check_in, nights, adults, children_ages)
    with _lock:
        if key in _memory:
            return _memory[key]
        running = _pending.get(key)
    if running is not None:
        if _no_wait.get():
            return None
        try:
            return running.result(timeout=TIMEOUT_S)
        except Exception:  # noqa: BLE001 — фоновый поиск упал или не успел: отвечает следующий поставщик
            return None
    return _search(data_dir, dest, check_in, nights, adults, children_ages, key, network=not _no_wait.get())


def _search(data_dir: Path, dest: dict, check_in: str, nights: int, adults: int,
            children_ages: list[int], key: str, network: bool = True) -> list[dict] | None:
    with _lock:
        conn = _db(data_dir)
        cached = flight_store.load_offers(conn, key, MAX_AGE_HOURS) if conn else None
    hotels = None
    if cached is not None:
        hotels = cached[0]
    elif not network:
        return None
    elif enabled() and (reg := region(data_dir, dest)):
        raw = fetch(reg["id"], check_in, nights, adults, children_ages)
        if raw is not None:
            hotels = parse(raw, {**dest, "ostrovok_region": reg}, check_in, nights, adults, children_ages)
            with _lock:
                if conn and hotels:
                    flight_store.save_offers(conn, key, hotels)
    if not hotels:  # сбой или пустая выдача — не «нет отелей»: отвечает OSM или генератор, в следующий раз спросим снова
        return None
    with _lock:
        _memory[key] = hotels
    return hotels


def prefetch(data_dir: Path, jobs: list[tuple[dict, str, int, int, list[int]]],
             budget_s: float | None = None) -> None:
    """Запустить поиски в фоне параллельно и подождать не дольше budget_s (None — до конца).
    Незаконченные доделываются в фоне и попадают в память и БД."""
    if not enabled():
        return
    started = []
    with _lock:
        for job in jobs:
            key = _key(job[0]["id"], *job[1:])
            if key in _memory or key in _pending:
                continue
            fut = _pool.submit(_search, data_dir, *job, key)
            _pending[key] = fut
            started.append((key, fut))
    for key, fut in started:
        fut.add_done_callback(lambda _, k=key: _forget(k))
    if started:
        wait([f for _, f in started], timeout=budget_s)


def _forget(key: str) -> None:
    with _lock:
        _pending.pop(key, None)
