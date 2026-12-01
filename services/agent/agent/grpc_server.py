"""Поток хода агента: шаги публикуются сразу, итог — ровно один."""
import asyncio
import json
import os
import grpc
from jsonschema.exceptions import ValidationError as SchemaError
from common.grpc import SCHEMA_VERSION, serve, session_id, user_id
from common.generated import agent_pb2 as pb, agent_pb2_grpc as rpc
from common.schemas import validate_state
from agent import checks, llm
from agent.main import turn
from agent.schemas import AgentTurnRequest, TripState


class Service(rpc.AgentServicer):
    async def TurnStream(self, request, context):
        if request.schema_version != SCHEMA_VERSION:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "неизвестная версия схемы")
        try:
            state = json.loads(request.state_json)
            validate_state(state)
            if state.get("version",0)!=request.state_version:
                raise ValueError("версия не совпадает")
            ctx = json.loads(request.context_json or "{}")
            if not isinstance(ctx, dict):
                raise ValueError("контекст должен быть объектом")
            req = AgentTurnRequest(session_id=request.session_id, state=state,
                event=json.loads(request.event_json), history=ctx.get("story", ctx.get("history", [])),
                profile=ctx.get("profile", {}), context=ctx)
        except (ValueError, TypeError, SchemaError):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "неверный запрос хода")
        session_id.set(request.session_id)
        user_id.set(request.user_id)
        await llm.status()
        queue = asyncio.Queue()
        task = asyncio.create_task(turn(req, on_step=queue.put_nowait))
        waiter = None
        try:
            while not task.done() or not queue.empty():
                waiter = asyncio.create_task(queue.get())
                done, _ = await asyncio.wait([task, waiter], return_when=asyncio.FIRST_COMPLETED)
                if waiter in done:
                    step = waiter.result()
                    fields = {k: step.get(k) for k in ("node", "summary", "status", "duration_ms")}
                    extra = {k: v for k, v in step.items() if k not in {*fields, "tool"}}
                    yield pb.TurnEvent(step=pb.Step(**fields, tool=step.get("tool") or "",
                        metadata_json=json.dumps(extra), schema_version=SCHEMA_VERSION))
                else:
                    waiter.cancel()
                    await asyncio.gather(waiter, return_exceptions=True)
            try:
                result = await task
            except Exception:
                await context.abort(grpc.StatusCode.INTERNAL, "не удалось выполнить ход")
            validate_state(result.state.model_dump())
            yield pb.TurnEvent(final=pb.Final(state_json=result.state.model_dump_json(),
                messages_json=json.dumps([m.model_dump() for m in result.messages], ensure_ascii=False),
                trace_json=json.dumps([t.model_dump() for t in result.trace], ensure_ascii=False),
                llm_mode=result.llm_mode, schema_version=SCHEMA_VERSION))
        finally:
            if waiter and not waiter.done():
                waiter.cancel()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, *([waiter] if waiter else []), return_exceptions=True)

    async def Validate(self, request, context):
        if request.schema_version != SCHEMA_VERSION:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "неизвестная версия схемы")
        try:
            state = TripState.model_validate_json(request.state_json)
            results = [check for bundle in state.bundles
                       for check in checks.check_bundle(bundle.get("items", []), bool(state.brief.children_ages))]
        except (ValueError, TypeError, KeyError):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "неверное состояние")
        problems = [check["message"] for check in results if check["status"] == "fail"]
        return pb.ValidateResponse(ok=not problems, problems=problems, checks_json=json.dumps(results, ensure_ascii=False))


async def main():
    grpc_server = serve(rpc.add_AgentServicer_to_server, Service(), 50051)
    if os.getenv("TRANSPORT", "grpc") == "http":
        import uvicorn
        await asyncio.gather(grpc_server, uvicorn.Server(uvicorn.Config("agent.main:app", host="0.0.0.0", port=8001)).serve())
    else:
        await grpc_server


if __name__ == "__main__":
    asyncio.run(main())
