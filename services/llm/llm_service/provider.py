"""Единственная граница SDK: дедлайн, retry, breaker и удержание слота при отмене."""
import asyncio
import contextvars
import os
import time

from common.retry import retry_async, temporary

PROVIDER = os.getenv("LLM_PROVIDER", "none").lower()
RETRIES = 3
DEFAULT_CONCURRENCY = {"gigachat": 1, "openai": 4}
_model = None
_models = {}
_slots = None
usage = contextvars.ContextVar("llm_usage", default={})


class CircuitOpen(RuntimeError):
    pass


class TemporaryProviderError(ConnectionError):
    pass


class Breaker:
    def __init__(self):
        self.failures = 0
        self.until = 0.0

    def check(self):
        if time.monotonic() < self.until:
            raise CircuitOpen("провайдер временно отключён")
        if self.until:
            self.until = 0.0
            self.failures = 0

    def record(self, success):
        if success:
            self.failures = 0
        else:
            self.failures += 1
            if self.failures >= 5:
                self.until = time.monotonic() + 60


breaker = Breaker()


def mode():
    if PROVIDER == "gigachat" and os.getenv("GIGACHAT_CREDENTIALS"):
        return "gigachat"
    if PROVIDER == "openai" and os.getenv("OPENAI_API_KEY"):
        return "openai"
    return "none"


def model_name():
    return {"gigachat": os.getenv("GIGACHAT_MODEL") or "GigaChat-2",
            "openai": os.getenv("OPENAI_MODEL") or "gpt-4o-mini"}.get(mode())


def concurrency():
    return max(1, int(os.getenv("LLM_CONCURRENCY") or DEFAULT_CONCURRENCY.get(mode(), 1)))


def _make_model(name, temperature):
    if mode() == "gigachat":
        from langchain_gigachat import GigaChat
        ca_bundle = os.getenv("GIGACHAT_CA_BUNDLE")
        return GigaChat(credentials=os.environ["GIGACHAT_CREDENTIALS"],
                        scope=os.getenv("GIGACHAT_SCOPE", "GIGACHAT_API_PERS"), model=name,
                        ca_bundle_file=ca_bundle, verify_ssl_certs=True,
                        temperature=temperature, timeout=40, max_retries=0)
    if mode() == "openai":
        from langchain_openai import ChatOpenAI
        return ChatOpenAI(base_url=os.getenv("OPENAI_BASE_URL") or None,
                          api_key=os.environ["OPENAI_API_KEY"], model=name,
                          temperature=temperature, timeout=40, max_retries=0)
    raise RuntimeError("LLM не подключён")


def _chat_model():
    global _model
    if _model is None:
        _model = _make_model(model_name(), 0)
    return _model


def _configured_model(name, temperature):
    if name == model_name() and temperature == 0:
        return _chat_model()
    key = (mode(), name, temperature)
    if key not in _models:
        _models[key] = _make_model(name, temperature)
    return _models[key]


def _semaphore():
    global _slots
    if _slots is None:
        _slots = asyncio.Semaphore(concurrency())
    return _slots


def is_temporary(exc):
    import httpx
    from openai import APIConnectionError
    if isinstance(exc, (httpx.TransportError, APIConnectionError)):
        return True
    status = getattr(exc, "status_code", None)
    # GigaChat ResponseError хранит HTTP-код первым аргументом.
    if not isinstance(status, int) and getattr(exc, "args", ()):
        status = exc.args[0] if isinstance(exc.args[0], int) else None
    return temporary(exc) or status == 429 or isinstance(status, int) and status >= 500


async def complete(messages, *, max_tokens=0, model=None, temperature=0, deadline=None, budget=None, tools=None):
    """Повторы только здесь. Синхронный SDK после отмены продолжает владеть слотом.
    С tools (задача act) возвращает целую реплику модели: текст и вызовы инструментов."""
    usage.set({"tokens_in": 0, "tokens_out": 0, "attempts": 0})
    totals = {"tokens_in": 0, "tokens_out": 0, "attempts": 0}
    end = deadline if deadline is not None else time.monotonic() + float(os.getenv("LLM_REQUEST_TIMEOUT_S", "40"))

    async def once():
        breaker.check()
        slots = _semaphore()
        async with asyncio.timeout_at(end):
            await slots.acquire()
        pending = None
        reservation = None
        settled = False
        try:
            breaker.check()
            if budget:
                reservation = await budget.reserve(messages, max_tokens)
            instance = _configured_model(model or model_name(), temperature)
            if tools:
                instance = instance.bind_tools(tools)
            if max_tokens:
                instance = instance.bind(max_tokens=max_tokens)
            totals["attempts"] += 1
            pending = asyncio.create_task(asyncio.to_thread(instance.invoke, messages))

            def finished(task):
                slots.release()
                if not task.cancelled():
                    breaker.record(task.exception() is None)
            pending.add_done_callback(finished)
            async with asyncio.timeout_at(end):
                reply = await asyncio.shield(pending)
            tokens = getattr(reply, "usage_metadata", None) or {}
            counted_in = max(0, int(tokens.get("input_tokens", 0)))
            counted_out = max(0, int(tokens.get("output_tokens", 0)))
            # SDK без usage: консервативная оценка по UTF-8, без бесплатных вызовов.
            if not tokens:
                counted_in = len(str(messages).encode("utf-8"))
                counted_out = len(str(reply.content).encode("utf-8"))
            totals["tokens_in"] += counted_in
            totals["tokens_out"] += counted_out
            if budget:
                await budget.settle(reservation, counted_in + counted_out)
            settled = True
            usage.set(dict(totals))
            return reply if tools else reply.content
        except Exception as exc:
            if is_temporary(exc) and not isinstance(exc, TimeoutError):
                raise TemporaryProviderError("временная ошибка провайдера") from None
            raise
        finally:
            if pending is None:
                slots.release()
                if reservation is not None and budget:
                    await budget.settle(reservation, 0)
            elif not settled and reservation is not None and budget:
                # Неизвестное использование/отмена: резерв списан, повтор не обходит квоту.
                budget.keep(reservation)
            usage.set(dict(totals))

    async with asyncio.timeout_at(end):
        return await retry_async(once, attempts=RETRIES, deadline=end)


async def status(*, deadline=None, budget=None):
    if mode() == "none":
        return {"provider": "none", "model": None, "ok": True, "latency_ms": None, "error": None}
    started = time.perf_counter()
    try:
        await complete("Ответь одним словом: готов", max_tokens=16, deadline=deadline, budget=budget)
        return {"provider": mode(), "model": model_name(), "ok": True,
                "latency_ms": int((time.perf_counter() - started) * 1000), "error": None}
    except Exception as exc:
        return {"provider": mode(), "model": model_name(), "ok": False,
                "latency_ms": None, "error": type(exc).__name__}
