import asyncio
import json
from common.generated import agent_pb2 as pb, agent_pb2_grpc as rpc
from common.grpc import channel, SCHEMA_VERSION
from common.testing.stubs import running_service, running_stub, LlmStub, ParsingStub
from agent.grpc_server import Service
from agent.schemas import TripState


def test_agent_stream_and_validate_without_database(monkeypatch):
    monkeypatch.delenv('DATABASE_URL', raising=False)
    with running_stub(LlmStub()) as llm, running_stub(ParsingStub()) as parsing:
        monkeypatch.setenv('LLM_ADDR', llm)
        monkeypatch.setenv('PARSING_ADDR', parsing)
        with running_service(rpc.add_AgentServicer_to_server, Service()) as target:
            async def scenario():
                async with channel(target) as connection:
                    events = [event async for event in rpc.AgentStub(connection).TurnStream(pb.TurnRequest(
                        session_id='s', state_json=TripState().model_dump_json(), event_json='{"kind":"message","text":"из Москвы"}',
                        schema_version=SCHEMA_VERSION), timeout=5)]
                    assert sum(e.HasField('final') for e in events) == 1
                    assert any(e.HasField('step') for e in events)
                    assert sum(e.HasField('step') for e in events) == len(json.loads(events[-1].final.trace_json))
                    assert json.loads(events[-1].final.state_json)['stage'] == 'brief'
                    result = await rpc.AgentStub(connection).Validate(pb.ValidateRequest(
                        state_json=TripState().model_dump_json(), schema_version=SCHEMA_VERSION), timeout=3)
                    assert result.ok
            asyncio.run(scenario())


def test_agent_rejects_invalid_state_and_context(monkeypatch):
    import grpc
    import pytest
    with running_service(rpc.add_AgentServicer_to_server, Service()) as target:
        async def scenario():
            async with channel(target) as connection:
                for state, context in [('{"stage":"bad"}', '{}'), (TripState().model_dump_json(), '[]')]:
                    with pytest.raises(grpc.aio.AioRpcError) as error:
                        async for _ in rpc.AgentStub(connection).TurnStream(pb.TurnRequest(
                            state_json=state, context_json=context, event_json='{"kind":"start"}',
                            schema_version=SCHEMA_VERSION), timeout=3):
                            pass
                    assert error.value.code() == grpc.StatusCode.INVALID_ARGUMENT
        asyncio.run(scenario())


def test_steps_arrive_before_final(monkeypatch):
    import threading
    from agent import grpc_server
    from agent.schemas import AgentTurnResponse
    finished = threading.Event()

    async def slow_turn(req, on_step=None):
        on_step({'node':'search', 'tool':'search_hotels', 'summary':'Ищу отели', 'status':'ok', 'duration_ms':1})
        await asyncio.sleep(.4)
        finished.set()
        return AgentTurnResponse(messages=[{'text':'Готово'}], state=req.state, trace=[], llm_mode='none')

    monkeypatch.setattr(grpc_server, 'turn', slow_turn)
    with running_stub(LlmStub()) as llm:
        monkeypatch.setenv('LLM_ADDR', llm)
        with running_service(rpc.add_AgentServicer_to_server, Service()) as target:
            async def scenario():
                async with channel(target) as connection:
                    stream = rpc.AgentStub(connection).TurnStream(pb.TurnRequest(session_id='s',
                        state_json=TripState().model_dump_json(), event_json='{"kind":"start"}',
                        schema_version=SCHEMA_VERSION), timeout=3)
                    first = await stream.read()
                    assert first.HasField('step') and not finished.is_set()
                    last = await stream.read()
                    assert last.HasField('final') and finished.is_set()
            asyncio.run(scenario())


def test_grpc_refreshes_llm_in_each_request(monkeypatch):
    from common.generated import llm_pb2
    stub = LlmStub(Status=llm_pb2.StatusResponse(provider='gigachat', ok=True),
                   Complete=llm_pb2.Completion(text='{"origin_city":"MOW"}', model='stub', attempts=1))
    with running_stub(stub) as llm, running_stub(ParsingStub()) as parsing:
        monkeypatch.setenv('LLM_ADDR', llm)
        monkeypatch.setenv('PARSING_ADDR', parsing)
        with running_service(rpc.add_AgentServicer_to_server,Service()) as target:
            async def scenario():
                async with channel(target) as connection:
                    for _ in range(2):
                        events = [event async for event in rpc.AgentStub(connection).TurnStream(pb.TurnRequest(
                            session_id='s',state_json=TripState().model_dump_json(),
                            event_json='{"kind":"message","text":"из Москвы"}',
                            schema_version=SCHEMA_VERSION),timeout=5)]
                        assert events[-1].final.llm_mode == 'gigachat'
            asyncio.run(scenario())
            assert stub.calls['Status'] == 2
            assert stub.calls['Complete'] >= 2


def test_slow_llm_leaves_time_for_rules_and_final(monkeypatch):
    import time
    from common.generated import llm_pb2
    def slow(request,context):
        time.sleep(.7)
        return llm_pb2.Completion(text='{}')
    stub = LlmStub(Status=llm_pb2.StatusResponse(provider='gigachat',ok=True),Complete=slow)
    with running_stub(stub) as llm,running_stub(ParsingStub()) as parsing:
        monkeypatch.setenv('LLM_ADDR',llm);monkeypatch.setenv('PARSING_ADDR',parsing)
        with running_service(rpc.add_AgentServicer_to_server,Service()) as target:
            async def scenario():
                async with channel(target) as connection:
                    events = [event async for event in rpc.AgentStub(connection).TurnStream(pb.TurnRequest(session_id='s',
                        state_json=TripState().model_dump_json(),event_json='{"kind":"message","text":"из Москвы"}',
                        schema_version=SCHEMA_VERSION),timeout=.5)]
                    assert events[-1].HasField('final')
                    assert json.loads(events[-1].final.state_json)['brief']['origin_city']=='MOW'
            asyncio.run(scenario())
