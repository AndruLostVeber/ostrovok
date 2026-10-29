"""Redis STM: атомарная дедупликация и вытеснение, асинхронный compact с generation fence."""
import json
import os
import socket
import threading
import uuid
import redis

TTL = 7 * 24 * 60 * 60

_APPEND = """
if redis.call('GET',KEYS[5]) ~= ARGV[1] then
  redis.call('DEL',KEYS[1],KEYS[2],KEYS[3],KEYS[4],KEYS[6])
  redis.call('SET',KEYS[5],ARGV[1])
end
if redis.call('SADD',KEYS[3],ARGV[2]) == 1 then
  redis.call('RPUSH',KEYS[1],ARGV[3])
  while redis.call('LLEN',KEYS[1]) > 10 do
    redis.call('RPUSH',KEYS[4],redis.call('LPOP',KEYS[1]))
  end
end
for i=1,5 do redis.call('EXPIRE',KEYS[i],ARGV[4]) end
return redis.call('LLEN',KEYS[4])
"""
_RESET = """
if redis.call('GET',KEYS[5]) ~= ARGV[1] then
  redis.call('DEL',KEYS[1],KEYS[2],KEYS[3],KEYS[4],KEYS[6])
end
redis.call('SET',KEYS[5],ARGV[1],'EX',ARGV[2])
return 0
"""
_BEGIN = """
if redis.call('GET',KEYS[5]) ~= ARGV[1] then return {} end
if redis.call('LLEN',KEYS[4]) == 0 then return {} end
if not redis.call('SET',KEYS[6],ARGV[2],'NX','EX',ARGV[3]) then return {} end
local values=redis.call('LRANGE',KEYS[4],0,63)
local result={redis.call('GET',KEYS[2]) or ''}
for _,value in ipairs(values) do table.insert(result,value) end
return result
"""
_COMMIT = """
if redis.call('GET',KEYS[5]) ~= ARGV[1] or redis.call('GET',KEYS[6]) ~= ARGV[2] then return -1 end
redis.call('LTRIM',KEYS[4],ARGV[3],-1)
redis.call('SET',KEYS[2],ARGV[4],'EX',ARGV[5])
redis.call('DEL',KEYS[6])
for i=1,5 do redis.call('EXPIRE',KEYS[i],ARGV[5]) end
return redis.call('LLEN',KEYS[4])
"""
_RELEASE = "if redis.call('GET',KEYS[1]) == ARGV[1] then return redis.call('DEL',KEYS[1]) end return 0"


class _Connection(redis.Connection):
    """DNS в пределах socket_connect_timeout. getaddrinfo не подчиняется таймаутам сокета: если имя Redis
    не резолвится (в Docker — остановленный или чужой контейнер), redis-py ждёт резолвер ~8 с, и вызов
    из to_thread держит ход памяти дольше gRPC-дедлайна вместо быстрого stale."""

    def _connect(self):
        result = {}

        def lookup():
            try:
                socket.getaddrinfo(self.host, self.port, self.socket_type, socket.SOCK_STREAM)
            except OSError as exc:
                result['error'] = exc

        worker = threading.Thread(target=lookup, daemon=True)
        worker.start()
        worker.join(self.socket_connect_timeout)
        if worker.is_alive():
            raise socket.timeout('DNS Redis не ответил')  # connect() превратит в redis TimeoutError
        if 'error' in result:
            raise result['error']  # OSError → redis ConnectionError
        return super()._connect()


class STM:
    def __init__(self, url=None, prefix=None):
        url = url or os.getenv('REDIS_URL', 'redis://redis:6379/0')
        tcp = {'connection_class': _Connection} if url.startswith('redis://') else {}  # rediss:// и unix — как было
        self.client = redis.Redis.from_url(url, decode_responses=True, socket_timeout=.25, socket_connect_timeout=.25,
            retry_on_timeout=False, **tcp)
        self.prefix = os.getenv('MEMORY_REDIS_PREFIX', '') if prefix is None else prefix

    def keys(self, sid):
        return [self.prefix+'stm:'+sid+':'+name for name in ('story','summary','seen','pending','generation','compact-lock')]

    def append(self, sid, generation, payload):
        message = {key: payload.get(key, '') for key in ('message_id','role','text','at')}
        return self.client.eval(_APPEND, 6, *self.keys(sid), str(generation), message['message_id'],
            json.dumps(message, ensure_ascii=False, separators=(',', ':')), TTL)

    def context(self, sid):
        keys = self.keys(sid)
        with self.client.pipeline(transaction=True) as pipe:
            pipe.get(keys[1]); pipe.lrange(keys[0], 0, -1); pipe.get(keys[4])
            summary, story, generation = pipe.execute()
        return summary or '', [json.loads(value) for value in story], generation

    def reset(self, sid, generation):
        return self.client.eval(_RESET, 6, *self.keys(sid), str(generation), TTL)

    def forget(self, sessions):
        keys = [key for sid in sessions for key in self.keys(sid)]
        if keys:
            self.client.delete(*keys)
        else:
            self.client.ping()  # Не подтверждать полное удаление при неизвестной доступности Redis.

    def pending(self, sid):
        return self.client.llen(self.keys(sid)[3])

    def begin_compact(self, sid, generation, timeout):
        token = uuid.uuid4().hex
        values = self.client.eval(_BEGIN, 6, *self.keys(sid), str(generation), token, max(10, int(timeout)+5))
        return (token, values[0], [json.loads(item) for item in values[1:]]) if values else None

    def commit_compact(self, sid, generation, token, count, summary):
        return self.client.eval(_COMMIT, 6, *self.keys(sid), str(generation), token, count, summary[:600], TTL)

    def release_compact(self, sid, token):
        self.client.eval(_RELEASE, 1, self.keys(sid)[5], token)

    def close(self):
        self.client.close()
