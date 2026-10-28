"""LLM-шлюз: выбор провайдера (GigaChat или любое OpenAI-совместимое API) и лимит одновременных вызовов.

Личный ключ GigaChat держит один запрос за раз — по умолчанию лимит 1; OpenAI-совместимым провайдерам — 4.
Переопределяется LLM_CONCURRENCY.
"""

import asyncio
import contextvars
import logging
import os
import time

from common.json import extract_json

PROVIDER = os.getenv("LLM_PROVIDER", "none").lower()
RETRIES = 3
DEFAULT_CONCURRENCY = {"gigachat": 1, "openai": 4}
log = logging.getLogger("agent.llm")
_model = None
_slots: asyncio.Semaphore | None = None
usage = contextvars.ContextVar("llm_usage", default={})


def mode() -> str:
    if PROVIDER == "gigachat" and os.getenv("GIGACHAT_CREDENTIALS"):
        return "gigachat"
    if PROVIDER == "openai" and os.getenv("OPENAI_API_KEY"):
        return "openai"
    return "none"


def model_name() -> str | None:
    return {"gigachat": os.getenv("GIGACHAT_MODEL") or "GigaChat-2",
            "openai": os.getenv("OPENAI_MODEL") or "gpt-4o-mini"}.get(mode())


def concurrency() -> int:
    return max(1, int(os.getenv("LLM_CONCURRENCY") or DEFAULT_CONCURRENCY.get(mode(), 1)))


def _chat_model():
    global _model
    if _model is None:
        if mode() == "gigachat":
            from langchain_gigachat import GigaChat

            ca_bundle = os.getenv("GIGACHAT_CA_BUNDLE")
            _model = GigaChat(
                credentials=os.environ["GIGACHAT_CREDENTIALS"],
                scope=os.getenv("GIGACHAT_SCOPE", "GIGACHAT_API_PERS"),
                model=model_name(),
                ca_bundle_file=ca_bundle,
                verify_ssl_certs=bool(ca_bundle),
                temperature=0,
                timeout=40,
            )
        elif mode() == "openai":
            from langchain_openai import ChatOpenAI

            # любое OpenAI-совместимое API: OpenAI, vLLM, OpenRouter, YandexGPT через совместимый шлюз
            _model = ChatOpenAI(
                base_url=os.getenv("OPENAI_BASE_URL") or None,
                api_key=os.environ["OPENAI_API_KEY"],
                model=model_name(),
                temperature=0,
                timeout=40,
                max_retries=0,  # повторы на 429 — свои, ниже
            )
        else:
            raise RuntimeError(f"провайдер {PROVIDER} не подключён")
    return _model


def _semaphore() -> asyncio.Semaphore:
    global _slots
    if _slots is None:
        _slots = asyncio.Semaphore(concurrency())
    return _slots


async def complete(messages: list[tuple[str, str]] | str, *, max_tokens: int = 0) -> str:
    """Один вызов LLM. На 429 (личный ключ, Retry-After не приходит) — короткая пауза и повтор."""
    slots = _semaphore()
    await slots.acquire()
    release = True
    try:
        for attempt in range(RETRIES):
            try:
                model = _chat_model()
                if max_tokens:
                    model = model.bind(max_tokens=max_tokens)
                pending = asyncio.create_task(asyncio.to_thread(model.invoke, messages))
                try:
                    reply = await asyncio.shield(pending)
                except asyncio.CancelledError:
                    release = False
                    def finished(task):
                        slots.release()
                        if not task.cancelled():
                            task.exception()
                    pending.add_done_callback(finished)
                    raise
                tokens = getattr(reply, "usage_metadata", None) or {}
                usage.set({"tokens_in": tokens.get("input_tokens", 0), "tokens_out": tokens.get("output_tokens", 0),
                           "attempts": attempt + 1})
                return reply.content
            except Exception as exc:
                if "429" not in str(exc) or attempt == RETRIES - 1:
                    raise
                log.warning("GigaChat 429, повтор через %.1f с", 1.5 * (attempt + 1))
                await asyncio.sleep(1.5 * (attempt + 1))
    finally:
        if release:
            slots.release()
    raise RuntimeError("недостижимо")




async def status() -> dict:
    if mode() == "none":
        return {"provider": "none", "model": None, "ok": True, "latency_ms": None, "error": None}
    started = time.perf_counter()
    try:
        await complete("Ответь одним словом: готов")
        return {"provider": mode(), "model": model_name(), "ok": True,
                "latency_ms": int((time.perf_counter() - started) * 1000), "error": None}
    except Exception as exc:
        return {"provider": mode(), "model": model_name(), "ok": False, "latency_ms": None,
                "error": f"{type(exc).__name__}: {exc}"[:300]}
