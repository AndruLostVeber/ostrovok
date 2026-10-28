"""Заготовка памяти: Gateway использует собственную историю до трека memory."""
import asyncio
from common.grpc import SCHEMA_VERSION, serve
from common.generated import memory_pb2 as pb, memory_pb2_grpc as rpc


class Service(rpc.MemoryServicer):
    async def Context(self, request, context):
        return pb.ContextResponse(stale=True)

    async def Profile(self, request, context):
        return pb.ProfileResponse(profile_json="{}", schema_version=SCHEMA_VERSION)

    async def SimilarTrips(self, request, context):
        return pb.SimilarResponse(trips_json="[]", schema_version=SCHEMA_VERSION)

    async def Append(self, request, context):
        return pb.Ack(ok=True)

    async def Remember(self, request, context):
        return pb.Ack(ok=True)

    async def Forget(self, request, context):
        return pb.Ack(ok=True)

    async def Reset(self, request, context):
        return pb.Ack(ok=True)


if __name__ == "__main__":
    asyncio.run(serve(rpc.add_MemoryServicer_to_server, Service(), 50054))
