"""Короткие транзакции Gateway. Внешние вызовы выполняются после возврата соединения."""
import os
import json
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from sqlalchemy import exists,select, insert, update, delete, text
from sqlalchemy.dialects.postgresql import insert as upsert
from common.db import engine
from app import models as m

TEST_CONNECTION = None
_test_lock = threading.RLock()


def utc():
    return datetime.now(timezone.utc)


def now():
    return utc().isoformat()


def empty_state():
    return {'version':0,'stage':'brief','brief':{'adults':2,'children_ages':[],'pets':False,'trip_type':'any',
            'assumptions':[],'missing':['origin_city','month','nights']},'destinations':[],'bundles':[],
            'selected_bundle_id':None,'pending_questions':[],'order_id':None}


class Conflict(Exception):
    pass


class LeaseLost(Exception):
    pass


class Store:
    def __init__(self,url=None):
        self.engine = engine(url or os.getenv('GATEWAY_DATABASE_URL') or os.environ['DATABASE_URL'])

    @contextmanager
    def transaction(self,*,isolation_level=None):
        if TEST_CONNECTION is not None:
            with _test_lock, TEST_CONNECTION.begin_nested():
                yield TEST_CONNECTION
        else:
            db = self.engine if isolation_level is None else self.engine.execution_options(isolation_level=isolation_level)
            with db.begin() as connection:
                yield connection

    def ping(self):
        with self.transaction() as c:
            c.execute(text('select 1'))

    def new_session(self,sid=None):
        sid = sid or 's_'+uuid.uuid4().hex
        state = empty_state()
        with self.transaction() as c:
            created = c.execute(upsert(m.sessions).values(id=sid).on_conflict_do_nothing(index_elements=['id']).returning(m.sessions.c.id)).scalar_one_or_none()
            if created is not None:
                c.execute(insert(m.trip_states).values(session_id=sid,version=0,state=state))
                c.execute(insert(m.trip_state_history).values(session_id=sid,version=0,state=state,event={'kind':'created'}))
        return self.get_session(sid)

    def get_session(self,sid):
        # State, cart and history belong to the same committed snapshot.
        with self.transaction(isolation_level='REPEATABLE READ') as c:
            row = c.execute(select(m.trip_states.c.state,m.trip_states.c.version,m.sessions.c.user_id)
                .join(m.sessions,m.sessions.c.id==m.trip_states.c.session_id).where(m.trip_states.c.session_id==sid)).mappings().first()
            if row is None:
                return None
            cart = c.execute(select(m.carts.c.data).where(m.carts.c.session_id==sid)).scalar_one_or_none()
            messages = [self.message_view(msg) for msg in c.execute(select(m.messages).where(m.messages.c.session_id==sid)
                .order_by(m.messages.c.seq)).mappings()]
        return {'id':sid,'user_id':row['user_id'],'version':row['version'],'state':row['state'],'cart':cart,'messages':messages}

    def historical(self,sid,version):
        with self.transaction() as c:
            return c.execute(select(m.trip_state_history.c.state).where(m.trip_state_history.c.session_id==sid,
                m.trip_state_history.c.version==version)).scalar_one_or_none()

    @staticmethod
    def message_view(row):
        return {'id':row['id'],'role':row['role'],'text':row['text'],'blocks':row['blocks'],
            'created_at':row['created_at'].isoformat(),**({'trace':row['trace']} if row['trace'] else {})}

    @staticmethod
    def message(role,text,blocks=None,trace=None):
        return {'id':'m_'+uuid.uuid4().hex,'role':role,'text':text,'blocks':blocks or [],'created_at':now(),
            **({'trace':trace} if trace else {})}

    @staticmethod
    def write_message(c,sid,msg):
        c.execute(insert(m.messages).values(id=msg['id'],session_id=sid,role=msg['role'],text=msg['text'],
            blocks=msg['blocks'],trace=msg.get('trace'),created_at=datetime.fromisoformat(msg['created_at'])))

    def add_message(self,session,role,text,blocks=None,trace=None):
        msg = self.message(role,text,blocks,trace)
        with self.transaction() as c:
            self.write_message(c,session['id'],msg)
        session['messages'].append(msg)
        return msg

    @staticmethod
    def save_cart(c,session):
        if session['cart']:
            statement = upsert(m.carts).values(session_id=session['id'],bundle=session['cart']['bundle'],data=session['cart'])
            c.execute(statement.on_conflict_do_update(index_elements=['session_id'],set_={
                'bundle':statement.excluded.bundle,'data':statement.excluded.data,'updated_at':utc()}))
        else:
            c.execute(delete(m.carts).where(m.carts.c.session_id==session['id']))

    def save_session(self,session):
        # Служебная совместимость для импорта/тестов; публичные изменения идут через commit_turn.
        with self.transaction() as c:
            version = session['version']+1
            state = {**session['state'],'version':version}
            result = c.execute(update(m.trip_states).where(m.trip_states.c.session_id==session['id'],
                m.trip_states.c.version==session['version']).values(state=state,version=version,updated_at=utc()))
            if not result.rowcount:
                raise Conflict()
            c.execute(insert(m.trip_state_history).values(session_id=session['id'],version=version,state=state,event={'kind':'maintenance'}))
            self.save_cart(c,session)
        session['version'],session['state'] = version,state

    def reserve(self,key,sid,request_hash,owner,lease_seconds):
        with self.transaction() as c:
            c.execute(delete(m.idempotency_keys).where(m.idempotency_keys.c.key==key,
                m.idempotency_keys.c.created_at < utc()-timedelta(hours=24)))
            statement = upsert(m.idempotency_keys).values(key=key,session_id=sid,request_hash=request_hash,owner=owner,
                lease_until=utc()+timedelta(seconds=lease_seconds))
            c.execute(statement.on_conflict_do_nothing(index_elements=['key']))
            row = c.execute(select(m.idempotency_keys).where(m.idempotency_keys.c.key==key).with_for_update()).mappings().one()
            if row['session_id']!=sid or row['request_hash']!=request_hash:
                return 'mismatch',None
            if row['response'] is not None:
                return 'done',row['response']
            if row['owner']==owner:
                return 'owned',None
            if row['lease_until']<=utc():
                c.execute(update(m.idempotency_keys).where(m.idempotency_keys.c.key==key).values(owner=owner,
                    lease_until=utc()+timedelta(seconds=lease_seconds)))
                return 'owned',None
            return 'pending',None

    def replay(self,key,sid,digest):
        with self.transaction() as c:
            return c.execute(select(m.idempotency_keys.c.response).where(m.idempotency_keys.c.key==key,
                m.idempotency_keys.c.session_id==sid,m.idempotency_keys.c.request_hash==digest)).scalar_one_or_none()

    def commit_turn(self,session,event,key,owner,response,messages,guards,*,change=True,order=None,preference=None):
        sid = session['id']
        with self.transaction() as c:
            c.execute(text('select pg_advisory_xact_lock(hashtext(:key))'),{'key':'stream:'+sid})
            lease = c.execute(select(m.idempotency_keys.c.owner).where(m.idempotency_keys.c.key==key).with_for_update()).scalar_one_or_none()
            if lease!=owner:
                raise LeaseLost()
            if change:
                version = session['version']+1
                state = {**session['state'],'version':version}
                result = c.execute(update(m.trip_states).where(m.trip_states.c.session_id==sid,
                    m.trip_states.c.version==session['version']).values(state=state,version=version,updated_at=utc()))
                if not result.rowcount:
                    raise Conflict()
                c.execute(insert(m.trip_state_history).values(session_id=sid,version=version,state=state,event=event))
                self.save_cart(c,session)
                response['body']['state'],response['body']['version'] = state,version
                if order:
                    self.write_order(c,order,key)
            else:
                # Отказ не меняет версию; ответ содержит свежий state даже при другом конкурентном ходе.
                row = c.execute(select(m.trip_states).where(m.trip_states.c.session_id==sid)).mappings().one()
                from common.sanitize import clean_tree
                response['body']['state'],response['body']['version'] = clean_tree(row['state']),row['version']
            for msg in messages:
                self.write_message(c,sid,msg)
                self.enqueue(c,'memory.Append',{'session_id':sid,'message_id':msg['id'],'role':msg['role'],
                    'text':msg['text'],'at':msg['created_at'],'user_id':session.get('user_id') or '','schema_version':'1'})
            if preference:
                event_id = uuid.uuid4().hex
                self.enqueue(c,'memory.Remember',{'user_id':session.get('user_id') or '', 'event_id':event_id,
                    'kind':preference,'payload_json':json.dumps(event,ensure_ascii=False),
                    'session_id':sid,'schema_version':'1'})
            for direction,verdict in guards:
                c.execute(insert(m.guard_events).values(id=uuid.uuid4().hex,session_id=sid,
                    message_id=next((msg['id'] for msg in messages if msg['role']==('user' if direction=='in' else 'agent')),None),
                    direction=direction,**{k:verdict[k] for k in ['verdict','labels','rules','score','degraded','latency_ms','policy_version']}))
            c.execute(update(m.idempotency_keys).where(m.idempotency_keys.c.key==key).values(response=response))
            self.emit(c,sid,'final',response['body'])
        return response

    @staticmethod
    def enqueue(c,topic,payload):
        c.execute(insert(m.outbox).values(id=uuid.uuid4().hex,topic=topic,payload=payload))

    @staticmethod
    def emit(c,sid,kind,payload):
        # Курсор SSE следует порядку commit одной сессии, а не выдаче sequence до commit.
        c.execute(text('select pg_advisory_xact_lock(hashtext(:key))'),{'key':'stream:'+sid})
        c.execute(insert(m.stream_events).values(session_id=sid,kind=kind,payload=payload))

    def stream_step(self,sid,payload):
        with self.transaction() as c:
            self.emit(c,sid,'step',payload)

    def stream_since(self,sid,cursor):
        with self.transaction() as c:
            return [dict(r) for r in c.execute(select(m.stream_events.c.id,m.stream_events.c.kind,m.stream_events.c.payload)
                .where(m.stream_events.c.session_id==sid,m.stream_events.c.id>cursor).order_by(m.stream_events.c.id).limit(100)).mappings()]

    def claim_outbox(self):
        with self.transaction() as c:
            earlier = m.outbox.alias('earlier')
            row = c.execute(select(m.outbox).where(m.outbox.c.sent_at.is_(None),m.outbox.c.locked_until<=utc(),
                ~exists(select(1).where(earlier.c.sent_at.is_(None),earlier.c.seq<m.outbox.c.seq,
                    earlier.c.payload['session_id'].astext==m.outbox.c.payload['session_id'].astext)))
                .order_by(m.outbox.c.seq).with_for_update(skip_locked=True).limit(1)).mappings().first()
            if row is None:
                return None
            c.execute(update(m.outbox).where(m.outbox.c.id==row['id']).values(attempts=m.outbox.c.attempts+1,
                locked_until=utc()+timedelta(seconds=min(60,2**min(row['attempts']+1,6)))))
            return dict(row)

    def ack_outbox(self,event_id):
        with self.transaction() as c:
            c.execute(update(m.outbox).where(m.outbox.c.id==event_id).values(sent_at=utc()))

    def cleanup(self):
        with self.transaction() as c:
            for table,days in [(m.idempotency_keys,1),(m.stream_events,1),(m.guard_events,30)]:
                c.execute(delete(table).where(table.c.created_at<utc()-timedelta(days=days)))

    @staticmethod
    def write_order(c,order,key=None):
        statement = upsert(m.orders).values(id=order['order_id'],session_id=order['session_id'],idempotency_key=key,
            data=order,created_at=datetime.fromisoformat(order['created_at']))
        c.execute(statement.on_conflict_do_update(index_elements=['id'],set_={'data':statement.excluded.data}))

    def save_order(self,order):
        with self.transaction() as c:
            self.write_order(c,order)

    def get_order(self,order_id):
        with self.transaction() as c:
            return c.execute(select(m.orders.c.data).where(m.orders.c.id==order_id)).scalar_one_or_none()


STORE = Store()
