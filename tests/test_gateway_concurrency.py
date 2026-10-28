"""Два независимых процесса Gateway с настоящими коммитами в отдельной БД."""
import asyncio
import json
import os
import subprocess
import sys
import threading
import time
import uuid
import pytest
from sqlalchemy import create_engine,text,select,func
from sqlalchemy.engine import make_url
from common.db import migrate
from common.generated import agent_pb2 as pb
from common.testing.stubs import AgentStub,MemoryStub,running_stub
from app import store as store_module,turns,models as m


@pytest.fixture
def isolated(monkeypatch,request):
    name = 'concurrency_'+uuid.uuid4().hex[:12]
    url = make_url(os.environ['GATEWAY_DATABASE_URL'])
    admin_url = url.set(username='odin',password='test-local',database='postgres')
    admin = create_engine(admin_url,isolation_level='AUTOCOMMIT')
    with admin.connect() as c:
        c.execute(text('CREATE DATABASE '+name))
    target = url.set(database=name)
    setup = create_engine(admin_url.set(database=name))
    with setup.begin() as c:
        c.execute(text('REVOKE CREATE ON SCHEMA public FROM PUBLIC'))
        c.execute(text('CREATE SCHEMA gateway AUTHORIZATION gateway'))
    setup.dispose()
    migrate('services/gateway','gateway',target.render_as_string(hide_password=False),getattr(request,'param','head'))
    monkeypatch.setattr(store_module,'TEST_CONNECTION',None)
    store = store_module.Store(target.render_as_string(hide_password=False))
    monkeypatch.setattr(turns,'STORE',store)
    monkeypatch.setattr(turns,'AGENT_MODE','live')
    try:
        yield store,target.render_as_string(hide_password=False)
    finally:
        store.engine.dispose()
        with admin.connect() as c:
            c.execute(text('DROP DATABASE '+name+' WITH (FORCE)'))
        admin.dispose()


def processes(url,sid,events,keys,agent,memory):
    code = '''import asyncio,json,sys
from app.turns import run_turn
response=asyncio.run(run_turn(sys.argv[1],json.loads(sys.argv[2]),sys.argv[3]))
print(json.dumps(response,ensure_ascii=False))
'''
    env = {**os.environ,'GATEWAY_DATABASE_URL':url,'DATABASE_URL':url,'AGENT_MODE':'live',
        'AGENT_ADDR':agent,'MEMORY_ADDR':memory,'GUARDS_ADDR':'127.0.0.1:1',
        'PYTHONPATH':'libs:services/gateway:services/agent:services/parsing'}
    children = [subprocess.Popen([sys.executable,'-c',code,sid,json.dumps(event),key],env=env,
        stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) for event,key in zip(events,keys)]
    results = []
    try:
        for child in children:
            stdout,stderr = child.communicate(timeout=20)
            assert child.returncode==0,stderr
            results.append(json.loads(stdout))
    finally:
        for child in children:
            if child.poll() is None:
                child.kill();child.wait()
    return results


def seed(store):
    s = store.new_session()
    store.save_session(s)  # исходная версия1 для двух ходов2/3
    return s['id']


def test_two_processes_retry_cas_without_losing_changes(isolated):
    store,url = isolated; sid = seed(store)
    barrier = threading.Barrier(2)
    count = 0
    lock = threading.Lock()
    def stream(req,ctx):
        nonlocal count
        with lock:
            count+=1;current=count
        state = json.loads(req.state_json)
        if current<=2:
            barrier.wait(timeout=10)
        state['brief'].setdefault('interests',[]).append(json.loads(req.event_json)['text'])
        return iter([pb.TurnEvent(final=pb.Final(state_json=json.dumps(state),messages_json='[]',trace_json='[]'))])
    agent = AgentStub(TurnStream=stream)
    with running_stub(agent) as a,running_stub(MemoryStub()) as memory:
        results = processes(url,sid,[{'kind':'message','text':'море'},{'kind':'message','text':'горы'}],
            [uuid.uuid4().hex,uuid.uuid4().hex],a,memory)
    assert sorted(r['body']['version'] for r in results)==[2,3]
    assert set(store.get_session(sid)['state']['brief']['interests'])=={'море','горы'}
    assert agent.calls['TurnStream']==3
    with store.transaction() as c:
        assert c.execute(select(func.count()).select_from(m.trip_state_history).where(m.trip_state_history.c.session_id==sid)).scalar_one()==4


def test_two_processes_same_key_call_agent_once_and_replay_after_new_process(isolated):
    store,url = isolated;sid = seed(store)
    def stream(req,ctx):
        time.sleep(.3)
        return iter([pb.TurnEvent(final=pb.Final(state_json=req.state_json,messages_json='[{"text":"готово","blocks":[]}]',trace_json='[]'))])
    agent = AgentStub(TurnStream=stream);event={'kind':'message','text':'В Сочи'};key=uuid.uuid4().hex
    with running_stub(agent) as a,running_stub(MemoryStub()) as memory:
        results = processes(url,sid,[event,event],[key,key],a,memory)
        assert results[0]==results[1] and results[0]['body']['version']==2
        assert processes(url,sid,[event],[key],a,memory)==[results[0]]
    assert agent.calls['TurnStream']==1
    assert store.get_session(sid)['version']==2


def test_stream_cursor_follows_commit_order_with_two_connections(isolated):
    store,_ = isolated;sid = seed(store)
    from concurrent.futures import ThreadPoolExecutor
    with store.engine.connect() as connection,ThreadPoolExecutor() as pool:
        transaction = connection.begin()
        store.emit(connection,sid,'final',{'state':{'version':1}})
        waiting = pool.submit(store.stream_step,sid,{'summary':'Планирую поездку'})
        try:
            time.sleep(.05)
            assert not waiting.done()
            assert store.stream_since(sid,0)==[]
            transaction.commit()
        finally:
            if transaction.is_active:
                transaction.rollback()
        waiting.result(timeout=5)
    rows = store.stream_since(sid,0)
    assert [r['kind'] for r in rows]==['final','step']
    assert [r['kind'] for r in store.stream_since(sid,rows[0]['id'])]==['step']


@pytest.mark.parametrize('isolated',['gateway_001'],indirect=True)
def test_upgrade_masks_legacy_pg_payloads(isolated):
    store,url = isolated
    import json
    state = store_module.empty_state()
    state['brief']['wanted_destination'] = 'Телефон +7 999 123-45-67'
    with store.engine.begin() as c:
        c.execute(text('INSERT INTO gateway.sessions(id,state) VALUES(:id,CAST(:state AS jsonb))'),{'id':'legacy','state':json.dumps(state)})
        c.execute(text("INSERT INTO gateway.messages(id,session_id,role,text,blocks) VALUES('m_old','legacy','user',:text,'[]')"),
            {'text':'Телефон +7 999 123-45-67'})
    migrate('services/gateway','gateway',url)
    restored = store.get_session('legacy')
    assert '999 123' not in json.dumps(restored,ensure_ascii=False)
    assert restored['version']==1 and '[телефон]' in restored['messages'][0]['text']
