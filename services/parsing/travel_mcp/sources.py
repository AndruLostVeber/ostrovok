"""Реестр, семидневный рейтинг и планирование источников без включения закрытых API."""
import os
from dataclasses import dataclass
from travel_mcp import offer_store


@dataclass(frozen=True)
class Source:
    id: str
    kind: str
    live: bool = False
    needs_token: bool = False
    fallback_of: str | None = None
    planned: bool = False

    def covers(self, dest, origin=None):
        if self.planned or self.id in {'ostrovok','aviasales_calendar','partner'}:
            return False
        if self.id=='travelpayouts':
            from travel_mcp import flights
            if flights.source()=='synthetic':
                return False
            if flights.live_enabled():
                return True
            if origin is None:
                return False
            from travel_mcp.aviasales_live import airport
            return (airport(origin),airport(dest)) in offer_store.covered_routes(flights._store(_data_dir()))
        if self.id=='osm':
            from travel_mcp.providers import OsmDemoProvider
            from travel_mcp.catalog import districts
            return os.getenv('HOTELS_SOURCE','osm')!='synthetic' and OsmDemoProvider(_data_dir(),districts()).covers(dest)
        return True


def _data_dir():
    from travel_mcp.catalog import DATA_DIR
    return DATA_DIR


REGISTRY = (
    Source('travelpayouts','flight',live=True,needs_token=True),
    Source('osm','hotel'), Source('synthetic','hotel',fallback_of='*'),
    Source('synthetic','flight',fallback_of='*'), Source('synthetic','train',fallback_of='*'),
    Source('synthetic','transfer',fallback_of='*'), Source('seed','catalog'),
    Source('ostrovok','hotel'), Source('aviasales_calendar','flight'), Source('partner','hotel',needs_token=True,planned=True),
    Source('rzd','train',planned=True),Source('tutu','train',planned=True),
    Source('yandex_travel','hotel',planned=True),Source('sutochno','hotel',planned=True),
    Source('kiwitaxi','transfer',planned=True),Source('tripster','activity',planned=True),
    Source('sputnik8','activity',planned=True),
)


def registry():
    return REGISTRY


def plan_sources(kind, dest, origin=None, store=None):
    ratings = offer_store.scores(store)
    eligible = [s for s in registry() if s.kind==kind and s.covers(dest,origin)]
    primary = [s for s in eligible if not s.fallback_of and not ratings.get((s.id,kind),{}).get('circuit_open',False)]
    primary.sort(key=lambda s:(-ratings.get((s.id,kind),{}).get('score',.5),s.id))
    try:
        count = max(1,min(10,int(os.getenv('SOURCES_TOP_N','2'))))
    except ValueError:
        count = 2
    # Запасной не участвует в сортировке и исключении breaker: остаётся последним даже после ошибок.
    return primary[:count]+[s for s in eligible if s.fallback_of]


def source_stats():
    ratings = offer_store.scores()
    return {'window_days':7,'formula':'.35*success+.25*completeness+.2*coverage+.1*accuracy+.1*(1-latency_norm)',
        'sources':[{'name':s.id,'id':s.id,'kind':s.kind,'live':s.live,'needs_token':s.needs_token,
            'fallback_of':s.fallback_of,'planned':s.planned,
            **ratings.get((s.id,s.kind),{'score':.5,'samples':0,'price_accuracy':.5,'price_accuracy_measured':False,
                                       'circuit_open':False})} for s in registry()]}
