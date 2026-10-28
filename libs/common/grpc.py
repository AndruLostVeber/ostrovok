"""Каналы, дедлайны и контекст вызова. Содержимое сообщений не логируется."""
import asyncio
import contextvars
import json
import inspect
import os
import time
from contextlib import contextmanager

import grpc
from grpc_health.v1 import health, health_pb2, health_pb2_grpc

SCHEMA_VERSION = "1"
session_id = contextvars.ContextVar("session_id", default="")
trace_id = contextvars.ContextVar("trace_id", default="")
user_id = contextvars.ContextVar("user_id", default="")
deadline = contextvars.ContextVar("deadline", default=None)


def timeout(limit=None):
    remaining = (deadline.get() - time.monotonic()) if deadline.get() is not None else float(os.getenv("TURN_DEADLINE_S", "25"))
    return max(0.001, min(remaining, limit or remaining))


def metadata():
    return (("session-id", session_id.get()), ("trace-id", trace_id.get()), ("user-id", user_id.get()))


@contextmanager
def call_context(sid="", tid="", uid="", remaining=None):
    values = [(session_id, sid), (trace_id, tid), (user_id, uid),
              (deadline, time.monotonic() + remaining if remaining is not None else None)]
    tokens = [(var, var.set(value)) for var, value in values]
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


def channel(target, *, retries=True):
    config = {"methodConfig": [{"name": [{}], "retryPolicy": {"maxAttempts": 3,
              "initialBackoff": "0.5s", "maxBackoff": "1s", "backoffMultiplier": 2,
              "retryableStatusCodes": ["UNAVAILABLE"]}}]} if retries else {}
    return grpc.aio.insecure_channel(target, options=[("grpc.service_config", json.dumps(config)),
        ("grpc.max_receive_message_length", 8 * 1024 * 1024), ("grpc.max_send_message_length", 8 * 1024 * 1024)])


class ContextInterceptor(grpc.aio.ServerInterceptor):
    async def intercept_service(self, continuation, details):
        handler = await continuation(details)
        if handler is None:
            return None
        headers = dict(details.invocation_metadata)

        def context(ctx):
            return call_context(headers.get("session-id", ""), headers.get("trace-id", ""),
                                headers.get("user-id", ""), ctx.time_remaining())

        if handler.unary_stream:
            async def stream(request, ctx):
                with context(ctx):
                    result = handler.unary_stream(request, ctx)
                    if hasattr(result, "__aiter__"):
                        async for event in result:
                            yield event
                    else:
                        await result
            return grpc.unary_stream_rpc_method_handler(stream, request_deserializer=handler.request_deserializer,
                response_serializer=handler.response_serializer)

        async def unary(request, ctx):
            with context(ctx):
                result = handler.unary_unary(request, ctx)
                return await result if inspect.isawaitable(result) else result
        return grpc.unary_unary_rpc_method_handler(unary, request_deserializer=handler.request_deserializer,
            response_serializer=handler.response_serializer)


async def serve(register, servicer, port, readiness=None):
    from common.logging import configure
    configure()
    if readiness:
        await asyncio.to_thread(readiness)
    server = grpc.aio.server(interceptors=[ContextInterceptor()])
    register(servicer, server)
    checker = health.aio.HealthServicer()
    health_pb2_grpc.add_HealthServicer_to_server(checker, server)
    await checker.set("", health_pb2.HealthCheckResponse.SERVING)
    server.add_insecure_port(f"[::]:{port}")
    await server.start()
    async def check_database():
        while True:
            try:
                await asyncio.to_thread(readiness)
                status = health_pb2.HealthCheckResponse.SERVING
            except Exception:
                status = health_pb2.HealthCheckResponse.NOT_SERVING
            await checker.set("", status)
            await asyncio.sleep(2)
    check = asyncio.create_task(check_database()) if readiness else None
    try:
        await server.wait_for_termination()
    finally:
        if check:
            check.cancel()
            await asyncio.gather(check, return_exceptions=True)
        await server.stop(3)
