import asyncio
from common.testing.stubs import AgentStub, running_stub
from app import agent_client


def test_gateway_uses_grpc_agent(monkeypatch):
    stub = AgentStub()
    with running_stub(stub) as target:
        monkeypatch.setenv('AGENT_ADDR', target)
        reply = asyncio.run(agent_client.turn({'session_id':'s', 'state':{}, 'event':{'kind':'start'}}))
    assert reply['messages'][0]['text'] == 'готово'
    assert stub.calls['TurnStream'] == 1
