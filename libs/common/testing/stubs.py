"""Настраиваемые gRPC-соседи для изолированных тестов сервисов."""
import asyncio
import atexit
import json
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import grpc
from common.grpc import SCHEMA_VERSION, ContextInterceptor
from common.generated import (agent_pb2, agent_pb2_grpc, parsing_pb2, parsing_pb2_grpc,
    llm_pb2, llm_pb2_grpc, memory_pb2, memory_pb2_grpc, guards_pb2, guards_pb2_grpc)


class Scripted:
    def __init__(self, **responses):
        self.responses = responses
        self.calls = Counter()
        self.requests = []

    def __getattr__(self, method):
        def call(request, context):
            self.calls[method] += 1
            self.requests.append((method, request))
            value = self.responses[method]
            return value(request, context) if callable(value) else value
        return call


class AgentStub(Scripted):
    def __init__(self, **responses):
        super().__init__(TurnStream=lambda req, ctx: iter([agent_pb2.TurnEvent(final=agent_pb2.Final(
            state_json=req.state_json, messages_json='[{"text":"готово","blocks":[]}]', trace_json="[]",
            llm_mode="none", schema_version=SCHEMA_VERSION))]),
            Validate=agent_pb2.ValidateResponse(ok=True, checks_json="[]"))
        self.responses.update(responses)


class ParsingStub(Scripted):
    def __init__(self, **responses):
        from travel_mcp.grpc_server import METHODS
        super().__init__(**{name: self.catalog(name) for name in METHODS})
        self.responses.update(responses)

    @staticmethod
    def catalog(method):
        def call(request, context):
            from travel_mcp.grpc_server import dispatch
            data = dispatch(method, json.loads(request.params_json or "{}"))
            return parsing_pb2.Result(data_json=json.dumps(data, ensure_ascii=False), schema_version=SCHEMA_VERSION)
        return call


class LlmStub(Scripted):
    def __init__(self, **responses):
        super().__init__(Status=llm_pb2.StatusResponse(provider="none", ok=True),
                         Complete=llm_pb2.Completion(text="{}", model="stub", attempts=1))
        self.responses.update(responses)


class MemoryStub(Scripted):
    def __init__(self, **responses):
        super().__init__(Context=memory_pb2.ContextResponse(stale=True), Profile=memory_pb2.ProfileResponse(profile_json="{}"),
            Append=memory_pb2.Ack(ok=True), Remember=memory_pb2.Ack(ok=True), Forget=memory_pb2.Ack(ok=True),
            Reset=memory_pb2.Ack(ok=True), SimilarTrips=memory_pb2.SimilarResponse(trips_json="[]"),
            Merge=memory_pb2.Ack(ok=True))
        self.responses.update(responses)


class GuardsStub(Scripted):
    def __init__(self, **responses):
        super().__init__(CheckInput=lambda req, ctx: guards_pb2.InputVerdict(sanitized_text=req.text,policy_version="stub"),
            CheckOutput=lambda req, ctx: guards_pb2.OutputVerdict(messages_json=req.messages_json,policy_version="stub"),
            Status=guards_pb2.StatusResponse(ok=True))
        self.responses.update(responses)


REGISTERS = {AgentStub: agent_pb2_grpc.add_AgentServicer_to_server,
            ParsingStub: parsing_pb2_grpc.add_ParsingServicer_to_server,
            LlmStub: llm_pb2_grpc.add_LlmServicer_to_server,
            MemoryStub: memory_pb2_grpc.add_MemoryServicer_to_server,
            GuardsStub: guards_pb2_grpc.add_GuardsServicer_to_server}


@contextmanager
def running_stub(stub):
    server = grpc.server(ThreadPoolExecutor(max_workers=8))
    REGISTERS[type(stub)](stub, server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    try:
        yield f"127.0.0.1:{port}"
    finally:
        server.stop(0).wait()


@contextmanager
def running_service(register, service):
    """Настоящий aio-сервер в отдельном loop, клиент может жить в TestClient."""
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    state = {}

    async def start():
        server = grpc.aio.server(interceptors=[ContextInterceptor()])
        register(service, server)
        state["port"] = server.add_insecure_port("127.0.0.1:0")
        await server.start()
        state["server"] = server

    def run():
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(start())
        except Exception as exc:
            state["error"] = exc
        finally:
            ready.set()
        if "server" in state:
            loop.run_forever()
        loop.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    if not ready.wait(10):
        raise TimeoutError("gRPC-сервер не запустился")
    if "error" in state:
        raise state["error"]
    try:
        yield f"127.0.0.1:{state['port']}"
    finally:
        asyncio.run_coroutine_threadsafe(state["server"].stop(0), loop).result(timeout=10)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=10)


class CatalogProxy:
    """Синхронный клиент тестового parsing; агент не импортирует каталог соседа."""
    _manager = None
    _target = None

    @property
    def target(self):
        if self._target is None:
            self._manager = running_stub(ParsingStub())
            self._target = self._manager.__enter__()
            atexit.register(self._manager.__exit__, None, None, None)
        return self._target

    def __getattr__(self, method):
        from agent.tools import METHODS
        fields = {"search_transport": ["origin_id", "destination_id", "date_out", "nights", "adults", "children"],
            "search_hotels": ["destination_id", "check_in", "nights", "adults", "children_ages", "pets"],
            "search_transfers": ["destination_id"], "get_climate": ["destination_id", "month"],
            "get_visa_rule": ["country_code"]}

        def call(*args, **kwargs):
            params = {**dict(zip(fields.get(method, []), args)), **kwargs}
            with grpc.insecure_channel(self.target) as connection:
                result = getattr(parsing_pb2_grpc.ParsingStub(connection), METHODS[method])(
                    parsing_pb2.Query(params_json=json.dumps(params), schema_version=SCHEMA_VERSION), timeout=10)
            return json.loads(result.data_json)
        return call


catalog = CatalogProxy()
