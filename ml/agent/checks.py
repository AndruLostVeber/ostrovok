"""Проверка состыковок пакета: прилёт → трансфер → заселение, выезд → трансфер → вылет."""

from datetime import datetime, timedelta

AIRPORT_BUFFER = timedelta(hours=2)


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _with_time(moment: datetime, hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return moment.replace(hour=h, minute=m, second=0, microsecond=0)


def check_bundle(items: list[dict], has_children: bool = False) -> list[dict]:
    by_kind = {item["kind"]: item for item in items}
    out, hotel = by_kind.get("outbound"), by_kind.get("hotel")
    back, t_in, t_out = by_kind.get("return"), by_kind.get("transfer_in"), by_kind.get("transfer_out")
    if hotel and not out and not back:  # только отель — дорогу человек берёт на себя, стыковать нечего
        return [{"code": "hotel_only", "status": "ok", "message": "Дорогу и трансфер до отеля вы берёте на себя"}]
    if not (out and hotel and back):
        return [{"code": "incomplete", "status": "fail", "message": "В пакете нет дороги или отеля"}]

    checks = []
    arrive = _at(out["end_at"]) + timedelta(minutes=(t_in or {}).get("details", {}).get("duration_min", 0))
    checkin = _with_time(_at(hotel["start_at"]), hotel["details"]["checkin_time"])
    wait = (checkin - arrive).total_seconds() / 3600
    late_days = (arrive.date() - checkin.date()).days
    if late_days > 1 or (late_days == 1 and arrive.hour >= 6):
        # долгий рейс или поезд прибывает на следующий день — первая оплаченная ночь в отеле пропадает
        checks.append({"code": "arrival_vs_checkin", "status": "fail",
                       "message": f"Приезд {arrive:%d.%m} — на день позже заезда, первая ночь пропадёт"})
    elif late_days == 1:
        checks.append({"code": "arrival_vs_checkin", "status": "warn",
                       "message": f"В отеле ночью, в {arrive:%H:%M} — предупредите отель о позднем заезде"})
    elif arrive.date() < checkin.date():
        checks.append({"code": "arrival_vs_checkin", "status": "warn",
                       "message": "Прилёт накануне заселения — нужна ещё одна ночь"})
    elif wait > 3:
        checks.append({"code": "arrival_vs_checkin", "status": "warn",
                       "message": f"В отеле в {arrive:%H:%M}, заселение с {checkin:%H:%M} — ждать ~{wait:.0f} ч"})
    else:
        checks.append({"code": "arrival_vs_checkin", "status": "ok",
                       "message": f"В отеле в {arrive:%H:%M}, заселение с {checkin:%H:%M}"})

    if 0 <= _at(out["end_at"]).hour < 6:
        msg = "Ночной прилёт" + (" — тяжело с ребёнком" if has_children else "")
        checks.append({"code": "night_arrival", "status": "warn", "message": msg})

    depart = _at(back["start_at"])
    checkout = _with_time(_at(hotel["end_at"]), hotel["details"]["checkout_time"])
    leave_by = depart - AIRPORT_BUFFER - timedelta(minutes=(t_out or {}).get("details", {}).get("duration_min", 0))
    if leave_by < checkout - timedelta(hours=10):
        checks.append({"code": "checkout_vs_departure", "status": "warn",
                       "message": f"Выезжать в {leave_by:%H:%M}, до расчётного часа — ночь оплачена впустую"})
    elif leave_by < checkout:
        checks.append({"code": "checkout_vs_departure", "status": "ok",
                       "message": f"Выезд из отеля до {leave_by:%H:%M} — раньше расчётного часа"})
    else:
        gap = (leave_by - checkout).total_seconds() / 3600
        status = "warn" if gap > 6 else "ok"
        checks.append({"code": "checkout_vs_departure", "status": status,
                       "message": f"Расчётный час {checkout:%H:%M}, выезжать в {leave_by:%H:%M}"
                                  + (f" — {gap:.0f} ч без номера" if status == "warn" else "")})
    return checks
