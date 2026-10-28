"""Настоящие PG pool/advisory waits: отменённая запись не переживает Forget."""
import asyncio
import json
import threading
import uuid

import grpc
import pytest
from sqlalchemy import create_engine, text
from common.generated import memory_pb2 as pb, memory_pb2_grpc as rpc
from common.grpc import channel
from common.testing.stubs import running_service
from memory_service import inbox
from memory_service.repository import Repository
from memory_service.server import Service


async def seed(service, uid, sid):
    assert (await service.Remember(pb.RememberRequest(user_id=uid, session_id=sid,
        event_id=uuid.uuid4().hex, kind='chose', payload_json=json.dumps({'action':'checkout',
        'brief':{'origin_city':'Москва','adults':2}, 'chosen_bundle':{'id':'balanced'}})), None)).ok
    assert (await service.Append(pb.AppendRequest(user_id=uid, session_id=sid,
        message_id=uuid.uuid4().hex, role='user', text='Тихий отель'), None)).ok


def mutation(method, uid, sid, event_id):
    if method == 'Append':
        return pb.AppendRequest(user_id=uid, session_id=sid, message_id=event_id, role='user', text='Новая поездка')
    if method == 'Remember':
        return pb.RememberRequest(user_id=uid, session_id=sid, event_id=event_id,
            kind='chose', payload_json=json.dumps({'action':'checkout','brief':{'origin_city':'Самара','adults':1}}))
    return pb.ContextRequest(session_id=sid)


def assert_erased(repository, stm, uid, sid):
    with repository.transaction() as c:
        for table, column in [('users','id'),('profiles','user_id'),('trips','user_id'),
                              ('preference_events','user_id'),('stm_sessions','user_id'),('inbox','user_id')]:
            assert c.execute(text(f'SELECT count(*) FROM memory.{table} WHERE {column}=:uid'), {'uid':uid}).scalar_one() == 0
        assert c.execute(text('SELECT count(*) FROM memory.inbox WHERE session_id=:sid'), {'sid':sid}).scalar_one() == 0
        assert c.execute(text('SELECT count(*) FROM memory.stm_sessions WHERE session_id=:sid'), {'sid':sid}).scalar_one() == 0
        assert c.execute(text('SELECT count(*) FROM memory.trip_embeddings e WHERE NOT EXISTS (SELECT 1 FROM memory.trips t WHERE t.id=e.trip_id)')).scalar_one() == 0
    assert not list(stm.client.scan_iter(match=stm.prefix+'stm:'+sid+':*'))


@pytest.mark.parametrize('method', ['Append','Remember','Reset'])
@pytest.mark.parametrize('separate_forget', [False, True])
def test_cancelled_pool_wait_does_not_resurrect_user(stm, monkeypatch, method, separate_forget):
    monkeypatch.setattr(inbox, 'TEST_CONNECTION', None)
    uid, sid = 'pool-user-'+uuid.uuid4().hex, 'pool-session-'+uuid.uuid4().hex
    repo, clean_repo = Repository(), Repository()
    url = repo.engine.url
    repo.engine.dispose()
    repo.engine = create_engine(url, pool_size=1, max_overflow=0, pool_timeout=2)
    service = Service(repository=repo, stm=stm)
    entered = threading.Event()
    observed_name = 'session_owner' if method == 'Reset' else method.lower()
    original = getattr(repo, observed_name)
    def observed(*args, **kwargs):
        entered.set()
        return original(*args, **kwargs)
    monkeypatch.setattr(repo, observed_name, observed)
    # Отдельный пул позволяет Forget завершиться, пока старый worker ещё ждёт свой pool.
    monkeypatch.setattr(repo, 'forget', clean_repo.forget)
    async def scenario():
        blocker = None
        other = None
        try:
            await seed(service, uid, sid)
            entered.clear()
            blocker = repo.engine.connect()
            writer = asyncio.create_task(getattr(service, method)(mutation(method, uid, sid, uuid.uuid4().hex), None))
            assert await asyncio.to_thread(entered.wait, 2)
            writer.cancel()
            with pytest.raises(asyncio.CancelledError):
                await writer
            if separate_forget:
                other = Service(repository=clean_repo, stm=stm)
                assert (await other.Forget(pb.UserRequest(user_id=uid), None)).ok
            else:
                eraser = asyncio.create_task(service.Forget(pb.UserRequest(user_id=uid), None))
                if method == 'Reset':
                    # Lookup владельца — только чтение до gate. Forget уже может закончиться;
                    # повторная проверка существования запрещает Reset создавать session заново.
                    assert (await asyncio.wait_for(eraser, 2)).ok
                else:
                    await asyncio.sleep(.03)
                    assert not eraser.done()  # Gate ещё принадлежит настоящему SQL worker.
            blocker.close(); blocker = None
            if not separate_forget:
                assert (await asyncio.wait_for(eraser, 2)).ok
            await service.close()  # Дожидаемся detached jobs до проверки данных.
            await service.maintenance_once()
            assert_erased(clean_repo, stm, uid, sid)
        finally:
            if blocker is not None:
                blocker.close()
            await service.close()
            await asyncio.to_thread(clean_repo.forget, uid, stm)
            if other is not None:
                await other.close()
            clean_repo.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('method', ['Append','Remember'])
def test_rpc_deadline_during_real_event_lock_cannot_survive_forget(stm, monkeypatch, method):
    monkeypatch.setattr(inbox, 'TEST_CONNECTION', None)
    uid, sid, event_id = 'lock-user-'+uuid.uuid4().hex, 'lock-session-'+uuid.uuid4().hex, uuid.uuid4().hex
    service = Service(stm=stm)
    asyncio.run(seed(service, uid, sid))
    # seed запускался без конкуренции; admission gate не привязан к другому loop.
    with service.repository.engine.connect() as blocker:
        transaction = blocker.begin()
        blocker.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:key,0))'), {'key':'memory:event:'+event_id})
        try:
            with running_service(rpc.add_MemoryServicer_to_server, service) as target:
                async def scenario():
                    async with channel(target, retries=False) as connection:
                        client = rpc.MemoryStub(connection)
                        with pytest.raises(grpc.aio.AioRpcError) as error:
                            await getattr(client, method)(mutation(method, uid, sid, event_id), timeout=.15)
                        assert error.value.code() in {grpc.StatusCode.DEADLINE_EXCEEDED, grpc.StatusCode.UNAVAILABLE}
                        # Блокер всё ещё удерживается. Statement timeout/fence должен освободить user gate.
                        assert (await client.Forget(pb.UserRequest(user_id=uid), timeout=2)).ok
                        assert_erased(service.repository, stm, uid, sid)
                        transaction.commit()
                        await asyncio.sleep(.03)
                        assert_erased(service.repository, stm, uid, sid)
                asyncio.run(scenario())
        finally:
            if transaction.is_active:
                transaction.rollback()
    try:
        asyncio.run(service.maintenance_once())
        assert_erased(service.repository, stm, uid, sid)
    finally:
        asyncio.run(service.close())
        service.repository.forget(uid, stm)
