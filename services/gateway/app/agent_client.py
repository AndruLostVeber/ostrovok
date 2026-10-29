"""Gateway вызывает поток хода и проверку агента только по gRPC."""
import json
import os
from common.grpc import SCHEMA_VERSION, channel, metadata, timeout
from common.generated import agent_pb2 as pb, agent_pb2_grpc as rpc


async def turn(request, on_step=None):
    async with channel(os.getenv("AGENT_ADDR", "agent:50051")) as connection:
        final = None
        async for event in rpc.AgentStub(connection).TurnStream(pb.TurnRequest(session_id=request["session_id"],
                user_id=request.get("user_id", ""), state_json=json.dumps(request["state"]),
                state_version=request["state"].get("version", 0), event_json=json.dumps(request["event"]),
                context_json=json.dumps({"user_id": request.get("user_id", ""), "session_id": request["session_id"], "history": request.get("history", []), "profile": request.get("profile", {}), "summary": request.get("summary", "")}),
                schema_version=SCHEMA_VERSION), timeout=timeout(), metadata=metadata()):
            if event.WhichOneof("event") == "step" and on_step:
                await on_step(event.step)
            elif event.WhichOneof("event") == "final":
                if final is not None:
                    raise ValueError("повторный итог хода")
                final = {"state": json.loads(event.final.state_json), "messages": json.loads(event.final.messages_json),
                         "trace": json.loads(event.final.trace_json), "llm_mode": event.final.llm_mode}
        if final is None:
            raise ValueError("агент не вернул итог")
        return final


async def validate(bundle, brief):
    async with channel(os.getenv("AGENT_ADDR", "agent:50051")) as connection:
        reply = await rpc.AgentStub(connection).Validate(pb.ValidateRequest(
            state_json=json.dumps({"brief": brief, "bundles": [bundle]}), schema_version=SCHEMA_VERSION), timeout=timeout(3), metadata=metadata())
    return {"ok": reply.ok, "checks": json.loads(reply.checks_json)}
