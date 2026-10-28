"""Тонкий клиент LLM; ключи и провайдеры находятся только в llm-сервисе."""
import contextvars
import os
from common.grpc import SCHEMA_VERSION, channel, metadata, session_id, user_id, timeout
from common.generated import llm_pb2 as pb, llm_pb2_grpc as rpc
from common.json import extract_json

_mode = contextvars.ContextVar("llm_mode", default="none")


def mode():
    return _mode.get()


async def status():
    try:
        async with channel(os.getenv("LLM_ADDR", "llm:50053")) as connection:
            reply = await rpc.LlmStub(connection).Status(pb.StatusRequest(), timeout=timeout(min(.3,timeout()*.25)), metadata=metadata())
        _mode.set(reply.provider if reply.ok else "none")
        return {"provider": mode(), "model": reply.model or None, "ok": reply.ok,
                "latency_ms": reply.latency_ms, "error": reply.error or None}
    except Exception:
        _mode.set("none")
        return {"provider": "none", "model": None, "ok": False, "latency_ms": None, "error": "LLM недоступен"}


async def complete(messages, *, task="parse", json_schema="", max_tokens=2000):
    messages = [("human", messages)] if isinstance(messages, str) else messages
    async with channel(os.getenv("LLM_ADDR", "llm:50053")) as connection:
        result = await rpc.LlmStub(connection).Complete(pb.CompleteRequest(task=task,
            messages=[pb.ChatMessage(role=role, content=content) for role, content in messages],
            json_schema=json_schema, max_tokens=max_tokens, session_id=session_id.get(), user_id=user_id.get(),
            schema_version=SCHEMA_VERSION), timeout=timeout(min(8,timeout()*.6)), metadata=metadata())
    return result.text
