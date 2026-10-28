"""Один контекст и остаток дедлайна для TurnStream и Validate."""
import asyncio
import json
import time
from common.generated import agent_pb2 as pb
from common.testing.stubs import AgentStub,running_stub
from app import main,mock_agent


def test_cart_validation_keeps_turn_metadata_and_remaining_deadline(monkeypatch):
    seen = {}
    def turn(req,ctx):
        seen['turn'] = dict(ctx.invocation_metadata())
        time.sleep(.08)
        return iter([pb.TurnEvent(final=pb.Final(state_json=req.state_json,messages_json='[]',trace_json='[]'))])
    def validate(req,ctx):
        seen['validate'] = dict(ctx.invocation_metadata())
        seen['remaining'] = ctx.time_remaining()
        time.sleep(.08)
        return pb.ValidateResponse(ok=True,checks_json='[]')
    monkeypatch.setattr(main,'AGENT_MODE','live')
    monkeypatch.setenv('TURN_DEADLINE_S','.12')
    s = main.STORE.new_session()
    s['state'] = mock_agent._load('turn_select_bundle')['state']
    with running_stub(AgentStub(TurnStream=turn,Validate=validate)) as target:
        monkeypatch.setenv('AGENT_ADDR',target)
        started = time.monotonic()
        asyncio.run(main._turn(s,{'kind':'action','action':{'type':'select_bundle','bundle_id':s['state']['selected_bundle_id']}}))
        elapsed = time.monotonic()-started
    assert seen['turn']['session-id']==s['id']==seen['validate']['session-id']
    assert seen['turn']['trace-id']==seen['validate']['trace-id'] and seen['turn']['trace-id']
    assert seen['remaining']<.07 and elapsed<.17


def test_direct_rest_cart_has_context(monkeypatch):
    from fastapi.testclient import TestClient
    seen = {}
    def validate(req,ctx):
        seen.update(dict(ctx.invocation_metadata()))
        return pb.ValidateResponse(ok=True,checks_json='[]')
    s = main.STORE.new_session()
    s['state'] = mock_agent._load('turn_select_bundle')['state']
    main.STORE.save_session(s)
    monkeypatch.setattr(main,'AGENT_MODE','live')
    with running_stub(AgentStub(Validate=validate)) as target:
        monkeypatch.setenv('AGENT_ADDR',target)
        response = TestClient(main.app).post('/api/sessions/'+s['id']+'/cart',json={'bundle_id':s['state']['selected_bundle_id']})
    assert response.status_code==200
    assert seen['session-id']==s['id'] and seen['trace-id']
