import asyncio
from common.generated import guards_pb2 as pb, guards_pb2_grpc as rpc
from common.grpc import channel
from common.testing.stubs import running_service
from guards_service.server import Service


def test_guards_grpc_normalizes_without_network():
    with running_service(rpc.add_GuardsServicer_to_server, Service()) as target:
        async def scenario():
            async with channel(target) as connection:
                result = await rpc.GuardsStub(connection).CheckInput(pb.InputRequest(text='Сочи\u200b'), timeout=3)
                assert result.sanitized_text == 'Сочи' and result.verdict == pb.SANITIZE
        asyncio.run(scenario())
