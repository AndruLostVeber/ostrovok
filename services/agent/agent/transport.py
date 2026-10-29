"""Выбор дороги по полной стоимости на всех пассажиров и времени каждого плеча."""
from datetime import datetime


def _legs(value):
    if value is None:
        return []
    if isinstance(value, (tuple, list)):
        return list(value)
    return [value]


def _night(segment):
    start, end = datetime.fromisoformat(segment["depart_at"]), datetime.fromisoformat(segment["arrive_at"])
    # Раннее прибытие само по себе не делает суточный дневной поезд ночным.
    return start.hour < 6 or start.hour >= 18 and end.date() > start.date()


def _eligible(train, brief):
    return bool(train) and all(s["duration_min"] <= 12 * 60 or
        brief.get("nights", 0) >= 5 and s["duration_min"] <= 24 * 60 and _night(s) for s in _legs(train))


def price(value):
    # parsing уже возвращает цену сегмента на весь состав, повторно на passengers не умножаем.
    return sum(s["price_rub"] for s in _legs(value))


def _within_limit(value, brief):
    limit = brief.get("max_travel_hours")
    return bool(value) and (not limit or all(s["duration_min"] <= limit*60 for s in _legs(value)))


def pick_transport(plane, train, brief):
    """Возвращает режимы для пакетов: ['flight'], ['train'] или оба при разнице <15%."""
    plane = plane if _within_limit(plane, brief) else None
    train = train if _within_limit(train, brief) else None
    wanted = brief.get("transport_mode", "any")
    if wanted == "flight":
        return ["flight"] if plane else []
    if wanted == "train":
        return ["train"] if train else []
    usable_train = train if _eligible(train, brief) else None
    if not plane:
        return ["train"] if usable_train else []
    if not usable_train:
        return ["flight"]
    flight_price, train_price = price(plane), price(usable_train)
    if abs(flight_price - train_price) < min(flight_price, train_price) * .15:
        return ["flight", "train"]
    return ["train"] if train_price < flight_price else ["flight"]


def allowed_legs(transport, brief):
    def aligned(out, back):
        start = datetime.fromisoformat(out["depart_at"]).date()
        hotel_day = max(start, datetime.fromisoformat(out["arrive_at"]).date()) if out["kind"] == "train" else start
        from datetime import timedelta
        return datetime.fromisoformat(back["depart_at"]).date() == hotel_day + timedelta(days=brief["nights"])
    pairs = [(out, back) for out in transport.get("outbound", []) for back in transport.get("return", [])
             if out["kind"] == back["kind"] and aligned(out, back) and _within_limit((out, back), brief)
             and (out["kind"] != "train" or brief.get("transport_mode") == "train" or _eligible((out, back), brief))]
    cheapest = {mode: min((p for p in pairs if p[0]["kind"] == mode), key=price, default=None)
                for mode in ("flight", "train")}
    modes = pick_transport(cheapest["flight"], cheapest["train"], brief)
    return [p for p in pairs if p[0]["kind"] in modes and
            (p[0]["kind"] != "train" or brief.get("transport_mode") == "train" or _eligible(p, brief))]


def comparison(train, plane):
    """Факты только из реально показанных пакетов; сравнивается вся цена, дорога — в обе стороны."""
    delta = train["total_rub"] - plane["total_rub"]
    minutes = lambda bundle: sum(i.get("details", {}).get("duration_min", 0) for i in bundle["items"]
                                  if i["kind"] in ("outbound", "return"))
    duration = minutes(train) - minutes(plane)
    money = f"на {abs(delta):,} ₽ {'дешевле' if delta < 0 else 'дороже'}".replace(",", " ") if delta else "стоит столько же"
    hours = f"{abs(duration) / 60:g}".replace(".", ",")
    road = f"; дорога туда и обратно на {hours} ч {'дольше' if duration > 0 else 'быстрее'}" if duration else ""
    return f"Вариант с поездом {money}{road}"
