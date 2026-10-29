import contextvars
"""Документированный Travelpayouts Data API: токен + TRAVELPAYOUTS_LIVE=on.
Кэш исходных рейсов в PostgreSQL; нормализованные сегменты дополнительно сохраняет
каталог перед ответом. Нет живых данных — явный synthetic fallback, без календаря сайта.
HTTP имеет единственный слой common.retry и бюджет 7.5 секунд, включая паузы.
"""

import gzip
import json
import logging
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from travel_mcp import offer_store, network

log = logging.getLogger("travel_mcp.flights")
_conn: offer_store.Store | None = None
_ready = False
_lock = threading.Lock()

API = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
TIMEOUT_S = 8
WORKERS = 8
MAX_AGE_HOURS = 6
USER_AGENT = "odin-zapros/1.0 (hackathon prototype)"


def source() -> str:
    return os.getenv("FLIGHTS_SOURCE", "auto").lower()


def _store(data_dir: Path) -> offer_store.Store | None:
    """Одно подключение на процесс. Пустую БД наполняем из коммитнутых JSON."""
    global _conn, _ready
    if _ready:
        return _conn
    conn = offer_store.connect(data_dir)
    if not offer_store.covered_routes(conn):
        offer_store.load_json(conn,data_dir)
    _conn, _ready = conn, True
    return _conn


def reset_cache() -> None:
    """Для тестов: забыть подключение, чтобы следующий вызов открыл БД заново."""
    global _conn, _ready
    if _conn is not None:
        _conn.close()
    _conn, _ready = None, False


def airport(place: dict) -> str:
    """Код для Aviasales: у Красной Поляны и Шерегеша своего аэропорта нет — летим в AER и NOZ."""
    return place.get("airport") or place["id"]


def token() -> str:
    return os.getenv("AVIASALES_TOKEN", "").strip()


def live_enabled() -> bool:
    return bool(token()) and source() != "synthetic" and os.getenv("TRAVELPAYOUTS_LIVE", "off").lower() == "on"


def fetch_day(origin: str, destination: str, day: date) -> list[dict] | None:
    """Рейсы маршрута на дату из Travelpayouts. None — сеть, лимит или токен подвели (не запоминаем)."""
    params = {"origin": origin, "destination": destination, "departure_at": day.isoformat(), "currency": "rub",
              "one_way": "true", "unique": "false", "sorting": "price", "limit": 30, "page": 1}
    req = urllib.request.Request(f"{API}?{urllib.parse.urlencode(params)}", headers={
        "X-Access-Token": token(), "Accept-Encoding": "gzip", "User-Agent": USER_AGENT})  # токен — не в URL
    try:
        raw,headers = network.read(req,timeout=2,attempts=3,budget=7.5)
        if headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        payload = json.loads(raw)
    except urllib.error.HTTPError as e:
        log.warning("Travelpayouts %s→%s %s: HTTP %s%s", origin, destination, day, e.code,
                    " — проверьте AVIASALES_TOKEN" if e.code == 401 else "")
        return None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
        log.info("Travelpayouts: %s", type(e).__name__)
        return None
    if not payload.get("success", True):
        return None
    return offer_store.rows_from_api(payload, origin, destination)


def refresh(data_dir: Path, origin: str, destination: str, day: date) -> None:
    """С токеном — свежие рейсы маршрута на дату в БД (раз в MAX_AGE_HOURS); без токена ничего не делает."""
    if not live_enabled() or origin == destination:
        return
    conn = _store(data_dir)
    if conn is None:
        return
    period = f"day:{day.isoformat()}"
    with _lock:
        if offer_store.fetched_recently(conn, origin, destination, period, MAX_AGE_HOURS):
            return
    # Рейтинг внутри хода кэшируется; соседний prefetch worker уже мог открыть breaker.
    if offer_store.circuit_open('travelpayouts','flight',conn):
        return
    import time
    started = time.monotonic()
    with network.measured() as metrics:
        rows = fetch_day(origin,destination,day)
    with _lock:
        if rows is None:
            with conn.transaction() as connection:
                offer_store.record_fetch(connection,'travelpayouts','flight',
                    offer_store.request_key(origin,destination,period),{},'error',attempts=metrics['attempts'],
                    http_code=metrics['http_code'],latency_ms=int((time.monotonic()-started)*1000))
            return
        offer_store.store_flight_fetch(conn,origin,destination,period,
            [r for r in rows if r['depart_date']==day.isoformat()],metrics,
            int((time.monotonic()-started)*1000))


def prefetch(data_dir: Path, routes: list[tuple[str, str, date]]) -> None:
    """Рейсы для экрана направлений — параллельно, как календарь цен."""
    if not live_enabled() or offer_store.circuit_open('travelpayouts','flight',_store(data_dir)):
        return
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        jobs = [pool.submit(contextvars.copy_context().run,refresh,data_dir,*route) for route in set(routes)]
        for job in jobs:
            job.result()


def available(data_dir: Path) -> bool:
    conn = _store(data_dir)
    return bool(conn and offer_store.covered_routes(conn))


def _duration(row: dict, fallback_min: int) -> int:
    """В кэше Travelpayouts длительность бывает пустой — тогда берём расчётную по расстоянию."""
    return int(row["duration_min"]) if row.get("duration_min") else fallback_min


SEARCH_HOST = "https://www.aviasales.ru"


def booking_url(row: dict, src: dict, dst: dict, day: date, adults: int = 1) -> str:
    """Ссылка на конкретный билет. API отдаёт относительный путь на одного взрослого — число пассажиров
    в нём меняем на нужное, билет (?t=…) остаётся тот же. Пути нет — поиск по маршруту и дате.

    AVIASALES_MARKER — партнёрский маркер; без него ссылка всё равно рабочая.
    """
    link = (row.get("link") or "").strip()
    if link.startswith("http"):
        url = link
    elif link:
        url = SEARCH_HOST + ("" if link.startswith("/") else "/") + link
        url = re.sub(r"(/search/[A-Z]{3}\d{4}[A-Z]{3})\d+", rf"\g<1>{max(1, adults)}", url, count=1)
    else:
        # формат поиска Aviasales: ORIGIN + ДДММ + DEST + число взрослых; у Поляны и Шерегеша — их аэропорты
        url = f"{SEARCH_HOST}/search/{airport(src)}{day:%d%m}{airport(dst)}{max(1, adults)}"
    # Ссылки из DB уже абсолютные; число взрослых меняется и для них.
    if url.startswith(SEARCH_HOST+'/search/'):
        url = re.sub(r"(/search/[A-Z]{3}\d{4}[A-Z]{3})\d+",rf"\g<1>{max(1,adults)}",url,count=1)
    marker = os.getenv("AVIASALES_MARKER", "").strip()
    if marker and "marker=" not in url:
        url += ("&" if "?" in url else "?") + f"marker={marker}"
    return url


def segments(data_dir: Path, src: dict, dst: dict, day: date, pax: float,
             fallback_min: int, limit: int = 3) -> list[dict] | None:
    """Реальные рейсы маршрута на дату в формате каталога. Пусто — зовущий берёт генератор."""
    if source() == "synthetic":
        return []
    origin, destination = airport(src), airport(dst)
    refresh(data_dir, origin, destination, day)
    conn = _store(data_dir)
    if conn is None:
        return []
    with _lock:
        rows = offer_store.segments(conn,origin,destination,day,limit=limit)
        if not rows and live_enabled():
            rows = offer_store.stale_segments(conn,origin,destination,day,limit)
            if not rows and (offer_store.circuit_open('travelpayouts','flight',conn) or
                    offer_store.last_status(conn,'travelpayouts','flight',
                        offer_store.request_key(origin,destination,'day:'+day.isoformat()))=='error'):
                return None  # Ошибка источника не является успешной пустой выдачей PA1.

    out = []
    for row in rows:
        try:
            depart = datetime.fromisoformat(row["departure_at"])
        except (TypeError, ValueError):
            continue
        if depart.tzinfo is None:
            depart = depart.replace(tzinfo=ZoneInfo(src["tz"]))
        minutes = _duration(row, fallback_min)
        arrive = (depart + timedelta(minutes=minutes)).astimezone(ZoneInfo(dst["tz"]))
        transfers = int(row.get("transfers") or 0)
        seg_id = f"av_{src['id']}_{dst['id']}_{day:%Y%m%d}_{row.get('airline') or 'XX'}{row.get('flight_number') or ''}"
        out.append({
            "id": seg_id,
            "kind": "flight",
            "carrier": row.get("airline") or "—",
            "depart_at": depart.isoformat(),
            "arrive_at": arrive.isoformat(),
            "duration_min": minutes,
            "stops": transfers,
            "price_rub": int(round(row["price_rub"] * pax)),
            # в кэше Travelpayouts нет признака багажа; не выдумываем, считаем, что его нет
            "baggage": False,
            "via": None,
            "layover_min": 0,
            "source": "aviasales",
            "demo_fields": ["baggage"],
            "found_at": row.get("found_at"),
            "fetched_at": row.get("fetched_at"),
            "stale": offer_store.stamp(row['fetched_at']) < offer_store.stamp()-timedelta(hours=MAX_AGE_HOURS),
            "booking_url": booking_url(row, src, dst, day, int(pax)),
        })
    return out
