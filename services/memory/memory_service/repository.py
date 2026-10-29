"""Durable inbox и LTM. Транзакция доставки Redis не охватывает вызов LLM."""
import json
import os
import uuid
from collections import Counter
from contextlib import contextmanager
from sqlalchemy import text
from common.db import engine
from memory_service import inbox
from memory_service.embedding import embedding, literal


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def lock(c, key, fence=None):
    if fence is not None:
        fence.check()
        remaining = fence.timeout_ms()
        if remaining is not None:
            c.execute(text("SELECT set_config('statement_timeout',:timeout,true)"), {'timeout':str(remaining)})
    c.execute(text('select pg_advisory_xact_lock(hashtextextended(:key,0))'), {'key': 'memory:'+key})
    if fence is not None:
        fence.check()


def profile_from_events(events):
    counters = {}
    rejected = Counter()
    interests = Counter()
    for kind, payload in events:
        state = payload.get('state') if isinstance(payload.get('state'), dict) else {}
        brief = payload.get('brief') or state.get('brief') or {}
        if not isinstance(brief, dict):
            continue
        if kind == 'rejected':
            destination = payload.get('destination') if isinstance(payload.get('destination'), dict) else {}
            country = payload.get('country') or destination.get('country')
            if isinstance(country, str) and country:
                rejected[country] += 1
            for country in brief.get('disliked_countries', []) if isinstance(brief.get('disliked_countries', []), list) else []:
                if isinstance(country, str):
                    rejected[country] += 1
            continue
        for key in ('origin_city', 'adults', 'children_ages', 'pets', 'budget_level', 'visas'):
            value = brief.get(key)
            if value is not None and value != '':
                counters.setdefault(key, Counter())[encoded(value)] += 1
        if 'budget_level' not in brief:
            budget, adults, nights = brief.get('budget_rub'), brief.get('adults'), brief.get('nights')
            if all(isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 for value in (budget, adults, nights)):
                per_night = budget / adults / nights
                level = 'low' if per_night < 12000 else 'mid' if per_night < 22000 else 'high'
                counters.setdefault('budget_level', Counter())[encoded(level)] += 1
        for interest in brief.get('interests', []) if isinstance(brief.get('interests', []), list) else []:
            if isinstance(interest, str):
                interests[interest] += 1
    result = {key: json.loads(counts.most_common(1)[0][0]) for key, counts in counters.items()}
    if interests:
        result['interests'] = [value for value, _ in interests.most_common(10)]
    if rejected:
        result['disliked_countries'] = sorted(country for country, count in rejected.items() if count >= 2)
    return result


class Repository:
    def __init__(self, url=None):
        self.engine = engine(url or os.getenv('MEMORY_DATABASE_URL') or os.environ['DATABASE_URL'])

    @contextmanager
    def transaction(self, fence=None):
        if fence is not None:
            fence.check()
        if inbox.TEST_CONNECTION is not None:
            with inbox._lock, inbox.TEST_CONNECTION.begin_nested():
                if fence is not None:
                    fence.check()
                yield inbox.TEST_CONNECTION
                if fence is not None:
                    fence.check()
        else:
            with self.engine.begin() as c:
                if fence is not None:
                    fence.check()
                yield c
                if fence is not None:
                    fence.check()

    @staticmethod
    def _user(c, uid):
        if uid:
            c.execute(text('INSERT INTO memory.users(id) VALUES(:uid) ON CONFLICT(id) DO UPDATE SET last_seen_at=now()'), {'uid': uid})

    @staticmethod
    def _resolve(c, uid, fence=None):
        # Аноним, слитый с аккаунтом, больше не создаёт своих строк: поздние события outbox
        # идут к аккаунту. Блокировка старого id берётся до чтения алиаса, Merge держит её же.
        if not uid:
            return uid
        lock(c, 'user:'+uid, fence)
        target = c.execute(text('SELECT to_id FROM memory.user_aliases WHERE from_id=:uid'), {'uid': uid}).scalar_one_or_none()
        if target:
            lock(c, 'user:'+target, fence)
        return target or uid

    @classmethod
    def _session(cls, c, sid, uid):
        cls._user(c, uid)
        c.execute(text('INSERT INTO memory.stm_sessions(session_id,user_id) VALUES(:sid,:uid) ON CONFLICT DO NOTHING'), {'sid': sid, 'uid': uid or None})
        row = c.execute(text('SELECT * FROM memory.stm_sessions WHERE session_id=:sid FOR UPDATE'), {'sid': sid}).mappings().one()
        if row['user_id'] and uid and row['user_id'] != uid:
            raise ValueError('session_owner_conflict')
        if uid and not row['user_id']:
            c.execute(text('UPDATE memory.stm_sessions SET user_id=:uid WHERE session_id=:sid'), {'uid': uid, 'sid': sid})
        return row['generation']

    @staticmethod
    def _insert(c, event_id, topic, payload, generation=0):
        return c.execute(text("""INSERT INTO memory.inbox(event_id,topic,payload,session_id,user_id,generation)
            VALUES(:id,:topic,CAST(:payload AS jsonb),:sid,:uid,:generation) ON CONFLICT DO NOTHING RETURNING event_id"""),
            {'id': event_id, 'topic': topic, 'payload': encoded(payload), 'sid': payload.get('session_id') or None,
             'uid': payload.get('user_id') or None, 'generation': generation}).scalar_one_or_none() is not None

    def append(self, payload, fence=None):
        sid = payload['session_id']
        with self.transaction(fence) as c:
            uid = self._resolve(c, payload.get('user_id') or '', fence)
            payload = {**payload, 'user_id': uid}
            lock(c, 'event:'+payload['message_id'], fence)
            if c.execute(text('SELECT 1 FROM memory.inbox WHERE event_id=:id'), {'id': payload['message_id']}).first():
                return False
            lock(c, 'session:'+sid, fence)
            if fence is not None:
                fence.check()
            generation = self._session(c, sid, uid)
            return self._insert(c, payload['message_id'], 'Append', payload, generation)

    @staticmethod
    def _remember(c, payload):
        uid = payload.get('user_id')
        if not uid:
            return  # Анонимные события не создают общий профиль всех анонимных пользователей.
        Repository._user(c, uid)
        body = json.loads(payload.get('payload_json') or '{}')
        kind = {'select_destination': 'chose', 'select_bundle': 'chose', 'checkout': 'chose'}.get(payload.get('kind'), payload.get('kind'))
        if kind not in {'chose', 'rejected', 'edited', 'asked'}:
            return  # Старые события принимаются без выдуманного предпочтения.
        event_id = payload['event_id']
        accepted = c.execute(text("""INSERT INTO memory.preference_events(id,event_id,user_id,kind,payload)
            VALUES(:id,:event,:uid,:kind,CAST(:payload AS jsonb)) ON CONFLICT(event_id) DO NOTHING RETURNING id"""),
            {'id': str(uuid.uuid5(uuid.NAMESPACE_URL, event_id)), 'event': event_id, 'uid': uid,
             'kind': kind, 'payload': encoded(body)}).scalar_one_or_none()
        if accepted is None:
            return
        sid = payload.get('session_id') or ''
        state = body.get('state') if isinstance(body.get('state'), dict) else {}
        brief = body.get('brief') or state.get('brief') or {}
        if not isinstance(brief, dict):
            brief = {}
        bundle = body.get('chosen_bundle')
        action = body.get('action') or body.get('type') or ''
        if isinstance(action, dict):
            action = action.get('type', '')
        status = 'ordered' if action == 'checkout' or body.get('kind') == 'checkout' else 'closed' if action == 'closed' or body.get('status') == 'closed' else 'planning'
        if sid:
            Repository._session(c, sid, uid)
            trip_id = str(uuid.uuid5(uuid.NAMESPACE_URL, uid+':'+sid))
            c.execute(text("""INSERT INTO memory.trips(id,user_id,session_id,brief,chosen_bundle,status)
                VALUES(:id,:uid,:sid,CAST(:brief AS jsonb),CAST(:bundle AS jsonb),:status)
                ON CONFLICT(user_id,session_id) DO UPDATE SET
                brief=CASE WHEN EXCLUDED.brief='{}'::jsonb THEN memory.trips.brief ELSE EXCLUDED.brief END,
                chosen_bundle=COALESCE(EXCLUDED.chosen_bundle,memory.trips.chosen_bundle),
                status=CASE WHEN EXCLUDED.status='planning' THEN memory.trips.status ELSE EXCLUDED.status END"""),
                {'id': trip_id, 'uid': uid, 'sid': sid, 'brief': encoded(brief),
                 'bundle': encoded(bundle) if bundle is not None else None, 'status': status})
            if brief:
                vector = embedding(brief)
                if any(vector):
                    c.execute(text("""INSERT INTO memory.trip_embeddings(trip_id,embedding) VALUES(:id,CAST(:vector AS vector))
                        ON CONFLICT(trip_id) DO UPDATE SET embedding=EXCLUDED.embedding"""), {'id': trip_id, 'vector': literal(vector)})
        if status in {'ordered', 'closed'}:
            events = [(r.kind, r.payload) for r in c.execute(text('SELECT kind,payload FROM memory.preference_events WHERE user_id=:uid ORDER BY at,id'), {'uid': uid})]
            derived = profile_from_events(events)
            # Историческое событие без brief не стирает известные значения профиля.
            c.execute(text("""INSERT INTO memory.profiles(user_id,data) VALUES(:uid,CAST(:data AS jsonb))
                ON CONFLICT(user_id) DO UPDATE SET data=memory.profiles.data || EXCLUDED.data,updated_at=now()"""), {'uid': uid, 'data': encoded(derived)})

    def remember(self, payload, fence=None):
        sid = payload.get('session_id')
        with self.transaction(fence) as c:
            uid = self._resolve(c, payload.get('user_id'), fence)
            if uid:
                payload = {**payload, 'user_id': uid}
            lock(c, 'event:'+payload['event_id'], fence)
            if sid:
                lock(c, 'session:'+sid, fence)
            if fence is not None:
                fence.check()
            if not self._insert(c, payload['event_id'], 'Remember', payload):
                return False
            self._remember(c, payload)
            c.execute(text('UPDATE memory.inbox SET processed_at=now() WHERE event_id=:id'), {'id': payload['event_id']})
            return True

    def session_owner(self, sid):
        with self.transaction() as c:
            row = c.execute(text('SELECT user_id FROM memory.stm_sessions WHERE session_id=:sid'), {'sid': sid}).first()
            return (row is not None, row[0] or '' if row is not None else '')

    def context_state(self, sid):
        with self.transaction() as c:
            row = c.execute(text("""SELECT generation, EXISTS(SELECT 1 FROM memory.inbox
                WHERE session_id=:sid AND processed_at IS NULL AND topic IN ('Append','Reset')) AS pending
                FROM memory.stm_sessions WHERE session_id=:sid"""), {'sid': sid}).first()
            return (row[0], row[1]) if row is not None else (None, True)

    def profile(self, uid):
        with self.transaction() as c:
            return c.execute(text('SELECT data FROM memory.profiles WHERE user_id=:uid'), {'uid': uid}).scalar_one_or_none() or {}

    def similar(self, uid, brief, k):
        vector = embedding(brief)
        if not uid or not any(vector):
            return []
        with self.transaction() as c:
            rows = c.execute(text("""SELECT t.id,t.session_id,t.brief,t.chosen_bundle,t.status,
                1-(e.embedding <=> CAST(:vector AS vector)) AS score
                FROM memory.trips t JOIN memory.trip_embeddings e ON e.trip_id=t.id
                WHERE t.user_id=:uid ORDER BY e.embedding <=> CAST(:vector AS vector),t.id LIMIT :k"""),
                {'uid': uid, 'vector': literal(vector), 'k': min(20, max(1, k or 3))}).mappings()
            return [{**dict(row), 'score': round(row['score'], 6)} for row in rows]

    def pending(self, limit=50):
        with self.transaction() as c:
            return [r[0] for r in c.execute(text('SELECT event_id FROM memory.inbox WHERE processed_at IS NULL ORDER BY seq LIMIT :n'), {'n': limit})]

    def deliver(self, event_id, stm):
        with self.transaction() as c:
            row = c.execute(text('SELECT * FROM memory.inbox WHERE event_id=:id AND processed_at IS NULL'), {'id': event_id}).mappings().first()
            if row is None:
                return
            uid, sid = row['user_id'], row['session_id']
            if uid:
                lock(c, 'user:'+uid)
            if sid:
                lock(c, 'session:'+sid)
            row = c.execute(text('SELECT * FROM memory.inbox WHERE event_id=:id AND processed_at IS NULL FOR UPDATE'), {'id': event_id}).mappings().first()
            if row is None:
                return
            # Доставляем весь предшествующий префикс, иначе конкурентные RPC пропустят
            # старшие события и вернут ACK, оставив доступный Redis с частичной историей.
            rows = c.execute(text("""SELECT * FROM memory.inbox WHERE session_id=:sid
                AND processed_at IS NULL AND seq<=:seq ORDER BY seq LIMIT 100 FOR UPDATE"""),
                {'sid': sid, 'seq': row['seq']}).mappings().all() if sid else [row]
            for item in rows:
                if item['topic'] == 'Remember':
                    self._remember(c, item['payload'])
                elif item['topic'] in {'Append', 'Reset'}:
                    generation = c.execute(text('SELECT generation FROM memory.stm_sessions WHERE session_id=:sid'), {'sid': sid}).scalar_one_or_none()
                    if generation is None and item['topic'] == 'Append':
                        generation = self._session(c, sid, uid)
                    if generation == item['generation']:
                        count = stm.append(sid, generation, item['payload']) if item['topic'] == 'Append' else stm.reset(sid, generation)
                        if count:
                            c.execute(text('UPDATE memory.stm_sessions SET needs_compact=true WHERE session_id=:sid'), {'sid': sid})
                c.execute(text('UPDATE memory.inbox SET processed_at=now() WHERE event_id=:id'), {'id': item['event_id']})

    def compact_candidates(self):
        with self.transaction() as c:
            return [(r.session_id, r.generation, r.user_id or "") for r in c.execute(text('SELECT session_id,generation,user_id FROM memory.stm_sessions WHERE needs_compact ORDER BY session_id LIMIT 50'))]

    def compact_finished(self, sid, generation, stm):
        with self.transaction() as c:
            lock(c, 'session:'+sid)
            if not stm.pending(sid):
                c.execute(text('UPDATE memory.stm_sessions SET needs_compact=false WHERE session_id=:sid AND generation=:g'), {'sid': sid, 'g': generation})

    def reset(self, sid, fence=None):
        with self.transaction(fence) as c:
            owner = c.execute(text('SELECT user_id FROM memory.stm_sessions WHERE session_id=:sid'), {'sid': sid}).first()
            if owner is None:
                return None
            if owner[0]:
                lock(c, 'user:'+owner[0], fence)
            lock(c, 'session:'+sid, fence)
            current = c.execute(text('SELECT user_id FROM memory.stm_sessions WHERE session_id=:sid FOR UPDATE'), {'sid': sid}).first()
            if current is None or current[0] != owner[0]:
                return None  # Forget удалил сессию; Reset не создаёт её заново.
            if fence is not None:
                fence.check()
            generation = c.execute(text('UPDATE memory.stm_sessions SET generation=generation+1,needs_compact=false WHERE session_id=:sid RETURNING generation'), {'sid': sid}).scalar_one()
            c.execute(text("UPDATE memory.inbox SET processed_at=now() WHERE session_id=:sid AND topic IN ('Append','Reset')"), {'sid': sid})
            event_id = 'reset:'+uuid.uuid4().hex
            self._insert(c, event_id, 'Reset', {'session_id': sid}, generation)
            return event_id

    def forget(self, uid, stm, fence=None):
        if not uid:
            return
        with self.transaction(fence) as c:
            lock(c, 'user:'+uid, fence)
            sessions = [r[0] for r in c.execute(text('SELECT session_id FROM memory.stm_sessions WHERE user_id=:uid ORDER BY session_id'), {'uid': uid})]
            for sid in sessions:
                lock(c, 'session:'+sid, fence)
            if fence is not None:
                fence.check()
            stm.forget(sessions)  # При недоступном Redis откатываем PG и не подтверждаем полное удаление.
            c.execute(text("DELETE FROM memory.inbox WHERE user_id=:uid OR payload->>'user_id'=:uid OR session_id IN (SELECT session_id FROM memory.stm_sessions WHERE user_id=:uid)"), {'uid': uid})
            c.execute(text('DELETE FROM memory.users WHERE id=:uid'), {'uid': uid})

    def merge(self, src, dst, fence=None):
        """Переносит LTM анонима в аккаунт. Повтор после успеха ничего не меняет."""
        if not src or not dst or src == dst:
            raise ValueError('merge_users')
        with self.transaction(fence) as c:
            # Порядок блокировок совпадает с _resolve: сначала старый id, затем аккаунт.
            lock(c, 'user:'+src, fence)
            lock(c, 'user:'+dst, fence)
            if fence is not None:
                fence.check()
            done = c.execute(text('SELECT to_id FROM memory.user_aliases WHERE from_id=:src'), {'src': src}).scalar_one_or_none()
            if done is not None:
                if done != dst:
                    raise ValueError('merge_conflict')
                return
            self._user(c, dst)
            if c.execute(text('SELECT 1 FROM memory.users WHERE id=:src'), {'src': src}).first():
                params = {'src': src, 'dst': dst}
                c.execute(text('UPDATE memory.preference_events SET user_id=:dst WHERE user_id=:src'), params)
                c.execute(text('UPDATE memory.trips SET user_id=:dst WHERE user_id=:src'), params)
                c.execute(text('UPDATE memory.stm_sessions SET user_id=:dst WHERE user_id=:src'), params)
                c.execute(text("""UPDATE memory.inbox SET user_id=:dst,
                    payload=CASE WHEN payload ? 'user_id' THEN jsonb_set(payload,'{user_id}',to_jsonb(CAST(:dst AS text))) ELSE payload END
                    WHERE user_id=:src OR payload->>'user_id'=:src"""), params)
                profiles = dict(c.execute(text('SELECT user_id,data FROM memory.profiles WHERE user_id IN (:src,:dst)'), params).all())
                if profiles:
                    events = [(r.kind, r.payload) for r in c.execute(text('SELECT kind,payload FROM memory.preference_events WHERE user_id=:dst ORDER BY at,id'), params)]
                    # Пересчёт по общей истории: два отказа от страны в анонимной и в аккаунтной сессии — уже устойчивый отказ.
                    data = {**profiles.get(src, {}), **profiles.get(dst, {}), **profile_from_events(events)}
                    c.execute(text("""INSERT INTO memory.profiles(user_id,data) VALUES(:dst,CAST(:data AS jsonb))
                        ON CONFLICT(user_id) DO UPDATE SET data=EXCLUDED.data,updated_at=now()"""), {'dst': dst, 'data': encoded(data)})
                c.execute(text('UPDATE memory.user_aliases SET to_id=:dst WHERE to_id=:src'), params)
                c.execute(text('DELETE FROM memory.users WHERE id=:src'), params)
            c.execute(text('INSERT INTO memory.user_aliases(from_id,to_id) VALUES(:src,:dst)'), {'src': src, 'dst': dst})

    def close(self):
        self.engine.dispose()
