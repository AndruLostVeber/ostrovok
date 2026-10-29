"""Контур хода на настоящем PostgreSQL и управляемых gRPC-соседях."""
import asyncio
import json
import uuid
import pytest
from sqlalchemy import select,func,update
from fastapi.testclient import TestClient
from common.generated import agent_pb2 as ap,guards_pb2 as gp,guards_pb2_grpc as gr
from common.testing.stubs import AgentStub,MemoryStub,GuardsStub,running_stub,running_service
from guards_service.server import Service as Guards
from app import turns,main,outbox,models as m
from app.store import STORE,utc


@pytest.fixture
def neighbors(monkeypatch):
    agent, memory = AgentStub(),MemoryStub()
    with running_stub(agent) as a,running_stub(memory) as b,running_service(gr.add_GuardsServicer_to_server,Guards()) as c:
        monkeypatch.setenv('AGENT_ADDR',a);monkeypatch.setenv('MEMORY_ADDR',b);monkeypatch.setenv('GUARDS_ADDR',c)
        monkeypatch.setattr(turns,'AGENT_MODE','live')
        yield agent,memory


def start(user_id=None):
    s = STORE.new_session(user_id=user_id)
    response = asyncio.run(turns.run_turn(s['id'],{'kind':'start'},uuid.uuid4().hex))
    assert response['status']==200
    return s['id']


def post(sid,text='В Сочи',key=None):
    return asyncio.run(turns.run_turn(sid,{'kind':'message','text':text},key or uuid.uuid4().hex))


def test_idempotent_replay_hash_and_session_boundary(neighbors):
    agent,_ = neighbors
    sid = start(); key = uuid.uuid4().hex
    first = post(sid,key=key)
    count = agent.calls['TurnStream']
    assert post(sid,key=key)==first
    assert agent.calls['TurnStream']==count
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as error:
        post(sid,'В Москву',key)
    assert error.value.status_code==422
    other = start(user_id=STORE.get_session(sid)['user_id'])
    with pytest.raises(HTTPException) as error:
        post(other,key=key)
    assert error.value.status_code==422
    assert agent.calls['TurnStream']==count+1


def test_history_exactly_once_and_historical_read(neighbors,database_connections):
    sid = start(); before = STORE.get_session(sid)
    response = post(sid)
    assert response['body']['version']==2
    assert STORE.historical(sid,1)==before['state']
    assert STORE.historical(sid,2)==response['body']['state']
    count = database_connections['gateway'].execute(select(func.count()).select_from(m.trip_state_history)
        .where(m.trip_state_history.c.session_id==sid)).scalar_one()
    assert count==3  # initial0 + start1 + message2


def test_pii_absent_from_all_gateway_payloads(neighbors,database_connections):
    agent,_ = neighbors
    sid = start()
    phone = '+7 999 123-45-67'
    response = post(sid,'Мой телефон '+phone+', хочу в Сочи')
    request = json.loads(agent.requests[-1][1].event_json)
    assert '[телефон]' in request['text'] and phone not in request['text']
    c = database_connections['gateway']
    for table in [m.messages,m.trip_state_history,m.outbox,m.idempotency_keys,m.stream_events,m.guard_events]:
        payload = json.dumps([dict(row) for row in c.execute(select(table)).mappings()],default=str,ensure_ascii=False)
        assert phone not in payload and '999 123' not in payload
    assert phone not in json.dumps(response,ensure_ascii=False)


def test_profile_name_reaches_agent_context_only(neighbors,database_connections):
    agent,_ = neighbors
    sid = start()
    event = {'kind':'message','text':'В Сочи','user_name':'Анна-Мария 123 <script>'}
    assert asyncio.run(turns.run_turn(sid,event,uuid.uuid4().hex))['status']==200
    request = agent.requests[-1][1]
    assert json.loads(request.context_json)['profile']['name']=='Анна-Мария script'
    assert 'user_name' not in json.loads(request.event_json)
    c = database_connections['gateway']
    for table in [m.messages,m.trip_state_history,m.outbox,m.idempotency_keys,m.stream_events]:
        payload = json.dumps([dict(row) for row in c.execute(select(table)).mappings()],default=str,ensure_ascii=False)
        assert 'Анна' not in payload


def test_card_is_blocked_and_does_not_return_via_context(neighbors):
    agent,_ = neighbors
    sid = start(); before = STORE.get_session(sid); calls = agent.calls['TurnStream']
    response = post(sid,'Моя карта '+'4111 '+'1111 '*2+'1111')
    assert response['body']['refused'] and response['body']['version']==before['version']
    assert agent.calls['TurnStream']==calls
    post(sid)
    ctx = json.loads(agent.requests[-1][1].context_json)
    assert '4111' not in json.dumps(ctx)
    assert '[запрос отклонён]' in json.dumps(ctx,ensure_ascii=False)


def test_bad_agent_state_and_agent_failure_never_write_user_or_state(neighbors):
    agent,_ = neighbors
    sid = start(); before = STORE.get_session(sid)
    def invalid(req,ctx):
        return iter([ap.TurnEvent(final=ap.Final(state_json='{"stage":"broken"}',messages_json='[]',trace_json='[]'))])
    agent.responses['TurnStream'] = invalid
    assert post(sid)['status']==502
    assert STORE.get_session(sid)==before
    def broken(req,ctx):
        raise RuntimeError('sensitive exception must stay internal')
    agent.responses['TurnStream'] = broken
    response = post(sid)
    assert response['status']==502 and 'sensitive' not in str(response)
    assert STORE.get_session(sid)==before


def test_stale_card_and_unknown_patch_rejected(neighbors):
    sid = start()
    for action in [{'type':'select_bundle','bundle_id':'missing'}, {'type':'update_brief','patch':{'unknown':1}},
                   {'type':'update_brief','patch':{'weights':{'unknown':1}}}]:
        response = asyncio.run(turns.run_turn(sid,{'kind':'action','action':action},uuid.uuid4().hex))
        assert response['status']==(409 if action['type']=='select_bundle' else 422)
    assert STORE.get_session(sid)['version']==1
    assert TestClient(main.app).post(f'/api/sessions/{sid}/messages',json={'text':'В Сочи'}).status_code==404


def test_guards_and_memory_down_fallback_or_closed(neighbors,monkeypatch):
    agent,_ = neighbors
    sid = start()
    monkeypatch.setenv('GUARDS_ADDR','127.0.0.1:1');monkeypatch.setenv('MEMORY_ADDR','127.0.0.1:1')
    response = post(sid)
    assert response['status']==200
    assert any('guards=degraded' in t['summary'] for t in response['body']['trace'])
    assert any(t['node']=='memory' and t['status']=='skipped' for t in response['body']['trace'])
    monkeypatch.setenv('GUARDS_FAIL_MODE','closed')
    before = STORE.get_session(sid)['version'];calls = agent.calls['TurnStream']
    assert post(sid)['body']['refused']
    assert STORE.get_session(sid)['version']==before and agent.calls['TurnStream']==calls


def test_output_block_preserves_state(neighbors,monkeypatch):
    sid = start(); before = STORE.get_session(sid)['state']
    guard = GuardsStub(CheckOutput=gp.OutputVerdict(verdict=gp.BLOCK,messages_json='[]',policy_version='test'))
    with running_stub(guard) as target:
        monkeypatch.setenv('GUARDS_ADDR',target)
        response = post(sid)
    assert response['body']['refused'] and response['body']['state']==before


def test_outbox_recovers_with_stable_ids_and_session_order(neighbors,monkeypatch,database_connections):
    _,memory = neighbors
    sid = start();post(sid)
    monkeypatch.setenv('MEMORY_ADDR','127.0.0.1:1')
    assert asyncio.run(outbox.drain_one(STORE))
    c = database_connections['gateway']
    pending = list(c.execute(select(m.outbox).order_by(m.outbox.c.seq)).mappings())
    first_id = pending[0]['payload']['message_id']
    assert pending[0]['attempts']==1 and pending[0]['sent_at'] is None
    assert STORE.claim_outbox() is None  # следующий элемент сессии не обгоняет первый
    c.execute(update(m.outbox).values(locked_until=utc()))
    with running_stub(memory) as target:
        monkeypatch.setenv('MEMORY_ADDR',target)
        while asyncio.run(outbox.drain_one(STORE)):
            pass
    assert next(req for method,req in memory.requests if method=='Append').message_id==first_id
    assert not c.execute(select(m.outbox).where(m.outbox.c.sent_at.is_(None))).first()


def test_step_persisted_before_final_contains_only_static_label(neighbors):
    agent,_ = neighbors
    sid = start()
    import time
    def stream(req,ctx):
        yield ap.TurnEvent(step=ap.Step(node='apply_event',summary='private data',metadata_json='secret'))
        time.sleep(.15)
        yield ap.TurnEvent(final=ap.Final(state_json=req.state_json,messages_json='[{"text":"готово","blocks":[]}]',trace_json='[]'))
    agent.responses['TurnStream'] = stream
    async def scenario():
        task = asyncio.create_task(turns.run_turn(sid,{'kind':'message','text':'В Сочи'},uuid.uuid4().hex))
        found = []
        for _ in range(50):
            found = [r for r in STORE.stream_since(sid,0) if r['kind']=='step' and r['payload']['node']=='agent']
            if found:
                break
            await asyncio.sleep(.01)
        assert found and not task.done()
        assert 'private' not in str(found) and 'secret' not in str(found)
        result = await task
        rows = STORE.stream_since(sid,found[-1]['id'])
        assert rows[-1]['kind']=='final' and rows[-1]['payload']==result['body']
    asyncio.run(scenario())


def test_failed_commit_rolls_back_state_history_and_messages(neighbors,monkeypatch):
    sid = start();before = STORE.get_session(sid)
    def fail(*args):
        raise RuntimeError('fail after state UPDATE')
    monkeypatch.setattr(STORE,'write_message',fail)
    assert post(sid)['status']==502
    assert STORE.get_session(sid)==before
    assert STORE.historical(sid,2) is None


def test_state_trace_and_links_are_sanitized(neighbors):
    agent,_ = neighbors;sid = start()
    def stream(req,ctx):
        state = json.loads(req.state_json)
        state['brief']['place_guess'] = 'Телефон +7 999 123-45-67'
        state['summary'] = {'url':'https://openstreetmap.org.evil.test/','safe_url':'https://openstreetmap.org/node/1'}
        return iter([ap.TurnEvent(final=ap.Final(state_json=json.dumps(state),
            messages_json='[{"text":"готово","blocks":[]}]',trace_json='[{"node":"tool","summary":"+7 999 123-45-67"}]'))])
    agent.responses['TurnStream'] = stream
    response = post(sid)
    assert response['status']==200
    state = STORE.get_session(sid)['state']
    assert state['summary']['url'] is None
    assert state['summary']['safe_url']=='https://openstreetmap.org/node/1'
    assert '999 123' not in json.dumps(STORE.get_session(sid),ensure_ascii=False)


def test_all_patch_strings_are_guarded_even_with_free_text(neighbors,monkeypatch):
    agent,_ = neighbors;sid = start();calls=agent.calls['TurnStream']
    def check(req,ctx):
        return gp.InputVerdict(verdict=gp.BLOCK if req.text=='TEST_REJECT' else gp.ALLOW,
            sanitized_text=req.text,policy_version='test')
    guards = GuardsStub(CheckInput=check)
    with running_stub(guards) as target:
        monkeypatch.setenv('GUARDS_ADDR',target)
        response = asyncio.run(turns.run_turn(sid,{'kind':'action','action':{'type':'update_brief',
            'free_text':'Сочи','patch':{'wanted_destination':'TEST_REJECT','destination_scope':'а'*1900}}},uuid.uuid4().hex))
    assert response['body']['refused'] and agent.calls['TurnStream']==calls
    assert any(req.text=='TEST_REJECT' for method,req in guards.requests if method=='CheckInput')


def test_identifiers_and_safe_travel_numbers_are_unchanged():
    from common.sanitize import clean_tree,input_verdict
    value = {'session_id':'s_1234567894ab4cde8fab123456789abc','order_id':'o_1234567894',
        'bundle_id':'b_AER_2026-11-14_balanced','text':'Рейс SU 1234 за 12 500 ₽'}
    assert clean_tree(value)==value
    assert input_verdict(value['text'])['verdict']=='allow'
    assert clean_tree({'website':'evil.example'})['website'] is None


@pytest.mark.parametrize('phone',['+1 212 555 0100','+995 555 12 34 56','7 999 123-45-67'])
def test_international_and_local_phone_formats(neighbors,phone):
    from common.sanitize import input_verdict
    verdict = input_verdict('Телефон '+phone+', хочу в Сочи')
    assert verdict['verdict']=='sanitize' and phone not in verdict['sanitized_text']


def test_repeated_session_creation_returns_same_response(neighbors):
    client = TestClient(main.app)
    key = uuid.uuid4().hex
    first = client.post('/api/sessions',headers={'Idempotency-Key':key})
    again = client.post('/api/sessions',headers={'Idempotency-Key':key})
    assert first.status_code==201==again.status_code
    assert first.json()==again.json()
    sid=first.json()['session_id']
    assert STORE.get_session(sid)['version']==1
    assert len(STORE.get_session(sid)['messages'])==1


@pytest.mark.parametrize('passport',['Паспорт серия 4510 номер 123456','Паспорт: 4510 № 123456'])
def test_passport_with_number_marker_is_masked(neighbors,passport,monkeypatch):
    # ID — метаданные, и случайный UUID может содержать цифры паспорта.
    # Воспроизводим это намеренно, проверяя при этом все содержательные поля.
    original_uuid4 = uuid.uuid4
    monkeypatch.setattr(uuid,'uuid4',lambda: uuid.UUID(hex=original_uuid4().hex[:-10]+'4510123456'))
    agent,_ = neighbors;sid=start()
    response=post(sid,passport+', хочу в Сочи')
    assert response['status']==200
    session=STORE.get_session(sid)
    assert '4510123456' in session['id']
    for envelope in (session,response['body']):
        content={'state':envelope['state'],'trace':envelope.get('trace',[]),
                 'messages':[{key:message.get(key) for key in ('text','blocks','trace')}
                             for message in envelope.get('messages',[])]}
        serialized=json.dumps(content,ensure_ascii=False)
        assert '4510' not in serialized and '123456' not in serialized
    assert [message['text'] for message in session['messages'] if message['role']=='user']==['[паспорт], хочу в Сочи']
    assert json.loads(agent.requests[-1][1].event_json)['text']=='[паспорт], хочу в Сочи'
