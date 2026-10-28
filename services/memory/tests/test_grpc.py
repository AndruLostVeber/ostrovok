import asyncio
from common.generated import memory_pb2 as pb, memory_pb2_grpc as rpc
from common.grpc import channel
from common.testing.stubs import running_service
from memory_service.server import Service


def test_memory_grpc_stale_context():
    with running_service(rpc.add_MemoryServicer_to_server, Service()) as target:
        async def scenario():
            async with channel(target) as connection:
                client = rpc.MemoryStub(connection)
                assert (await client.Context(pb.ContextRequest(session_id='s'), timeout=3)).stale
                assert (await client.Append(pb.AppendRequest(session_id='s', message_id='m'), timeout=3)).ok
        asyncio.run(scenario())
