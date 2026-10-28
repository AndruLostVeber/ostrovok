"""Контекст Gateway охватывает ход и явную валидацию корзины."""
import asyncio
import time
import uuid
from fastapi.testclient import TestClient
from common.generated import agent_pb2 as pb
from common.testing.stubs import AgentStub,running_stub
from app import main,turns,mock_agent


def test_turn_keeps_metadata_and_deadline(monkeypatch):
    seen={}
    def stream(req,ctx):
        seen.update(dict(ctx.invocation_metadata()))
        seen['remaining']=ctx.time_remaining()
        return iter([pb.TurnEvent(final=pb.Final(state_json=req.state_json,messages_json='[]',trace_json='[]'))])
    monkeypatch.setattr(turns,'AGENT_MODE','live')
    monkeypatch.setenv('GUARDS_ADDR','127.0.0.1:1');monkeypatch.setenv('MEMORY_ADDR','127.0.0.1:1')
    monkeypatch.setenv('TURN_DEADLINE_S','.5')
    s=main.STORE.new_session()
    with running_stub(AgentStub(TurnStream=stream)) as target:
        monkeypatch.setenv('AGENT_ADDR',target)
        result=asyncio.run(turns.run_turn(s['id'],{'kind':'message','text':'В Сочи'},uuid.uuid4().hex))
    assert result['status']==200
    assert seen['session-id']==s['id'] and seen['trace-id']
    assert 0<seen['remaining']<=.5


def test_direct_rest_cart_respects_remaining_deadline(monkeypatch):
    seen={}
    def validate(req,ctx):
        seen.update(dict(ctx.invocation_metadata()));seen['remaining']=ctx.time_remaining()
        time.sleep(.3)
        return pb.ValidateResponse(ok=True,checks_json='[]')
    s=main.STORE.new_session()
    s['state']=mock_agent._load('turn_select_bundle')['state']
    main.STORE.save_session(s)
    monkeypatch.setattr(turns,'AGENT_MODE','live')
    monkeypatch.setenv('TURN_DEADLINE_S','.12')
    with running_stub(AgentStub(Validate=validate)) as target:
        monkeypatch.setenv('AGENT_ADDR',target)
        from app.identity import COOKIE
        client=TestClient(main.app);client.cookies.set(COOKIE,s['user_id'])
        response=client.post('/api/sessions/'+s['id']+'/cart',
            json={'bundle_id':s['state']['selected_bundle_id']},headers={'Idempotency-Key':uuid.uuid4().hex})
    assert response.status_code==502
    assert seen['session-id']==s['id'] and seen['trace-id'] and seen['remaining']<=.12
    assert main.STORE.get_session(s['id'])['cart'] is None
