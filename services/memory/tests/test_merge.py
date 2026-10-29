"""Перенос анонимной LTM в аккаунт при входе."""
import asyncio
import json
import uuid

from sqlalchemy import text
from common.generated import memory_pb2 as pb
from memory_service.server import Service


def append(sid, i, uid):
    return pb.AppendRequest(session_id=sid, user_id=uid, message_id=f'{sid}-m-{i}', role='user',
        text=f'Реплика {i}', at=f'2026-10-29T12:00:{i:02d}Z', schema_version='1')


def remember(sid, event, uid, kind='edited', **body):
    return pb.RememberRequest(session_id=sid, user_id=uid, event_id=event, kind=kind,
        payload_json=json.dumps(body, ensure_ascii=False), schema_version='1')


def ids():
    tag = uuid.uuid4().hex[:8]
    return 'u-anon-'+tag, 'u-account-'+tag, tag


async def profile(service, uid):
    return json.loads((await service.Profile(pb.UserRequest(user_id=uid), None)).profile_json)


def test_merge_moves_trips_events_and_recounts_rejections(stm, database_connections):
    src, dst, tag = ids()
    db = database_connections['memory']

    async def scenario():
        service = Service(stm=stm)
        try:
            # Один отказ от Египта в аккаунте и один анонимно: по отдельности это не устойчивый отказ.
            await service.Remember(remember('acc-'+tag, 'acc-reject-'+tag, uid=dst, kind='rejected', country='Египет'), None)
            await service.Remember(remember('acc-'+tag, 'acc-close-'+tag, uid=dst, kind='chose', action='closed',
                brief={'origin_city': 'Москва', 'adults': 2}), None)
            await service.Append(append('anon-'+tag, 0, uid=src), None)
            await service.Remember(remember('anon-'+tag, 'anon-reject-'+tag, uid=src, kind='rejected', country='Египет'), None)
            await service.Remember(remember('anon-'+tag, 'anon-order-'+tag, uid=src, kind='chose', action='checkout',
                brief={'origin_city': 'Москва', 'adults': 2, 'interests': ['море']}, chosen_bundle={'id': 'balanced'}), None)
            assert not (await profile(service, dst)).get('disliked_countries')

            assert (await service.Merge(pb.MergeRequest(from_user_id=src, to_user_id=dst), None)).ok
            merged = await profile(service, dst)
            assert merged['disliked_countries'] == ['Египет'] and merged['interests'] == ['море']
            assert await profile(service, src) == {}
            for table in ('preference_events', 'trips', 'stm_sessions'):
                assert db.execute(text(f'SELECT count(*) FROM memory.{table} WHERE user_id=:u'), {'u': src}).scalar_one() == 0
            assert db.execute(text('SELECT count(*) FROM memory.users WHERE id=:u'), {'u': src}).scalar_one() == 0
            trips = json.loads((await service.SimilarTrips(pb.SimilarRequest(user_id=dst,
                brief_json=json.dumps({'origin_city': 'Москва', 'adults': 2, 'interests': ['море']}), k=5), None)).trips_json)
            assert {t['session_id'] for t in trips} >= {'anon-'+tag}
            # Повтор RPC после успеха не ломает данные.
            assert (await service.Merge(pb.MergeRequest(from_user_id=src, to_user_id=dst), None)).ok
            assert await profile(service, dst) == merged
        finally:
            await service.close()
    asyncio.run(scenario())


def test_late_outbox_events_of_merged_anonymous_land_in_account(stm, database_connections):
    src, dst, tag = ids()
    db = database_connections['memory']

    async def scenario():
        service = Service(stm=stm)
        try:
            await service.Append(append('late-'+tag, 0, uid=src), None)
            assert (await service.Merge(pb.MergeRequest(from_user_id=src, to_user_id=dst), None)).ok
            # Outbox Gateway доставляет реплику и событие, записанные до входа, уже после слияния.
            assert (await service.Append(append('late-'+tag, 1, uid=src), None)).ok
            assert (await service.Remember(remember('late-'+tag, 'late-order-'+tag, uid=src, kind='chose', action='checkout',
                brief={'origin_city': 'Казань', 'adults': 1}), None)).ok
            assert db.execute(text('SELECT count(*) FROM memory.users WHERE id=:u'), {'u': src}).scalar_one() == 0
            assert db.execute(text('SELECT user_id FROM memory.stm_sessions WHERE session_id=:s'), {'s': 'late-'+tag}).scalar_one() == dst
            assert (await profile(service, dst))['origin_city'] == 'Казань'
            value = await service.Context(pb.ContextRequest(session_id='late-'+tag), None)
            assert [m.message_id for m in value.story] == [f'late-{tag}-m-0', f'late-{tag}-m-1']
        finally:
            await service.close()
    asyncio.run(scenario())


def test_forget_account_removes_aliases_and_rejects_bad_merge(stm, database_connections):
    src, dst, tag = ids()
    db = database_connections['memory']

    async def scenario():
        service = Service(stm=stm)
        try:
            await service.Append(append('gone-'+tag, 0, uid=src), None)
            assert (await service.Merge(pb.MergeRequest(from_user_id=src, to_user_id=dst), None)).ok
            other = 'u-other-'+tag
            # Аноним уже принадлежит одному аккаунту и не переходит молча к другому.
            assert not (await service.Merge(pb.MergeRequest(from_user_id=src, to_user_id=other), None)).ok
            assert (await service.Forget(pb.UserRequest(user_id=dst), None)).ok
            assert db.execute(text('SELECT count(*) FROM memory.user_aliases WHERE from_id=:u'), {'u': src}).scalar_one() == 0
            assert db.execute(text('SELECT count(*) FROM memory.stm_sessions WHERE session_id=:s'), {'s': 'gone-'+tag}).scalar_one() == 0
            try:
                await service.Merge(pb.MergeRequest(from_user_id=dst, to_user_id=dst), None)
            except ValueError:
                pass
            else:
                raise AssertionError('слияние пользователя с самим собой должно отклоняться')
        finally:
            await service.close()
    asyncio.run(scenario())
