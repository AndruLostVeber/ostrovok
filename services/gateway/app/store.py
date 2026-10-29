"""Короткие транзакции Gateway. Внешние вызовы выполняются после возврата соединения."""
import asyncio
import copy
import hashlib
import os
import json
import threading
import uuid
from contextlib import contextmanager,asynccontextmanager
from datetime import datetime, timedelta, timezone
from sqlalchemy import exists,select, insert, update, delete, text,func,create_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.exc import IntegrityError
from common.db import engine
from app import models as m
from app.identity import TOKEN_DAYS,new_token,token_hash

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
        # Долгие advisory-блокировки используют отдельные соединения: занятый пул
        # не должен мешать коротким CAS-транзакциям активных ходов.
        self.locks = create_engine(self.engine.url,poolclass=NullPool,connect_args={'connect_timeout':2})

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

    def user_exists(self,uid):
        with self.transaction() as c:
            return c.execute(select(m.users.c.id).where(m.users.c.id==uid)).scalar_one_or_none() is not None

    def new_user(self):
        uid = 'u_'+uuid.uuid4().hex
        with self.transaction() as c:
            c.execute(insert(m.users).values(id=uid))
        return uid

    @asynccontextmanager
    async def user_lock(self,uid,*,exclusive=False,sid=None):
        # Блокировка уровня соединения охватывает RPC и конкурентный Forget.
        # Ожидание вынесено из цикла событий: ожидающий exclusive lock не мешает
        # текущему владельцу shared lock закончить сетевой вызов.
        if TEST_CONNECTION is not None:
            yield
            return
        connection = asyncio.create_task(asyncio.to_thread(self.locks.connect))
        try:
            c = await asyncio.shield(connection)
        except asyncio.CancelledError:
            (await connection).close()
            raise
        mode = '' if exclusive else '_shared'
        acquired = False
        turn = False
        try:
            task = asyncio.create_task(asyncio.to_thread(c.execute,
                text(f'select pg_advisory_lock{mode}(hashtextextended(:key,0))'),{'key':'user:'+uid}))
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                acquired = True
                raise
            acquired = True
            if sid:
                turn = c.execute(text('select pg_try_advisory_lock(hashtextextended(:key,0))'),{'key':'turn:'+sid}).scalar_one()
                if not turn:
                    from fastapi import HTTPException
                    raise HTTPException(429,'В этой поездке уже выполняется ход')
            yield
        finally:
            try:
                if turn:
                    c.execute(text('select pg_advisory_unlock(hashtextextended(:key,0))'),{'key':'turn:'+sid})
                if acquired:
                    c.execute(text(f'select pg_advisory_unlock{mode}(hashtextextended(:key,0))'),{'key':'user:'+uid})
            finally:
                c.close()

    def admit_turn(self,uid):
        with self.transaction() as c:
            if c.execute(select(m.users.c.id).where(m.users.c.id==uid).with_for_update()).scalar_one_or_none() is None:
                return False
            c.execute(delete(m.turn_requests).where(m.turn_requests.c.created_at<utc()-timedelta(minutes=1)))
            count = c.execute(select(func.count()).select_from(m.turn_requests).where(m.turn_requests.c.user_id==uid)).scalar_one()
            if count>=30:
                from fastapi import HTTPException
                raise HTTPException(429,'Не больше 30 ходов в минуту. Подождите немного.')
            c.execute(insert(m.turn_requests).values(user_id=uid))
            return True

    def forget_user(self,uid):
        with self.transaction() as c:
            sids = select(m.sessions.c.id).where(m.sessions.c.user_id==uid)
            c.execute(delete(m.outbox).where((m.outbox.c.payload['user_id'].astext==uid) |
                m.outbox.c.payload['session_id'].astext.in_(sids)))
            c.execute(delete(m.users).where(m.users.c.id==uid))

    def anonymous_exists(self,uid):
        # id аккаунта не принимается из cookie: аккаунт открывается только токеном входа.
        with self.transaction() as c:
            return c.execute(select(m.users.c.id).where(m.users.c.id==uid,m.users.c.email.is_(None))).scalar_one_or_none() is not None

    def user_by_token(self,token):
        with self.transaction() as c:
            return c.execute(select(m.auth_tokens.c.user_id).where(m.auth_tokens.c.token_hash==token_hash(token),
                m.auth_tokens.c.expires_at>utc())).scalar_one_or_none()

    def account_email(self,uid):
        with self.transaction() as c:
            return c.execute(select(m.users.c.email).where(m.users.c.id==uid)).scalar_one_or_none()

    def account_by_email(self,email):
        with self.transaction() as c:
            row = c.execute(select(m.users.c.id,m.users.c.password_hash).where(m.users.c.email==email)).first()
            return (row.id,row.password_hash) if row else None

    def register(self,uid,email,password_hash):
        try:
            with self.transaction() as c:
                if c.execute(select(m.users.c.id).where(m.users.c.email==email)).first():
                    return False
                return bool(c.execute(update(m.users).where(m.users.c.id==uid,m.users.c.email.is_(None))
                    .values(email=email,password_hash=password_hash,registered_at=utc())).rowcount)
        except IntegrityError:
            return False  # Тот же email одновременно занял другой браузер.

    def issue_token(self,uid):
        token = new_token()
        with self.transaction() as c:
            c.execute(delete(m.auth_tokens).where(m.auth_tokens.c.user_id==uid,m.auth_tokens.c.expires_at<=utc()))
            c.execute(insert(m.auth_tokens).values(token_hash=token_hash(token),user_id=uid,
                expires_at=utc()+timedelta(days=TOKEN_DAYS)))
        return token

    def revoke_token(self,token):
        with self.transaction() as c:
            c.execute(delete(m.auth_tokens).where(m.auth_tokens.c.token_hash==token_hash(token)))

    def login_blocked(self,email):
        with self.transaction() as c:
            c.execute(delete(m.auth_failures).where(m.auth_failures.c.created_at<utc()-timedelta(minutes=15)))
            return c.execute(select(func.count()).select_from(m.auth_failures).where(m.auth_failures.c.email==email)).scalar_one()>=10

    def login_failed(self,email):
        with self.transaction() as c:
            c.execute(insert(m.auth_failures).values(email=email))

    def has_sessions(self,uid):
        with self.transaction() as c:
            return c.execute(select(m.sessions.c.id).where(m.sessions.c.user_id==uid).limit(1)).first() is not None

    def list_sessions(self,uid,limit=30):
        """Поездки пользователя для меню: только начатые, свежие сверху."""
        first = (select(m.messages.c.text).where(m.messages.c.session_id==m.sessions.c.id,m.messages.c.role=='user')
            .order_by(m.messages.c.seq).limit(1).scalar_subquery())
        with self.transaction() as c:
            rows = c.execute(select(m.sessions.c.id,m.trip_states.c.state,m.trip_states.c.updated_at,first.label('first'))
                .join(m.trip_states,m.trip_states.c.session_id==m.sessions.c.id)
                .where(m.sessions.c.user_id==uid,first.is_not(None))
                .order_by(m.trip_states.c.updated_at.desc()).limit(limit)).mappings().all()
        result = []
        for row in rows:
            brief = row['state'].get('brief') or {}
            chosen = next((d for d in row['state'].get('destinations') or [] if d.get('destination_id')==brief.get('destination_id')),None)
            result.append({'session_id':row['id'],'first_message':row['first'],'updated_at':row['updated_at'].isoformat(),
                'city':(chosen or {}).get('city') or brief.get('wanted_destination') or brief.get('destination_scope'),
                'month':brief.get('month'),'stage':row['state'].get('stage')})
        return result

    def merge_user(self,src,dst):
        """Сессии, корзины и заказы анонима переходят к аккаунту; аноним удаляется."""
        with self.transaction() as c:
            moved = c.execute(update(m.sessions).where(m.sessions.c.user_id==src).values(user_id=dst)).rowcount
            c.execute(text("""UPDATE gateway.outbox SET payload=jsonb_set(payload,'{user_id}',to_jsonb(CAST(:dst AS text)))
                WHERE payload->>'user_id'=:src"""),{'src':src,'dst':dst})
            c.execute(delete(m.users).where(m.users.c.id==src))
        return moved

    def outbox_owner(self,event_id):
        with self.transaction() as c:
            return c.execute(select(m.outbox.c.payload['user_id'].astext).where(m.outbox.c.id==event_id,
                m.outbox.c.sent_at.is_(None))).scalar_one_or_none()

    def delivery_live(self,row):
        with self.transaction() as c:
            return c.execute(select(m.outbox.c.id).join(m.sessions,
                m.sessions.c.id==m.outbox.c.payload['session_id'].astext).join(m.users,m.users.c.id==m.sessions.c.user_id)
                .where(m.outbox.c.id==row['id'],m.outbox.c.sent_at.is_(None),m.users.c.id==row['payload'].get('user_id'))).first() is not None

    def copy_basket(self,source_sid,bundle_id,uid,*,sid=None):
        target = sid or 's_'+uuid.uuid4().hex
        # Вызывающий код задаёт детерминированный sid, изолированный по пользователю.
        copy_hash = hashlib.sha256((source_sid+':'+bundle_id).encode()).hexdigest()
        existing = self.get_session(target)
        if existing is not None:
            if existing['user_id']!=uid:
                return None
            with self.transaction() as c:
                initial = c.execute(select(m.trip_state_history).where(m.trip_state_history.c.session_id==target,
                    m.trip_state_history.c.version==0)).mappings().one()
                if initial['event'].get('copy_hash')!=copy_hash:
                    from fastapi import HTTPException
                    raise HTTPException(422,'ключ уже использован для другой корзины')
            return {**existing,'state':initial['state'],'version':0,'messages':[]}
        source = self.get_session(source_sid)
        if source is None or not source['cart'] or source['cart']['bundle']['bundle_id']!=bundle_id:
            return None
        state = copy.deepcopy(source['state'])
        state.update(version=0,stage='cart',order_id=None)
        copy_session = {'id':target,'user_id':uid,'version':0,'state':state,'messages':[],
            'cart':{**copy.deepcopy(source['cart']),'session_id':target}}
        with self.transaction() as c:
            created = c.execute(upsert(m.sessions).values(id=target,user_id=uid).on_conflict_do_nothing().returning(m.sessions.c.id)).scalar_one_or_none()
            if created:
                c.execute(insert(m.trip_states).values(session_id=target,version=0,state=state))
                c.execute(insert(m.trip_state_history).values(session_id=target,version=0,state=state,
                    event={'kind':'shared_copy','copy_hash':copy_hash}))
                self.save_cart(c,copy_session)
        if not created:
            return self.copy_basket(source_sid,bundle_id,uid,sid=target)
        return self.get_session(target)

    def new_session(self,sid=None,user_id=None):
        sid = sid or 's_'+uuid.uuid4().hex
        user_id = user_id or self.new_user()
        state = empty_state()
        with self.transaction() as c:
            created = c.execute(upsert(m.sessions).values(id=sid,user_id=user_id).on_conflict_do_nothing(index_elements=['id']).returning(m.sessions.c.id)).scalar_one_or_none()
            if created is not None:
                c.execute(insert(m.trip_states).values(session_id=sid,version=0,state=state))
                c.execute(insert(m.trip_state_history).values(session_id=sid,version=0,state=state,event={'kind':'created'}))
        return self.get_session(sid)

    def get_session(self,sid):
        # Состояние, корзина и сообщения читаются из одного снимка.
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

    def commit_turn(self,session,event,key,owner,response,messages,guards,*,change=True,order=None,preference=None,preference_details=None):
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
                snapshot = {'action':(event.get('action') or {}).get('type') or ('select_bundle' if event['kind']=='cart' else event['kind']),
                    'brief':session['state']['brief'],'chosen_bundle':(session.get('cart') or {}).get('bundle'),
                    'stage':session['state']['stage']}
                for extra in preference_details or [{}]:
                    self.enqueue(c,'memory.Remember',{'user_id':session.get('user_id') or '', 'event_id':uuid.uuid4().hex,
                        'kind':preference,'payload_json':json.dumps({**snapshot,**extra},ensure_ascii=False),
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
