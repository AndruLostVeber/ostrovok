import asyncio
import threading
import time

import pytest

from llm_service import provider as llm


@pytest.fixture
def provider(monkeypatch):
    def use(name: str, **env):
        monkeypatch.setattr(llm, "PROVIDER", name)
        monkeypatch.setattr(llm, "_model", None)
        monkeypatch.setattr(llm, "_slots", None)
        for key in ("GIGACHAT_CREDENTIALS", "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL", "LLM_CONCURRENCY"):
            monkeypatch.delenv(key, raising=False)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
    return use


def test_openai_compatible_provider(provider):
    provider("openai", OPENAI_API_KEY="sk-test", OPENAI_BASE_URL="http://llm.local/v1", OPENAI_MODEL="qwen-72b")
    assert llm.mode() == "openai" and llm.model_name() == "qwen-72b"
    model = llm._chat_model()
    assert type(model).__name__ == "ChatOpenAI"
    assert model.openai_api_base == "http://llm.local/v1" and model.model_name == "qwen-72b"


def test_no_key_means_rules(provider):
    provider("openai")
    assert llm.mode() == "none"
    provider("gigachat")
    assert llm.mode() == "none"


def test_concurrency_limits(provider):
    provider("gigachat", GIGACHAT_CREDENTIALS="x")
    assert llm.concurrency() == 1  # личный ключ GigaChat отвечает 429 на параллельные запросы
    provider("openai", OPENAI_API_KEY="sk", LLM_CONCURRENCY="6")
    assert llm.concurrency() == 6


def test_calls_run_in_parallel_up_to_limit(provider, monkeypatch):
    provider("openai", OPENAI_API_KEY="sk", LLM_CONCURRENCY="3")
    running, peak, lock = [0], [0], threading.Lock()

    class Slow:
        def invoke(self, messages):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            time.sleep(0.05)
            with lock:
                running[0] -= 1
            return type("Reply", (), {"content": "ok"})()

    monkeypatch.setattr(llm, "_chat_model", lambda: Slow())

    async def many():
        return await asyncio.gather(*(llm.complete("ping") for _ in range(8)))

    assert asyncio.run(many()) == ["ok"] * 8
    assert peak[0] == 3


def test_cancelled_request_keeps_slot_until_sync_invoke_finishes(monkeypatch):
    import threading
    import time
    from types import SimpleNamespace
    from llm_service import provider
    started,release = threading.Event(),threading.Event()
    calls = []
    def invoke(messages):
        calls.append(messages)
        started.set()
        release.wait(timeout=2)
        return SimpleNamespace(content='ok')
    monkeypatch.setattr(provider,'_chat_model',lambda:SimpleNamespace(invoke=invoke))
    monkeypatch.setattr(provider,'_slots',None)
    monkeypatch.setenv('LLM_CONCURRENCY','1')
    async def scenario():
        first = asyncio.create_task(provider.complete('first'))
        assert await asyncio.to_thread(started.wait,1)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second = asyncio.create_task(provider.complete('second'))
        try:
            await asyncio.sleep(.05)
            assert calls==['first']
        finally:
            release.set()
        assert await second=='ok'
        assert calls==['first','second']
    asyncio.run(scenario())
