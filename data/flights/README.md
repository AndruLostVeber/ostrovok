# Реальные цены на перелёты

Файлы `<ORIGIN>-<DEST>.json` собирает `data/build_flights.py` из Aviasales (Travelpayouts Data API).
Их коммитят: при старте `travel-mcp` поднимает из них SQLite (`data/flights.db`), и сеть во время
работы не нужна. Сама БД — производная, в git её нет.

Пусто — значит рейсы синтетические, как и раньше. Агент от этого не ломается.

Собрать:

    export AVIASALES_TOKEN=...
    python data/build_flights.py --origins MOW --all-destinations --months 2027-07
