"""gRPC-граница провайдера LLM."""
import asyncio
import grpc
from common.grpc import SCHEMA_VERSION, serve
from common.generated import llm_pb2 as pb, llm_pb2_grpc as rpc
from llm_service import provider

TASKS = {"parse", "explain", "answer", "compact", "critic", "guard"}


class Service(rpc.LlmServicer):
    async def Complete(self, request, context):
        if request.schema_version != SCHEMA_VERSION or request.task not in TASKS:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "неизвестная задача или версия схемы")
        if provider.mode() == "none":
            await context.abort(grpc.StatusCode.UNAVAILABLE, "LLM не подключён")
        text = await provider.complete([(m.role, m.content) for m in request.messages], max_tokens=request.max_tokens)
        return pb.Completion(text=text, model=provider.model_name() or "", **provider.usage.get(), schema_version=SCHEMA_VERSION)

    async def Status(self, request, context):
        result = await provider.status() if request.probe else {"provider": provider.mode(), "model": provider.model_name(), "ok": True}
        return pb.StatusResponse(provider=result["provider"], model=result.get("model") or "", ok=result["ok"],
                                 error=result.get("error") or "", latency_ms=result.get("latency_ms") or 0)


if __name__ == "__main__":
    asyncio.run(serve(rpc.add_LlmServicer_to_server, Service(), 50053))
