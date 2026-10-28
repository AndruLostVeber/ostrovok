"""Хранилище реальных цен на перелёты: SQLite + выгрузка в JSON.

Зачем БД, а не JSON как у отелей: цен на порядок больше (направление × дата × рейс),
и выбирать их надо по трём полям сразу. JSON рядом — чтобы изменения было видно в код-ревью
и чтобы репозиторий не зависел от бинарника: при старте БД восстанавливается из JSON.

Сеть нужна только сборщику (data/build_flights.py). Во время работы travel-mcp читает БД.
"""

import json
import os
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

DB_NAME = "flights.db"
JSON_DIR = "flights"
# Данные Travelpayouts — кэш пользовательских поисков. Старше этого считаем неактуальными.
DEFAULT_MAX_AGE_DAYS = 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS flight_prices (
    origin        TEXT    NOT NULL,
    destination   TEXT    NOT NULL,
    depart_date   TEXT    NOT NULL,
    departure_at  TEXT    NOT NULL,
    airline       TEXT    NOT NULL DEFAULT '',
    flight_number TEXT    NOT NULL DEFAULT '',
    transfers     INTEGER NOT NULL DEFAULT 0,
    duration_min  INTEGER,
    price_rub     INTEGER NOT NULL,
    link          TEXT,
    found_at      TEXT,
    fetched_at    TEXT    NOT NULL,
    source        TEXT    NOT NULL DEFAULT 'aviasales',
    PRIMARY KEY (origin, destination, depart_date, departure_at, airline, flight_number)
);
CREATE INDEX IF NOT EXISTS ix_route_date ON flight_prices (origin, destination, depart_date);

CREATE TABLE IF NOT EXISTS fetch_log (
    origin      TEXT NOT NULL,
    destination TEXT NOT NULL,
    period      TEXT NOT NULL,
    fetched_at  TEXT NOT NULL,
    rows        INTEGER NOT NULL,
    PRIMARY KEY (origin, destination, period)
);

-- календарь минимальных цен Aviasales (aviasales_live.py): цена на день, без рейса и времени
CREATE TABLE IF NOT EXISTS calendar_prices (
    origin      TEXT    NOT NULL,
    destination TEXT    NOT NULL,
    depart_date TEXT    NOT NULL,
    price_rub   INTEGER NOT NULL,
    PRIMARY KEY (origin, destination, depart_date)
);

-- живая выдача Островка (ostrovok_live.py): регион города и готовые отели на даты и состав
CREATE TABLE IF NOT EXISTS hotel_regions (
    destination TEXT    PRIMARY KEY,
    region_id   INTEGER,
    slug        TEXT
);
CREATE TABLE IF NOT EXISTS hotel_offers (
    search_key TEXT PRIMARY KEY,
    fetched_at TEXT NOT NULL,
    hotels     TEXT NOT NULL
);
"""


def db_path(data_dir: Path) -> Path:
    return Path(os.getenv("FLIGHTS_DB") or data_dir / DB_NAME)


def connect(data_dir: Path) -> sqlite3.Connection:
    path = db_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Колонки, добавленные после первых сборов, — чтобы старая БД не требовала пересбора."""
    have = {r["name"] for r in conn.execute("PRAGMA table_info(flight_prices)")}
    for column, decl in (("link", "TEXT"),):
        if column not in have:
            conn.execute(f"ALTER TABLE flight_prices ADD COLUMN {column} {decl}")
    conn.commit()


def rows_from_api(payload: dict, origin: str, destination: str) -> list[dict]:
    """Ответ Travelpayouts prices_for_dates → строки для БД. Поля, которых нет, не выдумываем: пишем None."""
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
            # относительный путь вида /search/MOW1007AER1?t=… — ссылка на этот билет, абсолютную собирает flights.py
            "link": item.get("link"),
            "found_at": item.get("found_at"),
            "fetched_at": fetched_at,
            "source": "aviasales",
        })
    return rows


def fetched_recently(conn: sqlite3.Connection, origin: str, destination: str, period: str, max_age_hours: int) -> bool:
    row = conn.execute("SELECT fetched_at FROM fetch_log WHERE origin = ? AND destination = ? AND period = ?",
                       (origin, destination, period)).fetchone()
    return bool(row) and datetime.fromisoformat(row["fetched_at"]) >= datetime.now().astimezone() - timedelta(
        hours=max_age_hours)


def upsert(conn: sqlite3.Connection, rows: list[dict]) -> int:
    """Идемпотентно: повторный забор тех же рейсов обновляет цену, а не плодит строки."""
    if not rows:
        return 0
    conn.executemany(
        """INSERT INTO flight_prices
           (origin, destination, depart_date, departure_at, airline, flight_number,
            transfers, duration_min, price_rub, link, found_at, fetched_at, source)
           VALUES (:origin, :destination, :depart_date, :departure_at, :airline, :flight_number,
                   :transfers, :duration_min, :price_rub, :link, :found_at, :fetched_at, :source)
           ON CONFLICT (origin, destination, depart_date, departure_at, airline, flight_number)
           DO UPDATE SET price_rub = excluded.price_rub,
                         duration_min = COALESCE(excluded.duration_min, duration_min),
                         link = COALESCE(excluded.link, link),
                         found_at = excluded.found_at,
                         fetched_at = excluded.fetched_at""",
        [{"link": None, **r} for r in rows],
    )
    conn.commit()
    return len(rows)


def log_fetch(conn: sqlite3.Connection, origin: str, destination: str, period: str, rows: int) -> None:
    conn.execute(
        """INSERT INTO fetch_log (origin, destination, period, fetched_at, rows)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT (origin, destination, period)
           DO UPDATE SET fetched_at = excluded.fetched_at, rows = excluded.rows""",
        (origin, destination, period, datetime.now().astimezone().isoformat(timespec="seconds"), rows),
    )
    conn.commit()


def save_calendar(conn: sqlite3.Connection, origin: str, destination: str, period: str,
                  prices: dict[str, int]) -> None:
    """Месяц календаря целиком: старые дни месяца заменяем, пустой ответ тоже запоминаем в fetch_log."""
    conn.execute("DELETE FROM calendar_prices WHERE origin = ? AND destination = ? AND depart_date LIKE ?",
                 (origin, destination, f"{period}-%"))
    conn.executemany("INSERT INTO calendar_prices VALUES (?, ?, ?, ?)",
                     [(origin, destination, day, price) for day, price in prices.items()])
    log_fetch(conn, origin, destination, f"calendar:{period}", len(prices))


def load_calendar(conn: sqlite3.Connection, origin: str, destination: str, period: str,
                  max_age_hours: int) -> dict[str, int] | None:
    """None — месяц не забирали или данные старше max_age_hours; {} — забирали, цен нет."""
    row = conn.execute("SELECT fetched_at FROM fetch_log WHERE origin = ? AND destination = ? AND period = ?",
                       (origin, destination, f"calendar:{period}")).fetchone()
    if not row or datetime.fromisoformat(row["fetched_at"]) < datetime.now().astimezone() - timedelta(hours=max_age_hours):
        return None
    cur = conn.execute("""SELECT depart_date, price_rub FROM calendar_prices
                          WHERE origin = ? AND destination = ? AND depart_date LIKE ?""",
                       (origin, destination, f"{period}-%"))
    return {r["depart_date"]: r["price_rub"] for r in cur.fetchall()}


def save_region(conn: sqlite3.Connection, destination: str, region: dict | None) -> None:
    """None тоже запоминаем: города нет на Островке — не спрашиваем каждый раз."""
    conn.execute("INSERT OR REPLACE INTO hotel_regions VALUES (?, ?, ?)",
                 (destination, region and region["id"], region and region["slug"]))
    conn.commit()


def load_region(conn: sqlite3.Connection, destination: str) -> dict | None | bool:
    """False — ещё не искали; None — искали, региона нет."""
    row = conn.execute("SELECT region_id, slug FROM hotel_regions WHERE destination = ?", (destination,)).fetchone()
    if not row:
        return False
    return {"id": row["region_id"], "slug": row["slug"]} if row["region_id"] else None


def save_offers(conn: sqlite3.Connection, key: str, hotels: list[dict]) -> None:
    conn.execute("INSERT OR REPLACE INTO hotel_offers VALUES (?, ?, ?)",
                 (key, datetime.now().astimezone().isoformat(timespec="seconds"), json.dumps(hotels, ensure_ascii=False)))
    conn.commit()


def load_offers(conn: sqlite3.Connection, key: str, max_age_hours: int) -> tuple[list[dict], str] | None:
    """Отели и когда получены; None — не искали или устарело."""
    row = conn.execute("SELECT fetched_at, hotels FROM hotel_offers WHERE search_key = ?", (key,)).fetchone()
    if not row or datetime.fromisoformat(row["fetched_at"]) < datetime.now().astimezone() - timedelta(hours=max_age_hours):
        return None
    return json.loads(row["hotels"]), row["fetched_at"]


def segments(conn: sqlite3.Connection, origin: str, destination: str, day: date,
             max_age_days: int = DEFAULT_MAX_AGE_DAYS, limit: int = 3) -> list[dict]:
    """Самые дешёвые рейсы маршрута на дату. Пустой список — данных нет, зовущий берёт синтетику."""
    fresh_after = (datetime.now() - timedelta(days=max_age_days)).isoformat()
    cur = conn.execute(
        """SELECT * FROM flight_prices
           WHERE origin = ? AND destination = ? AND depart_date = ? AND fetched_at >= ?
           ORDER BY price_rub LIMIT ?""",
        (origin, destination, day.isoformat(), fresh_after, limit),
    )
    return [dict(r) for r in cur.fetchall()]


def covered_routes(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    cur = conn.execute("SELECT DISTINCT origin, destination FROM flight_prices")
    return {(r["origin"], r["destination"]) for r in cur.fetchall()}


def stats(conn: sqlite3.Connection) -> dict:
    row = conn.execute(
        """SELECT COUNT(*) AS rows, COUNT(DISTINCT origin || destination) AS routes,
                  MIN(depart_date) AS first_day, MAX(depart_date) AS last_day,
                  MAX(fetched_at) AS last_fetch FROM flight_prices"""
    ).fetchone()
    return dict(row) if row else {}


# --- выгрузка и загрузка JSON: репозиторий не зависит от бинарника БД ---

def export_json(conn: sqlite3.Connection, data_dir: Path) -> list[Path]:
    """Один файл на маршрут: diff в код-ревью читаемый, порядок строк стабильный."""
    out_dir = data_dir / JSON_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for origin, destination in sorted(covered_routes(conn)):
        cur = conn.execute(
            """SELECT * FROM flight_prices WHERE origin = ? AND destination = ?
               ORDER BY depart_date, departure_at, airline, flight_number""",
            (origin, destination),
        )
        path = out_dir / f"{origin}-{destination}.json"
        path.write_text(
            json.dumps([dict(r) for r in cur.fetchall()], ensure_ascii=False, indent=1) + "\n",
            encoding="utf-8",
        )
        written.append(path)
    return written


def load_json(conn: sqlite3.Connection, data_dir: Path) -> int:
    """Восстановить БД из коммитнутых JSON. Зовётся при старте, если БД пустая."""
    out_dir = data_dir / JSON_DIR
    if not out_dir.is_dir():
        return 0
    total = 0
    for path in sorted(out_dir.glob("*.json")):
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue  # битый файл не должен ронять travel-mcp: ниже есть синтетика
        total += upsert(conn, rows)
    return total
