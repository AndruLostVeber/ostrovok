"""Одноразовый импорт прежних файлов. Источники открываются только для чтения."""
import argparse
import json
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert
from common.db import engine
from common.sanitize import clean_tree,input_verdict


def rows(database, table):
    exists = database.execute("select 1 from sqlite_master where type='table' and name=?",(table,)).fetchone()
    return list(map(dict,database.execute('select * from '+table))) if exists else []


def source(path):
    path = Path(path).resolve()
    # Импортируется остановленная база. immutable позволяет читать cold WAL-mode
    # файл с read-only volume, не пытаясь создавать рядом -shm/-wal.
    if Path(str(path)+'-wal').exists():
        raise ValueError('остановите старый сервис и выполните WAL checkpoint перед импортом')
    database = sqlite3.connect('file:'+quote(str(path))+'?mode=ro&immutable=1',uri=True)
    database.row_factory = sqlite3.Row
    return database


def migrate_app(path, connection):
    from app import models as m
    from app.store import Store
    counts = {}
    with closing(source(path)) as old, connection.begin_nested():
        old_sessions, old_messages, old_orders = rows(old,'sessions'), rows(old,'messages'), rows(old,'orders')
        # Все JSON проверяются до первой записи.
        for row in old_sessions:
            row['state'] = clean_tree(json.loads(row['state']))
            row['cart'] = clean_tree(json.loads(row['cart'])) if row.get('cart') else None
        for row in old_messages:
            row['blocks'] = clean_tree(json.loads(row['blocks']))
            row['trace'] = clean_tree(json.loads(row['trace'])) if row.get('trace') else None
        for row in old_orders:
            row['data'] = clean_tree(json.loads(row['data']))
        for row in old_sessions:
            # В прежнем приложении не было пользователей; каждой импортированной поездке
            # выдаётся случайный владелец. Повтор импорта сохраняет существующую привязку.
            uid=connection.execute(text('select user_id from gateway.sessions where id=:sid'),{'sid':row['id']}).scalar_one_or_none()
            if not uid:
                uid='u_'+uuid.uuid4().hex
                connection.execute(insert(m.users).values(id=uid))
            statement = insert(m.sessions).values(id=row['id'], user_id=uid,
                created_at=datetime.fromisoformat(row['created_at']), updated_at=datetime.fromisoformat(row['updated_at']))
            created = connection.execute(statement.on_conflict_do_nothing(index_elements=['id']).returning(m.sessions.c.id)).scalar_one_or_none()
            if created is not None:
                state = {**row['state'],'version':row['state'].get('version',0)}
                connection.execute(insert(m.trip_states).values(session_id=row['id'],version=state['version'],state=state))
                connection.execute(insert(m.trip_state_history).values(session_id=row['id'],version=state['version'],state=state,event={'kind':'legacy_import'}))
                if row['cart']:
                    Store.save_cart(connection,{'id':row['id'],'cart':row['cart']})
        for row in sorted(old_messages,key=lambda item:item['seq']):
            verdict = input_verdict(row['text'])
            row['text'] = '[запрос отклонён]' if row['role']=='user' and verdict['verdict']=='block' else verdict['sanitized_text']
            values = {key:row[key] for key in ['id','session_id','role','text','blocks','trace']}

            values['created_at'] = datetime.fromisoformat(row['created_at'])
            connection.execute(insert(m.messages).values(**values).on_conflict_do_nothing(index_elements=['id']))
        for row in old_orders:
            connection.execute(insert(m.orders).values(id=row['id'],session_id=row['session_id'],data=row['data'],
                created_at=datetime.fromisoformat(row['created_at'])).on_conflict_do_nothing(index_elements=['id']))
        counts = {'sessions':len(old_sessions),'messages':len(old_messages),'orders':len(old_orders)}
    return counts


def migrate_flights(path, store):
    from travel_mcp import offer_store as offers
    with closing(source(path)) as old:
        prices = rows(old,'flight_prices')
        for row in prices:
            row.setdefault('link',None)
        offers.upsert(store,prices)
        for row in rows(old,'fetch_log'):
            if row['period'].startswith('calendar:'):
                period = row['period'].split(':',1)[1]
                data = {item['depart_date']:item['price_rub'] for item in rows(old,'calendar_prices')
                    if item['origin']==row['origin'] and item['destination']==row['destination'] and item['depart_date'].startswith(period)}
                offers.save_calendar(store,row['origin'],row['destination'],period,data,row['fetched_at'])
            else:
                offers.log_fetch(store,row['origin'],row['destination'],row['period'],row['rows'],row['fetched_at'])
        for row in rows(old,'hotel_regions'):
            offers.save_region(store,row['destination'],{'id':row['region_id'],'slug':row['slug']} if row['region_id'] else None,
                               datetime(1970,1,1,tzinfo=timezone.utc))
        for row in rows(old,'hotel_offers'):
            offers.save_offers(store,row['search_key'],json.loads(row['hotels']),row['fetched_at'])
    return {'flights':len(prices)}


def main():
    import os
    from travel_mcp import offer_store
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app-db',type=Path)
    parser.add_argument('--flights-db',type=Path)
    args = parser.parse_args()
    if args.app_db:
        with engine(os.environ['GATEWAY_DATABASE_URL']).begin() as connection:
            print(migrate_app(args.app_db,connection))
    if args.flights_db:
        with engine(os.environ['PARSING_DATABASE_URL']).begin() as connection:
            store = offer_store.connect()
            store.connection = connection
            print(migrate_flights(args.flights_db,store))


if __name__ == '__main__':
    main()
