import asyncio
from fastmcp import Client
from common.generated import agent_pb2_grpc
from common.testing.stubs import running_service, running_stub, LlmStub, ParsingStub
from agent.grpc_server import Service
from app import main,turns
from app.mcp_server import mcp


def test_mcp_gateway_to_cart_without_client_state(monkeypatch):
    monkeypatch.setattr(turns, 'AGENT_MODE', 'live')
    with running_stub(LlmStub()) as llm, running_stub(ParsingStub()) as parsing:
        monkeypatch.setenv('LLM_ADDR', llm)
        monkeypatch.setenv('PARSING_ADDR', parsing)
        with running_service(agent_pb2_grpc.add_AgentServicer_to_server, Service()) as target:
            monkeypatch.setenv('AGENT_ADDR', target)
            async def scenario():
                from app.identity import current_user
                current_user.set(main.STORE.new_user())
                async with Client(mcp) as client:
                    tools = await client.list_tools()
                    assert {t.name for t in tools} == {'plan_trip','select'}
                    assert all('state' not in t.input_schema['properties'] for t in tools)
                    first = (await client.call_tool('plan_trip', {'idempotency_key':'mcp1','message':'к морю в ноябре из Москвы на неделю вдвоём'})).data
                    assert first['stage'] == 'destinations'
                    sid = first['session_id']
                    second = (await client.call_tool('select', {'session_id':sid,'idempotency_key':'mcp2',
                        'destination_id':first['destinations'][0]['destination_id']})).data
                    assert {b['label'] for b in second['bundles']} == {'cheapest','balanced','comfort'}
                    third = (await client.call_tool('select', {'session_id':sid,'idempotency_key':'mcp3',
                        'bundle_id':second['bundles'][1]['bundle_id']})).data
                    assert third['stage'] == 'cart'
                    assert main.STORE.get_session(sid)['cart']['ready']
                    fourth = (await client.call_tool('plan_trip', {'session_id':sid,'idempotency_key':'mcp4',
                        'message':'Что входит в пакет?'})).data
                    assert fourth['stage']=='cart' and main.STORE.get_session(sid)['cart']['ready']
                    reset = await turns.run_turn(sid,{'kind':'action','action':{'type':'reset'}},'mcp5')
                    assert reset['status']==200 and reset['body']['state']['stage']=='brief'
                    assert reset['body']['version']==fourth['version']+1
                    assert main.STORE.get_session(sid)['cart'] is None
            asyncio.run(scenario())
