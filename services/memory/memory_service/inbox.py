"""Совместимый низкоуровневый durable inbox и общий hook rollback-тестов."""
import os
import threading
from sqlalchemy import text
from common.db import engine
import json

TEST_CONNECTION = None
_lock = threading.RLock()


def accept(event_id,topic,payload):
    statement = text('INSERT INTO memory.inbox(event_id,topic,payload,session_id,user_id) VALUES(:id,:topic,CAST(:payload AS jsonb),:sid,:uid) ON CONFLICT DO NOTHING')
    values = {'id':event_id,'topic':topic,'payload':json.dumps(payload,ensure_ascii=False),'sid':payload.get('session_id') or None,'uid':payload.get('user_id') or None}
    if TEST_CONNECTION is not None:
        with _lock,TEST_CONNECTION.begin_nested():
            TEST_CONNECTION.execute(statement,values)
    else:
        db = engine(os.getenv('MEMORY_DATABASE_URL') or os.environ['DATABASE_URL'])
        try:
            with db.begin() as c:
                c.execute(statement,values)
        finally:
            db.dispose()
