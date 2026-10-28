import os
import sys
from pathlib import Path

os.environ["HOTELS_SOURCE"] = "synthetic"  # тесты агента без сети и с детерминированными отелями
os.environ["FLIGHTS_LIVE"] = "off"  # и без календаря цен Aviasales
os.environ["HOTELS_LIVE"] = "off"  # и без выдачи Островка
os.environ["AVIASALES_TOKEN"] = ""  # и без Travelpayouts
