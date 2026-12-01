from datetime import datetime,timedelta,timezone
from sqlalchemy import select,func
from travel_mcp import offer_store as offers, aviasales_live
from travel_mcp import models


def test_empty_calendar_and_failed_request_are_different(tmp_path,monkeypatch):
    monkeypatch.setattr(aviasales_live,'enabled',lambda:True)
    monkeypatch.setenv('FLIGHTS_LIVE','on')
    calls=[]
    def fetch(*args):
        calls.append(1)
        return None if len(calls)==1 else {'2027-07-10':5000}
    monkeypatch.setattr(aviasales_live,'fetch_month',fetch)
    assert aviasales_live.month(tmp_path,'MOW','AER','2027-07')=={}
    assert aviasales_live.month(tmp_path,'MOW','AER','2027-07')=={'2027-07-10':5000}
    assert len(calls)==2
    store=offers.connect()
    with store.transaction() as connection:
        assert set(connection.execute(select(models.source_fetch.c.status)).scalars())=={'error','ok'}


def test_cache_ttl_and_network_failure_preserve_old_offers():
    store=offers.connect()
    payload=[{'hotel_id':'hotel','name':'Отель','rates':[{'total_rub':5000}]}]
    offers.save_offers(store,'AER|dates',payload,datetime.now(timezone.utc)-timedelta(hours=7))
    assert offers.load_offers(store,'AER|dates',6) is None
    offers.log_error(store,'ostrovok','hotel','AER|dates')
    with store.transaction() as connection:
        assert connection.execute(select(func.count()).select_from(models.offer)).scalar_one()==1
        assert list(connection.execute(select(models.offer.c.payload)).scalars())==payload


def test_older_and_repeated_hotel_snapshot_cannot_replace_fresh_cache():
    store = offers.connect()
    fetched = datetime.now(timezone.utc)
    fresh = [{'hotel_id':'fresh','rates':[{'total_rub':7000}]}]
    old = [{'hotel_id':'old','rates':[{'total_rub':5000}]}]
    offers.save_offers(store,'AER|repeat',fresh,fetched)
    offers.save_offers(store,'AER|repeat',old,fetched-timedelta(hours=7))
    offers.save_offers(store,'AER|repeat',fresh,fetched)
    assert offers.load_offers(store,'AER|repeat',6)[0] == fresh


def test_older_and_repeated_calendar_snapshot_cannot_replace_fresh_cache():
    store = offers.connect()
    fetched = datetime.now(timezone.utc)
    offers.save_calendar(store,'MOW','AER','2027-07',{'2027-07-10':7000},fetched)
    offers.save_calendar(store,'MOW','AER','2027-07',{'2027-07-10':5000},fetched-timedelta(days=2))
    offers.save_calendar(store,'MOW','AER','2027-07',{'2027-07-10':7000},fetched)
    assert offers.load_calendar(store,'MOW','AER','2027-07',24) == {'2027-07-10':7000}
