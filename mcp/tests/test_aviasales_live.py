"""Календарь цен Aviasales: разбор ответа, кэш в БД и цены в рейсах каталога. Сеть подменена."""

from datetime import date

import pytest

from travel_mcp import aviasales_live, catalog, flight_store, flights

DAY = date(2027, 7, 10)
RIBBON = {"with_filters": False, "prices": [{"depart_date": "2027-07-10", "value": 5085.01, "no_directs": False},
                                            {"depart_date": "2027-07-17", "value": 6200, "no_directs": False},
                                            {"depart_date": "bad"}]}


@pytest.fixture
def live(tmp_path, monkeypatch):
    """Включённый календарь с подменённой сетью: считаем, сколько раз в неё сходили."""
    calls = []

    def fake_fetch(origin, destination, period):
        calls.append((origin, destination, period))
        return aviasales_live.parse(RIBBON) if (origin, destination) in {("MOW", "AER"), ("AER", "MOW")} else {}

    monkeypatch.setenv("FLIGHTS_LIVE", "on")
    monkeypatch.setenv("FLIGHTS_DB", str(tmp_path / "flights.db"))
    monkeypatch.setattr(catalog, "DATA_DIR", tmp_path)  # в БД нет рейсов Travelpayouts — работает календарь
    monkeypatch.setattr(aviasales_live, "fetch_month", fake_fetch)
    aviasales_live.reset_cache()
    flights.reset_cache()
    yield calls
    aviasales_live.reset_cache()
    flights.reset_cache()


def test_parse_rounds_and_skips_broken_rows():
    assert aviasales_live.parse(RIBBON) == {"2027-07-10": 5085, "2027-07-17": 6200}


def test_month_goes_to_network_once_and_survives_restart(live, tmp_path):
    assert aviasales_live.price(tmp_path, "MOW", "AER", DAY) == 5085
    assert aviasales_live.price(tmp_path, "MOW", "AER", date(2027, 7, 17)) == 6200
    assert len(live) == 1, "месяц забирается одним запросом"
    aviasales_live.reset_cache()  # перезапуск процесса: память пуста, БД осталась
    assert aviasales_live.price(tmp_path, "MOW", "AER", DAY) == 5085
    assert len(live) == 1, "после перезапуска — из БД, без сети"


def test_empty_answer_is_cached_too(live, tmp_path):
    assert aviasales_live.price(tmp_path, "MOW", "KRP", DAY) is None
    aviasales_live.reset_cache()
    assert aviasales_live.price(tmp_path, "MOW", "KRP", DAY) is None
    assert len(live) == 1


def test_network_failure_is_not_remembered_as_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("FLIGHTS_DB", str(tmp_path / "flights.db"))
    conn = flight_store.connect(tmp_path)
    assert flight_store.load_calendar(conn, "MOW", "AER", "2027-07", 24) is None  # не забирали — не «пусто»
    flight_store.save_calendar(conn, "MOW", "AER", "2027-07", {})
    assert flight_store.load_calendar(conn, "MOW", "AER", "2027-07", 24) == {}


def test_off_switch_never_calls_network(live, tmp_path, monkeypatch):
    monkeypatch.setenv("FLIGHTS_LIVE", "off")
    assert aviasales_live.price(tmp_path, "MOW", "AER", DAY) is None
    assert not live


def test_cheapest_flight_costs_exactly_the_aviasales_price(live):
    out = catalog.search_transport("MOW", "AER", DAY.isoformat(), 7, adults=2)["outbound"]
    planes = [s for s in out if s["kind"] == "flight"]
    assert all(s["source"] == "aviasales_calendar" for s in planes)
    cheapest = min(planes, key=lambda s: s["price_rub"])
    assert cheapest["price_rub"] == 5085 * 2  # цена за взрослого × двое
    assert cheapest["price_note"] == "минимальная цена Aviasales на эту дату"
    assert all(s["price_note"].startswith("оценка") for s in planes if s is not cheapest)
    assert "baggage" in cheapest["demo_fields"]


def test_every_flight_links_to_aviasales_search(live):
    back = catalog.search_transport("MOW", "AER", DAY.isoformat(), 7, adults=2)["return"]
    assert {s["booking_url"] for s in back if s["kind"] == "flight"} == {"https://www.aviasales.ru/search/AER1707MOW2"}
    assert all("booking_url" not in s for s in back if s["kind"] == "train")  # у поездов ссылки нет


def test_no_calendar_price_falls_back_to_generator(live):
    out = catalog.search_transport("MOW", "HRG", DAY.isoformat(), 7, adults=1)["outbound"]
    planes = [s for s in out if s["kind"] == "flight"]
    assert planes and all("source" not in s for s in planes)
    assert planes[0]["booking_url"] == "https://www.aviasales.ru/search/MOW1007HRG1"  # ссылка есть и у генератора


def test_place_without_airport_uses_its_airport(live):
    out = catalog.search_transport("MOW", "KRP", DAY.isoformat(), 7, adults=1)["outbound"]
    planes = [s for s in out if s["kind"] == "flight"]
    assert ("MOW", "AER", "2027-07") in live  # Поляна — через Сочи: и цена, и ссылка
    assert min(s["price_rub"] for s in planes) == 5085
    assert planes[0]["booking_url"] == "https://www.aviasales.ru/search/MOW1007AER1"


def test_destinations_screen_prefetches_months(live):
    catalog.search_destinations(7, "MOW", "any", limit=40, date_out=DAY.isoformat())
    asked = {(o, d) for o, d, _ in live}
    assert ("MOW", "AER") in asked and ("AER", "MOW") in asked
    assert len(live) == len(set(live)), "каждый месяц маршрута — один запрос"
