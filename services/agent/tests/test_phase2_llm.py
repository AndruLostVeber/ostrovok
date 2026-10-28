"""Контракты LLM на настоящем gRPC: task/schema, идентичность, трасса, отсутствие повторов."""
import asyncio
import json

import grpc
import pytest

from agent import llm
from agent.grpc_server import Service
from agent.schemas import TripState
from common.generated import agent_pb2, agent_pb2_grpc, llm_pb2
from common.grpc import channel
from common.testing.stubs import LlmStub, ParsingStub, running_service, running_stub


def test_tasks_schema_identity_trace_and_fallback(monkeypatch):
    def complete(request, context):
        if request.task == 'parse':
            text = json.dumps({'question': True}) if 'питание' in request.messages[-1].content else json.dumps({
                'origin_city': 'MOW', 'destination': 'Казань', 'month': 7, 'nights': 7, 'adults': 2})
        elif request.task == 'explain':
            text = json.dumps({'summary': 'Советую оптимальный вариант', **{k: {'why': ['Удобный вариант'], 'tradeoffs': []}
                for k in ('cheapest', 'balanced', 'comfort')}}, ensure_ascii=False)
        else:
            text = 'Питание указано в карточках вариантов.'
        return llm_pb2.Completion(text=text, model='test-model', tokens_in=17, tokens_out=9, cached=True, attempts=2)

    stub = LlmStub(Status=llm_pb2.StatusResponse(provider='openai', ok=True), Complete=complete)
    with running_stub(stub) as llm_target, running_stub(ParsingStub()) as parsing_target:
        monkeypatch.setenv('LLM_ADDR', llm_target)
        monkeypatch.setenv('PARSING_ADDR', parsing_target)
        monkeypatch.setenv('GUARDS_CANARY', 'rpc-unit-canary')
        with running_service(agent_pb2_grpc.add_AgentServicer_to_server, Service()) as target:
            async def scenario():
                async with channel(target) as connection:
                    client = agent_pb2_grpc.AgentStub(connection)
                    state = TripState().model_dump_json()
                    for text in ('В Казань в июле из Москвы на неделю вдвоём', 'а питание включено?'):
                        events = [e async for e in client.TurnStream(agent_pb2.TurnRequest(
                            session_id='real-session', user_id='real-user', state_json=state,
                            state_version=0, event_json=json.dumps({'kind': 'message', 'text': text}),
                            context_json=json.dumps({'summary': 'контекст-памяти', 'history': []}), schema_version='1'), timeout=10)]
                        final = events[-1].final
                        state = final.state_json
                        messages = json.loads(final.messages_json)
                        assert all(m['fallback_text'] for m in messages)
                        traces = [t for t in json.loads(final.trace_json) if t['tool'] == 'llm']
                        assert traces
                        assert all(t['model'] == 'test-model' and t['tokens_in'] == 17 and t['tokens_out'] == 9
                                   and t['cached'] and t['attempts'] == 2 for t in traces)
            asyncio.run(scenario())
    requests = [req for method, req in stub.requests if method == 'Complete']
    assert {r.task for r in requests} == {'parse', 'explain', 'answer'}
    assert all(r.session_id == 'real-session' and r.user_id == 'real-user' for r in requests)
    assert all(r.prompt_version.startswith('agent-') and r.temperature == 0 for r in requests)
    assert all(json.loads(r.json_schema)['type'] == 'object' for r in requests if r.task in ('parse', 'explain'))
    assert all('rpc-unit-canary' in r.messages[0].content and 'контекст-памяти' not in r.messages[0].content for r in requests)
    assert all('Ранее в диалоге' in r.messages[-1].content and 'контекст-памяти' in r.messages[-1].content for r in requests)


def test_agent_does_not_retry_unavailable_llm(monkeypatch):
    def unavailable(request, context):
        context.abort(grpc.StatusCode.UNAVAILABLE, 'temporary')
    stub = LlmStub(Complete=unavailable)
    with running_stub(stub) as target:
        monkeypatch.setenv('LLM_ADDR', target)
        async def scenario():
            with pytest.raises(grpc.aio.AioRpcError):
                await llm.complete([('human', 'обычный запрос')])
        asyncio.run(scenario())
    assert stub.calls['Complete'] == 1


def test_provider_errors_keep_only_safe_categories(monkeypatch):
    from agent import understand, explain
    monkeypatch.setattr(llm, 'mode', lambda: 'gigachat')
    async def complete(messages, **kwargs):
        raise RuntimeError('private-provider-detail')
    monkeypatch.setattr(llm, 'complete', complete)
    parsed = asyncio.run(understand.understand('в июле', {}, []))
    templates = {k: {'why': ['Подходит'], 'tradeoffs': [], 'risks': []} for k in explain.LABELS}
    explained = asyncio.run(explain.explain({}, {}, templates))
    assert 'private-provider-detail' not in json.dumps([parsed.trace, explained.trace])
    assert parsed.patch['month'] == 7


def test_turn_failure_streams_safe_category_and_generic_error(monkeypatch):
    from agent import main
    class FailedGraph:
        async def ainvoke(self, initial):
            raise RuntimeError("private-turn-detail")
    monkeypatch.setattr(main, "GRAPH", FailedGraph())
    with running_stub(LlmStub()) as llm_target:
        monkeypatch.setenv("LLM_ADDR", llm_target)
        with running_service(agent_pb2_grpc.add_AgentServicer_to_server, Service()) as target:
            async def scenario():
                events = []
                async with channel(target) as connection:
                    with pytest.raises(grpc.aio.AioRpcError) as error:
                        async for event in agent_pb2_grpc.AgentStub(connection).TurnStream(agent_pb2.TurnRequest(
                                session_id="failure", state_json=TripState().model_dump_json(),
                                event_json='{"kind":"start"}', schema_version="1"), timeout=3):
                            events.append(event)
                assert error.value.details() == "не удалось выполнить ход"
                assert any(e.step.status == "error" and "RuntimeError" in e.step.summary for e in events)
                assert "private-turn-detail" not in str(events) + error.value.details()
            asyncio.run(scenario())


def test_cached_completion_preserves_zero_provider_attempts_in_trace(monkeypatch):
    from agent.main import turn
    from agent.schemas import AgentTurnRequest
    monkeypatch.setattr(llm, "mode", lambda: "openai")
    stub = LlmStub(Complete=llm_pb2.Completion(text='{"month":11}', model="cached-model", cached=True, attempts=0))
    with running_stub(stub) as target:
        monkeypatch.setenv("LLM_ADDR", target)
        response = asyncio.run(turn(AgentTurnRequest(session_id="cache", event={"kind": "message", "text": "в ноябре"})))
    trace = next(step for step in response.trace if step.tool == "llm")
    assert trace.cached and trace.model == "cached-model" and trace.attempts == 0
    assert stub.calls["Complete"] == 1
