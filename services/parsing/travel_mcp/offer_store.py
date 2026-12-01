"""Предложения и кэш источников в PostgreSQL. Ошибка не становится пустой выдачей."""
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


class Store:
    def __init__(self):
        self.connection = None
        self.engine = engine(os.getenv('PARSING_DATABASE_URL') or os.environ['DATABASE_URL'])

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


def connect(data_dir=None):
    return Store()


def record_fetch(connection, source, kind, key, params, status, raw=None, fetched_at=None, error=None, attempts=1):
    fetch_id = uuid.uuid4().hex
    connection.execute(insert(m.source_fetch).values(id=fetch_id, source=source, kind=kind, request_key=key,
        params=params, status=status, http_code=None, latency_ms=0, attempts=attempts, error=error,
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


def upsert(store, rows):
    if not rows:
        return 0
    with store.transaction() as connection:
        fetched = max(stamp(row['fetched_at']) for row in rows)
        fetch_id = record_fetch(connection,'travelpayouts','flight','import',{},'ok',fetched_at=fetched)
        for row in rows:
            identity = [row.get(key,'') for key in ['origin','destination','depart_date','departure_at','airline','flight_number']]
            offer_id = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
            payload = {**row,'link':row.get('link'),'duration_min':row.get('duration_min')}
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


def save_calendar(store, origin, destination, period, prices, fetched_at=None):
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
            'ok' if prices else 'empty',fetched_at=fetched)


def load_calendar(store, origin, destination, period, max_age_hours):
    with store.transaction() as connection:
        connection.execute(text('select pg_advisory_xact_lock(hashtext(:key))'),
            {'key':'calendar:'+request_key(origin,destination,'calendar:'+period)})
        row = latest(connection,request_key(origin,destination,'calendar:'+period),'calendar')
        if not fresh(row,max_age_hours):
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


def save_offers(store, key, hotels, fetched_at=None):
    fetched = stamp(fetched_at)
    with store.transaction() as connection:
        if not newer_snapshot(connection,key,'hotel',fetched):
            return
        fetch_id = record_fetch(connection,'ostrovok','hotel',key,{},'ok' if hotels else 'empty',fetched_at=fetched)
        connection.execute(delete(m.offer).where(m.offer.c.kind=='hotel',m.offer.c.request_key==key))
        for index, hotel in enumerate(hotels):
            connection.execute(insert(m.offer).values(id=hashlib.sha256(f'{key}:{index}'.encode()).hexdigest(),
                fetch_id=fetch_id,source='ostrovok',kind='hotel',request_key=key,destination_id=key.split('|')[0],
                price_rub=min((rate['total_rub'] for rate in hotel.get('rates',[])),default=None),currency='RUB',
                payload=hotel,booking_url=hotel.get('booking_url'),valid_until=fetched+timedelta(hours=6)))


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
        return {(row['origin'],row['destination']) for row in rows}


def stats(store):
    with store.transaction() as connection:
        rows = list(connection.execute(select(m.offer.c.payload).where(m.offer.c.kind=='flight')).scalars())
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

