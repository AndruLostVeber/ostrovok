"""Приёмка PA1–PA4: настоящий PostgreSQL, внешняя сеть заменена на HTTP fixture."""
import asyncio
import json
import time
import urllib.error
from datetime import datetime,timedelta,timezone
from io import BytesIO
import pytest
from sqlalchemy import select,func
from sqlalchemy.exc import DataError
from common.generated import parsing_pb2 as pb, parsing_pb2_grpc as rpc
from common.grpc import channel,SCHEMA_VERSION
from common.testing.stubs import running_service
from travel_mcp import offer_store as store,models,network,sources,providers,catalog,flights
from travel_mcp.grpc_server import Service

DAY='2027-07-10'


@pytest.fixture(autouse=True)
def offline_dns(monkeypatch):
    # example.test не резолвится; сеть здесь подменена целиком, DNS проверяется в test_network.py
    monkeypatch.setattr(network,'_resolve',lambda request,timeout:None)


def hotel(name='Городской отель'):
    return {'hotel_id':'city_hotel','name':name,'rates':[{'rate_id':'rate_city','total_rub':5400}],
        'adults_only':False,'pets_allowed':True,'source':'synthetic',
        'booking_url':'https://ostrovok.ru/hotel/russia/sochi/'}


class Response(BytesIO):
    headers={}
    status=200
    def __enter__(self): return self
    def __exit__(self,*args): self.close()


def grpc_hotels():
    with running_service(rpc.add_ParsingServicer_to_server,Service()) as target:
        async def search():
            async with channel(target) as connection:
                return await rpc.ParsingStub(connection).SearchHotels(pb.Query(
                    schema_version=SCHEMA_VERSION,params_json=json.dumps(dict(
                        destination_id='AER',check_in=DAY,nights=7,adults=2))),timeout=5)
        return asyncio.run(search())


def test_http_retry_persists_once_then_reads_db(monkeypatch):
    monkeypatch.setenv('HOTELS_SOURCE','synthetic')
    monkeypatch.setenv('RETRY_BASE_DELAY','0')
    calls=[]
    def http(*args,**kwargs):
        calls.append(kwargs['timeout'])
        if len(calls)<3:
            raise urllib.error.HTTPError('https://example.test',503,'unavailable',{},None)
        return Response(json.dumps([hotel('<b>Городской отель</b>')]).encode())
    monkeypatch.setattr(network.urllib.request,'urlopen',http)
    def fetch(*args):
        raw,_=network.read('https://example.test',timeout=2,attempts=3,budget=7.5)
        return json.loads(raw)
    monkeypatch.setattr(providers.SyntheticProvider,'_fetch',fetch)
    first=grpc_hotels()
    second=grpc_hotels()
    assert len(calls)==3
    assert first.data_json==second.data_json
    assert json.loads(first.data_json)[0]['name']=='Городской отель'
    assert json.loads(first.data_json)[0]['text_flagged'] is True
    with store.connect().transaction() as connection:
        fetches=list(connection.execute(select(models.source_fetch)).mappings())
        offers=list(connection.execute(select(models.offer.c.payload)).scalars())
    assert len(fetches)==1 and fetches[0]['status']=='ok' and fetches[0]['attempts']==3
    assert fetches[0]['http_code']==200
    assert offers==json.loads(first.data_json)
    assert first.sources_used[0].fetched_at==fetches[0]['fetched_at'].isoformat()
    assert first.sources_used[0].live is False and first.sources_used[0].stale is False


def test_permanent_400_and_expired_turn_are_not_retried(monkeypatch):
    monkeypatch.setenv('RETRY_BASE_DELAY','0')
    calls=[]
    def bad(*args,**kwargs):
        calls.append(1)
        raise urllib.error.HTTPError('https://example.test',400,'bad query',{},None)
    monkeypatch.setattr(network.urllib.request,'urlopen',bad)
    with pytest.raises(urllib.error.HTTPError):
        network.read('https://example.test',timeout=2,attempts=3,budget=7.5)
    assert len(calls)==1
    with network.request_scope(time.monotonic()-1),pytest.raises(TimeoutError):
        network.read('https://example.test',timeout=2,attempts=3,budget=7.5)
    assert len(calls)==1


def test_remaining_turn_budget_shortens_request_timeout(monkeypatch):
    timeouts=[]
    monkeypatch.setattr(network.urllib.request,'urlopen',lambda *a,**kw:timeouts.append(kw['timeout']) or Response(b'{}'))
    with network.request_scope(time.monotonic()+.15):
        network.read('https://example.test',timeout=4,attempts=3,budget=13.5)
    assert 0<timeouts[0]<=.15


def test_failed_source_returns_old_database_payload_with_real_timestamp(monkeypatch):
    monkeypatch.setenv('HOTELS_SOURCE','synthetic')
    params=dict(destination_id='AER',check_in=DAY,nights=7,adults=2,children_ages=[])
    key=store.key_for('synthetic','hotel',params)
    old=datetime.now(timezone.utc)-timedelta(hours=7)
    store.save(store.connect(),'synthetic','hotel',key,[hotel()],params,fetched_at=old)
    def offline(*args): raise OSError('offline')
    monkeypatch.setattr(providers.SyntheticProvider,'_fetch',offline)
    result=grpc_hotels()
    assert json.loads(result.data_json)==[hotel()]
    assert result.sources_used[0].stale is True
    assert datetime.fromisoformat(result.sources_used[0].fetched_at)==old
    with store.connect().transaction() as connection:
        assert set(connection.execute(select(models.source_fetch.c.status)).scalars())=={'ok','error'}


def test_fetch_and_offer_are_rolled_back_together():
    db=store.connect()
    with pytest.raises(DataError):
        store.save(db,'synthetic','flight','invalid-price',[{'price_rub':'not-an-integer'}])
    with db.transaction() as connection:
        assert connection.execute(select(func.count()).select_from(models.source_fetch)).scalar_one()==0
        assert connection.execute(select(func.count()).select_from(models.offer)).scalar_one()==0


def test_provider_search_exposes_key_not_parser_payload(monkeypatch):
    monkeypatch.setenv('HOTELS_SOURCE','synthetic')
    provider=providers.SyntheticProvider()
    key=provider.search(catalog.destinations()['AER'],DAY,7,2,[],{})
    assert isinstance(key,str)
    assert store.read('hotel',key)


def test_structural_ids_dates_prices_and_osm_links_survive_sanitizing():
    identity='123456789012345678901234567890'
    payload={'hotel_id':identity,'price_rub':123456,'depart_at':'2027-07-10T10:00:00+03:00',
        'osm_url':'https://www.openstreetmap.org/node/12345678901','name':'**Городской** отель'}
    cleaned=store.sanitized_payload(payload)
    assert cleaned['hotel_id']==identity and cleaned['price_rub']==123456
    assert cleaned['depart_at']==payload['depart_at'] and cleaned['osm_url']==payload['osm_url']
    assert cleaned['name']=='Городской отель' and cleaned['text_flagged']


def test_seven_day_ranking_and_last_fallback(monkeypatch):
    monkeypatch.setenv('SOURCES_TOP_N','2')
    definitions=(sources.Source('first','hotel'),sources.Source('second','hotel'),
        sources.Source('synthetic','hotel',fallback_of='*'))
    monkeypatch.setattr(sources,'REGISTRY',definitions)
    db=store.connect()
    old=datetime.now(timezone.utc)-timedelta(days=2)
    with db.transaction() as connection:
        store.record_fetch(connection,'first','hotel','ok',{},'ok',fetched_at=old)
        for index in range(5):
            store.record_fetch(connection,'second','hotel',str(index),{},'error',fetched_at=old)
    plan=sources.plan_sources('hotel',{},store=db)
    assert [s.id for s in plan]==['first','second','synthetic']
    scores=store.scores(db)
    assert scores[('first','hotel')]['score']>scores[('second','hotel')]['score']
    assert sources.source_stats()['window_days']==7
    assert scores[('first','hotel')]['price_accuracy_measured'] is False


def test_breaker_excludes_one_hour_then_allows_probe(monkeypatch):
    monkeypatch.setattr(sources,'REGISTRY',(sources.Source('primary','hotel'),
        sources.Source('synthetic','hotel',fallback_of='*')))
    db=store.connect()
    now=datetime.now(timezone.utc)
    with db.transaction() as connection:
        for index in range(4):
            store.record_fetch(connection,'primary','hotel',str(index),{},'error',fetched_at=now)
    assert [s.id for s in sources.plan_sources('hotel',{},store=db)]==['synthetic']
    monkeypatch.setattr(store,'stamp',lambda value=None:datetime.fromisoformat(value) if isinstance(value,str) else value or now+timedelta(hours=2))
    assert [s.id for s in sources.plan_sources('hotel',{},store=db)]==['primary','synthetic']


def test_old_statistics_do_not_lower_new_source_score():
    db=store.connect()
    with db.transaction() as connection:
        store.record_fetch(connection,'osm','hotel','old',{},'error',
            fetched_at=datetime.now(timezone.utc)-timedelta(days=8))
    assert ('osm','hotel') not in store.scores(db)
    osm=next(s for s in sources.source_stats()['sources'] if s['name']=='osm')
    assert osm['score']==.5 and osm['samples']==0


def test_successful_first_provider_does_not_call_osm(monkeypatch):
    # Авторизованный первичный hotel API отсутствует в production; изолированный разрешённый fixture.
    monkeypatch.setattr(sources,'plan_sources',lambda *a,**kw:[sources.Source('synthetic','hotel'),sources.Source('osm','hotel')])
    monkeypatch.setattr(providers.OsmDemoProvider,'search',lambda *a,**kw:pytest.fail('второй источник не нужен'))
    assert catalog.search_hotels('AER',DAY,7,2)


def test_undocumented_sources_are_absent_and_planned_ones_stay_off():
    ids={s.id for s in sources.registry()}
    assert not ids & {'ostrovok','aviasales_calendar','yandex_travel','sutochno','tripster','sputnik8'}
    disabled=[s for s in sources.registry() if s.id in {'rzd','tutu','kiwitaxi','partner'}]
    assert all(s.live is False and not s.covers(catalog.destinations()['AER']) for s in disabled)


def test_moscow_kazan_returns_train_and_flight_with_honest_source(monkeypatch):
    monkeypatch.setenv('FLIGHTS_SOURCE','synthetic')
    result=catalog.search_transport('MOW','KZN',DAY,7,2)
    assert {'flight','train'}=={s['kind'] for s in result['outbound']}
    train=next(s for s in result['outbound'] if s['kind']=='train')
    assert train['price_rub']>0 and train['duration_min']==720 and train['source']=='synthetic'
    assert 'price' in train['demo_fields']
    assert train['booking_url'].startswith('https://ticket.rzd.ru/')
    assert '10.07.2027' in train['booking_url'] and 'code0=2000000' in train['booking_url'] and 'code1=2060500' in train['booking_url']


def test_short_train_has_affordable_pair_that_preserves_hotel_nights(monkeypatch):
    from datetime import date
    from statistics import median
    monkeypatch.setenv('FLIGHTS_SOURCE','synthetic')
    result=catalog.search_transport('MOW','KZN',DAY,7,2)
    outbound=[s for s in result['outbound'] if s['kind']=='train']
    back=[s for s in result['return'] if s['kind']=='train']
    flights_out=[s['price_rub'] for s in result['outbound'] if s['kind']=='flight']
    flights_back=[s['price_rub'] for s in result['return'] if s['kind']=='flight']
    feasible_pairs=[(out,ret) for out in outbound for ret in back
        if catalog._arrives_in_time(out,date.fromisoformat(DAY))
        and datetime.fromisoformat(ret['depart_at']).hour>=12
        and datetime.fromisoformat(ret['depart_at']).date()==date.fromisoformat(DAY)+timedelta(days=7)]
    assert any(out['price_rub']+ret['price_rub']<median(flights_out)+median(flights_back) for out,ret in feasible_pairs)
    assert len({s['id'] for s in outbound})==len(outbound)==2


def test_visa_seed_accepts_schengen_with_country_conditions():
    assert catalog.get_visa_rule('ES')['accepts']==['schengen']
    cy=catalog.get_visa_rule('CY')
    assert cy['accepts']==['schengen'] and 'два или несколько' in cy['note']


@pytest.mark.parametrize('wire',['json','proto'])
def test_held_visa_reaches_real_rpc_and_changes_filter(monkeypatch,wire):
    """Оба поля контракта работают; кэш различает наличие визы."""
    monkeypatch.setenv('FLIGHTS_SOURCE','synthetic')
    monkeypatch.setenv('HOTELS_SOURCE','synthetic')
    subset={k:v for k,v in catalog.destinations().items() if v['country_code'] in {'ES','CY'}}
    assert subset
    monkeypatch.setattr(catalog,'destinations',lambda:subset)
    monkeypatch.setattr(catalog,'min_trip_price',lambda *a,**kw:10000)
    with running_service(rpc.add_ParsingServicer_to_server,Service()) as target:
        async def run():
            async with channel(target) as connection:
                stub=rpc.ParsingStub(connection)
                params=dict(month=7,origin_id=None,visa_free_only=True,date_out=DAY)
                without=await stub.SearchDestinations(pb.Query(schema_version=SCHEMA_VERSION,
                    params_json=json.dumps(params)),timeout=5)
                held=await stub.SearchDestinations(pb.Query(schema_version=SCHEMA_VERSION,
                    params_json=json.dumps({**params,**({'visas':['schengen']} if wire=='json' else {})}),
                    visas=['schengen'] if wire=='proto' else []),timeout=5)
                return json.loads(without.data_json),json.loads(held.data_json)
        without,held=asyncio.run(run())
    assert not without['items'] and len(without['rejected'])==len(subset)
    assert len(held['items'])==len(subset) and not held['rejected']
    assert {row['visa']['regime'] for row in held['items']}=={'held'}
    assert all('действующая' in row['visa']['note'] for row in held['items'])
    assert all(catalog.get_visa_rule(v['country_code'])['regime']=='visa' for v in subset.values())


@pytest.mark.parametrize('excluded_by',['breaker','planner'])
def test_destinations_rpc_does_not_prefetch_excluded_source(monkeypatch,excluded_by):
    """SearchDestinations прежде запускал 54 refresh в обход рейтинга/предохранителя."""
    monkeypatch.setenv('FLIGHTS_SOURCE','auto')
    monkeypatch.setenv('TRAVELPAYOUTS_LIVE','on')
    monkeypatch.setenv('AVIASALES_TOKEN','fixture')
    monkeypatch.setenv('HOTELS_SOURCE','synthetic')
    calls=[]
    monkeypatch.setattr(flights,'refresh',lambda *a:calls.append(a))
    monkeypatch.setattr(catalog,'min_trip_price',lambda *a,**kw:10000)
    db=store.connect()
    if excluded_by=='breaker':
        with db.transaction() as connection:
            for index in range(4):
                store.record_fetch(connection,'travelpayouts','flight',f'prefetch-error-{index}',{},'error')
        assert store.scores(db)[('travelpayouts','flight')]['circuit_open']
        assert [s.id for s in sources.plan_sources('flight',catalog.destinations()['AER'],catalog.origins()['MOW'])]==['synthetic']
    else:
        monkeypatch.setattr(sources,'plan_sources',lambda *a,**kw:[sources.Source('synthetic','flight',fallback_of='*')])
    with running_service(rpc.add_ParsingServicer_to_server,Service()) as target:
        async def search():
            async with channel(target) as connection:
                return await rpc.ParsingStub(connection).SearchDestinations(pb.Query(schema_version=SCHEMA_VERSION,
                    params_json=json.dumps({'month':7,'origin_id':'MOW','date_out':DAY})),timeout=5)
        result=asyncio.run(search())
    assert json.loads(result.data_json)['items']
    assert calls==[]


def test_refresh_rechecks_live_breaker_then_resumes_after_cooldown(monkeypatch,tmp_path):
    from datetime import date
    monkeypatch.setenv('FLIGHTS_SOURCE','auto')
    monkeypatch.setenv('TRAVELPAYOUTS_LIVE','on')
    monkeypatch.setenv('AVIASALES_TOKEN','fixture')
    calls=[]
    monkeypatch.setattr(flights,'fetch_day',lambda *a:calls.append(a) or [])
    db=store.connect()
    now=datetime.now(timezone.utc)
    with store.source_scope():
        # Рейтинг хода вычислен до того, как другой worker записал отказы.
        assert not store.scores(db).get(('travelpayouts','flight'),{}).get('circuit_open',False)
        with db.transaction() as connection:
            for index in range(4):
                store.record_fetch(connection,'travelpayouts','flight',f'worker-error-{index}',{},'error',fetched_at=now)
        assert store.circuit_open('travelpayouts','flight',db)
        flights.prefetch(tmp_path,[('MOW','AER',date.fromisoformat(DAY))])
        flights.refresh(tmp_path,'MOW','AER',date.fromisoformat(DAY))
        assert calls==[]
        probe_time=[now+timedelta(minutes=59)]
        monkeypatch.setattr(store,'stamp',lambda value=None:datetime.fromisoformat(value) if isinstance(value,str) else value or probe_time[0])
        assert store.circuit_open('travelpayouts','flight',db)
        flights.refresh(tmp_path,'MOW','AER',date.fromisoformat(DAY))
        assert calls==[]
        probe_time[0]=now+timedelta(hours=1,seconds=1)
        assert not store.circuit_open('travelpayouts','flight',db)
        flights.refresh(tmp_path,'MOW','AER',date.fromisoformat(DAY))
        assert calls==[('MOW','AER',date.fromisoformat(DAY))]


def test_transport_failure_never_counts_as_successful_empty_snapshot(monkeypatch):
    monkeypatch.setenv('FLIGHTS_SOURCE','auto')
    monkeypatch.setenv('TRAVELPAYOUTS_LIVE','on')
    monkeypatch.setenv('AVIASALES_TOKEN','fixture')
    calls=[]
    monkeypatch.setattr(flights,'fetch_day',lambda *a:calls.append(a) or None)
    result=catalog.search_transport('MOW','KZN',DAY,7,2)
    assert result['outbound'] and result['return']
    with store.connect().transaction() as connection:
        statuses=list(connection.execute(select(models.source_fetch.c.status).where(
            models.source_fetch.c.source=='travelpayouts')).scalars())
    assert statuses and set(statuses)=={'error'}
    assert len(calls)==1, 'после отказа первого плеча breaker исключает второе'
