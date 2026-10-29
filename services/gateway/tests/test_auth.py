"""Регистрация, вход с переносом анонимных поездок и выход на настоящем PostgreSQL."""
import asyncio
import uuid
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from common.generated import memory_pb2 as mp
from common.testing.stubs import MemoryStub,running_stub
from app import main,turns,outbox,models as m
from app.store import STORE
from app.identity import COOKIE,TOKEN_PREFIX


@pytest.fixture(autouse=True)
def disconnected(monkeypatch):
    monkeypatch.setenv('GUARDS_ADDR','127.0.0.1:1')
    monkeypatch.setenv('MEMORY_ADDR','127.0.0.1:1')
    monkeypatch.setattr(turns,'AGENT_MODE','mock')


@pytest.fixture
def memory(monkeypatch):
    stub = MemoryStub(Profile=mp.ProfileResponse(profile_json='{"origin_city":"Москва","adults":2}',schema_version='1'))
    with running_stub(stub) as target:
        monkeypatch.setenv('MEMORY_ADDR',target)
        yield stub


def email():
    return f'user-{uuid.uuid4().hex[:10]}@example.ru'


def create(client):
    r = client.post('/api/sessions',headers={'Idempotency-Key':uuid.uuid4().hex})
    assert r.status_code==201,r.text
    return r.json()['session_id']


def account(client):
    return STORE.user_by_token(client.cookies[COOKIE])


def registered(address=None,password='секретный-пароль'):
    client = TestClient(main.app)
    sid = create(client)
    r = client.post('/api/auth/register',json={'email':address or email(),'password':password})
    assert r.status_code==200,r.text
    return client,sid


def test_register_keeps_anonymous_trips_and_hides_account_id(memory):
    client = TestClient(main.app)
    sid = create(client)
    anonymous = client.cookies[COOKIE]
    r = client.post('/api/auth/register',json={'email':'  Traveller@Example.RU ','password':'секретный-пароль'})
    assert r.status_code==200,r.text
    assert r.json()=={'registered':True,'email':'traveller@example.ru','profile':{'origin_city':'Москва','adults':2}}
    token = client.cookies[COOKIE]
    assert token.startswith(TOKEN_PREFIX) and anonymous not in token
    # Регистрация не меняет user_id: память и поездки уже записаны под ним.
    assert account(client)==anonymous
    assert client.get(f'/api/sessions/{sid}').status_code==200
    assert client.get('/api/me').json()['email']=='traveller@example.ru'
    c = TestClient(main.app)
    c.cookies.set(COOKIE,anonymous)
    # Сырой id аккаунта больше не открывает его: нужна cookie-токен.
    r = c.get(f'/api/sessions/{sid}')
    assert r.status_code==404 and r.cookies[COOKIE]!=anonymous


def test_password_is_hashed_and_registration_validates(database_connections):
    address = email()
    client,_ = registered(address,'очень-длинный-пароль')
    row = database_connections['gateway'].execute(select(m.users.c.password_hash).where(m.users.c.email==address)).scalar_one()
    assert row.startswith('scrypt$') and 'очень-длинный-пароль' not in row
    assert client.post('/api/auth/register',json={'email':email(),'password':'другой-пароль'}).status_code==409
    other = TestClient(main.app)
    assert other.post('/api/auth/register',json={'email':address.upper(),'password':'другой-пароль'}).status_code==409
    assert other.post('/api/auth/register',json={'email':'без-собаки','password':'другой-пароль'}).status_code==422
    assert other.post('/api/auth/register',json={'email':email(),'password':'коротко'}).status_code==422
    assert other.get('/api/me').json()['registered'] is False


def test_login_moves_browser_trips_into_account(memory,database_connections):
    address = email()
    first,own = registered(address)
    owner = account(first)
    second = TestClient(main.app)
    anonymous_trip = create(second)
    anonymous = second.cookies[COOKIE]
    r = second.post('/api/auth/login',json={'email':address,'password':'секретный-пароль'})
    assert r.status_code==200,r.text
    assert r.json()['registered'] and r.json()['merged_sessions']==1
    assert [(q.from_user_id,q.to_user_id) for method,q in memory.requests if method=='Merge']==[(anonymous,owner)]
    assert account(second)==owner and not STORE.user_exists(anonymous)
    # Оба браузера видят обе поездки аккаунта.
    for client in (first,second):
        for sid in (own,anonymous_trip):
            assert client.get(f'/api/sessions/{sid}').status_code==200
    owners = database_connections['gateway'].execute(select(m.outbox.c.payload['user_id'].astext)
        .where(m.outbox.c.payload['session_id'].astext==anonymous_trip)).scalars().all()
    assert owners and set(owners)=={owner}


def test_login_without_memory_changes_nothing(database_connections):
    address = email()
    registered(address)
    client = TestClient(main.app)
    sid = create(client)
    anonymous = client.cookies[COOKIE]
    r = client.post('/api/auth/login',json={'email':address,'password':'секретный-пароль'})
    assert r.status_code==503
    assert client.cookies[COOKIE]==anonymous and STORE.get_session(sid)['user_id']==anonymous


def test_empty_browser_login_needs_no_memory_and_wrong_password_is_limited():
    address = email()
    registered(address)
    client = TestClient(main.app)
    client.get('/api/meta')
    anonymous = client.cookies[COOKIE]
    r = client.post('/api/auth/login',json={'email':address,'password':'секретный-пароль'})
    assert r.status_code==200,r.text
    assert r.json()['merged_sessions']==0
    assert not STORE.user_exists(anonymous)
    intruder = TestClient(main.app)
    assert intruder.post('/api/auth/login',json={'email':'nobody-'+address,'password':'x'}).status_code==401
    for _ in range(10):
        assert intruder.post('/api/auth/login',json={'email':address,'password':'не-тот'}).status_code==401
    # Даже верный пароль ждёт окончания блокировки.
    assert intruder.post('/api/auth/login',json={'email':address,'password':'секретный-пароль'}).status_code==429


def test_logout_revokes_token_and_login_returns_trips():
    address = email()
    client,sid = registered(address)
    token = client.cookies[COOKIE]
    r = client.post('/api/auth/logout')
    assert r.status_code==200 and r.json()['registered'] is False
    assert not client.cookies[COOKIE].startswith(TOKEN_PREFIX)
    assert client.get(f'/api/sessions/{sid}').status_code==404
    stolen = TestClient(main.app)
    stolen.cookies.set(COOKIE,token)
    assert stolen.get(f'/api/sessions/{sid}').status_code==404
    # Пустой аноним после выхода не требует памяти для повторного входа.
    assert client.post('/api/auth/login',json={'email':address,'password':'секретный-пароль'}).status_code==200
    assert client.get(f'/api/sessions/{sid}').status_code==200
    anonymous = TestClient(main.app)
    trip = create(anonymous)
    assert anonymous.post('/api/auth/logout').json()['registered'] is False
    assert anonymous.get(f'/api/sessions/{trip}').status_code==200


def test_forget_account_frees_email(memory):
    address = email()
    client,sid = registered(address)
    owner = account(client)
    assert client.delete('/api/me').status_code==200
    assert not STORE.user_exists(owner) and STORE.get_session(sid) is None
    assert client.get('/api/me').json()['registered'] is False
    assert client.post('/api/auth/login',json={'email':address,'password':'секретный-пароль'}).status_code==401
    assert client.post('/api/auth/register',json={'email':address,'password':'новый-пароль-1'}).status_code==200


def test_outbox_event_claimed_before_login_is_redelivered_to_account(monkeypatch,memory):
    address = email()
    first,_ = registered(address)
    owner = account(first)
    second = TestClient(main.app)
    create(second)
    anonymous = second.cookies[COOKIE]
    stale = STORE.claim_outbox()
    while stale is not None and stale['payload'].get('user_id')!=anonymous:
        STORE.ack_outbox(stale['id'])
        stale = STORE.claim_outbox()
    assert stale is not None
    assert second.post('/api/auth/login',json={'email':address,'password':'секретный-пароль'}).status_code==200
    monkeypatch.setattr(STORE,'claim_outbox',lambda: stale)
    assert asyncio.run(outbox.drain_one(STORE))
    # Копия события со старым владельцем не подтверждена: строка ждёт доставки от имени аккаунта.
    assert STORE.outbox_owner(stale['id'])==owner
    assert not [q for method,q in memory.requests if method in ('Append','Remember') and q.user_id==anonymous]


def say(client,sid,text):
    r = client.post(f'/api/sessions/{sid}/messages',json={'text':text},headers={'Idempotency-Key':uuid.uuid4().hex})
    assert r.status_code==200,r.text


def test_trip_list_shows_started_trips_of_account_on_every_browser(memory):
    address = email()
    first,own = registered(address)
    create(first)  # пустая поездка без реплики пользователя в меню не попадает
    say(first,own,'Хочу в Сочи в июле')
    stranger = TestClient(main.app)
    foreign = create(stranger)
    say(stranger,foreign,'Казань на выходные')
    listed = first.get('/api/sessions').json()['sessions']
    assert [s['session_id'] for s in listed]==[own]
    assert listed[0]['first_message']=='Хочу в Сочи в июле' and listed[0]['updated_at']
    second = TestClient(main.app)
    trip = create(second)
    say(second,trip,'Калининград в мае')
    assert second.post('/api/auth/login',json={'email':address,'password':'секретный-пароль'}).status_code==200
    ids = [s['session_id'] for s in second.get('/api/sessions').json()['sessions']]
    assert set(ids)=={own,trip} and ids[0]==trip
    assert {s['session_id'] for s in first.get('/api/sessions').json()['sessions']}=={own,trip}
    assert foreign not in ids
