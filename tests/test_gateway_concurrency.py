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
from sqlalchemy import create_engine,text,select,func,event as sql_event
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
from fastapi import HTTPException
try:
    response=asyncio.run(run_turn(sys.argv[1],json.loads(sys.argv[2]),sys.argv[3]))
except HTTPException as e:
    if e.status_code!=429: raise
    response={'status':429}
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


def test_two_processes_reject_overlap_then_retry_without_losing_changes(isolated):
    store,url = isolated; sid = seed(store)
    count = 0
    lock = threading.Lock()
    def stream(req,ctx):
        nonlocal count
        with lock:
            count+=1;current=count
        state = json.loads(req.state_json)
        time.sleep(.3)
        state['brief'].setdefault('interests',[]).append(json.loads(req.event_json)['text'])
        return iter([pb.TurnEvent(final=pb.Final(state_json=json.dumps(state),messages_json='[]',trace_json='[]'))])
    agent = AgentStub(TurnStream=stream)
    with running_stub(agent) as a,running_stub(MemoryStub()) as memory:
        events=[{'kind':'message','text':'море'},{'kind':'message','text':'горы'}]
        keys=[uuid.uuid4().hex,uuid.uuid4().hex]
        results=processes(url,sid,events,keys,a,memory)
        assert sorted(r['status'] for r in results)==[200,429]
        rejected=next(i for i,r in enumerate(results) if r['status']==429)
        retried=processes(url,sid,[events[rejected]],[keys[rejected]],a,memory)[0]
    assert sorted([next(r['body']['version'] for r in results if r['status']==200),retried['body']['version']])==[2,3]
    assert set(store.get_session(sid)['state']['brief']['interests'])=={'море','горы'}
    assert agent.calls['TurnStream']==2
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
        winner=next(r for r in results if r['status']==200)
        assert all(r['status']==429 or r==winner for r in results)
        assert winner['body']['version']==2
        assert processes(url,sid,[event],[key],a,memory)==[winner]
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


def test_refusal_outbox_and_success_commit_in_one_session_order(isolated,monkeypatch):
    store,_=isolated;sid=seed(store);s=store.get_session(sid)
    for key in ['refusal','success']:store.reserve(key,sid,key,key,30)
    waiting,resume=threading.Event(),threading.Event()
    original=store.enqueue
    def enqueue(c,topic,payload):
        original(c,topic,payload)
        if payload.get('text')=='A':
            waiting.set();assert resume.wait(5)
    monkeypatch.setattr(store,'enqueue',enqueue)
    def commit(key,label,change):
        msg=store.message('user',label)
        return store.commit_turn(s,{'kind':key},key,key,{'status':200,'body':{'messages':[msg],
            'state':s['state'],'version':s['version']}},[msg],[],change=change)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor() as pool:
        first=pool.submit(commit,'refusal','A',False)
        assert waiting.wait(5)
        second=pool.submit(commit,'success','B',True)
        try:
            time.sleep(.05)
            assert not second.done() and store.claim_outbox() is None
        finally:
            resume.set()
        first.result(timeout=5);second.result(timeout=5)
    one=store.claim_outbox();store.ack_outbox(one['id']);two=store.claim_outbox()
    assert [one['payload']['text'],two['payload']['text']]==['A','B']
    assert [msg['text'] for msg in store.get_session(sid)['messages']]==['A','B']
    assert [event['payload']['messages'][0]['text'] for event in store.stream_since(sid,0)]==['A','B']


def test_expired_lease_replays_winner_without_recomputing(isolated,monkeypatch):
    store,_=isolated;sid=seed(store);calls=[]
    event={'kind':'message','text':'В Сочи'}
    digest=turns.request_hash(sid,event)
    import hashlib
    scoped_key=hashlib.sha256((store.get_session(sid)['user_id']+':lease').encode()).hexdigest()
    async def compute(s,event,on_step,user_name=''):
        calls.append(1)
        with store.transaction() as c:
            c.execute(text("UPDATE gateway.idempotency_keys SET lease_until=now()-interval '1 second' WHERE key=:key"),{'key':scoped_key})
        assert store.reserve(scoped_key,sid,digest,'winner',30)[0]=='owned'
        msg=store.message('agent','Победивший ответ')
        store.commit_turn(s,event,scoped_key,'winner',{'status':200,'body':{'messages':[msg],
            'state':s['state'],'version':s['version']}},[msg],[])
        return {'state':s['state'],'messages':[{'text':'Устаревший ответ','blocks':[]}],'trace':[]}
    monkeypatch.setattr(turns,'compute',compute)
    monkeypatch.setenv('GUARDS_ADDR','127.0.0.1:1')
    result=asyncio.run(turns.run_turn(sid,event,'lease'))
    assert result['status']==200 and result['body']['version']==2
    assert result['body']['messages'][0]['text']=='Победивший ответ'
    assert calls==[1]
    assert len(store.get_session(sid)['messages'])==1


def test_session_read_keeps_one_snapshot_during_concurrent_commit(isolated):
    store,_=isolated;sid=seed(store);s=store.get_session(sid)
    ready,resume=threading.Event(),threading.Event()
    def pause(c,cursor,statement,params,ctx,many):
        if threading.current_thread().name=='snapshot-reader' and statement.startswith('SELECT gateway.trip_states.state'):
            ready.set();assert resume.wait(5)
    sql_event.listen(store.engine,'after_cursor_execute',pause)
    from concurrent.futures import ThreadPoolExecutor
    try:
        with ThreadPoolExecutor(max_workers=1,thread_name_prefix='snapshot') as pool:
            def read():
                threading.current_thread().name='snapshot-reader'
                return store.get_session(sid)
            pending=pool.submit(read)
            try:
                assert ready.wait(5)
                s['state']['stage']='cart';s['state']['selected_bundle_id']='new-bundle'
                s['cart']={'bundle':{'bundle_id':'new-bundle'}}
                store.reserve('snapshot',sid,'digest','owner',30)
                msg=store.message('agent','Корзина v2 создана')
                store.commit_turn(s,{'kind':'cart'},'snapshot','owner',{'status':200,'body':{
                    'messages':[msg],'state':s['state'],'version':2}},[msg],[])
            finally:
                resume.set()
            snapshot=pending.result(timeout=5)
    finally:
        sql_event.remove(store.engine,'after_cursor_execute',pause)
    assert snapshot['version']==1 and snapshot['state']['stage']=='brief'
    assert snapshot['cart'] is None and snapshot['messages']==[]
    current=store.get_session(sid)
    assert current['version']==2 and current['state']['stage']=='cart'
    assert current['cart']['bundle']['bundle_id']=='new-bundle'
    assert [msg['text'] for msg in current['messages']]==['Корзина v2 создана']
