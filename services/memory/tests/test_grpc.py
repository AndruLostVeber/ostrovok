import asyncio
from common.generated import memory_pb2 as pb, memory_pb2_grpc as rpc
from common.grpc import channel
from common.testing.stubs import running_service
from memory_service.server import Service
from memory_service.stm import STM


def test_memory_grpc_stale_context():
    # Недоступный Redis задан адресом, а не именем: резолвер Docker отвечает на несуществующее имя
    # по 8 с, это дольше таймаута вызова, и тест зависел бы от DNS машины, а не от памяти.
    with running_service(rpc.add_MemoryServicer_to_server, Service(stm=STM('redis://127.0.0.1:1/0'))) as target:
        async def scenario():
            async with channel(target) as connection:
                client = rpc.MemoryStub(connection)
                assert (await client.Context(pb.ContextRequest(session_id='s'), timeout=3)).stale
                assert (await client.Append(pb.AppendRequest(session_id='s', message_id='m'), timeout=3)).ok
        asyncio.run(scenario())


def test_memory_grpc_functional_profile_context_and_forget(stm):
    import json
    service = Service(stm=stm)
    try:
        with running_service(rpc.add_MemoryServicer_to_server, service) as target:
            async def scenario():
                async with channel(target) as connection:
                    client = rpc.MemoryStub(connection)
                    assert (await client.Append(pb.AppendRequest(session_id='rpc-session',message_id='rpc-message',user_id='rpc-user',text='Тихий отель',role='user',schema_version='1'), timeout=3)).ok
                    value = await client.Context(pb.ContextRequest(session_id='rpc-session'),timeout=3)
                    assert not value.stale and value.story[0].text == 'Тихий отель'
                    assert (await client.Remember(pb.RememberRequest(user_id='rpc-user',session_id='rpc-session',event_id='rpc-order',kind='chose',payload_json=json.dumps({'action':'checkout','brief':{'origin_city':'Самара','adults':2}}),schema_version='1'),timeout=3)).ok
                    profile = await client.Profile(pb.UserRequest(user_id='rpc-user'),timeout=3)
                    assert json.loads(profile.profile_json)['origin_city'] == 'Самара'
                    similar = await client.SimilarTrips(pb.SimilarRequest(user_id='rpc-user',brief_json='{"origin_city":"Самара","adults":2}',schema_version='1'),timeout=3)
                    assert len(json.loads(similar.trips_json)) == 1
                    assert (await client.Forget(pb.UserRequest(user_id='rpc-user'),timeout=3)).ok
                    assert not (await client.Context(pb.ContextRequest(session_id='rpc-session'),timeout=3)).story
            asyncio.run(scenario())
    finally:
        asyncio.run(service.close())


def test_unresolvable_redis_is_stale_fast(monkeypatch):
    # Как резолвер Docker на несуществующем имени: отвечает ошибкой через 8 с
    import socket
    import threading
    import time
    from memory_service import stm as stm_module
    release = threading.Event()

    def hanging(*args, **kwargs):
        release.wait(8)
        raise socket.gaierror(-3, 'Temporary failure in name resolution')

    monkeypatch.setattr(stm_module.socket, 'getaddrinfo', hanging)
    started = time.monotonic()
    with running_service(rpc.add_MemoryServicer_to_server, Service(stm=STM('redis://redis-missing:6379/0'))) as target:
        async def scenario():
            async with channel(target) as connection:
                assert (await rpc.MemoryStub(connection).Context(pb.ContextRequest(session_id='s'), timeout=3)).stale
        asyncio.run(scenario())
    release.set()
    assert time.monotonic() - started < 3
