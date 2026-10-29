"""Повторяем доставку после сбоев процесса и памяти. У сообщения стабильный ключ."""
import asyncio
import logging
from app import neighbors
from common.grpc import call_context

log = logging.getLogger(__name__)


async def drain_one(store):
    row = store.claim_outbox()
    if row is None:
        return False
    try:
        uid = row['payload'].get('user_id','')
        async with store.user_lock(uid):
            owner = store.outbox_owner(row['id'])
            if owner is not None and owner!=uid:
                return True  # Вход перенёс событие к аккаунту: повтор придёт уже под его блокировкой.
            if not store.delivery_live(row):
                store.ack_outbox(row['id'])
                return True
            # Старые Remember-события не содержали полный снимок брифа.
            if row['topic']=='memory.Remember':
                import json
                payload = json.loads(row['payload'].get('payload_json') or '{}')
                if 'brief' not in payload:
                    s = store.get_session(row['payload']['session_id'])
                    row['payload']['payload_json'] = json.dumps({'action':('checkout' if payload.get('kind')=='checkout' else 'select_bundle' if (payload.get('action') or {}).get('type')=='select_bundle' else 'update_brief'),
                        'brief':s['state']['brief'],'chosen_bundle':(s.get('cart') or {}).get('bundle'),'stage':s['state']['stage']})
            with call_context(row['payload'].get('session_id',''),row['id'],uid,remaining=1):
                await neighbors.deliver(row)
                store.ack_outbox(row['id'])
    except Exception:
        log.info('outbox ожидает повторной доставки',extra={'event_id':row['id']})
    return True


async def worker(store):
    ticks = 0
    while True:
        try:
            if ticks%600==0:
                store.cleanup()
            if not await drain_one(store):
                await asyncio.sleep(.5)
            ticks += 1
        except asyncio.CancelledError:
            raise
        except Exception:
            await asyncio.sleep(1)
