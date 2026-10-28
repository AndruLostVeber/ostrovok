import asyncio
from common.generated import llm_pb2 as pb, llm_pb2_grpc as rpc
from common.grpc import channel
from common.testing.stubs import running_service
from llm_service.server import Service


def test_llm_grpc_without_keys(monkeypatch):
    monkeypatch.delenv('GIGACHAT_CREDENTIALS', raising=False)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    with running_service(rpc.add_LlmServicer_to_server, Service()) as target:
        async def scenario():
            async with channel(target) as connection:
                result = await rpc.LlmStub(connection).Status(pb.StatusRequest(), timeout=3)
                assert result.provider == 'none' and result.ok
        asyncio.run(scenario())
