import asyncio
import json
import threading
import time
from types import SimpleNamespace

import grpc
import pytest
from common.generated import llm_pb2 as pb, llm_pb2_grpc as rpc
from common.grpc import SCHEMA_VERSION, channel
from common.testing.stubs import running_service
from llm_service import provider
from llm_service.runtime import Runtime, RequestBudget, QuotaExceeded
from llm_service.server import Service, models, validator, InvalidCompletion


class RedisStub:
    def __init__(self):
        self.values = {}
        self.expiries = {}
        self.lock = asyncio.Lock()

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ex):
        self.values[key] = value
        self.expiries[key] = ex

    async def eval(self, script, count, *args):
        async with self.lock:
            keys = args[:count]
            amount = int(args[count])
            if "INCRBY" in script:
                limits = args[count+1:]
                if any(int(self.values.get(k, 0))+amount > lim for k, lim in zip(keys, limits)):
                    return 0
                for key in keys:
                    self.values[key] = int(self.values.get(key, 0)) + amount
                return 1
            for key in keys:
                self.values[key] = max(0, int(self.values.get(key, 0))+amount)
            return [self.values[k] for k in keys]


class Offline:
    async def get(self, *args):
        raise ConnectionError("private Redis URL")
    set = get
    eval = get


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(provider, "breaker", provider.Breaker())
    monkeypatch.setattr(provider, "_slots", None)
    monkeypatch.setenv("RETRY_BASE_DELAY", "0")
    monkeypatch.setenv("REDIS_URL", "")
    for name in ("FAST", "STRONG", "CHECK", "PARSE", "EXPLAIN", "ANSWER", "COMPACT", "CRITIC", "GUARD"):
        monkeypatch.delenv("LLM_MODEL_"+name, raising=False)
    monkeypatch.setenv("LLM_CHECK", "off")
    monkeypatch.setenv("LLM_SESSION_TOKENS", "100000")
    monkeypatch.setenv("LLM_DAILY_TOKENS", "1000000")


@pytest.fixture
def replies(monkeypatch):
    calls = []
    queue = []
    lock = threading.Lock()
    monkeypatch.setattr(provider, "mode", lambda: "openai")
    monkeypatch.setattr(provider, "model_name", lambda: "fast")
    class Model:
        def __init__(self, name, temperature):
            self.name, self.temperature = name, temperature
            self.max_tokens = None
            self.tools = None
        def bind(self, **kwargs):
            self.max_tokens = kwargs["max_tokens"]
            return self
        def bind_tools(self, tools):
            self.tools = tools
            return self
        def invoke(self, messages):
            with lock:
                calls.append((self.name, self.temperature, self.max_tokens, messages))
                value = queue.pop(0)
            if isinstance(value, BaseException):
                raise value
            if isinstance(value, dict):  # реплика с вызовами инструментов (задача act)
                return SimpleNamespace(**value, usage_metadata={"input_tokens": 10, "output_tokens": 5})
            return SimpleNamespace(content=value, usage_metadata={"input_tokens": 10, "output_tokens": 5})
    monkeypatch.setattr(provider, "_configured_model", Model)
    return queue, calls


def request(task="parse", **kwargs):
    return pb.CompleteRequest(task=task, messages=[pb.ChatMessage(role="human", content="Москва, два гостя")],
                              max_tokens=100, session_id="s", user_id="u", schema_version=SCHEMA_VERSION,
                              prompt_version="p1", **kwargs)


def run(service, req):
    return asyncio.run(service.run(req, validator(req.json_schema), time.monotonic()+5))


def test_schema_failure_cascades_and_counts_all_usage(replies, monkeypatch):
    queue, calls = replies
    monkeypatch.setenv("LLM_MODEL_STRONG", "strong")
    queue.extend(['{"guests":"two"}', '{"guests":2}'])
    req = request(json_schema=json.dumps({"type":"object", "properties":{"guests":{"type":"integer"}}, "required":["guests"]}))
    result = run(Service(Runtime(RedisStub())), req)
    assert [c[0] for c in calls] == ["fast", "strong"]
    assert result.text == '{"guests":2}' and result.model == "strong"
    assert result.tokens_in == 20 and result.tokens_out == 10 and result.attempts == 2
    assert req.json_schema in calls[0][3][0][1]


def test_one_model_one_call_and_invalid_output_is_not_cached(replies):
    queue, calls = replies
    queue.append('not json')
    redis = RedisStub()
    with pytest.raises(InvalidCompletion):
        run(Service(Runtime(redis)), request(json_schema='{"type":"object"}'))
    assert len(calls) == 1
    assert not redis.expiries


@pytest.mark.parametrize("task", ["parse", "compact", "guard"])
def test_deterministic_cache_has_no_provider_usage(task, replies):
    queue, calls = replies
    queue.append('{}')
    redis = RedisStub()
    service = Service(Runtime(redis))
    async def scenario():
        req = request(task)
        first = await service.run(req, None, time.monotonic()+5)
        spent = dict(service.runtime.local)
        second = await service.run(req, None, time.monotonic()+5)
        assert not first.cached and second.cached
        assert second.model == "fast" and second.attempts == 0
        assert second.tokens_in == second.tokens_out == 0
        assert service.runtime.local == spent
    asyncio.run(scenario())
    assert len(calls) == 1 and list(redis.expiries.values()) == [3600]
    assert all("Москва" not in key for key in redis.values)


@pytest.mark.parametrize("task,temperature", [("answer",0), ("explain",0), ("critic",0), ("parse",.2)])
def test_nondeterministic_or_chat_tasks_never_cache(task, temperature, replies):
    queue, calls = replies
    queue.extend(["ok", "ok"])
    service = Service(Runtime(RedisStub()))
    async def scenario():
        req = request(task, temperature=temperature)
        assert not (await service.run(req, None, time.monotonic()+5)).cached
        assert not (await service.run(req, None, time.monotonic()+5)).cached
    asyncio.run(scenario())
    assert len(calls) == 2


def test_cache_key_covers_prompt_model_schema_and_output(replies, monkeypatch):
    queue, calls = replies
    queue.extend(['{}']*6)
    service = Service(Runtime(RedisStub()))
    async def scenario():
        for field, value in [(None,None), ("prompt_version","p2"), ("json_schema",'{"type":"object"}'),
                             ("max_tokens",101), ("messages",None)]:
            req = request()
            if field == "messages":
                req.messages[0].content += "!"
            elif field:
                setattr(req, field, value)
            assert not (await service.run(req, validator(req.json_schema), time.monotonic()+5)).cached
        monkeypatch.setenv("LLM_MODEL_PARSE", "another")
        assert not (await service.run(request(), None, time.monotonic()+5)).cached
    asyncio.run(scenario())
    assert len(calls) == 6


def test_checker_is_opt_in_and_fix_invokes_strong(replies, monkeypatch):
    queue, calls = replies
    monkeypatch.setenv("LLM_MODEL_STRONG", "strong")
    monkeypatch.setenv("LLM_MODEL_CHECK", "checker")
    queue.append("draft")
    assert run(Service(Runtime(RedisStub())), request("explain")).attempts == 1
    monkeypatch.setenv("LLM_CHECK", "on")
    queue.extend(["draft", "fix: неверное число гостей", "correct", "ok"])
    result = run(Service(Runtime(RedisStub())), request("explain"))
    assert [c[0] for c in calls] == ["fast", "fast", "checker", "strong", "checker"]
    assert result.attempts == 4 and result.model == "strong"


def test_single_model_skips_same_model_checker(replies, monkeypatch):
    queue, calls = replies
    monkeypatch.setenv("LLM_CHECK", "on")
    queue.append("ok")
    assert run(Service(Runtime(RedisStub())), request("explain")).attempts == 1
    assert len(calls) == 1


def test_redis_degradation_is_explicit_without_messages_in_logs(replies, caplog):
    queue, calls = replies
    queue.extend(["ok","ok"])
    service = Service(Runtime(Offline()))
    async def scenario():
        for _ in range(2):
            assert not (await service.run(request(), None, time.monotonic()+5)).cached
    asyncio.run(scenario())
    assert len(calls) == 2
    assert "quota=local_per_replica" in caplog.text
    assert "Москва" not in caplog.text and "private Redis URL" not in caplog.text


@pytest.mark.parametrize("name,value", [("LLM_SESSION_TOKENS","100"), ("LLM_DAILY_TOKENS","100"), ("LLM_REQUEST_TOKENS","100")])
def test_limits_reject_before_provider(name, value, replies, monkeypatch):
    queue, calls = replies
    monkeypatch.setenv(name, value)
    with pytest.raises(QuotaExceeded):
        run(Service(Runtime(RedisStub())), request())
    assert not calls


def test_actual_usage_reconciles_and_reservations_are_atomic(monkeypatch):
    monkeypatch.setenv("LLM_SESSION_TOKENS", "100")
    runtime = Runtime(RedisStub())
    async def scenario():
        keys = runtime.keys("s","u")
        results = await asyncio.gather(*(runtime.reserve(keys, 60) for _ in range(4)), return_exceptions=True)
        good = [r for r in results if not isinstance(r, BaseException)]
        assert len(good) == 1
        await runtime.settle(good[0], 10)
        assert runtime.local[keys[0]] == 10
        await runtime.reserve(keys, 60)
        assert runtime.local[keys[0]] == 70
    asyncio.run(scenario())


def test_actual_larger_than_reservation_is_charged_and_blocked(monkeypatch):
    monkeypatch.setenv("LLM_SESSION_TOKENS", "100")
    runtime = Runtime(RedisStub())
    async def scenario():
        keys = runtime.keys("s","u")
        reservation = await runtime.reserve(keys, 10)
        with pytest.raises(QuotaExceeded):
            await runtime.settle(reservation, 110)
        assert runtime.local[keys[0]] == 110
        assert runtime.client.values[keys[0]] == 110
        with pytest.raises(QuotaExceeded):
            await runtime.reserve(keys, 1)
    asyncio.run(scenario())


def test_anonymous_user_cannot_reset_daily_quota_by_new_session():
    runtime = Runtime(RedisStub())
    assert runtime.keys("first", "")[1] == runtime.keys("second", "")[1]


def test_temporary_retry_and_attempts(replies):
    queue, calls = replies
    queue.extend([ConnectionError("secret"), "ok"])
    result = run(Service(Runtime(RedisStub())), request("answer"))
    assert result.attempts == 2 and len(calls) == 2


def test_permanent_error_not_retried_and_breaker_opens_after_five(replies):
    queue, calls = replies
    queue.extend([ValueError("secret")]*5)
    async def scenario():
        service = Service(Runtime(RedisStub()))
        for _ in range(5):
            with pytest.raises(ValueError):
                await service.run(request("answer"), None, time.monotonic()+5)
        with pytest.raises(provider.CircuitOpen):
            await service.run(request("answer"), None, time.monotonic()+5)
    asyncio.run(scenario())
    assert len(calls) == 5
    assert 59 <= provider.breaker.until-time.monotonic() <= 60


def test_breaker_recovers_after_cooldown_and_success_resets(replies, monkeypatch):
    queue, calls = replies
    provider.breaker.failures = 5
    provider.breaker.until = time.monotonic()-1
    queue.append("ok")
    run(Service(Runtime(RedisStub())), request("answer"))
    assert provider.breaker.failures == 0 and provider.breaker.until == 0


def test_deadline_and_cancel_keep_concurrency_slot(replies, monkeypatch):
    started, release = threading.Event(), threading.Event()
    calls = []
    monkeypatch.setenv("LLM_CONCURRENCY", "1")
    class Slow:
        def bind(self, **kwargs): return self
        def invoke(self, messages):
            calls.append(messages)
            started.set()
            release.wait(timeout=2)
            return SimpleNamespace(content="ok",usage_metadata={"input_tokens":1,"output_tokens":1})
    monkeypatch.setattr(provider, "_configured_model", lambda *args: Slow())
    async def scenario():
        service = Service(Runtime(RedisStub()))
        first = asyncio.create_task(service.run(request("answer"), None, time.monotonic()+.05))
        assert await asyncio.to_thread(started.wait, 1)
        with pytest.raises(TimeoutError): await first
        second = asyncio.create_task(service.run(request("answer"), None, time.monotonic()+1))
        await asyncio.sleep(.05)
        assert len(calls) == 1
        release.set()
        assert (await second).text == "ok"
        assert len(calls) == 2
    asyncio.run(scenario())


def test_schema_cannot_fetch_external_resources():
    with pytest.raises(ValueError): validator('{"$ref":"https://private/schema"}')
    with pytest.raises(ValueError): validator('{"$defs":{"x":{"$dynamicRef":"file:///etc/passwd"}}}')


@pytest.mark.parametrize("change,code", [
    ({"max_tokens":5000},grpc.StatusCode.RESOURCE_EXHAUSTED),
    ({"max_tokens":-1},grpc.StatusCode.INVALID_ARGUMENT),
    ({"task":"bad"},grpc.StatusCode.INVALID_ARGUMENT),
    ({"json_schema":'{"type":"bad"}'},grpc.StatusCode.INVALID_ARGUMENT),
    ({"temperature":float("nan")},grpc.StatusCode.INVALID_ARGUMENT),
])
def test_grpc_rejections_are_explicit(change, code, replies):
    queue, calls = replies
    service = Service(Runtime(RedisStub()))
    with running_service(rpc.add_LlmServicer_to_server, service) as target:
        async def scenario():
            async with channel(target, retries=False) as connection:
                req = request()
                for k,v in change.items(): setattr(req,k,v)
                with pytest.raises(grpc.aio.AioRpcError) as error:
                    await rpc.LlmStub(connection).Complete(req, timeout=2)
                assert error.value.code() == code
        asyncio.run(scenario())
    assert not calls


def test_grpc_quota_and_provider_error_do_not_expose_private_text(replies, monkeypatch):
    queue, calls = replies
    queue.append(ValueError("private key and user text"))
    with running_service(rpc.add_LlmServicer_to_server, Service(Runtime(RedisStub()))) as target:
        async def scenario():
            async with channel(target,retries=False) as conn:
                with pytest.raises(grpc.aio.AioRpcError) as error:
                    await rpc.LlmStub(conn).Complete(request(),timeout=2)
                assert error.value.code() == grpc.StatusCode.UNAVAILABLE
                assert "private" not in error.value.details()
                monkeypatch.setenv("LLM_SESSION_TOKENS","1")
                with pytest.raises(grpc.aio.AioRpcError) as error:
                    await rpc.LlmStub(conn).Complete(request(),timeout=2)
                assert error.value.code() == grpc.StatusCode.RESOURCE_EXHAUSTED
        asyncio.run(scenario())


@pytest.mark.parametrize("task", ["parse", "explain", "answer", "compact", "critic", "guard"])
def test_task_model_override(task, replies, monkeypatch):
    queue,calls = replies
    monkeypatch.setenv("LLM_MODEL_"+task.upper(), "task-model")
    queue.append("ok")
    assert run(Service(Runtime(RedisStub())),request(task)).model == "task-model"
    assert calls[0][0] == "task-model"


def test_grpc_cascade_then_cached_contract(replies, monkeypatch):
    queue,calls = replies
    monkeypatch.setenv("LLM_MODEL_STRONG","strong")
    queue.extend(["bad", '{"ok":true}'])
    with running_service(rpc.add_LlmServicer_to_server,Service(Runtime(RedisStub()))) as target:
        async def scenario():
            async with channel(target,retries=False) as conn:
                req = request(json_schema='{"type":"object"}')
                first = await rpc.LlmStub(conn).Complete(req,timeout=2)
                second = await rpc.LlmStub(conn).Complete(req,timeout=2)
                assert first.model == "strong" and first.attempts == 2
                assert first.tokens_in == 20 and first.tokens_out == 10
                assert second.cached and second.attempts == second.tokens_in == second.tokens_out == 0
        asyncio.run(scenario())
    assert len(calls) == 2


def test_agent_uses_rules_after_real_llm_quota_rejection(replies, monkeypatch):
    from agent import llm, understand
    queue,calls = replies
    monkeypatch.setenv("LLM_SESSION_TOKENS","1")
    with running_service(rpc.add_LlmServicer_to_server,Service(Runtime(RedisStub()))) as target:
        monkeypatch.setenv("LLM_ADDR",target)
        async def scenario():
            token = llm._mode.set("openai")
            try:
                result = await understand.understand("из Москвы на неделю",{},[])
                assert result.patch["origin_city"] == "MOW" and result.patch["nights"] == 7
                assert result.trace["tool"] is None and "правила" in result.trace["summary"]
            finally:
                llm._mode.reset(token)
        asyncio.run(scenario())
    assert not calls


def test_sdk_transport_errors_are_temporary():
    import httpx
    from openai import APIConnectionError
    assert provider.is_temporary(httpx.ConnectError("private"))
    assert provider.is_temporary(httpx.ReadTimeout("private"))
    assert provider.is_temporary(APIConnectionError(request=httpx.Request("GET","https://example.invalid")))
    assert not provider.is_temporary(ValueError("private"))


def test_probe_cannot_bypass_quota(replies,monkeypatch):
    queue,calls = replies
    monkeypatch.setenv("LLM_SESSION_TOKENS","1")
    with running_service(rpc.add_LlmServicer_to_server,Service(Runtime(RedisStub()))) as target:
        async def scenario():
            async with channel(target,retries=False) as conn:
                result = await rpc.LlmStub(conn).Status(pb.StatusRequest(probe=True),timeout=2)
                assert not result.ok and result.error == "QuotaExceeded"
        asyncio.run(scenario())
    assert not calls


def test_cascade_accumulates_retry_attempts_without_an_extra_retry_layer(replies,monkeypatch):
    queue,calls = replies
    monkeypatch.setenv("LLM_MODEL_STRONG","strong")
    queue.extend([ConnectionError("private"),"bad",'{}'])
    result = run(Service(Runtime(RedisStub())),request(json_schema='{"type":"object"}'))
    assert [c[0] for c in calls] == ["fast","fast","strong"]
    assert result.attempts == 3 and result.tokens_in == 20 and result.tokens_out == 10


def test_non_text_draft_is_a_validation_failure_and_can_be_corrected(replies,monkeypatch):
    queue,calls = replies
    monkeypatch.setenv("LLM_MODEL_STRONG","strong")
    queue.extend([None,"ok"])
    result = run(Service(Runtime(RedisStub())),request("explain"))
    assert result.model == "strong" and result.text == "ok" and result.attempts == 2


NONSTANDARD_JSON_RESPONSES = [
    '{"value":NaN}',
    '{"value":Infinity}',
    '{"value":-Infinity}',
    '{"value":1e309}',
    '{"value":-1e309}',
    '{"value":1,"value":2}',
    r'{"value":1,"\u0076alue":2}',
    '{"value":{"nested":NaN}}',
]


@pytest.mark.parametrize("draft", NONSTANDARD_JSON_RESPONSES)
def test_strict_json_draft_failure_invokes_strong(draft, replies, monkeypatch):
    queue,calls = replies
    monkeypatch.setenv("LLM_MODEL_STRONG","strong")
    # Широкая схема намеренно не ограничивает value: проверяем именно JSON-loader.
    queue.extend([draft,'{"value":2}'])
    result = run(Service(Runtime(RedisStub())),request(json_schema='{"type":"object"}'))
    assert [call[0] for call in calls] == ["fast","strong"]
    assert result.text == '{"value":2}' and result.model == "strong" and result.attempts == 2


@pytest.mark.parametrize("raw", [
    '{"type":"number","minimum":NaN}',
    '{"type":"number","minimum":Infinity}',
    '{"type":"number","minimum":-Infinity}',
    '{"type":"number","minimum":1e309}',
    '{"type":"number","minimum":-1e309}',
    '{"type":"number","minimum":0,"minimum":1}',
    r'{"type":"number","minimum":0,"\u006dinimum":1}',
    '{"type":"object","properties":{"x":{"minimum":NaN}}}',
])
def test_grpc_rejects_nonstandard_json_schema_before_provider(raw, replies):
    queue,calls = replies
    with running_service(rpc.add_LlmServicer_to_server,Service(Runtime(RedisStub()))) as target:
        async def scenario():
            async with channel(target,retries=False) as conn:
                with pytest.raises(grpc.aio.AioRpcError) as error:
                    await rpc.LlmStub(conn).Complete(request(json_schema=raw),timeout=2)
                assert error.value.code() == grpc.StatusCode.INVALID_ARGUMENT
        asyncio.run(scenario())
    assert not calls


@pytest.mark.parametrize("invalid", NONSTANDARD_JSON_RESPONSES)
def test_invalid_json_cached_response_is_a_miss(invalid,replies):
    queue,calls = replies
    queue.extend(['{"value":1}','{"value":2}'])
    redis = RedisStub()
    service = Service(Runtime(redis))
    async def scenario():
        req = request(json_schema='{"type":"object"}')
        assert not (await service.run(req,validator(req.json_schema),time.monotonic()+5)).cached
        key = next(iter(redis.expiries))
        redis.values[key] = json.dumps({"text":invalid,"model":"fast"})
        result = await service.run(req,validator(req.json_schema),time.monotonic()+5)
        assert not result.cached and result.text == '{"value":2}' and result.attempts == 1
        assert service.runtime.redis_ok is True
    asyncio.run(scenario())
    assert len(calls) == 2


@pytest.mark.parametrize("invalid", [
    '{"text":"{}","model":"fast","unexpected":NaN}',
    '{"text":"{}","model":"fast","unexpected":Infinity}',
    '{"text":"{}","model":"fast","unexpected":1e309}',
    '{"text":"{}","text":"{}","model":"fast"}',
    r'{"text":"{}","\u0074ext":"{}","model":"fast"}',
])
def test_nonstandard_cache_envelope_is_a_miss_not_a_redis_outage(invalid,replies,caplog):
    queue,calls = replies
    queue.extend(['{}','{}'])
    redis = RedisStub()
    service = Service(Runtime(redis))
    async def scenario():
        req = request()
        await service.run(req,None,time.monotonic()+5)
        redis.values[next(iter(redis.expiries))] = invalid
        result = await service.run(req,None,time.monotonic()+5)
        assert not result.cached and result.text == '{}'
        assert service.runtime.redis_ok is True
    asyncio.run(scenario())
    assert len(calls) == 2
    assert "redis_cache_invalid" in caplog.text and "redis_unavailable" not in caplog.text
    assert "unexpected" not in caplog.text


def test_strict_json_loader_preserves_finite_numbers_and_unique_decoded_keys():
    from llm_service.strict_json import loads
    value = loads('{"amount":9223372036854775807,"temperature":1e308,"nested":{"ok":true}}')
    assert value["amount"] == 9223372036854775807 and value["temperature"] == 1e308
    assert value["nested"] == {"ok":True}


@pytest.mark.parametrize("value",[float("nan"),float("inf"),float("-inf")])
def test_cache_writer_does_not_store_nonfinite_values(value,caplog):
    redis = RedisStub()
    runtime = Runtime(redis)
    asyncio.run(runtime.put("test-cache",{"value":value}))
    assert not redis.values
    assert "redis_cache_invalid" in caplog.text


def test_json_schema_joins_first_system_message(replies):
    # GigaChat отвечает 400 на второе system-сообщение — схема дописывается в первое
    queue, calls = replies
    queue.append('{"guests":2}')
    req = pb.CompleteRequest(task="parse", messages=[pb.ChatMessage(role="system", content="Ты разбираешь запрос."),
                                                     pb.ChatMessage(role="human", content="Москва, два гостя")],
                             json_schema='{"type":"object"}', max_tokens=100, session_id="s", user_id="u",
                             schema_version=SCHEMA_VERSION, prompt_version="p1")
    run(Service(Runtime(RedisStub())), req)
    sent = calls[0][3]
    assert [role for role, _ in sent] == ["system", "human"]
    assert sent[0][1].startswith("Ты разбираешь запрос.") and req.json_schema in sent[0][1]


TOOLS = [{"type": "function", "function": {"name": "ask_user", "description": "вопрос",
                                           "parameters": {"type": "object", "properties": {"q": {"type": "string"}}}}}]


def act_request(**kwargs):
    messages = kwargs.pop("messages", [pb.ChatMessage(role="system", content="агент"),
                                       pb.ChatMessage(role="human", content="к морю")])
    return pb.CompleteRequest(task="act", messages=messages, tools_json=kwargs.pop("tools_json", json.dumps(TOOLS)),
                              max_tokens=100, session_id="s", user_id="u", schema_version=SCHEMA_VERSION,
                              prompt_version="p1", **kwargs)


def test_tools_only_with_act():
    from llm_service.server import validate_request
    validate_request(act_request())
    with pytest.raises(ValueError):
        validate_request(act_request(tools_json=""))
    with pytest.raises(ValueError):
        validate_request(request(tools_json=json.dumps(TOOLS)))


@pytest.mark.parametrize("raw", [
    "[]",
    '{"type":"function"}',
    json.dumps([{"type": "code", "function": {"name": "x"}}]),
    json.dumps([{"type": "function", "function": {"name": "drop table"}}]),
    json.dumps([{"type": "function", "function": {"name": "x", "parameters": {"type": "bad"}}}]),
    json.dumps([TOOLS[0]] * 25),
])
def test_tools_check_rejects_bad_descriptions(raw):
    from llm_service.server import tools_check
    with pytest.raises(Exception):
        tools_check(raw)


def test_act_messages_keep_roles_and_tool_calls():
    from llm_service.server import act_messages
    call = {"id": "c1", "name": "ask_user", "args": {"q": "когда?"}}
    out = act_messages(act_request(messages=[
        pb.ChatMessage(role="system", content="агент"),
        pb.ChatMessage(role="user", content="к морю"),
        pb.ChatMessage(role="ai", content="", tool_calls_json=json.dumps([call])),
        pb.ChatMessage(role="tool", content='{"ok":true}', tool_call_id="c1"),
    ]))
    assert [type(m).__name__ for m in out] == ["SystemMessage", "HumanMessage", "AIMessage", "ToolMessage"]
    assert out[2].tool_calls[0]["name"] == "ask_user" and out[2].tool_calls[0]["args"] == {"q": "когда?"}
    assert out[3].tool_call_id == "c1"


def test_act_returns_whole_reply_without_cache(replies):
    queue, calls = replies
    reply = {"content": "", "tool_calls": [{"id": "c1", "name": "ask_user", "args": {"q": "когда?"}}]}
    queue.extend([reply, dict(reply)])
    redis = RedisStub()
    service = Service(Runtime(redis))
    first, second = run(service, act_request()), run(service, act_request())
    assert len(calls) == 2 and not first.cached and not second.cached
    assert json.loads(first.tool_calls_json) == [{"id": "c1", "name": "ask_user", "args": {"q": "когда?"}}]
    assert first.tokens_in == 10 and first.attempts == 1
