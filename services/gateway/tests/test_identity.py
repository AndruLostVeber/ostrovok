"""Изоляция пользователей, события предпочтений и общий лимит на настоящем PostgreSQL."""
import asyncio
import json
import uuid
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select,func
from common.generated import memory_pb2 as mp
from common.testing.stubs import AgentStub,MemoryStub,running_stub
from app import main,turns,models as m,mock_agent,outbox
from app.store import STORE
from app.identity import COOKIE,current_user


@pytest.fixture(autouse=True)
def disconnected(monkeypatch):
    monkeypatch.setenv('GUARDS_ADDR','127.0.0.1:1')
    monkeypatch.setenv('MEMORY_ADDR','127.0.0.1:1')
    monkeypatch.setattr(turns,'AGENT_MODE','mock')


def create(client,key=None):
    r=client.post('/api/sessions',headers={'Idempotency-Key':key or uuid.uuid4().hex})
    assert r.status_code==201,r.text
    return r.json()['session_id']


def owned(uid=None):
    s=STORE.new_session(user_id=uid)
    c=TestClient(main.app);c.cookies.set(COOKIE,s['user_id'],domain='testserver.local',path='/')
    return c,s


def basket(s):
    s['state']=mock_agent._load('turn_select_bundle')['state']
    b=next(b for b in s['state']['bundles'] if b['bundle_id']==s['state']['selected_bundle_id'])
    s['cart']={'session_id':s['id'],'bundle':b,'total_rub':b['total_rub'],'checks':b['checks'],'ready':True}
    STORE.save_session(s)
    return b


def test_cookie_flags_scoped_creation_and_untrusted_cookie():
    a,b=TestClient(main.app),TestClient(main.app)
    sid=create(a,'same-key');other=create(b,'same-key')
    assert sid!=other and a.cookies[COOKIE]!=b.cookies[COOKIE]
    response=a.get('/api/meta')
    assert COOKIE not in response.headers.get('set-cookie','')
    secure=TestClient(main.app,base_url='https://testserver')
    first=secure.get('/api/meta')
    value=first.headers['set-cookie'].lower()
    assert 'httponly' in value and 'samesite=lax' in value and 'secure' in value
    a.cookies.clear();a.cookies.set(COOKIE,'untrusted-id')
    r=a.get('/api/meta')
    assert r.cookies[COOKIE]!='untrusted-id'
    assert not STORE.user_exists('untrusted-id')


def test_every_rest_read_and_write_rejects_other_user():
    a,s=owned();b,_=owned();bundle=basket(s)
    order={'order_id':'o_'+uuid.uuid4().hex,'session_id':s['id'],'created_at':'2026-10-29T00:00:00+00:00',
        'bundle':bundle,'requests':[],'total_rub':bundle['total_rub'],'status':'paid_mock'}
    STORE.save_order(order)
    sid=s['id'];oid=order['order_id']
    for url in [f'/api/sessions/{sid}',f'/api/sessions/{sid}/state',f'/api/sessions/{sid}/state?version=0',
                f'/api/sessions/{sid}/cart',f'/api/sessions/{sid}/stream',f'/api/orders/{oid}']:
        assert b.get(url).status_code==404,url
    for url,body in [(f'/api/sessions/{sid}/messages',{'text':'Сочи'}),
        (f'/api/sessions/{sid}/actions',{'type':'reset'}),(f'/api/sessions/{sid}/cart',{'bundle_id':bundle['bundle_id']}),
        (f'/api/sessions/{sid}/checkout',{'contact_name':'Иван','payment_method':'mock_card'}),
        (f'/api/orders/{oid}/requests',{'kind':'early_checkin'})]:
        assert b.post(url,json=body,headers={'Idempotency-Key':uuid.uuid4().hex}).status_code==404,url
    assert a.get(f'/api/sessions/{sid}').status_code==200


def test_shared_basket_copies_state_without_history_or_order():
    a,s=owned();b,_=owned();bundle=basket(s)
    assert b.post('/api/sessions/share',json={'trip':s['id'],'bundle':bundle['bundle_id']}).status_code==422
    STORE.add_message(s,'user','Личное пожелание')
    s['state'].update(stage='ordered',order_id='o_secret');STORE.save_session(s)
    key=uuid.uuid4().hex
    r=b.post('/api/sessions/share',json={'trip':s['id'],'bundle':bundle['bundle_id']},headers={'Idempotency-Key':key})
    assert r.status_code==200,r.text
    copied=r.json();assert copied['session_id']!=s['id'] and copied['messages']==[]
    assert copied['state']['stage']=='cart' and copied['state']['order_id'] is None
    assert copied['version']==0
    assert b.post('/api/sessions/share',json={'trip':s['id'],'bundle':'different'},headers={'Idempotency-Key':key}).status_code==422
    assert b.post('/api/sessions/share',json={'trip':s['id'],'bundle':bundle['bundle_id']},headers={'Idempotency-Key':key}).json()==copied
    view=b.get('/api/sessions/'+copied['session_id']).json()
    assert view['messages']==[] and view['state']['selected_bundle_id']==bundle['bundle_id']
    assert b.get('/api/sessions/'+s['id']).status_code==404
    assert a.get('/api/sessions/'+copied['session_id']).status_code==404
    assert b.get('/api/sessions/'+copied['session_id']+'/state?version=1').status_code==404
    assert b.post('/api/sessions/share',json={'trip':s['id'],'bundle':'missing'},headers={'Idempotency-Key':uuid.uuid4().hex}).status_code==404


def test_profile_first_turn_context_and_user_quota_metadata(monkeypatch):
    memory=MemoryStub(Profile=mp.ProfileResponse(profile_json='{"origin_city":"MOW"}',schema_version='1'))
    agent=AgentStub()
    with running_stub(memory) as mem,running_stub(agent) as target:
        monkeypatch.setenv('MEMORY_ADDR',mem);monkeypatch.setenv('AGENT_ADDR',target)
        monkeypatch.setattr(turns,'AGENT_MODE','live')
        client=TestClient(main.app)
        first=create(client);second=create(client)
        for method,req in agent.requests:
            if method=='TurnStream':
                ctx=json.loads(req.context_json)
                assert ctx['profile']=={'origin_city':'MOW'}
                assert ctx['user_id']==client.cookies[COOKIE] and ctx['session_id'] in (first,second)
        assert len([r for method,r in memory.requests if method=='Profile'])==2
        client.post(f'/api/sessions/{second}/messages',json={'text':'Сочи'},headers={'Idempotency-Key':uuid.uuid4().hex})
        assert len([r for method,r in memory.requests if method=='Profile'])==2


def test_thirty_turns_across_sessions_and_replay_does_not_spend_quota():
    a,s=owned();other=STORE.new_session(user_id=s['user_id'])
    key=uuid.uuid4().hex
    for i in range(30):
        r=a.post(f"/api/sessions/{s['id'] if i%2 else other['id']}/messages",json={'text':'привет'},
            headers={'Idempotency-Key':key if i==1 else uuid.uuid4().hex})
        assert r.status_code==200,(i,r.text)
    assert a.post(f"/api/sessions/{s['id']}/messages",json={'text':'привет'},headers={'Idempotency-Key':key}).status_code==200
    assert a.post(f"/api/sessions/{other['id']}/messages",json={'text':'привет'},headers={'Idempotency-Key':uuid.uuid4().hex}).status_code==429
    b,_=owned();assert create(b)


def test_one_active_turn_returns_429_and_releases(monkeypatch):
    from fastapi import HTTPException
    s=STORE.new_session();entered=asyncio.Event();release=asyncio.Event()
    original=turns.compute
    async def slow(*args):
        entered.set();await release.wait();return await original(*args)
    monkeypatch.setattr(turns,'compute',slow)
    async def scenario():
        first=asyncio.create_task(turns.run_turn(s['id'],{'kind':'message','text':'Сочи'},uuid.uuid4().hex))
        await entered.wait()
        with pytest.raises(HTTPException) as e:
            await turns.run_turn(s['id'],{'kind':'message','text':'Казань'},uuid.uuid4().hex)
        assert e.value.status_code==429
        release.set();assert (await first)['status']==200
        assert (await turns.run_turn(s['id'],{'kind':'message','text':'Казань'},uuid.uuid4().hex))['status']==200
    asyncio.run(scenario())


def test_semantic_remember_has_complete_brief_and_bundle(database_connections):
    client,s=owned();bundle=basket(s)
    response=client.post(f"/api/sessions/{s['id']}/actions",json={'type':'select_bundle','bundle_id':bundle['bundle_id']},
        headers={'Idempotency-Key':uuid.uuid4().hex})
    assert response.status_code==200,response.text
    rows=list(database_connections['gateway'].execute(select(m.outbox).where(m.outbox.c.topic=='memory.Remember')).mappings())
    payload=json.loads(rows[-1]['payload']['payload_json'])
    assert rows[-1]['payload']['kind']=='chose' and payload['action']=='select_bundle'
    assert payload['brief']==response.json()['state']['brief'] and payload['chosen_bundle']==STORE.get_session(s['id'])['cart']['bundle'] and payload['stage']=='cart'


def test_forget_deletes_gateway_records_and_rotates_cookie(monkeypatch,database_connections):
    a,s=owned();bundle=basket(s);old_uid=s['user_id']
    other=STORE.new_session(user_id=old_uid)
    STORE.save_order({'order_id':'o_'+uuid.uuid4().hex,'session_id':s['id'],'created_at':'2026-10-29T00:00:00+00:00','requests':[]})
    a.post(f"/api/sessions/{s['id']}/messages",json={'text':'Мой телефон +7 999 123-45-67'},headers={'Idempotency-Key':uuid.uuid4().hex})
    memory=MemoryStub()
    with running_stub(memory) as target:
        monkeypatch.setenv('MEMORY_ADDR',target)
        r=a.delete('/api/me')
    assert r.status_code==200,r.text
    assert a.cookies[COOKIE]!=old_uid and not STORE.user_exists(old_uid)
    assert STORE.get_session(s['id']) is None and STORE.get_session(other['id']) is None
    assert [req.user_id for method,req in memory.requests if method=='Forget']==[old_uid]
    c=database_connections['gateway']
    for table in (m.messages,m.trip_states,m.trip_state_history,m.carts,m.orders,m.guard_events,m.stream_events,m.idempotency_keys):
        assert c.execute(select(func.count()).select_from(table)).scalar_one()==0,table.name
    assert c.execute(select(func.count()).select_from(m.outbox)).scalar_one()==0
    assert a.get('/api/sessions/'+s['id']).status_code==404


def test_forget_does_not_claim_success_if_memory_fails():
    a,s=owned();uid=s['user_id']
    assert a.delete('/api/me').status_code==503
    assert a.cookies[COOKIE]==uid and STORE.get_session(s['id']) is not None


def test_pii_refusal_notice_and_masked_reload():
    a,s=owned();sid=s['id']
    r=a.post(f'/api/sessions/{sid}/messages',json={'text':'Моя карта '+'4111 '+'1111 '*2+'1111'},headers={'Idempotency-Key':uuid.uuid4().hex})
    assert r.json()['refused'] and r.json()['version']==0
    agent=r.json()['messages'][-1]
    assert 'Не пишите паспорт и карту' in agent['text'] and agent['blocks'][0]['type']=='notice'
    a.post(f'/api/sessions/{sid}/messages',json={'text':'Телефон +7 999 123-45-67'},headers={'Idempotency-Key':uuid.uuid4().hex})
    text=json.dumps(a.get(f'/api/sessions/{sid}').json(),ensure_ascii=False)
    assert '[телефон]' in text and '999 123' not in text


def test_selected_bundle_refreshes_summary_without_calling_turn_agent():
    client,s=owned();bundle=basket(s)
    s['state']['summary']={'transport':'any'};STORE.save_session(s)
    r=client.post(f"/api/sessions/{s['id']}/actions",json={'type':'select_bundle','bundle_id':bundle['bundle_id']},headers={'Idempotency-Key':uuid.uuid4().hex})
    summary=r.json()['state']['summary']
    assert summary['transport']=='flight'
    assert summary['date_from']==min(x['start_at'][:10] for x in bundle['items'])
    assert summary['date_to']==max(x['end_at'][:10] for x in bundle['items'])
    assert summary['adults']==r.json()['state']['brief']['adults']


def test_http_mcp_principal_tracks_cookie_each_request(monkeypatch):
    async def idle(_):
        await asyncio.Event().wait()
    monkeypatch.setattr(outbox,'worker',idle)
    a,s=owned();b,other=owned()
    def rpc(client,arguments):
        response=client.post('/mcp',json={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':'plan_trip','arguments':arguments}},
            headers={'Accept':'application/json, text/event-stream','MCP-Protocol-Version':'2025-11-25'})
        assert response.status_code==200,response.text
        if response.headers.get('content-type','').startswith('text/event-stream'):
            return json.loads(next(line[6:] for line in response.text.splitlines() if line.startswith('data: ')))['result']
        return response.json()['result']
    with TestClient(main.app) as client:
        client.cookies.set(COOKIE,s['user_id'],domain='testserver.local',path='/')
        result=rpc(client,{'session_id':s['id'],'message':'Казань','idempotency_key':uuid.uuid4().hex})
        assert not result.get('isError'),result
        client.cookies.set(COOKIE,other['user_id'],domain='testserver.local',path='/')
        result=rpc(client,{'session_id':s['id'],'message':'Сочи','idempotency_key':uuid.uuid4().hex})
        assert result.get('isError') and '404' in json.dumps(result)
        result=rpc(client,{'session_id':other['id'],'message':'Сочи','idempotency_key':uuid.uuid4().hex})
        assert not result.get('isError'),result


def test_rejected_outbox_learns_only_new_countries_once_per_turn(monkeypatch,database_connections):
    client,s=owned()
    s['state']=mock_agent._load('turn_destinations')['state']
    s['state']['destinations']=[{**s['state']['destinations'][0],'destination_id':'HRG','city':'Хургада','country':'Египет'},
        {**s['state']['destinations'][0],'destination_id':'SSH','city':'Шарм-эль-Шейх','country':'Египет'}]
    STORE.save_session(s)
    async def reject(session,event,on_step,user_name=''):
        session['state']['brief']['excluded_destinations']=['HRG','SSH']
        session['state']['destinations']=[]
        return {'state':session['state'],'messages':[{'text':'Поищу другие направления.','blocks':[]}],'trace':[]}
    monkeypatch.setattr(turns,'compute',reject)
    for _ in range(2):
        response=client.post(f"/api/sessions/{s['id']}/messages",json={'text':'Египет не подходит'},headers={'Idempotency-Key':uuid.uuid4().hex})
        assert response.status_code==200,response.text
    rows=list(database_connections['gateway'].execute(select(m.outbox).where(m.outbox.c.topic=='memory.Remember')).mappings())
    # Один естественный отказ от двух курортов — не два независимых отказа от страны.
    assert len(rows)==1
    event=rows[0]['payload'];payload=json.loads(event['payload_json'])
    assert event['kind']=='rejected' and payload['action']=='reject_destination'
    assert payload['country']=='Египет'
    assert {d['destination_id'] for d in payload['rejected_destinations']}=={'HRG','SSH'}
    assert payload['brief']['excluded_destinations']==['HRG','SSH']
    assert payload['chosen_bundle'] is None and payload['stage']=='destinations'


def test_rejection_does_not_invent_unknown_country():
    before={'brief':{'excluded_destinations':['HRG']},'destinations':[{'destination_id':'HRG','country':'Египет'}]}
    after={'brief':{'excluded_destinations':['HRG','UNKNOWN']},'destinations':[]}
    details=turns.rejection_details(before,after)
    assert len(details)==1 and 'country' not in details[0]
    assert details[0]['rejected_destinations']==[{'destination_id':'UNKNOWN','city':None,'country':None}]
