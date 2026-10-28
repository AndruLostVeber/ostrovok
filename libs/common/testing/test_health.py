import asyncio
from grpc_health.v1 import health, health_pb2, health_pb2_grpc
from common.grpc import channel
from common.testing.stubs import running_service


def test_health_check_and_watch_through_interceptor():
    checker = health.aio.HealthServicer()
    with running_service(health_pb2_grpc.add_HealthServicer_to_server, checker) as target:
        async def scenario():
            async with channel(target) as connection:
                client = health_pb2_grpc.HealthStub(connection)
                result = await client.Check(health_pb2.HealthCheckRequest(), timeout=3)
                assert result.status == health_pb2.HealthCheckResponse.SERVING
                stream = client.Watch(health_pb2.HealthCheckRequest(), timeout=3)
                first = await stream.read()
                assert first.status == health_pb2.HealthCheckResponse.SERVING
                stream.cancel()
        asyncio.run(scenario())
