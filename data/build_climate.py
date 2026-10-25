"""Собирает климатические нормы направлений по месяцам из Open-Meteo.

Воздух и осадки — Archive API (ERA5), вода — Marine API. Берём дневные значения за 3 полных года
и усредняем по месяцам. Результат коммитим в data/climate.json: агенту не нужна сеть у жюри.

Запуск: python data/build_climate.py  (только стандартная библиотека)
"""

import json
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parent
YEARS = (2023, 2025)
START, END = f"{YEARS[0]}-01-01", f"{YEARS[1]}-12-31"
N_YEARS = YEARS[1] - YEARS[0] + 1
# ERA5 в тропиках считает дождём морось: при пороге 1 мм у Пхукета в ноябре 25 дней, по станциям ~15.
# С порогом 3 мм тропики совпадают со справочниками, а в средних широтах (Сочи, Анталья) точнее 1 мм.
TROPICS_LAT = 23.5


def rain_threshold(lat: float) -> float:
    return 3.0 if abs(lat) < TROPICS_LAT else 1.0


def fetch(base: str, params: dict) -> dict:
    url = f"{base}?{urllib.parse.urlencode(params)}"
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=60) as resp:
                return json.load(resp)
        except Exception as exc:  # сеть или лимит — короткая пауза и повтор
            if attempt == 2:
                raise RuntimeError(f"{base}: {exc}") from exc
            time.sleep(3)


def by_month(days: list[str], values: list) -> dict[int, list[float]]:
    out: dict[int, list[float]] = defaultdict(list)
    for day, value in zip(days, values):
        if value is not None:
            out[int(day[5:7])].append(value)
    return out


def build_one(dest: dict) -> dict:
    air = fetch("https://archive-api.open-meteo.com/v1/archive", {
        "latitude": dest["lat"], "longitude": dest["lon"], "start_date": START, "end_date": END,
        "daily": "temperature_2m_max,precipitation_sum", "timezone": "auto",
    })["daily"]
    t_max = by_month(air["time"], air["temperature_2m_max"])
    rain = by_month(air["time"], air["precipitation_sum"])

    sea: dict[int, list[float]] = {}
    if dest.get("sea_lat") is not None:
        marine = fetch("https://marine-api.open-meteo.com/v1/marine", {
            "latitude": dest["sea_lat"], "longitude": dest["sea_lon"], "start_date": START, "end_date": END,
            "daily": "sea_surface_temperature_mean", "timezone": "auto",
        })["daily"]
        sea = by_month(marine["time"], marine["sea_surface_temperature_mean"])
        if not any(sea.values()):
            raise RuntimeError(f"{dest['id']}: Marine API вернул пустую воду — сдвиньте sea_lat/sea_lon в море")

    threshold = rain_threshold(dest["lat"])
    months = {}
    for m in range(1, 13):
        months[str(m)] = {
            "air_max_c": round(mean(t_max[m]), 1),
            "sea_c": round(mean(sea[m]), 1) if sea.get(m) else None,
            "rainy_days": round(sum(v > threshold for v in rain[m]) / N_YEARS, 1),
        }
    return months


def main() -> None:
    destinations = json.loads((ROOT / "seed" / "destinations.json").read_text(encoding="utf-8"))
    result = {"source": f"open-meteo archive+marine {YEARS[0]}-{YEARS[1]}",
              "rainy_day": f"осадки > 3 мм в тропиках (|широта| < {TROPICS_LAT}°), > 1 мм в остальных", "destinations": {}}
    for dest in destinations:
        result["destinations"][dest["id"]] = build_one(dest)
        nov = result["destinations"][dest["id"]]["11"]
        print(f"{dest['id']:4} {dest['city']:16} ноябрь: воздух {nov['air_max_c']}, вода {nov['sea_c']}, дождь {nov['rainy_days']} дн.")
        time.sleep(0.5)
    out = ROOT / "climate.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"записано: {out}")


if __name__ == "__main__":
    main()
