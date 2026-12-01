"""Конкурентное обновление рейса на отдельных commit-соединениях."""
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta,timezone
import pytest
from sqlalchemy import create_engine,text,event,select
from sqlalchemy.engine import make_url
from common.db import migrate
from travel_mcp import offer_store as offers,models


def test_concurrent_refresh_preserves_link_and_duration(monkeypatch):
    name = 'parsing_race_'+uuid.uuid4().hex[:12]
    base = make_url(os.environ['PARSING_DATABASE_URL'])
    admin_url = base.set(username='odin',password='test-local',database='postgres')
    admin = create_engine(admin_url,isolation_level='AUTOCOMMIT')
    stores=[]
    with admin.connect() as c:
        c.execute(text('CREATE DATABASE '+name))
    try:
        setup = create_engine(admin_url.set(database=name))
        with setup.begin() as c:
            c.execute(text('CREATE SCHEMA parsing AUTHORIZATION parsing'))
        setup.dispose()
        url = base.set(database=name).render_as_string(hide_password=False)
        migrate('services/parsing','parsing',url)
        monkeypatch.setenv('PARSING_DATABASE_URL',url)
        monkeypatch.setattr(offers,'TEST_CONNECTION',None)
        first,second = offers.connect(),offers.connect();stores=[first,second]
        waiting,resume = threading.Event(),threading.Event()
        def pause(c,cursor,statement,params,context,executemany):
            if statement.startswith('INSERT INTO parsing.offer '):
                waiting.set()
                assert resume.wait(5)
        event.listen(first.engine,'before_cursor_execute',pause)
        now = datetime.now(timezone.utc)
        row = {'origin':'MOW','destination':'AER','depart_date':'2027-07-10','departure_at':'2027-07-10T10:00:00+03:00',
            'airline':'SU','flight_number':'123','transfers':0,'price_rub':5000,'fetched_at':now.isoformat(),'source':'aviasales'}
        with ThreadPoolExecutor() as pool:
            future = pool.submit(offers.upsert,first,[{**row,'fetched_at':(now+timedelta(seconds=1)).isoformat(),'link':None,'duration_min':None}])
            try:
                assert waiting.wait(5)
                offers.upsert(second,[{**row,'link':'/search/real','duration_min':120}])
            finally:
                resume.set()
            future.result(timeout=5)
        with first.transaction() as c:
            value = c.execute(select(models.offer.c.payload,models.offer.c.booking_url)).one()
        assert value.payload['link']=='https://www.aviasales.ru/search/real' and value.booking_url=='https://www.aviasales.ru/search/real'
        assert value.payload['duration_min']==120
    finally:
        for store in stores:store.close()
        with admin.connect() as c:c.execute(text('DROP DATABASE '+name+' WITH (FORCE)'))
        admin.dispose()
