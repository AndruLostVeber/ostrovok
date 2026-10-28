"""Короткая структурированная сводка из подтверждённых данных состояния."""
from datetime import date, timedelta


def trip_summary(state):
    brief = state.get("brief") or {}
    chosen = next((d for d in state.get("destinations", []) if d.get("destination_id") == brief.get("destination_id")), {})
    bundle = next((b for b in state.get("bundles", []) if b.get("bundle_id") == state.get("selected_bundle_id")), {})
    modes = [i.get("details", {}).get("mode") for i in bundle.get("items", []) if i.get("kind") in ("outbound", "return")]
    transport = (modes[0] if modes and len(set(modes)) == 1 else "mixed" if modes else
                 "none" if brief.get("transport") == "none" else brief.get("transport_mode", "any"))
    start, nights = brief.get("date_from"), brief.get("nights")
    end = (date.fromisoformat(start) + timedelta(days=nights)).isoformat() if start and nights else None
    items = bundle.get("items", [])
    starts = [i["start_at"][:10] for i in items if i.get("start_at")]
    ends = [i["end_at"][:10] for i in items if i.get("end_at")]
    if starts and ends:
        start, end = min(starts), max(ends)
    place = chosen.get("city") or brief.get("destination_scope") or brief.get("trip_type", "any")
    return {"transport": transport, "place": place, "date_from": start, "date_to": end,
            "nights": nights, "adults": brief.get("adults"), "children_ages": list(brief.get("children_ages") or []),
            "budget_rub": brief.get("budget_rub"), "visas": list(brief.get("visas") or []), "sources": dict(brief.get("sources") or {})}
