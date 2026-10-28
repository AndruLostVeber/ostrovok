"""Real PostgreSQL connections: Forget must wait for already-claimed RPCs."""
import asyncio
import json
import uuid
from sqlalchemy import insert,select,delete,text
from fastapi import HTTPException
from app import store as storage,outbox,neighbors,models as m,main
from app.identity import current_user


def test_inflight_and_claimed_outbox_cannot_resurrect_forgotten_user(monkeypatch):
    # The shared rollback fixture cannot test session-level locks. Use committed
    # records in the isolated gateway track database, with per-test identifiers.
    monkeypatch.setattr(storage,'TEST_CONNECTION',None)
    store=storage.Store();monkeypatch.setattr(main,'STORE',store)
    uid=store.new_user();s=store.new_session(user_id=uid)
    row_id=uuid.uuid4().hex
    with store.transaction() as c:
        store.enqueue(c,'memory.Append',{'session_id':s['id'],'user_id':uid,'message_id':row_id,
            'role':'user','text':'Поездка в Казань','at':'2026-10-29T00:00:00+00:00','schema_version':'1'})
    claimed=[];external=[];entered=asyncio.Event();release=asyncio.Event();forgot=asyncio.Event()
    async def deliver(row):
        claimed.append(row);entered.set();await release.wait();external.append(row['payload']['user_id'])
    async def forget(user_id):
        assert user_id==uid
        external.clear();forgot.set()
    monkeypatch.setattr(neighbors,'deliver',deliver);monkeypatch.setattr(neighbors,'forget',forget)
    async def scenario():
        sending=asyncio.create_task(outbox.drain_one(store))
        await asyncio.wait_for(entered.wait(),2)
        from starlette.requests import Request
        request=Request({'type':'http','method':'DELETE','path':'/api/me','headers':[]});request.state.user_id=uid
        token=current_user.set(uid)
        deleting=asyncio.create_task(main.forget_me(request));current_user.reset(token)
        # An exclusive waiter is visible in pg_locks while the shared RPC holds it.
        waiting=False
        for _ in range(100):
            with store.transaction() as c:
                waiting=bool(c.execute(text("select 1 from pg_locks where locktype='advisory' and mode='ExclusiveLock' and not granted")).first())
            if waiting:break
            await asyncio.sleep(.01)
        assert waiting and not deleting.done() and not forgot.is_set()
        release.set();assert await sending
        assert (await asyncio.wait_for(deleting,3))=={'forgotten':True}
        assert not external and not store.user_exists(uid) and store.get_session(s['id']) is None
        # A second worker may have claimed this row before Forget and only now
        # acquire the shared lock. It must re-check existence before any RPC.
        row=claimed[0]
        monkeypatch.setattr(store,'claim_outbox',lambda:row)
        await outbox.drain_one(store)
        assert not external
        assert not store.delivery_live(row)
        # No everlasting tombstone is needed; a genuinely new user can work.
        with store.transaction() as c:
            c.execute(delete(m.users).where(m.users.c.id==request.state.user_id))
    try:
        asyncio.run(scenario())
    finally:
        store.forget_user(uid);store.engine.dispose()


def test_session_advisory_lock_rejects_another_replica(monkeypatch):
    monkeypatch.setattr(storage,'TEST_CONNECTION',None)
    first=storage.Store();second=storage.Store();uid=first.new_user();sid=first.new_session(user_id=uid)['id']
    async def scenario():
        async with first.user_lock(uid,sid=sid):
            try:
                async with second.user_lock(uid,sid=sid):
                    raise AssertionError('second replica entered active turn')
            except HTTPException as error:
                assert error.status_code==429
        async with second.user_lock(uid,sid=sid):
            pass
    try:
        asyncio.run(scenario())
    finally:
        first.forget_user(uid);first.engine.dispose();second.engine.dispose()
