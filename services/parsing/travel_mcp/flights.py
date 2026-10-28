"""Поставщики перелётов. Агенту всё равно, откуда рейс: формат один (docs/MCP_TOOLS.md, search_transport).

- AviasalesProvider — настоящие рейсы из кэша Travelpayouts в БД (flight_store.py): номер рейса,
  авиакомпания, время и ссылка на этот билет на Aviasales. БД наполняет data/build_flights.py заранее,
  а с AVIASALES_TOKEN в окружении — и сам travel-mcp: маршрут и дата — один запрос (refresh), кэш 6 часов.
- календарь Aviasales (aviasales_live.py) — без токена, минимальная цена на дату; генератор даёт
  время и слоты, а цену самого дешёвого слота ставит ровно по календарю.
- синтетика — генератор в catalog.py, он же запасной путь для маршрутов и дат без данных.

Ссылка booking_url есть у каждого рейса: у настоящего — на этот билет (?t=…), у остальных — на поиск по дате:
без токена конкретных билетов не узнать — выдача Aviasales за reCAPTCHA, а календарь цен знает только цену дня.

Выбор — переменная FLIGHTS_SOURCE:
  auto (по умолчанию) — реальные там, где собраны, иначе генератор;
  synthetic           — всегда генератор (воспроизводимое демо, тесты);
  aviasales           — только реальные: нет данных на маршрут — рейсов не будет.

Цена Travelpayouts — за одного пассажира в одну сторону, поэтому умножается на pax,
как и в генераторе. Поле source в сегменте говорит интерфейсу, что помечать демо, а что нет.
"""

import gzip
import json
import logging
import os
import re
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from travel_mcp import aviasales_live, flight_store

log = logging.getLogger("travel_mcp.flights")
_conn: sqlite3.Connection | None = None
_ready = False
_lock = threading.Lock()

API = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
TIMEOUT_S = 8
WORKERS = 8
MAX_AGE_HOURS = 6
USER_AGENT = "odin-zapros/1.0 (hackathon prototype)"


def source() -> str:
    return os.getenv("FLIGHTS_SOURCE", "auto").lower()


def _store(data_dir: Path) -> sqlite3.Connection | None:
    """Одно подключение на процесс. Пустую БД наполняем из коммитнутых JSON."""
    global _conn, _ready
    if _ready:
        return _conn
    _ready = True
    try:
        conn = flight_store.connect(data_dir)
        if not flight_store.covered_routes(conn):
            loaded = flight_store.load_json(conn, data_dir)
            if loaded:
                log.info("рейсы: загружено %s строк из data/%s", loaded, flight_store.JSON_DIR)
        _conn = conn
    except sqlite3.Error as e:  # БД недоступна — работаем на генераторе, а не падаем
        log.warning("рейсы: БД недоступна (%s), работаем на синтетике", e)
        _conn = None
    return _conn


def reset_cache() -> None:
    """Для тестов: забыть подключение, чтобы следующий вызов открыл БД заново."""
    global _conn, _ready
    if _conn is not None:
        _conn.close()
    _conn, _ready = None, False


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
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            raw = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            payload = json.loads(raw)
    except urllib.error.HTTPError as e:
        log.warning("Travelpayouts %s→%s %s: HTTP %s%s", origin, destination, day, e.code,
                    " — проверьте AVIASALES_TOKEN" if e.code == 401 else "")
        return None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
        log.info("Travelpayouts %s→%s %s: %s", origin, destination, day, e)
        return None
    if not payload.get("success", True):
        return None
    return flight_store.rows_from_api(payload, origin, destination)


def refresh(data_dir: Path, origin: str, destination: str, day: date) -> None:
    """С токеном — свежие рейсы маршрута на дату в БД (раз в MAX_AGE_HOURS); без токена ничего не делает."""
    if not live_enabled() or origin == destination:
        return
    conn = _store(data_dir)
    if conn is None:
        return
    period = f"day:{day.isoformat()}"
    with _lock:
        if flight_store.fetched_recently(conn, origin, destination, period, MAX_AGE_HOURS):
            return
    rows = fetch_day(origin, destination, day)
    if rows is None:
        return
    with _lock:
        flight_store.upsert(conn, [r for r in rows if r["depart_date"] == day.isoformat()])
        flight_store.log_fetch(conn, origin, destination, period, len(rows))


def prefetch(data_dir: Path, routes: list[tuple[str, str, date]]) -> None:
    """Рейсы для экрана направлений — параллельно, как календарь цен."""
    if not live_enabled():
        return
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(lambda r: refresh(data_dir, *r), set(routes)))


def available(data_dir: Path) -> bool:
    conn = _store(data_dir)
    return bool(conn and flight_store.covered_routes(conn))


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
        url = f"{SEARCH_HOST}/search/{aviasales_live.airport(src)}{day:%d%m}{aviasales_live.airport(dst)}{max(1, adults)}"
    marker = os.getenv("AVIASALES_MARKER", "").strip()
    if marker and "marker=" not in url:
        url += ("&" if "?" in url else "?") + f"marker={marker}"
    return url


def segments(data_dir: Path, src: dict, dst: dict, day: date, pax: float,
             fallback_min: int, limit: int = 3) -> list[dict]:
    """Реальные рейсы маршрута на дату в формате каталога. Пусто — зовущий берёт генератор."""
    if source() == "synthetic":
        return []
    origin, destination = aviasales_live.airport(src), aviasales_live.airport(dst)
    refresh(data_dir, origin, destination, day)
    conn = _store(data_dir)
    if conn is None:
        return []
    try:
        with _lock:
            rows = flight_store.segments(conn, origin, destination, day, limit=limit)
    except sqlite3.Error as e:
        log.warning("рейсы: ошибка чтения БД (%s)", e)
        return []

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
            "booking_url": booking_url(row, src, dst, day, int(pax)),
        })
    return out
