"""Живые цены Aviasales без токена: календарь минимальных цен, который сайт рисует над выдачей.

tickets-api.aviasales.ru/search/prices/ribbon отдаёт минимальную цену на каждый день месяца —
за одного взрослого, в одну сторону, эконом. Времени вылета и авиакомпании там нет: только цена.
Эндпоинт публичный, но не документирован — может поменяться; тогда работаем на генераторе.

Ходим в сеть один раз на маршрут и месяц, результат кладём в SQLite (flight_store, сутки).
Для экрана направлений месяцы забираются параллельно (prefetch) — иначе первый ответ ждал бы
десятки последовательных запросов. FLIGHTS_LIVE=off — не ходить в сеть (тесты, офлайн-демо).
"""

import json
import logging
import os
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

from travel_mcp import flight_store

log = logging.getLogger("travel_mcp.aviasales_live")

API = "https://tickets-api.aviasales.ru/search/prices/ribbon"
TIMEOUT_S = 6
WORKERS = 8
MAX_AGE_HOURS = 24
USER_AGENT = "odin-zapros/1.0 (hackathon prototype)"

_lock = threading.Lock()
_memory: dict[tuple[str, str, str], dict[str, int]] = {}  # (откуда, куда, ГГГГ-ММ) → {дата: цена}
_conn: sqlite3.Connection | None = None


def enabled() -> bool:
    return os.getenv("FLIGHTS_LIVE", "off").lower() not in ("off", "0", "false", "no")


def airport(place: dict) -> str:
    """Код для Aviasales: у Красной Поляны и Шерегеша своего аэропорта нет — летим в AER и NOZ."""
    return place.get("airport") or place["id"]


def _period(day: date) -> str:
    return f"{day:%Y-%m}"


def _db(data_dir: Path) -> sqlite3.Connection | None:
    global _conn
    if _conn is None:
        try:
            _conn = flight_store.connect(data_dir)
        except sqlite3.Error as e:
            log.warning("календарь цен: БД недоступна (%s), держим только в памяти", e)
    return _conn


def reset_cache() -> None:
    """Для тестов: забыть память и подключение."""
    global _conn
    with _lock:
        _memory.clear()
        if _conn is not None:
            _conn.close()
        _conn = None


def fetch_month(origin: str, destination: str, period: str) -> dict[str, int] | None:
    """Минимальные цены по дням месяца. None — сеть или API подвели (не кэшируем как «пусто»)."""
    first = date.fromisoformat(f"{period}-01")
    last = (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    params = {
        "origin": origin, "origin_type": "city", "destination": destination, "destination_type": "city",
        "currency": "RUB", "brand": "AS", "market": "ru", "trip_class": "Y",
        "passengers_adults": 1, "passengers_children": 0, "passengers_infants": 0,
        "is_one_way": "true", "filters_state": "{}",
        "depart_date_min": first.isoformat(), "depart_date_max": last.isoformat(),
    }
    req = urllib.request.Request(f"{API}?{urllib.parse.urlencode(params)}",
                                 headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            data = json.loads(resp.read())
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
        log.info("календарь цен %s→%s %s: %s", origin, destination, period, e)
        return None
    return parse(data)


def parse(data: dict) -> dict[str, int]:
    out = {}
    for p in data.get("prices") or []:
        try:
            out[p["depart_date"]] = int(round(float(p["value"])))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def month(data_dir: Path, origin: str, destination: str, period: str) -> dict[str, int]:
    """Цены месяца из памяти, БД или сети — по очереди. Пустой словарь — на маршрут цен нет."""
    key = (origin, destination, period)
    with _lock:
        if key in _memory:
            return _memory[key]
        conn = _db(data_dir)
        cached = flight_store.load_calendar(conn, origin, destination, period, MAX_AGE_HOURS) if conn else None
    if cached is None and enabled():
        fetched = fetch_month(origin, destination, period)
        if fetched is not None:
            cached = fetched
            with _lock:
                if conn:
                    flight_store.save_calendar(conn, origin, destination, period, fetched)
    with _lock:
        _memory[key] = cached or {}
        return _memory[key]


def prefetch(data_dir: Path, routes: list[tuple[str, str, date]]) -> None:
    """Забрать месяцы параллельно, чтобы следующие price() отвечали из памяти."""
    keys = {(o, d, _period(day)) for o, d, day in routes if o != d}
    with _lock:
        keys -= _memory.keys()
    if not keys:
        return
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(lambda k: month(data_dir, *k), keys))


def price(data_dir: Path, origin: str, destination: str, day: date) -> int | None:
    """Минимальная цена на дату за одного взрослого или None."""
    if origin == destination:
        return None
    return month(data_dir, origin, destination, _period(day)).get(day.isoformat())
