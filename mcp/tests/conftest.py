import os

os.environ.setdefault("FLIGHTS_LIVE", "off")  # тесты каталога без сети: календарь Aviasales подменяется в тестах
os.environ.setdefault("HOTELS_LIVE", "off")  # и без выдачи Островка: она подменяется в тестах
