"""Отели из OpenStreetMap: что берём как есть, что достраиваем демо и как устроен Большой Сочи."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from travel_mcp import catalog, providers  # noqa: E402

JULY = "2026-07-11"


@pytest.fixture(autouse=True)
def osm(monkeypatch):
    monkeypatch.setenv("HOTELS_SOURCE", "osm")


def test_sochi_hotels_are_real_and_prices_are_marked_demo():
    hotels = catalog.search_hotels("AER", JULY, 7, 2)
    assert len(hotels) > 150
    for h in hotels:
        assert h["source"] == "osm" and h["osm_url"].startswith("https://www.openstreetmap.org/")
        assert {"price", "availability"} <= set(h["demo_fields"])
        assert h["rating"] is None, "оценок гостей в открытых данных нет — не выдумываем"
    assert {h["district"] for h in hotels} == {"Лазаревское", "Дагомыс", "Центр Сочи", "Хоста и Мацеста", "Адлер",
                                               "Сириус (Имеретинка)"}
    assert sum(h["to_beach_m"] is not None and h["to_beach_m"] < 500 for h in hotels) > 50, "у моря много отелей"


def test_mountain_hotels_know_distance_to_lifts():
    hotels = catalog.search_hotels("KRP", "2027-02-06", 7, 2)
    assert all(h["to_beach_m"] is None for h in hotels)
    lifts = [h["to_lift_m"] for h in hotels if h["to_lift_m"] is not None]
    assert len(lifts) > 50 and min(lifts) < 300


def test_demo_prices_follow_season_and_kind():
    def median_night(day):
        prices = sorted(min(r["total_rub"] for r in h["rates"]) / 7 for h in catalog.search_hotels("AER", day, 7, 2))
        return prices[len(prices) // 2]
    assert median_night(JULY) > median_night("2026-11-14") * 1.2, "летом у моря дороже"
    hotels = catalog.search_hotels("AER", JULY, 7, 2)
    guest = [min(r["total_rub"] for r in h["rates"]) for h in hotels if h["kind"] == "guest_house"]
    resort = [min(r["total_rub"] for r in h["rates"]) for h in hotels if h["kind"] in ("hotel", "resort") and h["stars"] >= 4]
    assert sorted(guest)[len(guest) // 2] < sorted(resort)[len(resort) // 2]
    assert all(r["meal"] == "RO" for h in hotels if h["kind"] == "guest_house" for r in h["rates"])


def test_osm_search_is_deterministic_and_filters_family():
    args = ("AER", JULY, 7, 2, [5, 9])
    assert catalog.search_hotels(*args) == catalog.search_hotels(*args)
    assert not any(h["adults_only"] for h in catalog.search_hotels(*args))


def test_partner_slot_falls_back_without_access(monkeypatch):
    monkeypatch.setenv("HOTELS_SOURCE", "partner")
    assert catalog.search_hotels("AER", JULY, 7, 2)[0]["source"] == "osm", "без партнёрского доступа — OSM"
    with pytest.raises(NotImplementedError):
        providers.PartnerApiProvider().search({}, JULY, 7, 2, [], {})


def test_synthetic_switch(monkeypatch):
    monkeypatch.setenv("HOTELS_SOURCE", "synthetic")
    assert all(h["source"] == "synthetic" for h in catalog.search_hotels("AER", JULY, 7, 2))
