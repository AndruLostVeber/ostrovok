import json
from datetime import datetime,timedelta,timezone,date
from sqlalchemy import text
from scripts import migrate_sqlite_to_pg as migration
from app.store import Store,empty_state
from travel_mcp import offer_store as offers


def test_legacy_app_import_preserves_state_cart_messages_and_order(tmp_path,database_connections):
    path=tmp_path/'legacy-app.db'
    created=datetime.now(timezone.utc).isoformat()
    state=empty_state()
    cart={'session_id':'legacy','bundle':{'bundle_id':'b','total_rub':1234,'checks':[]},'total_rub':1234,'checks':[],'ready':True}
    order={'order_id':'old_order','session_id':'legacy','created_at':created,'contact_name':'Иван','requests':[]}
    with migration.sqlite3.connect(path) as old:
        old.executescript('''CREATE TABLE sessions(id text,state text,cart text,created_at text,updated_at text);
        CREATE TABLE messages(seq integer,id text,session_id text,role text,text text,blocks text,trace text,created_at text);
        CREATE TABLE orders(id text,session_id text,data text,created_at text);''')
        old.execute('INSERT INTO sessions VALUES(?,?,?,?,?)',('legacy',json.dumps(state),json.dumps(cart),created,created))
        old.execute('INSERT INTO messages VALUES(?,?,?,?,?,?,?,?)',(12,'legacy_message','legacy','user','В Сочи — вдвоём','[]','[{"node":"parse"}]',created))
        old.execute('INSERT INTO orders VALUES(?,?,?,?)',('old_order','legacy',json.dumps(order),created))
    first=migration.migrate_app(path,database_connections['gateway'])
    assert first=={'sessions':1,'messages':1,'orders':1}
    migration.migrate_app(path,database_connections['gateway'])
    store=Store()
    restored=store.get_session('legacy')
    assert restored['state']==state and restored['cart']==cart
    assert restored['messages'][0]['text']=='В Сочи — вдвоём'
    assert restored['messages'][0]['trace']==[{'node':'parse'}]
    assert len(restored['messages'])==1 and store.get_order('old_order')==order
    assert restored['user_id'].startswith('u_') and len(restored['user_id'])==34
    owner=restored['user_id']
    migration.migrate_app(path,database_connections['gateway'])
    assert store.get_session('legacy')['user_id']==owner
    previous = database_connections['gateway'].execute(text('select max(seq) from gateway.messages')).scalar_one()
    store.add_message(restored,'user','ещё сообщение')
    assert database_connections['gateway'].execute(text('select max(seq) from gateway.messages')).scalar_one()>previous


def test_legacy_flights_without_link_preserve_age_and_identity(tmp_path):
    path=tmp_path/'legacy-flights.db'
    now=datetime.now(timezone.utc)
    with migration.sqlite3.connect(path) as old:
        old.execute('''CREATE TABLE flight_prices(origin text,destination text,depart_date text,departure_at text,
            airline text,flight_number text,transfers integer,duration_min integer,price_rub integer,
            found_at text,fetched_at text,source text)''')
        for number,fetched in [('1',now),('2',now-timedelta(hours=7))]:
            old.execute('INSERT INTO flight_prices VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                ('MOW','AER','2027-07-10','2027-07-10T10:00:00+03:00','SU',number,0,120,5000,
                 now.isoformat(),fetched.isoformat(),'aviasales'))
    store=offers.connect()
    assert migration.migrate_flights(path,store)=={'flights':2}
    migration.migrate_flights(path,store)
    assert offers.stats(store)['rows']==2
    fresh=offers.segments(store,'MOW','AER',date(2027,7,10))
    assert len(fresh)==1 and fresh[0]['flight_number']=='1' and fresh[0]['link'] is None


def test_repeat_import_preserves_live_cart_and_accepts_colliding_legacy_sequence(tmp_path,database_connections):
    from app import models as m
    from sqlalchemy import select
    store = Store()
    existing = store.new_session()
    live = store.add_message(existing,'user','Новая поездка')
    sequence = database_connections['gateway'].execute(select(m.messages.c.seq).where(m.messages.c.id==live['id'])).scalar_one()
    path = tmp_path/'overlap.db'
    created = datetime.now(timezone.utc).isoformat()
    state = empty_state()
    cart = {'session_id':'legacy_overlap','bundle':{'bundle_id':'b','total_rub':1000,'checks':[]},'total_rub':1000,'checks':[],'ready':True}
    with migration.sqlite3.connect(path) as old:
        old.executescript('''CREATE TABLE sessions(id text,state text,cart text,created_at text,updated_at text);
        CREATE TABLE messages(seq integer,id text,session_id text,role text,text text,blocks text,trace text,created_at text);''')
        old.execute('INSERT INTO sessions VALUES(?,?,?,?,?)',('legacy_overlap',json.dumps(state),json.dumps(cart),created,created))
        old.execute('INSERT INTO messages VALUES(?,?,?,?,?,?,?,?)',(sequence,'old_overlap','legacy_overlap','user','Старая поездка','[]',None,created))
    migration.migrate_app(path,database_connections['gateway'])
    restored = store.get_session('legacy_overlap')
    assert restored['messages'][0]['id']=='old_overlap'
    restored['cart']['total_rub']=9999
    store.save_session(restored)
    migration.migrate_app(path,database_connections['gateway'])
    assert store.get_session('legacy_overlap')['cart']['total_rub']==9999
    assert len(store.get_session('legacy_overlap')['messages'])==1
    assert store.get_session(existing['id'])['messages'][0]['id']==live['id']
