import asyncio
import json
import os
import threading
import time
import uuid

import grpc
import pytest
from sqlalchemy import text
from common.generated import memory_pb2 as pb, llm_pb2
from common.testing.stubs import LlmStub, running_stub
from memory_service.server import Service
from memory_service.stm import STM, TTL




def disabled_llm(request, context):
    context.abort(grpc.StatusCode.UNAVAILABLE, 'disabled')


def append(sid, i, uid='u-memory'):
    return pb.AppendRequest(session_id=sid, user_id=uid, message_id=f'{sid}-m-{i}', role='user',
        text=f'Пожелание {i}: тихий отель у моря', at=f'2026-10-29T12:{i//60:02d}:{i%60:02d}Z', schema_version='1')


def remember(sid, event, uid='u-memory', kind='edited', **body):
    return pb.RememberRequest(session_id=sid, user_id=uid, event_id=event, kind=kind,
        payload_json=json.dumps(body, ensure_ascii=False), schema_version='1')


async def eventually(check, timeout=5):
    end = time.monotonic()+timeout
    while time.monotonic() < end:
        result = await check()
        if result:
            return result
        await asyncio.sleep(.025)
    raise AssertionError('memory did not reach expected state')


def test_last_story_compact_dedup_ttl_and_reset(stm, monkeypatch):
    with running_stub(LlmStub(Complete=disabled_llm)) as target:
        monkeypatch.setenv('LLM_ADDR', target)
        async def scenario():
            service = Service(stm=stm)
            await service.start()
            try:
                for i in range(15):
                    assert (await service.Append(append('story', i), None)).ok
                async def compacted():
                    value = await service.Context(pb.ContextRequest(session_id='story'), None)
                    return value if value.summary and not stm.pending('story') else None
                value = await eventually(compacted)
                assert not value.stale and len(value.story) == 10
                assert [m.message_id for m in value.story] == [f'story-m-{i}' for i in range(5,15)]
                assert 0 < len(value.summary) <= 600
                assert 0 < stm.client.ttl(stm.keys('story')[0]) <= TTL
                duplicate = append('story', 8)
                duplicate.text = 'другой текст при повторной доставке'
                assert (await service.Append(duplicate, None)).ok
                assert (await service.Context(pb.ContextRequest(session_id='story'), None)) == value
                assert (await service.Reset(pb.ContextRequest(session_id='story'), None)).ok
                value = await service.Context(pb.ContextRequest(session_id='story'), None)
                assert not value.story and not value.summary
                assert (await service.Append(duplicate, None)).ok
                assert not (await service.Context(pb.ContextRequest(session_id='story'), None)).story
            finally:
                await service.close()
        asyncio.run(scenario())


def test_redis_failure_stale_durable_append_and_replay(stm, database_connections):
    async def scenario():
        unavailable = STM('redis://127.0.0.1:1/15', prefix=stm.prefix)
        service = Service(stm=unavailable)
        try:
            assert (await service.Append(append('outage', 0), None)).ok
            assert (await service.Context(pb.ContextRequest(session_id='outage'), None)).stale
            assert database_connections['memory'].execute(text("SELECT processed_at FROM memory.inbox WHERE event_id='outage-m-0'")).scalar_one() is None
            service.stm = stm
            await service.maintenance_once()
            value = await service.Context(pb.ContextRequest(session_id='outage'), None)
            assert not value.stale and [m.message_id for m in value.story] == ['outage-m-0']
            assert database_connections['memory'].execute(text("SELECT processed_at FROM memory.inbox WHERE event_id='outage-m-0'")).scalar_one() is not None
        finally:
            unavailable.close()
            await service.close()
    asyncio.run(scenario())


def test_reset_during_redis_outage_does_not_restore_old_story(stm):
    async def scenario():
        service = Service(stm=stm)
        unavailable = STM('redis://127.0.0.1:1/15', prefix=stm.prefix)
        try:
            await service.Append(append('reset-outage', 0), None)
            service.stm = unavailable
            assert (await service.Reset(pb.ContextRequest(session_id='reset-outage'), None)).ok
            await service.Append(append('reset-outage', 1), None)
            service.stm = stm
            before_replay = await service.Context(pb.ContextRequest(session_id='reset-outage'), None)
            assert before_replay.stale and not before_replay.story and not before_replay.summary
            await service.maintenance_once()
            value = await service.Context(pb.ContextRequest(session_id='reset-outage'), None)
            assert [m.message_id for m in value.story] == ['reset-outage-m-1']
        finally:
            unavailable.close()
            await service.close()
    asyncio.run(scenario())


def test_compact_is_async_and_reset_fences_inflight_llm(stm, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    def slow(request, context):
        assert request.task == 'compact' and request.schema_version == '1'
        assert request.session_id == 'async' and request.user_id == 'u-memory'
        headers = dict(context.invocation_metadata())
        assert headers['session-id'] == 'async' and headers['user-id'] == 'u-memory'
        assert headers['trace-id'].startswith('compact-')
        entered.set()
        release.wait(5)
        return llm_pb2.Completion(text='Старая сводка из вытесненной истории')
    with running_stub(LlmStub(Complete=slow)) as target:
        monkeypatch.setenv('LLM_ADDR', target)
        async def scenario():
            service = Service(stm=stm)
            await service.start()
            try:
                for i in range(11):
                    await service.Append(append('async', i), None)
                assert await asyncio.to_thread(entered.wait, 3)
                start = time.monotonic()
                assert (await service.Append(append('async', 11), None)).ok
                assert time.monotonic()-start < .5
                await service.Reset(pb.ContextRequest(session_id='async'), None)
                release.set()
                await asyncio.sleep(.15)
                value = await service.Context(pb.ContextRequest(session_id='async'), None)
                assert not value.story and not value.summary
            finally:
                release.set()
                await service.close()
        asyncio.run(scenario())


def test_profile_two_sessions_idempotent_events_similar_and_complete_forget(stm, database_connections):
    async def scenario():
        service = Service(stm=stm)
        try:
            brief = {'origin_city':'Москва', 'adults':2, 'nights':7, 'interests':['море']}
            first = remember('trip-a', 'preference-1', action='update_brief', brief=brief)
            assert (await service.Remember(first, None)).ok
            assert (await service.Remember(first, None)).ok
            assert json.loads((await service.Profile(pb.UserRequest(user_id='u-memory'), None)).profile_json) == {}
            await service.Remember(remember('trip-a', 'checkout-1', kind='chose', action='checkout', brief=brief, chosen_bundle={'id':'balanced'}), None)
            # A second session reads a profile derived from the completed first one.
            await service.Append(append('trip-b', 0), None)
            profile = json.loads((await service.Profile(pb.UserRequest(user_id='u-memory'), None)).profile_json)
            assert profile['origin_city'] == 'Москва' and profile['adults'] == 2
            await service.Remember(remember('trip-b', 'old-checkout', kind='chose', action='checkout'), None)
            assert json.loads((await service.Profile(pb.UserRequest(user_id='u-memory'), None)).profile_json) == profile
            await service.Remember(remember('trip-foreign', 'foreign-1', uid='other-user', kind='chose', action='checkout', brief=brief), None)
            result = json.loads((await service.SimilarTrips(pb.SimilarRequest(user_id='u-memory', brief_json=json.dumps(brief), k=3, schema_version='1'), None)).trips_json)
            assert len(result) == 1 and result[0]['session_id'] == 'trip-a' and result[0]['score'] == pytest.approx(1)
            assert result[0]['chosen_bundle']['id'] == 'balanced'
            assert (await service.Forget(pb.UserRequest(user_id='u-memory'), None)).ok
            assert json.loads((await service.Profile(pb.UserRequest(user_id='u-memory'), None)).profile_json) == {}
            for table in ('users','profiles','trips','preference_events','stm_sessions'):
                column = 'id' if table == 'users' else 'user_id'
                assert database_connections['memory'].execute(text(f'SELECT count(*) FROM memory.{table} WHERE {column}=:uid'), {'uid':'u-memory'}).scalar_one() == 0
            assert database_connections['memory'].execute(text("SELECT count(*) FROM memory.inbox WHERE user_id='u-memory'")).scalar_one() == 0
            assert not list(stm.client.scan_iter(match=stm.prefix+'stm:trip-a:*'))
            assert not list(stm.client.scan_iter(match=stm.prefix+'stm:trip-b:*'))
            assert len(json.loads((await service.SimilarTrips(pb.SimilarRequest(user_id='other-user', brief_json=json.dumps(brief)), None)).trips_json)) == 1
            assert (await service.Forget(pb.UserRequest(user_id='u-memory'), None)).ok
        finally:
            await service.close()
    asyncio.run(scenario())


def test_forget_does_not_ack_partial_erasure_when_redis_down(stm, database_connections):
    async def scenario():
        service = Service(stm=stm)
        unavailable = STM('redis://127.0.0.1:1/15', prefix=stm.prefix)
        try:
            await service.Append(append('forget-outage', 0), None)
            service.stm = unavailable
            assert not (await service.Forget(pb.UserRequest(user_id='u-memory'), None)).ok
            assert database_connections['memory'].execute(text("SELECT count(*) FROM memory.users WHERE id='u-memory'")).scalar_one() == 1
            service.stm = stm
            assert (await service.Forget(pb.UserRequest(user_id='u-memory'), None)).ok
            assert not list(stm.client.scan_iter(match=stm.prefix+'stm:forget-outage:*'))
        finally:
            unavailable.close()
            await service.close()
    asyncio.run(scenario())


def test_concurrent_duplicate_appends_change_story_once(stm, database_connections):
    async def scenario():
        service = Service(stm=stm)
        try:
            replies = await asyncio.gather(*(service.Append(append('parallel', i % 15), None) for i in range(45)))
            assert all(reply.ok for reply in replies)
            value = await service.Context(pb.ContextRequest(session_id='parallel'), None)
            assert len(value.story) == 10 and len({message.message_id for message in value.story}) == 10
            assert database_connections['memory'].execute(text("SELECT count(*) FROM memory.inbox WHERE session_id='parallel'")).scalar_one() == 15
        finally:
            await service.close()
    asyncio.run(scenario())


def test_recovery_does_not_allow_fresh_append_to_overtake_retry(stm):
    async def scenario():
        unavailable = STM('redis://127.0.0.1:1/15', prefix=stm.prefix)
        service = Service(stm=unavailable)
        try:
            await service.Append(append('ordered', 0), None)
            service.stm = stm
            await service.Append(append('ordered', 1), None)
            await service.maintenance_once()
            value = await service.Context(pb.ContextRequest(session_id='ordered'), None)
            assert [m.message_id for m in value.story] == ['ordered-m-0','ordered-m-1']
        finally:
            unavailable.close()
            await service.close()
    asyncio.run(scenario())


def test_closed_session_derives_profile_and_persistent_rejections(stm):
    async def scenario():
        service = Service(stm=stm)
        try:
            for i in range(2):
                await service.Remember(remember('closed', f'reject-{i}', kind='rejected', country='Италия'), None)
            await service.Remember(remember('closed', 'closed-final', kind='chose', action='closed',
                brief={'origin_city':'Казань', 'adults':1, 'visas':['шенген'], 'interests':['музеи']}), None)
            profile = json.loads((await service.Profile(pb.UserRequest(user_id='u-memory'), None)).profile_json)
            assert profile == {'origin_city':'Казань','adults':1,'visas':['шенген'],'interests':['музеи'],'disliked_countries':['Италия']}
        finally:
            await service.close()
    asyncio.run(scenario())


def test_committed_parallel_append_remember_and_forget(stm, monkeypatch):
    from memory_service import inbox
    monkeypatch.setattr(inbox, 'TEST_CONNECTION', None)
    uid, sid = 'commit-user-'+uuid.uuid4().hex, 'commit-session-'+uuid.uuid4().hex
    async def scenario():
        service = Service(stm=stm)
        try:
            replies = await asyncio.gather(*(service.Append(append(sid, i % 15, uid), None) for i in range(45)))
            assert all(reply.ok for reply in replies)
            value = await service.Context(pb.ContextRequest(session_id=sid), None)
            assert len(value.story) == 10 and len({m.message_id for m in value.story}) == 10
            request = remember(sid, 'commit-event-'+uuid.uuid4().hex, uid=uid, kind='chose', action='checkout', brief={'origin_city':'Москва','adults':2,'nights':7,'budget_rub':150000})
            assert all(reply.ok for reply in await asyncio.gather(*(service.Remember(request, None) for _ in range(8))))
            with service.repository.transaction() as c:
                assert c.execute(text('SELECT count(*) FROM memory.preference_events WHERE user_id=:uid'), {'uid':uid}).scalar_one() == 1
                assert c.execute(text('SELECT count(*) FROM memory.inbox WHERE user_id=:uid'), {'uid':uid}).scalar_one() == 16
            assert (await service.Forget(pb.UserRequest(user_id=uid), None)).ok
            with service.repository.transaction() as c:
                assert c.execute(text('SELECT count(*) FROM memory.users WHERE id=:uid'), {'uid':uid}).scalar_one() == 0
                assert c.execute(text('SELECT count(*) FROM memory.inbox WHERE user_id=:uid'), {'uid':uid}).scalar_one() == 0
        finally:
            await asyncio.to_thread(service.repository.forget, uid, stm)
            await service.close()
    asyncio.run(scenario())


def test_similar_trips_ranks_real_pgvector_results_and_honors_k(stm):
    async def scenario():
        service = Service(stm=stm)
        try:
            exact = {'origin_city':'Москва','adults':2,'nights':7,'trip_type':'beach','interests':['море']}
            different = {'origin_city':'Казань','adults':1,'nights':3,'trip_type':'culture','interests':['музеи']}
            await service.Remember(remember('rank-a','rank-event-a',kind='chose',brief=exact,action='closed'), None)
            await service.Remember(remember('rank-b','rank-event-b',kind='chose',brief=different,action='closed'), None)
            result = json.loads((await service.SimilarTrips(pb.SimilarRequest(user_id='u-memory',brief_json=json.dumps(exact),k=2), None)).trips_json)
            assert len(result) == 2 and result[0]['session_id'] == 'rank-a'
            assert result[0]['score'] > result[1]['score']
            one = json.loads((await service.SimilarTrips(pb.SimilarRequest(user_id='u-memory',brief_json=json.dumps(exact),k=1), None)).trips_json)
            assert one == result[:1]
        finally:
            await service.close()
    asyncio.run(scenario())


def test_healthy_append_delivers_older_durable_prefix_without_background_worker(stm):
    async def scenario():
        unavailable = STM('redis://127.0.0.1:1/15', prefix=stm.prefix)
        service = Service(stm=unavailable)
        try:
            for i in range(15):
                assert (await service.Append(append('prefix', i), None)).ok
            service.stm = stm
            assert (await service.Append(append('prefix', 15), None)).ok
            value = await service.Context(pb.ContextRequest(session_id='prefix'), None)
            assert not value.stale and len(value.story) == 10
            assert [m.message_id for m in value.story] == [f'prefix-m-{i}' for i in range(6,16)]
        finally:
            unavailable.close()
            await service.close()
    asyncio.run(scenario())


def test_context_is_stale_while_durable_prefix_exceeds_foreground_batch(stm):
    async def scenario():
        unavailable = STM('redis://127.0.0.1:1/15', prefix=stm.prefix)
        service = Service(stm=unavailable)
        try:
            for i in range(101):
                await service.Append(append('large-prefix', i), None)
            service.stm = stm
            await service.Append(append('large-prefix', 101), None)
            value = await service.Context(pb.ContextRequest(session_id='large-prefix'), None)
            assert value.stale and not value.story and not value.summary
            await service.maintenance_once()
            value = await service.Context(pb.ContextRequest(session_id='large-prefix'), None)
            assert not value.stale and len(value.story) == 10
            assert [m.message_id for m in value.story] == [f'large-prefix-m-{i}' for i in range(92,102)]
        finally:
            unavailable.close()
            await service.close()
    asyncio.run(scenario())
