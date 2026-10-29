import os
import sys
from pathlib import Path

os.environ["HOTELS_SOURCE"] = "synthetic"  # тесты агента без сети и с детерминированными отелями
os.environ["AVIASALES_TOKEN"] = ""  # и без Travelpayouts
