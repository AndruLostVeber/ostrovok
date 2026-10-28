"""Нет подтверждённого публичного realtime API с ценами: только честный synthetic."""
from urllib.parse import urlencode

# Коды станций РЖД (Экспресс-3); для остальных направлений в поиске передаётся название.
STATIONS = {'MOW':'2000000','KZN':'2060500','LED':'2004000','AER':'2064130'}


def booking_url(src,dst,day):
    return 'https://ticket.rzd.ru/searchresults/v/1/'+ '?'+urlencode({
        'st0':src.get('city') or src.get('name') or src['id'],
        'st1':dst.get('city') or dst.get('name') or dst['id'],
        'code0':STATIONS.get(src['id'],''),'code1':STATIONS.get(dst['id'],''),
        'dt0':day.strftime('%d.%m.%Y'),'tfl':3,'checkSeats':1})
