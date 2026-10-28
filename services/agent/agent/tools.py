"""gRPC-клиент parsing. Каждый законченный вызов сразу попадает в трассу."""
import json
import os
import time
from common.grpc import SCHEMA_VERSION, channel, metadata, timeout
from common.generated import parsing_pb2 as pb, parsing_pb2_grpc as rpc

METHODS = {"list_origins": "ListOrigins", "search_destinations": "SearchDestinations",
           "search_transport": "SearchTransport", "search_hotels": "SearchHotels",
           "search_transfers": "SearchTransfers", "get_climate": "GetClimate", "get_visa_rule": "GetVisaRule"}


class Tools:
    def __init__(self, trace):
        self.trace = trace

    async def __aenter__(self):
        self.connection = channel(os.getenv("PARSING_ADDR", "parsing:50052"))
        self.client = rpc.ParsingStub(self.connection)
        return self

    async def __aexit__(self, *exc):
        await self.connection.close()

    async def call(self, node, name, summary, **args):
        started, status = time.perf_counter(), "ok"
        sources = []
        try:
            result = await getattr(self.client, METHODS[name])(pb.Query(params_json=json.dumps(args),
                schema_version=SCHEMA_VERSION), timeout=timeout(20), metadata=metadata())
            sources = [{"source": s.source, "live": s.live, "stale": s.stale, "fetched_at": s.fetched_at}
                       for s in result.sources_used]
            return json.loads(result.data_json)
        except Exception:
            status = "error"
            raise
        finally:
            self.trace.append({"node": node, "tool": name, "summary": summary, "status": status,
                               "duration_ms": int((time.perf_counter() - started) * 1000), "sources_used": sources})
