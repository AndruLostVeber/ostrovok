"""Хранилище Gateway в PostgreSQL. JSON хранится в JSONB, соединения короткие."""
import os
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from sqlalchemy import select, insert, update, delete, text
from sqlalchemy.dialects.postgresql import insert as upsert
from common.db import engine
from app import models as m

TEST_CONNECTION = None
_test_lock = threading.RLock()


def now():
    return datetime.now(timezone.utc).isoformat()


def empty_state():
    return {'stage':'brief', 'brief':{'adults':2, 'children_ages':[], 'pets':False, 'trip_type':'any',
            'assumptions':[], 'missing':['origin_city','month','nights']}, 'destinations':[], 'bundles':[],
            'selected_bundle_id':None, 'pending_questions':[], 'order_id':None}


class Store:
    def __init__(self, url=None):
        self.engine = engine(url or os.getenv('GATEWAY_DATABASE_URL') or os.environ['DATABASE_URL'])

    @contextmanager
    def transaction(self):
        if TEST_CONNECTION is not None:
            with _test_lock, TEST_CONNECTION.begin_nested():
                yield TEST_CONNECTION
        else:
            with self.engine.begin() as connection:
                yield connection

    def ping(self):
        with self.transaction() as connection:
            connection.execute(text('select 1'))

    def new_session(self):
        session = {'id':'s_'+uuid.uuid4().hex, 'user_id':None, 'state':empty_state(), 'cart':None, 'messages':[]}
        with self.transaction() as connection:
            connection.execute(insert(m.sessions).values(id=session['id'], state=session['state']))
        return session

    def get_session(self, session_id):
        with self.transaction() as connection:
            row = connection.execute(select(m.sessions).where(m.sessions.c.id==session_id)).mappings().first()
            if row is None:
                return None
            cart = connection.execute(select(m.carts.c.data).where(m.carts.c.session_id==session_id)).scalar_one_or_none()
            messages = [self.message_view(msg) for msg in connection.execute(
                select(m.messages).where(m.messages.c.session_id==session_id).order_by(m.messages.c.seq)).mappings()]
        return {'id':row['id'], 'user_id':row['user_id'], 'state':row['state'], 'cart':cart, 'messages':messages}

    @staticmethod
    def message_view(row):
        return {'id':row['id'], 'role':row['role'], 'text':row['text'], 'blocks':row['blocks'],
                'created_at':row['created_at'].isoformat(), **({'trace':row['trace']} if row['trace'] else {})}

    def save_session(self, session):
        with self.transaction() as connection:
            connection.execute(update(m.sessions).where(m.sessions.c.id==session['id']).values(
                state=session['state'], updated_at=datetime.now(timezone.utc)))
            self.save_cart(connection, session)

    @staticmethod
    def save_cart(connection, session):
        if session['cart']:
            statement = upsert(m.carts).values(session_id=session['id'], bundle=session['cart']['bundle'], data=session['cart'])
            connection.execute(statement.on_conflict_do_update(index_elements=['session_id'], set_={
                'bundle':statement.excluded.bundle, 'data':statement.excluded.data, 'updated_at':datetime.now(timezone.utc)}))
        else:
            connection.execute(delete(m.carts).where(m.carts.c.session_id==session['id']))

    def add_message(self, session, role, text, blocks=None, trace=None):
        msg = {'id':'m_'+uuid.uuid4().hex, 'role':role, 'text':text, 'blocks':blocks or [], 'created_at':now(),
               **({'trace':trace} if trace else {})}
        with self.transaction() as connection:
            connection.execute(insert(m.messages).values(id=msg['id'], session_id=session['id'], role=role,
                text=text, blocks=msg['blocks'], trace=trace, created_at=datetime.fromisoformat(msg['created_at'])))
        session['messages'].append(msg)
        return msg

    def save_order(self, order):
        with self.transaction() as connection:
            statement = upsert(m.orders).values(id=order['order_id'], session_id=order['session_id'],
                data=order, created_at=datetime.fromisoformat(order['created_at']))
            connection.execute(statement.on_conflict_do_update(index_elements=['id'], set_={'data':statement.excluded.data}))

    def get_order(self, order_id):
        with self.transaction() as connection:
            return connection.execute(select(m.orders.c.data).where(m.orders.c.id==order_id)).scalar_one_or_none()


STORE = Store()
