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
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"libs"))
sys.path.insert(0,str(ROOT/"services"/"parsing"))

from travel_mcp import offer_store,network  # noqa: E402

DATA_DIR = Path(os.getenv("DATA_DIR", ROOT / "data"))
API = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
USER_AGENT = "odin-zapros/1.0 (hackathon prototype)"
PAUSE_S = 1.0       # вежливая пауза между запросами


class ApiError(RuntimeError):
    pass


def _get(params: dict, token: str) -> dict:
    url = f"{API}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={
        "X-Access-Token": token,
        "Accept-Encoding": "gzip",
        "User-Agent": USER_AGENT,
    })
    try:
        raw,headers=network.read(req,timeout=2,attempts=3,budget=7.5)
        if headers.get('Content-Encoding')=='gzip':
            raw=gzip.decompress(raw)
        return json.loads(raw)
    except (urllib.error.URLError,TimeoutError,OSError,ValueError) as exc:
        code=getattr(exc,'code',None)
        raise ApiError(f"источник недоступен: HTTP {code}" if code else type(exc).__name__) from exc


def _rows(payload: dict, origin: str, destination: str) -> list[dict]:
    if not payload.get("success", True):
        raise ApiError('API вернул признак ошибки')
    return offer_store.rows_from_api(payload, origin, destination)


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

    conn = offer_store.connect(DATA_DIR)

    if args.stats:
        s = offer_store.stats(conn)
        print(f"строк: {s.get('rows') or 0}, маршрутов: {s.get('routes') or 0}")
        print(f"даты: {s.get('first_day') or '—'} … {s.get('last_day') or '—'}")
        print(f"последний забор: {s.get('last_fetch') or '—'}")
        print("БД: PostgreSQL, схема parsing")
        return 0

    if args.from_json:
        n = offer_store.load_json(conn, DATA_DIR)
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
                    started=time.monotonic()
                    with network.measured() as metrics:
                        rows=fetch_route(token,origin,destination,month,args.limit)
                except ApiError as e:
                    with conn.transaction() as connection:
                        offer_store.record_fetch(connection,'travelpayouts','flight',
                            offer_store.request_key(origin,destination,month),
                            {'origin':origin,'destination':destination,'period':month},'error',
                            attempts=metrics['attempts'],http_code=metrics['http_code'],
                            latency_ms=int((time.monotonic()-started)*1000))
                    failed += 1
                    print(f"  {origin}→{destination} {month}: {e}", file=sys.stderr)
                    continue
                n=offer_store.store_flight_fetch(conn,origin,destination,month,rows,metrics,
                    int((time.monotonic()-started)*1000))
                total += n
                print(f"  {origin}→{destination} {month}: {n} рейсов")
                time.sleep(PAUSE_S)

    print(f"\nзаписано строк: {total}" + (f", маршрутов с ошибкой: {failed}" if failed else ""))
    if total and not args.no_export:
        files = offer_store.export_json(conn, DATA_DIR)
        print(f"выгружено файлов JSON: {len(files)} → data/{offer_store.JSON_DIR}/")
        print("закоммитьте их: тогда БД поднимется у жюри без сети")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
