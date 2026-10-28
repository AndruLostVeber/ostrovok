import asyncio
from fastmcp import Client
from common.generated import agent_pb2_grpc
from common.testing.stubs import running_service, running_stub, LlmStub, ParsingStub
from agent.grpc_server import Service
from app import main
from app.mcp_server import mcp


def test_mcp_gateway_to_cart_without_client_state(monkeypatch):
    monkeypatch.setattr(main, 'AGENT_MODE', 'live')
    with running_stub(LlmStub()) as llm, running_stub(ParsingStub()) as parsing:
        monkeypatch.setenv('LLM_ADDR', llm)
        monkeypatch.setenv('PARSING_ADDR', parsing)
        with running_service(agent_pb2_grpc.add_AgentServicer_to_server, Service()) as target:
            monkeypatch.setenv('AGENT_ADDR', target)
            async def scenario():
                async with Client(mcp) as client:
                    tools = await client.list_tools()
                    assert {t.name for t in tools} == {'plan_trip','select'}
                    assert all('state' not in t.input_schema['properties'] for t in tools)
                    first = (await client.call_tool('plan_trip', {'message':'к морю в ноябре из Москвы на неделю вдвоём'})).data
                    assert first['stage'] == 'destinations'
                    sid = first['session_id']
                    second = (await client.call_tool('select', {'session_id':sid,
                        'destination_id':first['destinations'][0]['destination_id']})).data
                    assert {b['label'] for b in second['bundles']} == {'cheapest','balanced','comfort'}
                    third = (await client.call_tool('select', {'session_id':sid,
                        'bundle_id':second['bundles'][1]['bundle_id']})).data
                    assert third['stage'] == 'cart'
                    assert main.STORE.get_session(sid)['cart']['ready']
            asyncio.run(scenario())
