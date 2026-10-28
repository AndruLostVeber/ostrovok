import asyncio
import json
from common.generated import parsing_pb2 as pb, parsing_pb2_grpc as rpc
from common.grpc import channel, SCHEMA_VERSION
from common.testing.stubs import running_service
from travel_mcp.grpc_server import Service


def test_parsing_grpc_catalog_and_registry():
    with running_service(rpc.add_ParsingServicer_to_server, Service()) as target:
        async def scenario():
            async with channel(target) as connection:
                client = rpc.ParsingStub(connection)
                result = await client.ListOrigins(pb.Query(schema_version=SCHEMA_VERSION), timeout=3)
                assert any(o['id'] == 'MOW' for o in json.loads(result.data_json))
                result = await client.SourceStats(pb.Query(schema_version=SCHEMA_VERSION), timeout=3)
                assert next(s for s in json.loads(result.data_json)['sources'] if s['name'] == 'ostrovok')['live'] is False
        asyncio.run(scenario())
