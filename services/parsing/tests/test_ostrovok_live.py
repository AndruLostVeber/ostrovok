"""Живая выдача Островка: разбор, кэш в БД, ссылки на номер и откат на OSM/генератор. Сеть подменена."""

import pytest

from travel_mcp import catalog, ostrovok_live

CHECK_IN = "2026-12-12"


def raw_hotel(ota_id, price, meal="nomeal", free_until="2026-12-12T12:00:00Z", filters=("has_kids",), stars=40):
    return {
        "ota_hotel_id": ota_id, "master_id": 7374217,
        "static_vm": {"name": f"Отель {ota_id}", "star_rating": stars, "rating": {"total": 8.6}, "kind": "Resort",
                      "address": "ул. Черноморская, 3", "latitude": 43.57, "longitude": 39.73,
                      "region_catalog_slug": "russia/sochi", "serp_filters": list(filters),
                      "nearest_beaches": [{"distance": 168}]},
        "rates": [{"meal": [meal], "room_name": "Двухместный Стандарт", "shash": "s-room",
                   "cancellation_info": {"free_cancellation_before": free_until},
                   "payment_options": {"payment_types": [{"show_amount": f"{price}.00"}]}}],
    }


RAW = [raw_hotel("zhemchuzhina", 39200), raw_hotel("cosmos", 26320, meal="breakfast", free_until=None,
                                                      filters=("has_pets",)),
       {"ota_hotel_id": "no_rates", "static_vm": {}, "rates": []}]


@pytest.fixture
def live(tmp_path, monkeypatch):
    calls = []

    def fake_fetch(region_id, check_in, nights, adults, children_ages):
        calls.append((region_id, check_in, nights, adults, tuple(children_ages)))
        return RAW if region_id == 5580 else None

    monkeypatch.setattr(ostrovok_live,'enabled',lambda:__import__('os').getenv('HOTELS_LIVE')=='on')
    from travel_mcp import sources
    original_covers = sources.Source.covers
    monkeypatch.setattr(sources.Source,'covers',lambda self,dest,origin=None:
        ostrovok_live.enabled() if self.id=='ostrovok' else original_covers(self,dest,origin))
    monkeypatch.setenv("HOTELS_LIVE", "on")
    monkeypatch.setenv("HOTELS_SOURCE", "osm")  # тесты агента ставят synthetic на весь прогон
    monkeypatch.setattr(ostrovok_live, "fetch", fake_fetch)
    monkeypatch.setattr(ostrovok_live, "find_region", lambda d: {"id": 5580, "slug": "russia/sochi"}
                        if d["id"] == "AER" else None)
    from datetime import datetime,timedelta,timezone
    from travel_mcp import offer_store
    store = offer_store.connect()
    offer_store.save(store,'ostrovok','hotel','test-permission-rating',[
        {'hotel_id':'prior','rates':[{'total_rub':5000}],
         'booking_url':'https://ostrovok.ru/hotel/russia/sochi/'}],{'check_in':CHECK_IN},
         fetched_at=datetime.now(timezone.utc)-timedelta(days=2))
    ostrovok_live.reset_cache()
    yield calls
    ostrovok_live.reset_cache()


def test_parse_keeps_real_price_meal_and_cancellation():
    dest = catalog.destinations()["AER"]
    hotels = ostrovok_live.parse(RAW, dest, CHECK_IN, 7, 2, [])
    assert [h["hotel_id"] for h in hotels] == ["ost_zhemchuzhina", "ost_cosmos"]  # без тарифов — пропущен
    first, second = hotels
    assert first["stars"] == 4 and first["rating"] == 8.6 and first["to_beach_m"] == 168
    assert first["kids_friendly"] and not first["pets_allowed"]
    assert first["rates"][0] | {} == {**first["rates"][0], "total_rub": 39200, "meal": "RO", "cancellation": "free"}
    assert first["rates"][0]["free_cancel_until"] == "2026-12-12T15:00:00+03:00"
    assert second["rates"][0]["meal"] == "BB" and second["rates"][0]["cancellation"] == "non_refundable"
    assert first["source"] == "ostrovok" and first["price_note"] == ostrovok_live.PRICE_NOTE


def test_booking_url_opens_the_room_on_dates_and_guests():
    url = ostrovok_live.hotel_url("russia/sochi", 7374217, "zhemchuzhina", CHECK_IN, 7, 2, [5, 7], "s-room")
    assert url == ("https://ostrovok.ru/hotel/russia/sochi/mid7374217/zhemchuzhina/"
                   "?dates=12.12.2026-19.12.2026&guests=2and5.7&room=s-room")


def test_search_hotels_takes_live_prices_and_caches_them(live, tmp_path):
    hotels = catalog.search_hotels("AER", CHECK_IN, 7, 2)
    assert {h["source"] for h in hotels} == {"ostrovok"}
    assert min(r["total_rub"] for h in hotels for r in h["rates"]) == 26320
    assert hotels[0]["booking_url"].startswith("https://ostrovok.ru/hotel/russia/sochi/mid7374217/")
    ostrovok_live.reset_cache()  # «перезапуск»: память пуста, БД осталась
    assert catalog.search_hotels("AER", CHECK_IN, 7, 2) == hotels
    assert len(live) == 1


def test_pets_filter_uses_real_flag(live):
    assert [h["hotel_id"] for h in catalog.search_hotels("AER", CHECK_IN, 7, 2, pets=True)] == ["ost_cosmos"]


def test_city_not_on_ostrovok_falls_back_to_next_provider(live):
    hotels = catalog.search_hotels("HRG", CHECK_IN, 7, 2)
    assert hotels and "ostrovok" not in {h["source"] for h in hotels}
    assert live == []  # региона нет — в выдачу не ходили


def test_off_switch_keeps_old_providers(live, monkeypatch):
    monkeypatch.setenv("HOTELS_LIVE", "off")
    assert "ostrovok" not in {h["source"] for h in catalog.search_hotels("AER", CHECK_IN, 7, 2)}
    assert live == []


def test_prefetch_runs_each_search_once(live):
    dest = catalog.destinations()["AER"]
    ostrovok_live.prefetch(catalog.DATA_DIR, [(dest, CHECK_IN, 7, 2, [])] * 3)
    ostrovok_live.prefetch(catalog.DATA_DIR, [(dest, CHECK_IN, 7, 2, [])])
    assert len(live) == 1


def test_unfinished_background_search_does_not_block_destinations(live, monkeypatch):
    """Экран направлений не ждёт Островок: недоехавший город считается по OSM/генератору."""
    import threading

    release = threading.Event()
    slow = ostrovok_live.fetch

    def blocked(*args):
        release.wait(5)
        return slow(*args)

    monkeypatch.setattr(ostrovok_live, "fetch", blocked)
    dest = catalog.destinations()["AER"]
    ostrovok_live.prefetch(catalog.DATA_DIR, [(dest, CHECK_IN, 7, 2, [])], budget_s=0.05)
    with ostrovok_live.without_waiting():
        assert "ostrovok" not in {h["source"] for h in catalog.search_hotels("AER", CHECK_IN, 7, 2)}
    release.set()
    assert {h["source"] for h in catalog.search_hotels("AER", CHECK_IN, 7, 2)} == {"ostrovok"}  # дождались фон
    assert len(live) == 1


def test_without_waiting_never_goes_to_network(live):
    with ostrovok_live.without_waiting():
        assert "ostrovok" not in {h["source"] for h in catalog.search_hotels("AER", CHECK_IN, 7, 2)}
    assert live == []
    catalog.search_hotels("AER", CHECK_IN, 7, 2)  # теперь в кэше — экран направлений его видит
    with ostrovok_live.without_waiting():
        assert {h["source"] for h in catalog.search_hotels("AER", CHECK_IN, 7, 2)} == {"ostrovok"}


def test_failed_search_is_retried_next_time(live, monkeypatch):
    monkeypatch.setattr(ostrovok_live, "fetch", lambda *a: live.append(a) or None)
    catalog.search_hotels("AER", CHECK_IN, 7, 2)
    catalog.search_hotels("AER", CHECK_IN, 7, 2)
    assert len(live) == 1  # breaker исключает источник после ошибки до конца cooldown


def test_destinations_screen_prefetches_shown_cities(live, monkeypatch):
    monkeypatch.setenv("FLIGHTS_LIVE", "off")
    found = catalog.search_destinations(12, "MOW", date_out=CHECK_IN, limit=5)
    import time
    for _ in range(50):  # фон дорабатывает
        if not ostrovok_live._pending:
            break
        time.sleep(0.02)
    shown = {i["destination_id"] for i in found["items"][:5]}
    assert ("AER" in shown) == any(c[0] == 5580 for c in live)
