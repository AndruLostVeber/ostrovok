"""LLM-шлюз: выбор провайдера и одна очередь на все вызовы (личный ключ GigaChat держит один запрос)."""

import asyncio
import os
import time

PROVIDER = os.getenv("LLM_PROVIDER", "none").lower()
_lock = asyncio.Lock()
_model = None


def mode() -> str:
    if PROVIDER == "gigachat" and os.getenv("GIGACHAT_CREDENTIALS"):
        return "gigachat"
    if PROVIDER == "openai" and os.getenv("OPENAI_API_KEY"):
        return "openai"
    return "none"


def model_name() -> str | None:
    return {"gigachat": os.getenv("GIGACHAT_MODEL", "GigaChat-2"),
            "openai": os.getenv("OPENAI_MODEL")}.get(mode())


def _chat_model():
    global _model
    if _model is None:
        if mode() != "gigachat":
            raise RuntimeError(f"провайдер {PROVIDER} в скелете не подключён")
        from langchain_gigachat import GigaChat

        ca_bundle = os.getenv("GIGACHAT_CA_BUNDLE")
        _model = GigaChat(
            credentials=os.environ["GIGACHAT_CREDENTIALS"],
            scope=os.getenv("GIGACHAT_SCOPE", "GIGACHAT_API_PERS"),
            model=model_name(),
            ca_bundle_file=ca_bundle,
            verify_ssl_certs=bool(ca_bundle),
            timeout=60,
        )
    return _model


async def complete(prompt: str) -> str:
    async with _lock:
        reply = await asyncio.to_thread(_chat_model().invoke, prompt)
    return reply.content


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
