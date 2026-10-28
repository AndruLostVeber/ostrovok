"""Контракт Lua с настоящим Redis. Удаляются только ключи уникального namespace."""
import asyncio
import os
import uuid

import pytest
from llm_service.runtime import Runtime, QuotaExceeded


def test_real_redis_atomic_multi_replica_quota_cache_ttl_and_reconcile(monkeypatch):
    url = os.getenv("LLM_TEST_REDIS_URL")
    if not url:
        pytest.skip("задайте LLM_TEST_REDIS_URL для контракта настоящего Redis")
    from redis.asyncio import Redis
    monkeypatch.setenv("LLM_SESSION_TOKENS", "100")
    monkeypatch.setenv("LLM_DAILY_TOKENS", "100")
    namespace = "llm-test-" + uuid.uuid4().hex
    async def scenario():
        client = Redis.from_url(url, decode_responses=True, socket_timeout=1)
        first = Runtime(client, namespace)
        second = Runtime(client, namespace)
        keys = first.keys("session", "user")
        cache_key = first.cache_key("deterministic-request")
        try:
            # Разные локальные ledger/locks: только Lua может запретить второй резерв.
            results = await asyncio.gather(first.reserve(keys,60), second.reserve(keys,60), return_exceptions=True)
            assert sum(isinstance(value,QuotaExceeded) for value in results) == 1
            winner = first if not isinstance(results[0],BaseException) else second
            reservation = next(value for value in results if not isinstance(value,BaseException))
            assert await client.get(keys[0]) == "60"
            await winner.settle(reservation,10)
            assert await client.get(keys[0]) == "10"
            assert await client.get(keys[1]) == "10"
            assert await client.ttl(keys[0]) == -1
            assert 172790 <= await client.ttl(keys[1]) <= 172800
            # Более крупный фактический usage атомарно начисляется и не уходит в минус.
            reservation = await second.reserve(keys,20)
            await second.settle(reservation,30)
            assert await client.get(keys[0]) == "40"
            assert await client.get(keys[1]) == "40"
            await first.put(cache_key,{"text":"{}", "model":"stub"})
            assert await second.get(cache_key) == {"text":"{}", "model":"stub"}
            assert 3590 <= await client.ttl(cache_key) <= 3600
        finally:
            await client.delete(*keys,cache_key)
            await client.aclose()
    asyncio.run(scenario())
