#!/usr/bin/env python3
"""Сбор реальных цен на перелёты из Aviasales (Travelpayouts Data API) в БД.

Запускается РУКАМИ, заранее, а не во время демо: у жюри сети к API может не быть,
и решение, которое ходит в интернет при проверке, проигрывает. Результат коммитится
как JSON (data/flights/<ORIGIN>-<DEST>.json), travel-mcp поднимает из него БД при старте.

Токен: личный кабинет Travelpayouts → API token. Передаётся заголовком X-Access-Token,
в URL не попадает, в логи не пишется.
    export AVIASALES_TOKEN=...

Примеры:
    # один маршрут на июль
    python data/build_flights.py --origins MOW --destinations AER --months 2027-07

    # все направления каталога из двух городов, два месяца
    python data/build_flights.py --origins MOW,LED --all-destinations --months 2027-07,2027-08

    # посмотреть, что уже собрано
    python data/build_flights.py --stats

    # пересобрать БД из коммитнутых JSON, без сети
    python data/build_flights.py --from-json

Документация API: https://support.travelpayouts.com/hc/en-us/articles/203956163-Aviasales-Data-API
"""

import argparse
import gzip
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp"))

from travel_mcp import flight_store  # noqa: E402

DATA_DIR = Path(os.getenv("DATA_DIR", ROOT / "data"))
API = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
USER_AGENT = "odin-zapros/1.0 (hackathon prototype)"
PAUSE_S = 1.0       # вежливая пауза между запросами
RETRIES = 3
TIMEOUT_S = 20


class ApiError(RuntimeError):
    pass


def _get(params: dict, token: str) -> dict:
    url = f"{API}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={
        "X-Access-Token": token,
        "Accept-Encoding": "gzip",
        "User-Agent": USER_AGENT,
    })
    last = None
    for attempt in range(1, RETRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw)
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 401:
                raise ApiError("токен не принят (401): проверьте AVIASALES_TOKEN") from e
            if e.code not in (429, 500, 502, 503, 504):
                raise ApiError(f"HTTP {e.code} от API") from e
            time.sleep(PAUSE_S * 2 ** attempt)  # 429 и 5xx — ждём дольше и пробуем снова
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            last = e
            time.sleep(PAUSE_S * attempt)
    raise ApiError(f"не удалось получить данные после {RETRIES} попыток: {last}")


def _rows(payload: dict, origin: str, destination: str) -> list[dict]:
    """Ответ API → строки для БД. Поля, которых нет, не выдумываем: пишем None."""
    if not payload.get("success", True):
        raise ApiError(f"API вернул ошибку: {payload.get('error')}")
    fetched_at = datetime.now().astimezone().isoformat(timespec="seconds")
    rows = []
    for item in payload.get("data") or []:
        departure_at = item.get("departure_at")
        price = item.get("price") or item.get("value")
        if not departure_at or not price:
            continue
        rows.append({
            "origin": item.get("origin") or origin,
            "destination": item.get("destination") or destination,
            "depart_date": departure_at[:10],
            "departure_at": departure_at,
            "airline": item.get("airline") or "",
            "flight_number": str(item.get("flight_number") or ""),
            "transfers": int(item.get("transfers") or item.get("number_of_changes") or 0),
            "duration_min": item.get("duration_to") or item.get("duration") or None,
            "price_rub": int(round(float(price))),
            # относительный путь вида /search/MOW1007AER1?… — абсолютный собирает flights.py
            "link": item.get("link"),
            "found_at": item.get("found_at"),
            "fetched_at": fetched_at,
            "source": "aviasales",
        })
    return rows


def fetch_route(token: str, origin: str, destination: str, month: str, limit: int) -> list[dict]:
    payload = _get({
        "origin": origin,
        "destination": destination,
        "departure_at": month,     # YYYY-MM — весь месяц одним запросом
        "currency": "rub",
        "one_way": "true",
        "unique": "false",
        "sorting": "price",
        "limit": limit,
        "page": 1,
    }, token)
    return _rows(payload, origin, destination)


def catalog_destinations() -> list[str]:
    path = DATA_DIR / "seed" / "destinations.json"
    return [d["id"] for d in json.loads(path.read_text(encoding="utf-8"))]


def main() -> int:
    p = argparse.ArgumentParser(description="Сбор реальных цен на перелёты в БД")
    p.add_argument("--origins", default="MOW", help="коды IATA через запятую")
    p.add_argument("--destinations", default="", help="коды IATA через запятую")
    p.add_argument("--all-destinations", action="store_true", help="все направления каталога")
    p.add_argument("--months", default="", help="YYYY-MM через запятую; по умолчанию текущий месяц")
    p.add_argument("--limit", type=int, default=100, help="сколько предложений просить на месяц")
    p.add_argument("--stats", action="store_true", help="показать, что уже собрано, и выйти")
    p.add_argument("--from-json", action="store_true", help="пересобрать БД из JSON, без сети")
    p.add_argument("--no-export", action="store_true", help="не перезаписывать JSON")
    args = p.parse_args()

    conn = flight_store.connect(DATA_DIR)

    if args.stats:
        s = flight_store.stats(conn)
        print(f"строк: {s.get('rows') or 0}, маршрутов: {s.get('routes') or 0}")
        print(f"даты: {s.get('first_day') or '—'} … {s.get('last_day') or '—'}")
        print(f"последний забор: {s.get('last_fetch') or '—'}")
        print(f"БД: {flight_store.db_path(DATA_DIR)}")
        return 0

    if args.from_json:
        n = flight_store.load_json(conn, DATA_DIR)
        print(f"загружено строк из JSON: {n}")
        return 0

    token = os.getenv("AVIASALES_TOKEN", "").strip()
    if not token:
        print("нет AVIASALES_TOKEN. Токен — в личном кабинете Travelpayouts, раздел API token.\n"
              "  export AVIASALES_TOKEN=...\n"
              "Без него агент продолжит работать на синтетических рейсах.", file=sys.stderr)
        return 2

    origins = [o.strip().upper() for o in args.origins.split(",") if o.strip()]
    if args.all_destinations:
        destinations = catalog_destinations()
    else:
        destinations = [d.strip().upper() for d in args.destinations.split(",") if d.strip()]
    if not destinations:
        print("укажите --destinations или --all-destinations", file=sys.stderr)
        return 2
    months = [m.strip() for m in args.months.split(",") if m.strip()] or [date.today().strftime("%Y-%m")]

    total, failed = 0, 0
    for origin in origins:
        for destination in destinations:
            if origin == destination:
                continue
            for month in months:
                try:
                    rows = fetch_route(token, origin, destination, month, args.limit)
                except ApiError as e:
                    failed += 1
                    print(f"  {origin}→{destination} {month}: {e}", file=sys.stderr)
                    continue
                n = flight_store.upsert(conn, rows)
                flight_store.log_fetch(conn, origin, destination, month, n)
                total += n
                print(f"  {origin}→{destination} {month}: {n} рейсов")
                time.sleep(PAUSE_S)

    print(f"\nзаписано строк: {total}" + (f", маршрутов с ошибкой: {failed}" if failed else ""))
    if total and not args.no_export:
        files = flight_store.export_json(conn, DATA_DIR)
        print(f"выгружено файлов JSON: {len(files)} → data/{flight_store.JSON_DIR}/")
        print("закоммитьте их: тогда БД поднимется у жюри без сети")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
