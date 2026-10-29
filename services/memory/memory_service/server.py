"""gRPC памяти: durable ACK, Redis STM и PostgreSQL LTM."""
import asyncio
import json
import os
from contextlib import AsyncExitStack, asynccontextmanager
import grpc
from google.protobuf.json_format import MessageToDict
from common.grpc import SCHEMA_VERSION, serve
from common.generated import memory_pb2 as pb, memory_pb2_grpc as rpc
from memory_service.repository import Repository
from memory_service.stm import STM
from memory_service.compact import summarize
from memory_service.fence import WriteFence


def envelope(request):
    if getattr(request, 'schema_version', '') not in {'', SCHEMA_VERSION}:
        raise ValueError('schema_version')
    return MessageToDict(request, preserving_proto_field_name=True)


def payload_object(value):
    payload = json.loads(value or '{}')
    if not isinstance(payload, dict):
        raise ValueError('payload_object')
    return payload


class Service(rpc.MemoryServicer):
    def __init__(self, repository=None, stm=None):
        self.repository = repository or Repository()
        self.stm = stm or STM()
        self._worker = None
        self._compactors = {}
        self._jobs = {}
        self._gates = {}
        self.compact_timeout = max(.1, min(10, float(os.getenv('MEMORY_COMPACT_TIMEOUT_S', '3'))))

    async def start(self):
        if self._worker is None:
            self._worker = asyncio.create_task(self._maintenance())

    async def close(self):
        tasks = ([self._worker] if self._worker else []) + list(self._compactors.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._worker = None
        self._compactors.clear()
        for fence in self._jobs.values():
            fence.cancel()
        if self._jobs:
            await asyncio.shield(asyncio.gather(*list(self._jobs), return_exceptions=True))
        await asyncio.to_thread(self.stm.close)
        await asyncio.to_thread(self.repository.close)

    @asynccontextmanager
    async def _gate(self, uid, sid=''):
        key = 'user:'+uid if uid else 'session:'+sid
        entry = self._gates.setdefault(key, [asyncio.Lock(), 0])
        entry[1] += 1
        try:
            async with entry[0]:
                yield
        finally:
            entry[1] -= 1
            if entry[1] == 0:
                self._gates.pop(key, None)

    async def _mutation(self, method, *args, context=None, uid='', sid='', lookup_owner=False, also=''):
        fence = WriteFence(context)
        async def operation():
            owner = uid
            if lookup_owner:
                exists, owner = await asyncio.to_thread(self.repository.session_owner, sid)
                fence.check()
                if not exists:
                    return None
            async with AsyncExitStack() as gates:
                await gates.enter_async_context(self._gate(owner, sid))
                if also:
                    await gates.enter_async_context(self._gate(also))
                fence.check()
                return await asyncio.to_thread(method, *args, fence=fence)
        # Gate принадлежит job, а не RPC: отмена RPC не освобождает gate до
        # завершения настоящего SQL worker, даже если он ещё ждёт пул/lock.
        job = asyncio.create_task(operation())
        self._jobs[job] = fence
        def finished(task):
            self._jobs.pop(task, None)
            if not task.cancelled():
                task.exception()  # Забираем ошибку и у завершившегося после отмены RPC job.
        job.add_done_callback(finished)
        try:
            return await asyncio.shield(job)
        except asyncio.CancelledError:
            fence.cancel()
            raise

    async def _deliver(self, event_id):
        try:
            await asyncio.to_thread(self.repository.deliver, event_id, self.stm)
        except Exception:
            pass  # Inbox повторит доставку; сырой текст и исключение в лог не пишутся.

    async def _compact(self, sid, generation, user_id=""):
        snapshot = None
        try:
            snapshot = await asyncio.to_thread(self.stm.begin_compact, sid, generation, self.compact_timeout)
            if snapshot is None:
                await asyncio.to_thread(self.repository.compact_finished, sid, generation, self.stm)
                return
            token, previous, story = snapshot
            summary = await summarize(previous, story, sid, self.compact_timeout, user_id=user_id)
            remaining = await asyncio.to_thread(self.stm.commit_compact, sid, generation, token, len(story), summary)
            if remaining == 0:
                await asyncio.to_thread(self.repository.compact_finished, sid, generation, self.stm)
        except Exception:
            pass
        finally:
            if snapshot is not None:
                try:
                    await asyncio.to_thread(self.stm.release_compact, sid, snapshot[0])
                except Exception:
                    pass

    async def maintenance_once(self):
        for event_id in await asyncio.to_thread(self.repository.pending):
            await self._deliver(event_id)
        self._compactors = {sid: task for sid, task in self._compactors.items() if not task.done()}
        for sid, generation, user_id in await asyncio.to_thread(self.repository.compact_candidates):
            if len(self._compactors) >= 4:
                break
            current = self._compactors.get(sid)
            if current is None or current.done():
                self._compactors[sid] = asyncio.create_task(self._compact(sid, generation, user_id))
        self._compactors = {sid: task for sid, task in self._compactors.items() if not task.done()}

    async def _maintenance(self):
        while True:
            try:
                await self.maintenance_once()
            except Exception:
                pass
            await asyncio.sleep(.2)

    async def Context(self, request, context):
        try:
            expected, pending = await asyncio.to_thread(self.repository.context_state, request.session_id)
            summary, story, generation = await asyncio.to_thread(self.stm.context, request.session_id)
            if expected is None or pending or generation != str(expected):
                return pb.ContextResponse(stale=True)
            return pb.ContextResponse(summary=summary, story=[pb.StoryMessage(**message) for message in story], stale=False)
        except Exception:
            return pb.ContextResponse(stale=True)

    async def Profile(self, request, context):
        try:
            profile = await asyncio.to_thread(self.repository.profile, request.user_id)
        except Exception:
            return await self._unavailable(context)
        return pb.ProfileResponse(profile_json=json.dumps(profile, ensure_ascii=False), schema_version=SCHEMA_VERSION)

    async def SimilarTrips(self, request, context):
        try:
            envelope(request)
            brief = payload_object(request.brief_json)
        except (ValueError, json.JSONDecodeError):
            return await self._invalid(context)
        try:
            trips = await asyncio.to_thread(self.repository.similar, request.user_id, brief, request.k)
        except Exception:
            return await self._unavailable(context)
        return pb.SimilarResponse(trips_json=json.dumps(trips, ensure_ascii=False), schema_version=SCHEMA_VERSION)

    @staticmethod
    async def _invalid(context):
        if context is not None:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, 'invalid_memory_request')
        raise ValueError('invalid_memory_request')

    @staticmethod
    async def _unavailable(context):
        if context is not None:
            await context.abort(grpc.StatusCode.UNAVAILABLE, 'memory_store_unavailable')
        raise RuntimeError('memory_store_unavailable') from None

    async def Append(self, request, context):
        try:
            payload = envelope(request)
            if not request.session_id or not request.message_id or len(request.text) > 20000:
                raise ValueError('append_fields')
            await self._mutation(self.repository.append, payload, context=context, uid=request.user_id, sid=request.session_id)
        except ValueError:
            return await self._invalid(context)
        except Exception:
            return await self._unavailable(context)
        await self._deliver(request.message_id)
        return pb.Ack(ok=True)

    async def Remember(self, request, context):
        try:
            payload = envelope(request)
            if not request.event_id:
                raise ValueError('event_id')
            payload_object(request.payload_json)
            await self._mutation(self.repository.remember, payload, context=context, uid=request.user_id, sid=request.session_id)
        except (ValueError, json.JSONDecodeError):
            return await self._invalid(context)
        except Exception:
            return await self._unavailable(context)
        return pb.Ack(ok=True)

    async def Forget(self, request, context):
        try:
            await self._mutation(self.repository.forget, request.user_id, self.stm, context=context, uid=request.user_id)
            return pb.Ack(ok=True)
        except Exception:
            # Удаление требует обоих хранилищ; при отказе Redis успех не подтверждается.
            return pb.Ack(ok=False)

    async def Merge(self, request, context):
        src, dst = request.from_user_id, request.to_user_id
        if not src or not dst or src == dst:
            return await self._invalid(context)
        try:
            await self._mutation(self.repository.merge, src, dst, context=context, uid=src, also=dst)
            return pb.Ack(ok=True)
        except Exception:
            # Как и Forget: без подтверждения Gateway не переносит сессии и не меняет cookie.
            return pb.Ack(ok=False)

    async def Reset(self, request, context):
        if not request.session_id:
            return await self._invalid(context)
        try:
            event_id = await self._mutation(self.repository.reset, request.session_id, context=context, sid=request.session_id, lookup_owner=True)
        except Exception:
            return await self._unavailable(context)
        if event_id is not None:
            await self._deliver(event_id)
        return pb.Ack(ok=True)


async def main():
    from sqlalchemy import text
    service = Service()
    def readiness():
        with service.repository.transaction() as c:
            c.execute(text('select 1'))
    await service.start()
    try:
        await serve(rpc.add_MemoryServicer_to_server, service, 50054, readiness=readiness)
    finally:
        await service.close()


if __name__ == '__main__':
    asyncio.run(main())
