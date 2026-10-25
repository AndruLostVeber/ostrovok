"""Хранилище сессий и заказов. Скелет — в памяти; на этапе бэкенда переезжает в SQLite."""

import uuid


def empty_state() -> dict:
    return {"stage": "brief",
            "brief": {"adults": 2, "children_ages": [], "pets": False, "trip_type": "any",
                      "assumptions": [], "missing": ["origin_city", "month", "nights"]},
            "destinations": [], "bundles": [], "selected_bundle_id": None, "pending_questions": [],
            "order_id": None}


class Store:
    def __init__(self) -> None:
        self.sessions: dict[str, dict] = {}
        self.orders: dict[str, dict] = {}

    def new_session(self) -> dict:
        session = {"id": f"s_{uuid.uuid4().hex[:8]}", "state": empty_state(), "messages": [], "cart": None}
        self.sessions[session["id"]] = session
        return session


STORE = Store()
