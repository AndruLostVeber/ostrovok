"""Повторы только временных ошибок, в пределах общего дедлайна."""
import asyncio
import os
import random
import time


def temporary(exc):
    import grpc
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    if isinstance(exc, grpc.RpcError):
        return exc.code() == grpc.StatusCode.UNAVAILABLE
    code = getattr(exc, "code", None)
    if not isinstance(code, int):
        code = getattr(getattr(exc, "response", None), "status_code", None)
    return code == 429 or isinstance(code, int) and code >= 500


def _delay(attempt, delays, deadline):
    pause = delays[min(attempt, len(delays) - 1)] * float(os.getenv("RETRY_BASE_DELAY", "1")) * random.uniform(.8, 1.2)
    if deadline is not None and time.monotonic() + pause >= deadline:
        return None
    return pause


def retry(fn, attempts=3, delays=(.5, 1), retry_on=temporary, deadline=None, on_retry=None):
    for attempt in range(attempts):
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("истёк дедлайн")
        try:
            return fn()
        except Exception as exc:
            if attempt + 1 >= attempts or not retry_on(exc):
                raise
            pause = _delay(attempt, delays, deadline)
            if pause is None:
                raise
            if on_retry:
                on_retry(attempt + 1, exc)
            time.sleep(pause)


async def retry_async(fn, attempts=3, delays=(.5, 1), retry_on=temporary, deadline=None, on_retry=None):
    for attempt in range(attempts):
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("истёк дедлайн")
        try:
            return await fn()
        except Exception as exc:
            if attempt + 1 >= attempts or not retry_on(exc):
                raise
            pause = _delay(attempt, delays, deadline)
            if pause is None:
                raise
            if on_retry:
                on_retry(attempt + 1, exc)
            await asyncio.sleep(pause)
