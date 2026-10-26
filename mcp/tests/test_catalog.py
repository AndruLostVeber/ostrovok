import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from travel_mcp import catalog  # noqa: E402


def test_beach_in_november_needs_warm_sea_and_air():
    found = catalog.search_destinations(11, "MOW", "beach")
    ids = {d["destination_id"] for d in found["items"]}
    rejected = {r["destination_id"]: r["reason"] for r in found["rejected"]}
    assert "HRG" in ids
    assert "AER" in rejected and "вода" in rejected["AER"]
    for d in found["items"]:
        assert d["climate"]["sea_c"] >= 24 and d["climate"]["air_max_c"] >= 25


def test_every_origin_flies_and_neighbours_are_skipped():
    for origin_id in catalog.origins():
        found = catalog.search_destinations(2, origin_id, "mountains", limit=40)
        assert found["items"], origin_id  # часовой пояс и координаты города вылета в порядке
    from_sochi = {d["destination_id"] for d in catalog.search_destinations(2, "AER", "mountains", limit=40)["items"]}
    assert "KRP" not in from_sochi and "KRP" in {
        d["destination_id"] for d in catalog.search_destinations(2, "KUF", "mountains", limit=40)["items"]}


def test_hotel_only_search_has_no_road():
    found = catalog.search_destinations(7, None, "beach", nights=7, limit=40)
    sochi = next(d for d in found["items"] if d["destination_id"] == "AER")
    assert sochi["travel"] is None and "sochi" in sochi["aliases"]
    stay = min(r["total_rub"] for h in catalog.search_hotels("AER", catalog._default_day(7).isoformat(), 7, 2)
               for r in h["rates"])
    assert sochi["est_total_rub"] == stay  # «от» — только проживание


def test_thresholds_are_adjustable():
    strict = catalog.search_destinations(11, "MOW", "beach", limit=40)
    loose = catalog.search_destinations(11, "MOW", "beach", min_sea_c=22, min_air_c=20, limit=40)
    assert len(loose["items"]) > len(strict["items"])


def test_search_is_deterministic():
    args = ("MOW", "HRG", "2026-11-14", 7, 2, 1)
    assert catalog.search_transport(*args) == catalog.search_transport(*args)
    hotels = ("HRG", "2026-11-14", 7, 2, [5])
    assert catalog.search_hotels(*hotels) == catalog.search_hotels(*hotels)


def test_times_have_timezones_and_return_after_nights():
    t = catalog.search_transport("MOW", "HRG", "2026-11-14", 7, 2)
    for seg in t["outbound"] + t["return"]:
        assert datetime.fromisoformat(seg["depart_at"]).tzinfo is not None
        assert datetime.fromisoformat(seg["arrive_at"]) > datetime.fromisoformat(seg["depart_at"])
    back_day = datetime.fromisoformat(t["return"][0]["depart_at"]).date()
    assert back_day == date(2026, 11, 14) + timedelta(days=7)


def test_family_filters():
    with_kids = catalog.search_hotels("HRG", "2026-11-14", 7, 2, [5])
    assert not any(h["adults_only"] for h in with_kids)
    with_pet = catalog.search_hotels("HRG", "2026-11-14", 7, 2, pets=True)
    assert all(h["pets_allowed"] for h in with_pet)
    family = catalog.search_hotels("HRG", "2026-11-14", 7, 2, [5, 9])
    assert all(r["room"] == "Семейный номер" for h in family for r in h["rates"])


def test_conflicts_exist_for_the_agent():
    t = catalog.search_transport("MOW", "HRG", "2026-11-14", 7, 2)
    assert any(datetime.fromisoformat(s["arrive_at"]).hour < 8 for s in t["outbound"]), "нужен ранний прилёт"
    assert any(not s["baggage"] for s in t["outbound"]), "нужен тариф без багажа"
    hotels = catalog.search_hotels("HRG", "2026-11-14", 7, 2)
    assert any(r["cancellation"] == "non_refundable" for h in hotels for r in h["rates"])
    layovers = catalog.search_transport("MOW", "TFS", "2026-11-14", 7, 2)["outbound"]
    assert max(s["layover_min"] for s in layovers) > min(s["layover_min"] for s in layovers)


def test_availability_depends_on_dates():
    days = [f"2026-11-{d:02d}" for d in range(1, 15)]
    sizes = {len(catalog.search_hotels("HRG", d, 7, 2)) for d in days}
    assert len(sizes) > 1


def test_catalog_size_and_sea_data():
    dests = catalog.destinations()
    assert 25 <= len(dests) <= 30
    for d in dests.values():
        for m in range(1, 13):
            sea = catalog.get_climate(d["id"], m)["sea_c"]
            assert (sea is not None) == ("beach" in d["tags"]), f"{d['id']}: вода есть ровно у пляжных"


def test_price_estimate_is_real_minimum():
    found = catalog.search_destinations(11, "MOW", "beach", nights=7, adults=2, date_out="2026-11-14")
    hrg = next(d for d in found["items"] if d["destination_id"] == "HRG")
    t = catalog.search_transport("MOW", "HRG", "2026-11-14", 7, 2)
    hotels = catalog.search_hotels("HRG", "2026-11-14", 7, 2)
    cheapest_hotel = min(r["total_rub"] for h in hotels for r in h["rates"])
    cheapest_way = min(s["price_rub"] for s in t["outbound"]) + min(s["price_rub"] for s in t["return"])
    assert hrg["est_total_rub"] >= cheapest_hotel + cheapest_way  # плюс трансферы
    assert hrg["est_total_rub"] <= cheapest_hotel + cheapest_way + 10000


def test_price_estimate_follows_dates():
    a = catalog.search_destinations(11, "MOW", "beach", date_out="2026-11-07")["items"]
    b = catalog.search_destinations(11, "MOW", "beach", date_out="2026-11-21")["items"]
    assert {d["destination_id"]: d["est_total_rub"] for d in a} != {d["destination_id"]: d["est_total_rub"] for d in b}


def test_train_only_where_it_runs():
    sochi = catalog.search_transport("MOW", "AER", "2026-11-14", 7, 2)["outbound"]
    egypt = catalog.search_transport("MOW", "HRG", "2026-11-14", 7, 2)["outbound"]
    assert any(s["kind"] == "train" for s in sochi)
    assert not any(s["kind"] == "train" for s in egypt)
