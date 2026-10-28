"""Реальные рейсы: хранилище, выдача в формате каталога и откат на генератор. Сеть не нужна."""

import json
from datetime import date, datetime

import pytest

from travel_mcp import flight_store, flights

MOW = {"id": "MOW", "tz": "Europe/Moscow"}
AER = {"id": "AER", "tz": "Europe/Moscow"}
DAY = date(2027, 7, 10)


def row(departure_at="2027-07-10T07:40:00+03:00", price=5000, airline="SU", number="1120",
        transfers=0, duration=145, link="/search/MOW1007AER1?t=abc"):
    return {"origin": "MOW", "destination": "AER", "depart_date": departure_at[:10],
            "departure_at": departure_at, "airline": airline, "flight_number": number,
            "transfers": transfers, "duration_min": duration, "price_rub": price, "link": link,
            "found_at": "2027-06-01T10:00:00+03:00",
            "fetched_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "source": "aviasales"}


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("FLIGHTS_DB", str(tmp_path / "flights.db"))
    monkeypatch.setenv("FLIGHTS_SOURCE", "auto")
    flights.reset_cache()
    conn = flight_store.connect(tmp_path)
    yield tmp_path, conn
    conn.close()
    flights.reset_cache()


def test_upsert_is_idempotent(store):
    _, conn = store
    flight_store.upsert(conn, [row()])
    flight_store.upsert(conn, [row(price=4200)])
    found = flight_store.segments(conn, "MOW", "AER", DAY)
    assert len(found) == 1, "тот же рейс не должен дублироваться"
    assert found[0]["price_rub"] == 4200, "повторный забор обновляет цену"


def test_segments_sorted_by_price(store):
    _, conn = store
    flight_store.upsert(conn, [
        row(departure_at="2027-07-10T07:40:00+03:00", price=9000, number="1"),
        row(departure_at="2027-07-10T12:00:00+03:00", price=4000, number="2"),
        row(departure_at="2027-07-10T19:00:00+03:00", price=6000, number="3"),
    ])
    prices = [s["price_rub"] for s in flight_store.segments(conn, "MOW", "AER", DAY)]
    assert prices == [4000, 6000, 9000]


def test_stale_rows_are_ignored(store):
    _, conn = store
    old = row() | {"fetched_at": "2020-01-01T00:00:00+03:00"}
    flight_store.upsert(conn, [old])
    assert flight_store.segments(conn, "MOW", "AER", DAY) == [], "данные старше срока не выдаются"


def test_segments_in_catalog_format(store):
    data_dir, conn = store
    flight_store.upsert(conn, [row(price=5000, duration=145)])
    flights.reset_cache()
    segs = flights.segments(data_dir, MOW, AER, DAY, pax=2.0, fallback_min=138)
    assert len(segs) == 1
    seg = segs[0]
    assert seg["price_rub"] == 10000, "цена API — за одного, умножается на пассажиров"
    assert seg["duration_min"] == 145
    assert seg["stops"] == 0
    assert seg["source"] == "aviasales"
    assert seg["arrive_at"].startswith("2027-07-10T10:05"), "прилёт = вылет + длительность"
    assert {"id", "kind", "carrier", "depart_at", "arrive_at", "duration_min",
            "stops", "price_rub", "baggage", "via", "layover_min"} <= seg.keys()
    assert seg["booking_url"] == "https://www.aviasales.ru/search/MOW1007AER2?t=abc", "тот же билет, на двоих"


def test_booking_url_falls_back_to_route_search(store):
    """Нет link в кэше — всё равно даём рабочую ссылку на поиск по маршруту и дате."""
    data_dir, conn = store
    flight_store.upsert(conn, [row(link=None)])
    flights.reset_cache()
    seg = flights.segments(data_dir, MOW, AER, DAY, pax=1.0, fallback_min=138)[0]
    assert seg["booking_url"] == "https://www.aviasales.ru/search/MOW1007AER1"


def test_marker_is_appended(store, monkeypatch):
    data_dir, conn = store
    flight_store.upsert(conn, [row()])
    monkeypatch.setenv("AVIASALES_MARKER", "12345")
    flights.reset_cache()
    seg = flights.segments(data_dir, MOW, AER, DAY, pax=1.0, fallback_min=138)[0]
    assert seg["booking_url"].endswith("&marker=12345")


def test_old_db_without_link_column_migrates(store):
    """БД, собранная до появления ссылок, не должна требовать пересбора."""
    data_dir, conn = store
    conn.execute("ALTER TABLE flight_prices RENAME TO old")
    conn.execute("""CREATE TABLE flight_prices (
        origin TEXT, destination TEXT, depart_date TEXT, departure_at TEXT,
        airline TEXT, flight_number TEXT, transfers INTEGER, duration_min INTEGER,
        price_rub INTEGER, found_at TEXT, fetched_at TEXT, source TEXT,
        PRIMARY KEY (origin, destination, depart_date, departure_at, airline, flight_number))""")
    conn.commit()
    conn.close()
    flights.reset_cache()
    fresh = flight_store.connect(data_dir)
    cols = {r["name"] for r in fresh.execute("PRAGMA table_info(flight_prices)")}
    assert "link" in cols, "колонка должна добавиться миграцией"
    assert flight_store.upsert(fresh, [row()]) == 1
    fresh.close()


def test_fallback_duration_when_api_has_none(store):
    data_dir, conn = store
    flight_store.upsert(conn, [row(duration=None)])
    flights.reset_cache()
    seg = flights.segments(data_dir, MOW, AER, DAY, pax=1.0, fallback_min=138)[0]
    assert seg["duration_min"] == 138, "нет длительности в API — берём расчётную"


def test_no_data_means_no_segments(store):
    data_dir, _ = store
    assert flights.segments(data_dir, MOW, AER, DAY, pax=1.0, fallback_min=138) == []


def test_synthetic_mode_skips_store(store, monkeypatch):
    data_dir, conn = store
    flight_store.upsert(conn, [row()])
    monkeypatch.setenv("FLIGHTS_SOURCE", "synthetic")
    flights.reset_cache()
    assert flights.segments(data_dir, MOW, AER, DAY, pax=1.0, fallback_min=138) == [], \
        "в режиме synthetic реальные рейсы не берутся"


def test_json_round_trip(store):
    data_dir, conn = store
    flight_store.upsert(conn, [row(), row(number="2", price=7000,
                                          departure_at="2027-07-10T18:00:00+03:00")])
    files = flight_store.export_json(conn, data_dir)
    assert len(files) == 1 and files[0].name == "MOW-AER.json"
    assert len(json.loads(files[0].read_text(encoding="utf-8"))) == 2

    conn.execute("DELETE FROM flight_prices")
    conn.commit()
    assert flight_store.load_json(conn, data_dir) == 2
    assert len(flight_store.segments(conn, "MOW", "AER", DAY)) == 2


def test_broken_json_does_not_crash(store):
    data_dir, conn = store
    (data_dir / flight_store.JSON_DIR).mkdir(parents=True, exist_ok=True)
    (data_dir / flight_store.JSON_DIR / "MOW-AER.json").write_text("{битый", encoding="utf-8")
    assert flight_store.load_json(conn, data_dir) == 0, "битый файл не должен ронять travel-mcp"


def test_catalog_falls_back_to_synthetic(monkeypatch, tmp_path):
    """Главное для сдачи: без собранных данных каталог отдаёт рейсы, как и раньше."""
    monkeypatch.setenv("FLIGHTS_DB", str(tmp_path / "empty.db"))
    monkeypatch.setenv("FLIGHTS_SOURCE", "auto")
    flights.reset_cache()
    from travel_mcp import catalog
    out = catalog.search_transport("MOW", "AER", "2027-07-10", 7, 2, 0)["outbound"]
    assert out, "генератор должен сработать, когда реальных данных нет"
    assert all("source" not in s or s["source"] != "aviasales" for s in out)


API_ANSWER = {"success": True, "data": [
    {"origin": "MOW", "destination": "AER", "departure_at": "2027-07-10T07:40:00+03:00", "airline": "SU",
     "flight_number": 1120, "transfers": 0, "duration_to": 145, "price": 5200,
     "link": "/search/MOW1007AER1?t=SU17654321&search_date=01062027"},
    {"origin": "MOW", "destination": "AER", "departure_at": "2027-07-11T09:00:00+03:00", "airline": "DP",
     "flight_number": 405, "price": 3100, "link": "/search/MOW1107AER1?t=DP1"},  # другая дата — не берём
]}


@pytest.fixture
def tp_live(store, monkeypatch):
    """Токен есть, сеть подменена: считаем запросы к Travelpayouts."""
    calls = []

    def fake_fetch(origin, destination, day):
        calls.append((origin, destination, day))
        return flight_store.rows_from_api(API_ANSWER, origin, destination)

    monkeypatch.setenv("AVIASALES_TOKEN", "test-token")
    monkeypatch.setenv("TRAVELPAYOUTS_LIVE", "on")
    monkeypatch.setattr(flights, "fetch_day", fake_fetch)
    return store[0], calls


def test_token_gives_a_specific_ticket_link(tp_live):
    data_dir, calls = tp_live
    segs = flights.segments(data_dir, MOW, AER, DAY, pax=2.0, fallback_min=138)
    assert [s["carrier"] for s in segs] == ["SU"]
    assert segs[0]["price_rub"] == 10400
    assert segs[0]["booking_url"] == "https://www.aviasales.ru/search/MOW1007AER2?t=SU17654321&search_date=01062027"
    flights.segments(data_dir, MOW, AER, DAY, pax=2.0, fallback_min=138)
    assert len(calls) == 1, "маршрут и дата — один запрос, дальше из БД"


def test_flight_to_place_without_airport_uses_its_airport(tp_live):
    data_dir, calls = tp_live
    krp = {"id": "KRP", "airport": "AER", "tz": "Europe/Moscow"}
    assert flights.segments(data_dir, MOW, krp, DAY, pax=1.0, fallback_min=138)
    assert calls == [("MOW", "AER", DAY)]


def test_no_token_no_requests(store, monkeypatch):
    monkeypatch.delenv("AVIASALES_TOKEN", raising=False)
    monkeypatch.setattr(flights, "fetch_day", lambda *a: pytest.fail("без токена в сеть не ходим"))
    assert flights.segments(store[0], MOW, AER, DAY, pax=1.0, fallback_min=138) == []


def test_failed_request_is_retried(tp_live, monkeypatch):
    data_dir, calls = tp_live
    monkeypatch.setattr(flights, "fetch_day", lambda *a: calls.append(a) or None)
    flights.segments(data_dir, MOW, AER, DAY, pax=1.0, fallback_min=138)
    flights.segments(data_dir, MOW, AER, DAY, pax=1.0, fallback_min=138)
    assert len(calls) == 2
