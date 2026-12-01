"""Предложения и кэш источников в PostgreSQL. Ошибка не становится пустой выдачей."""
import functools
import contextvars
import time
import statistics
import hashlib
import json
import os
import threading
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from sqlalchemy import select, insert, delete, func, text, Integer
from sqlalchemy.dialects.postgresql import insert as upsert_pg
from common.db import engine
from travel_mcp import models as m

JSON_DIR = 'flights'
DEFAULT_MAX_AGE_DAYS = .25
TEST_CONNECTION = None
_test_lock = threading.RLock()


def stamp(value=None):
    value = datetime.fromisoformat(value) if isinstance(value,str) else value or datetime.now(timezone.utc)
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


@functools.lru_cache(maxsize=8)
def _engine(url):
    return engine(url)


class Store:
    def __init__(self, shared=False):
        self.connection = None
        url=os.getenv('PARSING_DATABASE_URL') or os.environ['DATABASE_URL']
        self.engine = _engine(url) if shared else engine(url)

    @contextmanager
    def transaction(self):
        target = self.connection if self.connection is not None else TEST_CONNECTION
        if target is not None:
            with _test_lock, target.begin_nested():
                yield target
        else:
            with self.engine.begin() as connection:
                yield connection

    def close(self):
        self.engine.dispose()


def connect(data_dir=None, *, shared=False):
    return Store(shared=shared)


def record_fetch(connection, source, kind, key, params, status, raw=None, fetched_at=None, error=None, attempts=1, latency_ms=0, http_code=None):
    fetch_id = uuid.uuid4().hex
    connection.execute(insert(m.source_fetch).values(id=fetch_id, source=source, kind=kind, request_key=key,
        params=params, status=status, http_code=http_code, latency_ms=latency_ms, attempts=attempts, error=error,
        fetched_at=stamp(fetched_at), raw=raw))
    return fetch_id


def latest(connection, key, kind):
    return connection.execute(select(m.source_fetch).where(m.source_fetch.c.request_key==key,
        m.source_fetch.c.kind==kind, m.source_fetch.c.status.in_(['ok','empty']))
        .order_by(m.source_fetch.c.fetched_at.desc()).limit(1)).mappings().first()


def fresh(row, hours):
    return row is not None and stamp(row['fetched_at']) >= stamp()-timedelta(hours=hours)


def newer_snapshot(connection, key, kind, fetched):
    # Сериализуем замену одного snapshot, включая первый запрос без существующей строки.
    connection.execute(text('select pg_advisory_xact_lock(hashtext(:key))'), {'key':kind+':'+key})
    previous = latest(connection, key, kind)
    return previous is None or stamp(previous['fetched_at']) < fetched


def request_key(origin, destination, period):
    return f'{origin}:{destination}:{period}'


def fetched_recently(store, origin, destination, period, max_age_hours):
    with store.transaction() as connection:
        return fresh(latest(connection,request_key(origin,destination,period),'flight'),max_age_hours)


def upsert(store, rows, fetch_meta=None):
    if not rows and fetch_meta is None:
        return 0
    with store.transaction() as connection:
        fetched = max((stamp(row['fetched_at']) for row in rows),default=stamp())
        meta = fetch_meta or {}
        fetch_id = record_fetch(connection,'travelpayouts','flight',meta.get('key','import'),meta.get('params',{}),
            'ok' if rows else 'empty',fetched_at=fetched,attempts=meta.get('attempts',0),
            latency_ms=meta.get('latency_ms',0),http_code=meta.get('http_code'))
        for row in rows:
            identity = [row.get(key,'') for key in ['origin','destination','depart_date','departure_at','airline','flight_number']]
            offer_id = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
            link = row.get('link')
            if link and link.startswith('/'):
                link = 'https://www.aviasales.ru'+link
            payload = sanitized_payload({**row,'link':link,'duration_min':row.get('duration_min')})
            statement = upsert_pg(m.offer).values(id=offer_id, fetch_id=fetch_id, source=row.get('source','aviasales'),
                kind='flight', request_key=request_key(row['origin'],row['destination'],row['depart_date']),
                destination_id=row['destination'], start_at=stamp(row['departure_at']), price_rub=row['price_rub'],
                currency='RUB', payload=payload, booking_url=payload.get('link'),
                valid_until=stamp(row['fetched_at'])+timedelta(hours=6))
            updates = {key:getattr(statement.excluded,key) for key in ['fetch_id','price_rub','valid_until']}
            # COALESCE выполняется в момент конфликта, после ожидания конкурентного writer.
            link = func.coalesce(func.nullif(statement.excluded.payload['link'].astext,''),m.offer.c.payload['link'].astext)
            duration = func.coalesce(statement.excluded.payload['duration_min'].astext.cast(Integer),
                m.offer.c.payload['duration_min'].astext.cast(Integer))
            updates.update(payload=statement.excluded.payload.op('||')(func.jsonb_build_object('link',link,'duration_min',duration)),
                booking_url=link)
            connection.execute(statement.on_conflict_do_update(index_elements=['id'],set_=updates,
                where=m.offer.c.valid_until<=statement.excluded.valid_until))
    return len(rows)


def log_fetch(store, origin, destination, period, rows, fetched_at=None):
    with store.transaction() as connection:
        record_fetch(connection,'travelpayouts','flight',request_key(origin,destination,period),
            {'origin':origin,'destination':destination,'period':period},'ok' if rows else 'empty',fetched_at=fetched_at)


def log_error(store, source, kind, key, params=None):
    with store.transaction() as connection:
        record_fetch(connection,source,kind,key,params or {},'error',error='источник недоступен')


def save_calendar(store, origin, destination, period, prices, fetched_at=None, **metrics):
    fetched = stamp(fetched_at)
    key = request_key(origin,destination,'calendar:'+period)
    with store.transaction() as connection:
        if not newer_snapshot(connection,key,'calendar',fetched):
            return
        connection.execute(delete(m.price_calendar).where(m.price_calendar.c.origin==origin,
            m.price_calendar.c.destination==destination,m.price_calendar.c.period==period))
        for day, price in prices.items():
            connection.execute(insert(m.price_calendar).values(source='aviasales_calendar',origin=origin,
                destination=destination,period=period,day=date.fromisoformat(day),price_rub=price,fetched_at=fetched))
        record_fetch(connection,'aviasales_calendar','calendar',key,{'origin':origin,'destination':destination,'period':period},
            'ok' if prices else 'empty',fetched_at=fetched,**metrics)


def load_calendar(store, origin, destination, period, max_age_hours):
    with store.transaction() as connection:
        connection.execute(text('select pg_advisory_xact_lock(hashtext(:key))'),
            {'key':'calendar:'+request_key(origin,destination,'calendar:'+period)})
        row = latest(connection,request_key(origin,destination,'calendar:'+period),'calendar')
        if row is None or max_age_hours is not None and not fresh(row,max_age_hours):
            return None
        rows = connection.execute(select(m.price_calendar).where(m.price_calendar.c.origin==origin,
            m.price_calendar.c.destination==destination,m.price_calendar.c.period==period)).mappings()
        return {row['day'].isoformat():row['price_rub'] for row in rows}


def save_region(store, destination, region, fetched_at=None):
    with store.transaction() as connection:
        statement = upsert_pg(m.hotel_region).values(destination_id=destination,region=region,fetched_at=stamp(fetched_at))
        connection.execute(statement.on_conflict_do_update(index_elements=['destination_id'],set_={
            'region':statement.excluded.region,'fetched_at':statement.excluded.fetched_at},
            where=m.hotel_region.c.fetched_at < statement.excluded.fetched_at))


def load_region(store, destination):
    with store.transaction() as connection:
        row = connection.execute(select(m.hotel_region.c.region).where(m.hotel_region.c.destination_id==destination)).first()
        return False if row is None else row[0]


def save_offers(store,key,hotels,fetched_at=None,**metrics):
    parts=key.split('|')
    params={'destination_id':parts[0]}
    if len(parts)>1 and len(parts[1])==10:
        params['check_in']=parts[1]
    return save(store,'ostrovok','hotel',key,hotels,params,fetched_at=fetched_at,**metrics)


def load_offers(store, key, max_age_hours):
    with store.transaction() as connection:
        connection.execute(text('select pg_advisory_xact_lock(hashtext(:key))'), {'key':'hotel:'+key})
        row = latest(connection,key,'hotel')
        if not fresh(row,max_age_hours):
            return None
        payloads = list(connection.execute(select(m.offer.c.payload).where(m.offer.c.fetch_id==row['id'])
            .order_by(m.offer.c.id)).scalars())
        return payloads, row['fetched_at'].isoformat()


def segments(store, origin, destination, day, max_age_days=DEFAULT_MAX_AGE_DAYS, limit=3):
    with store.transaction() as connection:
        rows = connection.execute(select(m.offer.c.payload).where(m.offer.c.kind=='flight',
            m.offer.c.request_key==request_key(origin,destination,day.isoformat()),m.offer.c.valid_until>=stamp())
            .order_by(m.offer.c.price_rub).limit(limit)).scalars()
        return list(rows)


def covered_routes(store):
    with store.transaction() as connection:
        rows = connection.execute(select(m.offer.c.payload).where(m.offer.c.kind=='flight')).scalars()
        return {(row['origin'],row['destination']) for row in rows if 'origin' in row and 'destination' in row}


def stats(store):
    with store.transaction() as connection:
        rows = [r for r in connection.execute(select(m.offer.c.payload).where(m.offer.c.kind=='flight')).scalars() if 'origin' in r and 'destination' in r]
        return {'rows':len(rows),'routes':len({(r['origin'],r['destination']) for r in rows}),
            'first_day':min((r['depart_date'] for r in rows),default=None),
            'last_day':max((r['depart_date'] for r in rows),default=None),
            'last_fetch':max((r['fetched_at'] for r in rows),default=None)}


def clear(store):
    with store.transaction() as connection:
        connection.execute(delete(m.offer).where(m.offer.c.kind=='flight'))


def export_json(store, data_dir):
    directory = data_dir / JSON_DIR
    directory.mkdir(parents=True,exist_ok=True)
    with store.transaction() as connection:
        rows = list(connection.execute(select(m.offer.c.payload).where(m.offer.c.kind=='flight')).scalars())
    rows = [r for r in rows if 'origin' in r and 'destination' in r]
    paths = []
    for origin,destination in sorted({(r['origin'],r['destination']) for r in rows}):
        data = sorted([r for r in rows if (r['origin'],r['destination'])==(origin,destination)],
            key=lambda r:(r['depart_date'],r['departure_at'],r['airline'],r['flight_number']))
        path = directory / f'{origin}-{destination}.json'
        path.write_text(json.dumps(data,ensure_ascii=False,indent=1)+'\n')
        paths.append(path)
    return paths


def load_json(store, data_dir):
    total = 0
    for path in sorted((data_dir/JSON_DIR).glob('*.json')):
        try:
            rows = json.loads(path.read_text())
        except (ValueError,OSError):
            continue
        total += upsert(store,rows)
    return total


def rows_from_api(payload: dict, origin: str, destination: str) -> list[dict]:
    """Ответ Travelpayouts prices_for_dates → строки для БД. Поля, которых нет, не выдумываем: пишем None."""
    fetched_at = datetime.now().astimezone().isoformat(timespec="seconds")
    rows = []
    for item in payload.get("data") or []:
        departure_at = item.get("departure_at")
        price = item.get("price") or item.get("value")
        if not departure_at or not price:
            continue
        rows.append({
            "origin": item.get("origin") or origin,
            "destination": item.get("destination") or destination,
            "depart_date": departure_at[:10],
            "departure_at": departure_at,
            "airline": item.get("airline") or "",
            "flight_number": str(item.get("flight_number") or ""),
            "transfers": int(item.get("transfers") or item.get("number_of_changes") or 0),
            "duration_min": item.get("duration_to") or item.get("duration") or None,
            "price_rub": int(round(float(price))),
            # относительный путь вида /search/MOW1007AER1?t=… — ссылка на этот билет, абсолютную собирает flights.py
            "link": item.get("link"),
            "found_at": item.get("found_at"),
            "fetched_at": fetched_at,
            "source": "aviasales",
        })
    return rows



_used = contextvars.ContextVar("parsing_sources_used", default=None)
_score_cache = contextvars.ContextVar("parsing_score_cache",default=None)


@contextmanager
def source_scope():
    used = []
    token = _used.set(used)
    score_token = _score_cache.set({})
    try:
        yield used
    finally:
        _used.reset(token)
        _score_cache.reset(score_token)


def key_for(source, kind, params):
    digest = hashlib.sha256(json.dumps(params,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    return f"{source}:{kind}:{digest}"


def sanitized_payload(payload):
    """На диск попадают только очищенные строки; подозрительный текст не идёт в модель."""
    from common.sanitize import clean_tree, input_verdict, allowed_url
    import re
    flagged = False
    machine = {'id','source','kind','tz','currency','origin','destination','depart_date','fetched_at',
               'departure_at','depart_at','arrive_at','found_at','rate_id','hotel_id','transfer_id',
               'flight_number','airline','meal','cancellation','room_hash','checkin_time','checkout_time',
               'free_cancel_until','destination_id','origin_id'}
    def inspect(value,key=''):
        nonlocal flagged
        if isinstance(value,str):
            if key in machine or key.endswith('_id'):
                if 'injection' in input_verdict(value)['labels']:
                    flagged=True
                    return '[идентификатор источника скрыт]'
                return value
            if key=='osm_url' and re.fullmatch(r'https://(?:www\.)?openstreetmap\.org/(?:node|way|relation)/[0-9]+',value) and allowed_url(value):
                return value
            verdict = input_verdict(value)
            if verdict['verdict'] != 'allow':
                flagged = True
            if 'injection' in verdict['labels']:
                return '[текст источника скрыт]'
            return clean_tree(value,key)
        if isinstance(value,list):
            return [inspect(v,key) for v in value]
        if isinstance(value,dict):
            return {k:inspect(v,k) for k,v in value.items()}
        return value
    cleaned = inspect(payload)
    if cleaned != payload or flagged:
        cleaned['text_flagged'] = True
    return cleaned


def snapshot(store, kind, key, *, max_age_hours=None):
    with store.transaction() as connection:
        connection.execute(text('select pg_advisory_xact_lock(hashtext(:key))'),{'key':kind+':'+key})
        row = latest(connection,key,kind)
        if row is None or max_age_hours is not None and not fresh(row,max_age_hours):
            return None
        payloads = list(connection.execute(select(m.offer.c.payload).where(m.offer.c.fetch_id==row['id'])
            .order_by(m.offer.c.id)).scalars())
        return payloads, dict(row)


def read(kind, request_key, store=None, *, max_age_hours=None):
    store = store or connect(shared=True)
    cached = snapshot(store,kind,request_key,max_age_hours=max_age_hours)
    if cached is None:
        return None
    payloads, row = cached
    used = _used.get()
    if used is not None:
        from travel_mcp.sources import registry
        definition = next((s for s in registry() if s.id==row['source'] and s.kind==kind),None)
        used.append({'source':row['source'],'live':bool(definition and definition.live),
            'stale':not fresh(row,float(os.getenv('PARSING_CACHE_HOURS','6'))),
            'fetched_at':stamp(row['fetched_at']).isoformat()})
    return payloads


def save(store, source, kind, key, payloads, params=None, *, fetched_at=None, attempts=0,
         latency_ms=0, http_code=None):
    fetched = stamp(fetched_at)
    params = params or {}
    cleaned = [sanitized_payload(item) for item in payloads]
    with store.transaction() as connection:
        if not newer_snapshot(connection,key,kind,fetched):
            return key
        fetch_id = record_fetch(connection,source,kind,key,params,'ok' if cleaned else 'empty',
            fetched_at=fetched,attempts=attempts,latency_ms=latency_ms,http_code=http_code)
        connection.execute(delete(m.offer).where(m.offer.c.kind==kind,m.offer.c.request_key==key))
        values=[]
        for index,payload in enumerate(cleaned):
            price = payload.get('price_rub')
            if kind=='hotel':
                price = min((r['total_rub'] for r in payload.get('rates',[]) if isinstance(r.get('total_rub'),int)),default=None)
            start = payload.get('depart_at') or params.get('check_in')
            end = payload.get('arrive_at')
            if start and len(start)==10:
                start += 'T00:00:00+00:00'
            values.append(dict(
                id=hashlib.sha256(f'{kind}:{key}'.encode()).hexdigest()+f':{index:08}',
                fetch_id=fetch_id,source=source,kind=kind,request_key=key,
                destination_id=params.get('destination_id'),start_at=stamp(start) if start else None,
                end_at=stamp(end) if end else None,price_rub=price,currency='RUB',payload=payload,
                booking_url=payload.get('booking_url') or payload.get('osm_url'),
                valid_until=fetched+timedelta(hours=float(os.getenv('PARSING_CACHE_HOURS','6')))))
        if values:
            connection.execute(insert(m.offer),values)
    return key


def acquire(store, source, kind, params, fetch):
    """Один владелец snapshot на процесс; сетевые повторы живут только в network.read."""
    from travel_mcp import network
    key = key_for(source,kind,params)
    with _request_lock(key):
        if snapshot(store,kind,key,max_age_hours=float(os.getenv('PARSING_CACHE_HOURS','6'))) is not None:
            return key
        started = time.monotonic()
        with network.measured() as metrics:
            try:
                payloads = fetch()
                if payloads is None:
                    raise ConnectionError('источник не вернул данные')
            except OSError as exc:
                with store.transaction() as connection:
                    record_fetch(connection,source,kind,key,params,'error',
                        error=type(exc).__name__,attempts=metrics['attempts'],http_code=metrics['http_code'],
                        latency_ms=int((time.monotonic()-started)*1000))
                # Последний успешный snapshot остаётся доступен с реальным fetched_at.
                return key
            old = [p.get('fetched_at') for p in payloads if p.get('stale') and p.get('fetched_at')]
            return save(store,source,kind,key,payloads,params,fetched_at=min(old) if old else None,attempts=metrics['attempts'],
                http_code=metrics['http_code'],latency_ms=int((time.monotonic()-started)*1000))


# Ограниченное число полос вместо неограниченного словаря пользовательских ключей.
_request_locks = [threading.RLock() for _ in range(64)]
def _request_lock(key):
    return _request_locks[int(hashlib.sha256(key.encode()).hexdigest()[:8],16)%len(_request_locks)]


def _circuit_state(recent,now):
    success=sum(row['status']!='error' for row in recent)/len(recent) if recent else 1.
    until=max((stamp(row['fetched_at']) for row in recent),default=now)+timedelta(hours=1)
    opened=success<.3 and until>now
    return {'circuit_open':opened,'circuit_until':until.isoformat() if opened else None}


def last_status(store,source,kind,key):
    with store.transaction() as connection:
        return connection.execute(select(m.source_fetch.c.status).where(
            m.source_fetch.c.source==source,m.source_fetch.c.kind==kind,m.source_fetch.c.request_key==key)
            .order_by(m.source_fetch.c.fetched_at.desc()).limit(1)).scalar_one_or_none()


def circuit_open(source,kind,store=None):
    """Живой суточный breaker, без кэша рейтинга одного пользовательского хода.

    Prefetch workers могут завершить запросы после вычисления plan_sources;
    поэтому непосредственно перед HTTP нужна актуальная проверка source_fetch.
    """
    store=store or connect(shared=True)
    now=stamp()
    with store.transaction() as connection:
        rows=list(connection.execute(select(m.source_fetch.c.status,m.source_fetch.c.fetched_at).where(
            m.source_fetch.c.source==source,m.source_fetch.c.kind==kind,
            m.source_fetch.c.fetched_at>=now-timedelta(days=1))).mappings())
    return _circuit_state(rows,now)['circuit_open']


def scores(store=None):
    """Скользящие семь суток. Accuracy=.5: перепроверка цены поставщиком ещё не подключена."""
    cached = _score_cache.get()
    if cached is not None and 'ratings' in cached:
        return cached['ratings']
    store = store or connect(shared=True)
    now = stamp()
    with store.transaction() as connection:
        fetches = list(connection.execute(select(m.source_fetch).where(
            m.source_fetch.c.fetched_at>=now-timedelta(days=7))).mappings())
        offers = list(connection.execute(select(m.offer)).mappings())
        out = {}
        for identity in {(r['source'],r['kind']) for r in fetches}:
            rows = [r for r in fetches if (r['source'],r['kind'])==identity]
            successful = [r for r in rows if r['status'] in ('ok','empty')]
            found = [r for r in offers if r['fetch_id'] in {f['id'] for f in rows}]
            success = len(successful)/len(rows)
            complete = sum(bool(r['price_rub'] and r['booking_url'] and r['start_at']) for r in found)/len(found) if found else 0.
            coverage = sum(r['status']=='ok' for r in rows)/len(rows)
            latency = statistics.median(r['latency_ms'] for r in rows)
            accuracy = .5
            score = .35*success+.25*complete+.2*coverage+.1*accuracy+.1*(1-min(1,latency/15000))
            values = dict(source=identity[0],kind=identity[1],success_rate=success,completeness=complete,
                coverage=coverage,price_accuracy=accuracy,p50_latency=latency,score=score,
                samples=len(rows),calculated_at=now)
            stmt = upsert_pg(m.source_score).values(**values)
            connection.execute(stmt.on_conflict_do_update(index_elements=['source','kind'],
                set_={k:getattr(stmt.excluded,k) for k in values if k not in ('source','kind')}))
            recent = [r for r in rows if stamp(r['fetched_at'])>=now-timedelta(days=1)]
            values.update(_circuit_state(recent,now))
            values['price_accuracy_measured'] = False
            values['calculated_at'] = now.isoformat()
            out[identity] = values
        if cached is not None:
            cached['ratings'] = out
        return out


def store_flight_fetch(store,origin,destination,period,rows,metrics,latency_ms):
    return upsert(store,rows,fetch_meta={'key':request_key(origin,destination,period),
        'params':{'origin':origin,'destination':destination,'period':period},
        **metrics,'latency_ms':latency_ms})


def stale_segments(store,origin,destination,day,limit=3):
    with store.transaction() as connection:
        return list(connection.execute(select(m.offer.c.payload).where(m.offer.c.kind=='flight',
            m.offer.c.request_key==request_key(origin,destination,day.isoformat()))
            .order_by(m.offer.c.price_rub).limit(limit)).scalars())


def tracked(fn):
    @functools.wraps(fn)
    def call(*args,**kwargs):
        if _used.get() is not None:
            return fn(*args,**kwargs)
        with source_scope():
            return fn(*args,**kwargs)
    return call
