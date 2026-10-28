"""Предложения и аудит источников в схеме parsing."""
from sqlalchemy import MetaData, Table, Column, Text, Integer, BigInteger, Date, DateTime, ForeignKey, Numeric, Index, func
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData(schema='parsing')
source_fetch = Table('source_fetch', metadata, Column('id',Text,primary_key=True), Column('source',Text,nullable=False),
    Column('kind',Text,nullable=False), Column('request_key',Text,nullable=False), Column('params',JSONB,nullable=False),
    Column('status',Text,nullable=False), Column('http_code',Integer), Column('latency_ms',Integer,nullable=False),
    Column('attempts',Integer,nullable=False), Column('error',Text),
    Column('fetched_at',DateTime(timezone=True),nullable=False), Column('raw',JSONB))
offer = Table('offer', metadata, Column('id',Text,primary_key=True),
    Column('fetch_id',Text,ForeignKey('parsing.source_fetch.id'),nullable=False), Column('source',Text,nullable=False),
    Column('kind',Text,nullable=False), Column('request_key',Text,nullable=False), Column('destination_id',Text),
    Column('start_at',DateTime(timezone=True)), Column('end_at',DateTime(timezone=True)), Column('price_rub',BigInteger),
    Column('currency',Text,nullable=False), Column('payload',JSONB,nullable=False), Column('booking_url',Text),
    Column('valid_until',DateTime(timezone=True),nullable=False))
price_calendar = Table('price_calendar', metadata, Column('source',Text,primary_key=True),
    Column('origin',Text,primary_key=True), Column('destination',Text,primary_key=True), Column('period',Text,primary_key=True),
    Column('day',Date,primary_key=True), Column('price_rub',BigInteger,nullable=False), Column('fetched_at',DateTime(timezone=True),nullable=False))
hotel_region = Table('hotel_region', metadata, Column('destination_id',Text,primary_key=True), Column('region',JSONB),
    Column('fetched_at',DateTime(timezone=True),nullable=False))
Index('offer_request_fresh',offer.c.kind,offer.c.request_key,offer.c.valid_until)
Index('fetch_source_time',source_fetch.c.source,source_fetch.c.fetched_at)

from sqlalchemy import Float
source_score = Table('source_score', metadata,
    Column('source',Text,primary_key=True), Column('kind',Text,primary_key=True),
    Column('success_rate',Float,nullable=False), Column('completeness',Float,nullable=False),
    Column('coverage',Float,nullable=False), Column('price_accuracy',Float,nullable=False),
    Column('p50_latency',Float,nullable=False), Column('score',Float,nullable=False),
    Column('samples',Integer,nullable=False), Column('calculated_at',DateTime(timezone=True),nullable=False))
