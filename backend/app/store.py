"""Хранилище сессий, сообщений и заказов в SQLite. Сложные поля — JSON-строки: по ним не ищем."""

import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone

DB_PATH = os.getenv("DB_PATH", "app.db")
SCHEMA = """
create table if not exists sessions (
    id text primary key,
    state text not null,
    cart text,
    created_at text not null,
    updated_at text not null
);
create table if not exists messages (
    seq integer primary key autoincrement,
    id text unique not null,
    session_id text not null references sessions(id),
    role text not null,
    text text not null,
    blocks text not null,
    trace text,
    created_at text not null
);
create index if not exists messages_by_session on messages(session_id, seq);
create table if not exists orders (
    id text primary key,
    session_id text not null references sessions(id),
    data text not null,
    created_at text not null
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def empty_state() -> dict:
    return {"stage": "brief",
            "brief": {"adults": 2, "children_ages": [], "pets": False, "trip_type": "any",
                      "assumptions": [], "missing": ["origin_city", "month", "nights"]},
            "destinations": [], "bundles": [], "selected_bundle_id": None, "pending_questions": [],
            "order_id": None}


class Store:
    def __init__(self, path: str = DB_PATH) -> None:
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.execute("pragma journal_mode=wal")
            self._db.executescript(SCHEMA)

    def _exec(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, params).fetchall()

    def new_session(self) -> dict:
        session = {"id": f"s_{uuid.uuid4().hex[:8]}", "state": empty_state(), "cart": None, "messages": []}
        stamp = now()
        self._exec("insert into sessions (id, state, cart, created_at, updated_at) values (?, ?, null, ?, ?)",
                   (session["id"], json.dumps(session["state"], ensure_ascii=False), stamp, stamp))
        return session

    def get_session(self, session_id: str) -> dict | None:
        rows = self._exec("select id, state, cart from sessions where id = ?", (session_id,))
        if not rows:
            return None
        row = rows[0]
        messages = [
            {"id": m["id"], "role": m["role"], "text": m["text"], "blocks": json.loads(m["blocks"]),
             "created_at": m["created_at"], **({"trace": json.loads(m["trace"])} if m["trace"] else {})}
            for m in self._exec("select * from messages where session_id = ? order by seq", (session_id,))
        ]
        return {"id": row["id"], "state": json.loads(row["state"]),
                "cart": json.loads(row["cart"]) if row["cart"] else None, "messages": messages}

    def save_session(self, session: dict) -> None:
        self._exec("update sessions set state = ?, cart = ?, updated_at = ? where id = ?",
                   (json.dumps(session["state"], ensure_ascii=False),
                    json.dumps(session["cart"], ensure_ascii=False) if session["cart"] else None,
                    now(), session["id"]))

    def add_message(self, session: dict, role: str, text: str, blocks: list | None = None,
                    trace: list | None = None) -> dict:
        msg = {"id": f"m_{uuid.uuid4().hex[:8]}", "role": role, "text": text, "blocks": blocks or [],
               "created_at": now(), **({"trace": trace} if trace else {})}
        self._exec("insert into messages (id, session_id, role, text, blocks, trace, created_at) "
                   "values (?, ?, ?, ?, ?, ?, ?)",
                   (msg["id"], session["id"], role, text, json.dumps(msg["blocks"], ensure_ascii=False),
                    json.dumps(trace, ensure_ascii=False) if trace else None, msg["created_at"]))
        session["messages"].append(msg)
        return msg

    def save_order(self, order: dict) -> None:
        self._exec("insert or replace into orders (id, session_id, data, created_at) values (?, ?, ?, ?)",
                   (order["order_id"], order["session_id"], json.dumps(order, ensure_ascii=False),
                    order["created_at"]))

    def get_order(self, order_id: str) -> dict | None:
        rows = self._exec("select data from orders where id = ?", (order_id,))
        return json.loads(rows[0]["data"]) if rows else None


STORE = Store()
