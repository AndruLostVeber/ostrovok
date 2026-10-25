"""Бэкенд поездок: сессии, ход агента, корзина, заказы. Контракт — api/openapi.yaml."""

import logging
import os
import uuid
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app import agent_client, mock_agent
from app.store import STORE

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("backend")
app = FastAPI(title="backend", version="0.1.0")

AGENT_MODE = os.getenv("AGENT_MODE", "live")
DATA_NOTICE = ("Отели, билеты и цены синтетические. Погода — реальные средние Open-Meteo за 2023–2025. "
               "Оплата имитируется.")
_last_llm_mode = {"value": "none"}


class UserMessageRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class AddToCartRequest(BaseModel):
    bundle_id: str


class CheckoutRequest(BaseModel):
    contact_name: str = Field(min_length=1, max_length=100)
    payment_method: str = Field(pattern="^mock_card$")


class PostPurchaseRequestCreate(BaseModel):
    kind: str = Field(pattern="^(early_checkin|change_dates|add_transfer)$")
    comment: str = Field("", max_length=500)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _session(session_id: str) -> dict:
    session = STORE.sessions.get(session_id)
    if session is None:
        raise HTTPException(404, "сессия не найдена")
    return session


async def _turn(session: dict, event: dict) -> dict:
    """Один ход: агент (или мок), сохранение состояния и сообщений."""
    request = {"session_id": session["id"], "event": event, "state": session["state"],
               "history": [{"role": m["role"], "text": m["text"]} for m in session["messages"][-10:]]}
    if AGENT_MODE == "mock":
        reply = mock_agent.turn(request)
    else:
        try:
            reply = await agent_client.turn(request)
        except Exception as exc:
            log.warning("агент недоступен, отвечаю заглушкой: %s", exc)
            reply = mock_agent.turn(request)
            reply["messages"][0]["blocks"].insert(
                0, {"type": "notice", "level": "warn", "text": "Агент недоступен — показан заготовленный ответ"})
    _last_llm_mode["value"] = reply.get("llm_mode", "none")

    session["state"] = reply["state"]
    new_messages = []
    for m in reply["messages"]:
        msg = {"id": f"m_{uuid.uuid4().hex[:8]}", "role": "agent", "text": m["text"],
               "blocks": m.get("blocks", []), "created_at": _now()}
        session["messages"].append(msg)
        new_messages.append(msg)

    if session["state"].get("selected_bundle_id"):
        await _put_in_cart(session, session["state"]["selected_bundle_id"])
    return {"session_id": session["id"], "messages": new_messages, "state": session["state"],
            "trace": reply.get("trace", [])}


async def _put_in_cart(session: dict, bundle_id: str) -> dict:
    bundle = next((b for b in session["state"]["bundles"] if b["bundle_id"] == bundle_id), None)
    if bundle is None:
        raise HTTPException(404, "пакет не найден в предложенных")
    if AGENT_MODE == "mock":
        result = {"ok": True, "checks": bundle["checks"]}
    else:
        try:
            result = await agent_client.validate(bundle, session["state"]["brief"])
        except Exception as exc:
            log.warning("проверка состыковок недоступна: %s", exc)
            result = {"ok": True, "checks": bundle["checks"]}
    session["cart"] = {"session_id": session["id"], "bundle": bundle, "total_rub": bundle["total_rub"],
                       "checks": result["checks"], "ready": result["ok"]}
    session["state"]["selected_bundle_id"] = bundle_id
    session["state"]["stage"] = "cart"
    return session["cart"]


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/api/meta")
def meta() -> dict:
    return {"agent_mode": AGENT_MODE, "llm_mode": _last_llm_mode["value"], "data_notice": DATA_NOTICE}


@app.post("/api/sessions", status_code=201)
async def create_session() -> dict:
    session = STORE.new_session()
    return await _turn(session, {"kind": "start"})


@app.get("/api/sessions/{session_id}")
def get_session(session_id: str) -> dict:
    s = _session(session_id)
    return {"session_id": s["id"], "messages": s["messages"], "state": s["state"]}


@app.post("/api/sessions/{session_id}/messages")
async def post_message(session_id: str, body: UserMessageRequest) -> dict:
    session = _session(session_id)
    session["messages"].append({"id": f"m_{uuid.uuid4().hex[:8]}", "role": "user", "text": body.text,
                                "blocks": [], "created_at": _now()})
    return await _turn(session, {"kind": "message", "text": body.text})


@app.post("/api/sessions/{session_id}/actions")
async def post_action(session_id: str, action: dict) -> dict:
    if action.get("type") not in {"answer_question", "skip_question", "select_destination", "select_bundle",
                                  "update_brief", "reset"}:
        raise HTTPException(422, "неизвестный type действия")
    return await _turn(_session(session_id), {"kind": "action", "action": action})


@app.get("/api/sessions/{session_id}/cart")
def get_cart(session_id: str) -> dict:
    s = _session(session_id)
    return s.get("cart") or {"session_id": s["id"], "bundle": None, "total_rub": 0, "checks": [], "ready": False}


@app.post("/api/sessions/{session_id}/cart")
async def add_to_cart(session_id: str, body: AddToCartRequest) -> dict:
    return await _put_in_cart(_session(session_id), body.bundle_id)


@app.post("/api/sessions/{session_id}/checkout", status_code=201)
def checkout(session_id: str, body: CheckoutRequest) -> dict:
    s = _session(session_id)
    cart = s.get("cart")
    if not cart or not cart["bundle"]:
        raise HTTPException(409, "корзина пуста")
    if not cart["ready"]:
        raise HTTPException(409, "состыковки не прошли проверку")
    order = {"order_id": f"o_{uuid.uuid4().hex[:8]}", "session_id": s["id"], "status": "paid_mock",
             "total_rub": cart["total_rub"], "bundle": cart["bundle"], "created_at": _now(), "requests": [],
             "contact_name": body.contact_name}
    STORE.orders[order["order_id"]] = order
    s["state"]["stage"], s["state"]["order_id"] = "ordered", order["order_id"]
    return order


@app.get("/api/orders/{order_id}")
def get_order(order_id: str) -> dict:
    order = STORE.orders.get(order_id)
    if order is None:
        raise HTTPException(404, "заказ не найден")
    return order


@app.post("/api/orders/{order_id}/requests", status_code=201)
def create_request(order_id: str, body: PostPurchaseRequestCreate) -> dict:
    order = get_order(order_id)
    request = {"id": f"pr_{uuid.uuid4().hex[:8]}", "kind": body.kind, "status": "pending",
               "comment": body.comment, "agent_note": "Запрос передан в отель (имитация), ответ придёт в течение суток."}
    order["requests"].append(request)
    return request
