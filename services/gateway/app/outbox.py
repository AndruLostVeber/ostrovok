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
        with call_context(row['payload'].get('session_id',''),row['id'],row['payload'].get('user_id',''),remaining=1):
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
