"""gRPC-инструменты каталога. Блокирующий каталог работает в пуле потоков."""
import asyncio
import json
from datetime import datetime, timezone
import grpc
from common.grpc import SCHEMA_VERSION, serve
from common.generated import parsing_pb2 as pb, parsing_pb2_grpc as rpc
from travel_mcp import catalog
from travel_mcp import offer_store

METHODS = {"ListOrigins": "list_origins", "SearchDestinations": "search_destinations",
           "SearchTransport": "search_transport", "SearchHotels": "search_hotels",
           "SearchTransfers": "search_transfers", "GetClimate": "get_climate", "GetVisaRule": "get_visa_rule",
           "SourceStats": "source_stats"}


def dispatch(method, params):
    if method == "ListOrigins":
        return [{"id": o["id"], "name": o["name"], "tz": o["tz"]} for o in catalog.origins().values()]
    if method == "SourceStats":
        return {"sources": [{"name": "ostrovok", "live": False}, {"name": "osm", "live": False},
                            {"name": "synthetic", "live": False}]}
    return getattr(catalog, METHODS[method])(**params)


def source_names(data):
    found = set()
    if isinstance(data, dict):
        if data.get("source") in {"osm", "synthetic", "aviasales", "aviasales_calendar", "ostrovok"}:
            found.add(data["source"])
        for value in data.values():
            found.update(source_names(value))
    elif isinstance(data, list):
        for value in data:
            found.update(source_names(value))
    return found


class Service(rpc.ParsingServicer):
    async def query(self, method, request, context):
        if request.schema_version != SCHEMA_VERSION:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "неизвестная версия схемы")
        try:
            params = json.loads(request.params_json or "{}")
            if not isinstance(params, dict):
                raise ValueError("параметры должны быть объектом")
            result = await asyncio.to_thread(dispatch, method, params)
        except (TypeError, ValueError, KeyError):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "неверные параметры поиска")
        stamp = datetime.now(timezone.utc).isoformat()
        names = source_names(result) or {"open_meteo" if method == "GetClimate" else
            "seed" if method in {"ListOrigins", "GetVisaRule", "SourceStats"} else "synthetic"}
        return pb.Result(data_json=json.dumps(result, ensure_ascii=False), schema_version=SCHEMA_VERSION,
            sources_used=[pb.SourceUsed(source=name, live=False, fetched_at=stamp) for name in sorted(names)],
            fetched_at=stamp)


def handler(name):
    async def call(self, request, context):
        return await self.query(name, request, context)
    return call


for method in METHODS:
    setattr(Service, method, handler(method))

def readiness(store):
    with store.transaction() as connection:
        from sqlalchemy import text
        connection.execute(text('select 1'))


if __name__ == "__main__":
    from pathlib import Path
    from common.db import migrate
    migrate(Path(__file__).resolve().parents[1], 'parsing')
    store = offer_store.connect()
    if not offer_store.covered_routes(store):
        offer_store.load_json(store, catalog.DATA_DIR)
    asyncio.run(serve(rpc.add_ParsingServicer_to_server, Service(), 50052, readiness=lambda: readiness(store)))
