"""Redis-кэш и атомарные квоты; без Redis — локальные квоты одной реплики."""
import asyncio
import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from llm_service.strict_json import loads as strict_loads

log = logging.getLogger("llm.runtime")


class QuotaExceeded(RuntimeError):
    pass


def positive(name, default):
    value = int(os.getenv(name, str(default)))
    if value < 1:
        raise ValueError(name + " должен быть положительным")
    return value


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class Runtime:
    def __init__(self, redis=None, namespace="llm"):
        self.namespace = namespace
        self.client = redis
        self.initialized = redis is not None
        self.redis_ok = None
        self.local = {}
        self.lock = asyncio.Lock()

    def redis(self):
        if not self.initialized:
            self.initialized = True
            url = os.getenv("REDIS_URL", "redis://redis:6379/0")
            if url:
                from redis.asyncio import Redis
                self.client = Redis.from_url(url, socket_connect_timeout=.2, socket_timeout=.2,
                                             retry_on_timeout=False, decode_responses=True)
        return self.client

    def availability(self, ok):
        if ok != self.redis_ok:
            # Ни URL (может содержать пароль), ни ключи/сообщения не попадают в журнал.
            if not ok:
                log.warning("redis_unavailable cache=off quota=local_per_replica")
            elif self.redis_ok is False:
                log.info("redis_available cache=on quota=shared")
            self.redis_ok = ok

    async def get(self, key):
        client = self.redis()
        if client is None:
            self.availability(False)
            return None
        try:
            value = await client.get(key)
        except Exception:
            self.availability(False)
            return None
        self.availability(True)
        try:
            return strict_loads(value) if value else None
        except (ValueError, TypeError):
            # Повреждённый кэш — промах; доступность Redis от формата значения не зависит.
            log.warning("redis_cache_invalid")
            return None

    async def put(self, key, value):
        client = self.redis()
        if client is None:
            return
        try:
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
        except (ValueError, TypeError):
            log.warning("redis_cache_invalid")
            return
        try:
            await client.set(key, encoded, ex=3600)
            self.availability(True)
        except Exception:
            self.availability(False)

    def cache_key(self, value):
        return self.namespace + ":cache:v1:" + digest(value)

    def keys(self, session, user):
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        # Пустой пользователь не получает новую квоту на каждый session_id.
        return (self.namespace + ":quota:session:" + digest(session or "anonymous"),
                self.namespace + ":quota:day:" + day + ":" + digest(user or "anonymous"))

    async def reserve(self, keys, amount):
        limits = [positive("LLM_SESSION_TOKENS", 20000), positive("LLM_DAILY_TOKENS", 100000)]
        async with self.lock:
            if any(self.local.get(key, 0) + amount > limit for key, limit in zip(keys, limits)):
                raise QuotaExceeded("исчерпан лимит токенов")
            for key in keys:
                self.local[key] = self.local.get(key, 0) + amount
        client = self.redis()
        shared = False
        if client is not None:
            try:
                result = await client.eval("""
                    for i=1,2 do
                        if tonumber(redis.call('GET',KEYS[i]) or '0') + tonumber(ARGV[1]) > tonumber(ARGV[i+1]) then return 0 end
                    end
                    redis.call('INCRBY',KEYS[1],ARGV[1])
                    redis.call('INCRBY',KEYS[2],ARGV[1])
                    redis.call('EXPIRE',KEYS[2],172800)
                    return 1
                """, 2, *keys, amount, *limits)
                self.availability(True)
                if not result:
                    async with self.lock:
                        for key in keys:
                            self.local[key] -= amount
                    raise QuotaExceeded("исчерпан лимит токенов")
                shared = True
            except QuotaExceeded:
                raise
            except Exception:
                self.availability(False)
        else:
            self.availability(False)
        return (keys, amount, shared)

    async def settle(self, reservation, actual):
        keys, amount, shared = reservation
        delta = actual - amount
        async with self.lock:
            for key in keys:
                self.local[key] = max(0, self.local.get(key, 0) + delta)
        exceeded = any(self.local.get(key, 0) > limit for key, limit in zip(keys,
            [positive("LLM_SESSION_TOKENS", 20000), positive("LLM_DAILY_TOKENS", 100000)]))
        if shared:
            try:
                # Атомарное уточнение использования, без TTL у квоты сессии.
                balances = await self.redis().eval("""
                    for i=1,2 do
                        local value=math.max(0,tonumber(redis.call('GET',KEYS[i]) or '0')+tonumber(ARGV[1]))
                        redis.call('SET',KEYS[i],value,'KEEPTTL')
                    end
                    return {redis.call('GET',KEYS[1]),redis.call('GET',KEYS[2])}
                """, 2, *keys, delta)
                exceeded = exceeded or any(int(value) > limit for value, limit in zip(balances,
                    [positive("LLM_SESSION_TOKENS", 20000), positive("LLM_DAILY_TOKENS", 100000)]))
                self.availability(True)
            except Exception:
                # При неясном результате оставшийся Redis-резерв безопасно завышает расход.
                self.availability(False)
        if exceeded:
            raise QuotaExceeded("исчерпан лимит токенов")


class RequestBudget:
    def __init__(self, runtime, session, user):
        self.runtime = runtime
        self.keys = runtime.keys(session, user)
        self.spent = 0
        self.limit = positive("LLM_REQUEST_TOKENS", 16384)

    async def reserve(self, messages, max_tokens):
        estimate = len(str(messages).encode("utf-8")) + max_tokens
        if self.spent + estimate > self.limit:
            raise QuotaExceeded("исчерпан лимит запроса")
        result = await self.runtime.reserve(self.keys, estimate)
        self.spent += estimate
        return result

    async def settle(self, reservation, actual):
        self.spent += actual - reservation[1]
        await self.runtime.settle(reservation, actual)
        if self.spent > self.limit:
            raise QuotaExceeded("исчерпан лимит запроса")

    def keep(self, reservation):
        # Резерв уже учтён. Неизвестное использование не освобождается при отмене.
        pass
