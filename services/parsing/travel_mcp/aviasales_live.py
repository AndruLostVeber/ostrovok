import contextvars
import time
"""Архивный парсер календаря Aviasales: production enabled=False независимо от env.
Недокументированный endpoint не используется каталогом. Сохранён для unit-fixtures;
его HTTP всё равно ограничен common.retry, результаты и ошибки хранятся в PostgreSQL.
"""

import json
import logging
import os
import threading
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

from travel_mcp import offer_store, network

log = logging.getLogger("travel_mcp.aviasales_live")

API = "https://tickets-api.aviasales.ru/search/prices/ribbon"
TIMEOUT_S = 6
WORKERS = 8
MAX_AGE_HOURS = 24
USER_AGENT = "odin-zapros/1.0 (hackathon prototype)"

_lock = threading.Lock()
_conn: offer_store.Store | None = None


def enabled() -> bool:
    # Недокументированный endpoint сайта: env не является разрешением на сбор.
    return False



def airport(place: dict) -> str:
    """Код для Aviasales: у Красной Поляны и Шерегеша своего аэропорта нет — летим в AER и NOZ."""
    return place.get("airport") or place["id"]


def _period(day: date) -> str:
    return f"{day:%Y-%m}"


def _db(data_dir: Path) -> offer_store.Store | None:
    global _conn
    if _conn is None:
        _conn = offer_store.connect(data_dir)
    return _conn


def reset_cache() -> None:
    """Для тестов: забыть память и подключение."""
    global _conn
    with _lock:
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
        raw,_ = network.read(req,timeout=2.5,attempts=2,budget=5.5)
        data = json.loads(raw)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
        log.info("календарь цен: %s", type(e).__name__)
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
        conn = _db(data_dir)
        cached = offer_store.load_calendar(conn, origin, destination, period, MAX_AGE_HOURS) if conn else None
    if cached is None and enabled():
        started=time.monotonic()
        with network.measured() as metrics:
            fetched=fetch_month(origin,destination,period)
        if fetched is not None:
            cached = fetched
            with _lock:
                if conn:
                    offer_store.save_calendar(conn,origin,destination,period,fetched,**metrics,
                        latency_ms=int((time.monotonic()-started)*1000))
                    cached = offer_store.load_calendar(conn, origin, destination, period, MAX_AGE_HOURS)
    if cached is None and conn is not None and enabled():
        with conn.transaction() as connection:
            offer_store.record_fetch(connection,'aviasales_calendar','calendar',
                offer_store.request_key(origin,destination,'calendar:'+period),{},'error',**metrics,
                latency_ms=int((time.monotonic()-started)*1000))
        cached=offer_store.load_calendar(conn,origin,destination,period,None)
    return cached if cached is not None else {}


def prefetch(data_dir: Path, routes: list[tuple[str, str, date]]) -> None:
    """Забрать месяцы параллельно, чтобы следующие price() отвечали из памяти."""
    keys = {(o, d, _period(day)) for o, d, day in routes if o != d}
    if not keys:
        return
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        jobs = [pool.submit(contextvars.copy_context().run,month,data_dir,*key) for key in keys]
        for job in jobs:
            job.result()


def price(data_dir: Path, origin: str, destination: str, day: date) -> int | None:
    """Минимальная цена на дату за одного взрослого или None."""
    if origin == destination:
        return None
    return month(data_dir, origin, destination, _period(day)).get(day.isoformat())
