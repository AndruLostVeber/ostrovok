"""Начальная gRPC-проверка: нормализация и ограничение длины."""
import asyncio
import time
from common.grpc import serve
from common.generated import guards_pb2 as pb, guards_pb2_grpc as rpc
from common.sanitize import normalize


class Service(rpc.GuardsServicer):
    async def CheckInput(self, request, context):
        started = time.perf_counter()
        text = normalize(request.text)
        return pb.InputVerdict(verdict=pb.SANITIZE if text != request.text else pb.ALLOW,
            sanitized_text=text, policy_version="foundation-1", latency_ms=int((time.perf_counter()-started)*1000))

    async def CheckOutput(self, request, context):
        return pb.OutputVerdict(verdict=pb.ALLOW, messages_json=request.messages_json, policy_version="foundation-1")

    async def Status(self, request, context):
        return pb.StatusResponse(ok=True, policy_version="foundation-1", classifier="off", llm=False)


if __name__ == "__main__":
    asyncio.run(serve(rpc.add_GuardsServicer_to_server, Service(), 50055))
