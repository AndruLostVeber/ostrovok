"""Бэкенд поездок: сессии, ход агента, корзина, заказы. Контракт — api/openapi.yaml."""

import asyncio
import logging
import os
import uuid
from collections import defaultdict
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app import agent_client, mock_agent
from app.store import STORE, now

from common.grpc import call_context
from common.logging import configure
configure()
log = logging.getLogger("backend")
from app.mcp_server import mcp
mcp_app = mcp.http_app(path="/mcp")
app = FastAPI(title="gateway", version="0.2.0", lifespan=mcp_app.lifespan)

AGENT_MODE = os.getenv("AGENT_MODE", "live")
DATA_NOTICE = ("Отели настоящие (© участники OpenStreetMap, ODbL), их цены и наличие — демо. Перелёты и трансферы "
               "синтетические. Погода — реальные средние Open-Meteo за 2023–2025. "
               "Оплата имитируется.")
_last_llm_mode = {"value": "none"}
# один ход на сессию за раз: двойной клик не должен запускать два хода поверх одного состояния
_session_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


class UserMessageRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["answer_question", "skip_question", "select_destination", "select_bundle", "update_brief", "reset"]
    question_id: str | None = None
    option_ids: list[str] | None = None
    free_text: str | None = Field(None, max_length=500)
    destination_id: str | None = None
    bundle_id: str | None = None
    patch: dict | None = None


class AddToCartRequest(BaseModel):
    bundle_id: str


class CheckoutRequest(BaseModel):
    contact_name: str = Field(min_length=1, max_length=100)
    payment_method: Literal["mock_card"]


class PostPurchaseRequestCreate(BaseModel):
    kind: Literal["early_checkin", "change_dates", "add_transfer"]
    comment: str = Field("", max_length=500)


POST_PURCHASE_NOTES = {
    "early_checkin": "Запрос на ранний заезд передан в отель (имитация). Обычно отвечают за сутки до заезда.",
    "change_dates": "Запрос на смену дат передан (имитация). Агент пересчитает разницу в цене, когда отель ответит.",
    "add_transfer": "Трансфер добавлен к заказу (имитация): водитель встретит у выхода с табличкой.",
}


def _session(session_id: str) -> dict:
    session = STORE.get_session(session_id)
    if session is None:
        raise HTTPException(404, "сессия не найдена")
    return session


async def _ask_agent(request: dict) -> dict:
    if AGENT_MODE == "mock":
        return mock_agent.turn(request)
    try:
        return await agent_client.turn(request)
    except httpx.TimeoutException:
        notice = "Агент не ответил за 60 секунд — показан заготовленный ответ"
    except Exception as exc:
        log.warning("агент недоступен: %r", exc)
        notice = "Агент недоступен — показан заготовленный ответ"
    reply = mock_agent.turn(request)
    reply["messages"][0]["blocks"].insert(0, {"type": "notice", "level": "warn", "text": notice})
    return reply


async def _turn(session: dict, event: dict) -> dict:
    with call_context(session['id'],uuid.uuid4().hex,remaining=float(os.getenv('TURN_DEADLINE_S','25'))):
        return await _perform_turn(session,event)


async def _perform_turn(session: dict, event: dict) -> dict:
    """Один ход: агент (или мок) → сохранить состояние и сообщения."""
    request = {"session_id": session["id"], "event": event, "state": session["state"],
               "history": [{"role": m["role"], "text": m["text"]} for m in session["messages"][-10:]]}
    reply = await _ask_agent(request)
    _last_llm_mode["value"] = reply.get("llm_mode", "none")
    session["state"] = reply["state"]

    trace = reply.get("trace", [])
    new_messages = []
    for i, m in enumerate(reply["messages"]):
        last = i == len(reply["messages"]) - 1
        new_messages.append(STORE.add_message(session, "agent", m["text"], m.get("blocks", []),
                                              trace if last else None))
    if session["state"].get("selected_bundle_id") and session["state"]["stage"] == "cart":
        await _put_in_cart(session, session["state"]["selected_bundle_id"])
    STORE.save_session(session)
    return {"session_id": session["id"], "messages": new_messages, "state": session["state"], "trace": trace}


async def _put_in_cart(session: dict, bundle_id: str) -> dict:
    bundle = next((b for b in session["state"]["bundles"] if b["bundle_id"] == bundle_id), None)
    if bundle is None:
        raise HTTPException(404, "пакет не найден среди предложенных")
    result = {"ok": not any(c["status"] == "fail" for c in bundle["checks"]), "checks": bundle["checks"]}
    if AGENT_MODE != "mock":
        try:
            result = await agent_client.validate(bundle, session["state"]["brief"])
        except Exception as exc:
            log.warning("проверка состыковок недоступна, беру проверки из пакета: %r", exc)
    session["cart"] = {"session_id": session["id"], "bundle": bundle, "total_rub": bundle["total_rub"],
                       "checks": result["checks"], "ready": result["ok"]}
    session["state"]["selected_bundle_id"] = bundle_id
    session["state"]["stage"] = "cart"
    return session["cart"]


@app.get("/health")
def health() -> dict:
    STORE.ping()
    return {"status": "ok"}


@app.get("/api/meta")
def meta() -> dict:
    return {"agent_mode": AGENT_MODE, "llm_mode": _last_llm_mode["value"], "data_notice": DATA_NOTICE}


@app.post("/api/sessions", status_code=201)
async def create_session() -> dict:
    session = STORE.new_session()
    async with _session_locks[session["id"]]:
        return await _turn(session, {"kind": "start"})


@app.get("/api/sessions/{session_id}")
def get_session(session_id: str) -> dict:
    s = _session(session_id)
    return {"session_id": s["id"], "messages": s["messages"], "state": s["state"]}


@app.post("/api/sessions/{session_id}/messages")
async def post_message(session_id: str, body: UserMessageRequest) -> dict:
    async with _session_locks[session_id]:
        session = _session(session_id)
        STORE.add_message(session, "user", body.text)
        return await _turn(session, {"kind": "message", "text": body.text})


@app.post("/api/sessions/{session_id}/actions")
async def post_action(session_id: str, action: Action) -> dict:
    async with _session_locks[session_id]:
        session = _session(session_id)
        return await _turn(session, {"kind": "action", "action": action.model_dump(exclude_none=True)})


@app.get("/api/sessions/{session_id}/cart")
def get_cart(session_id: str) -> dict:
    s = _session(session_id)
    return s["cart"] or {"session_id": s["id"], "bundle": None, "total_rub": 0, "checks": [], "ready": False}


@app.post("/api/sessions/{session_id}/cart")
async def add_to_cart(session_id: str, body: AddToCartRequest) -> dict:
    async with _session_locks[session_id]:
        with call_context(session_id,uuid.uuid4().hex,remaining=float(os.getenv('TURN_DEADLINE_S','25'))):
            session = _session(session_id)
            cart = await _put_in_cart(session, body.bundle_id)
            STORE.save_session(session)
            return cart


@app.post("/api/sessions/{session_id}/checkout", status_code=201)
async def checkout(session_id: str, body: CheckoutRequest) -> dict:
    async with _session_locks[session_id]:
        s = _session(session_id)
        cart = s["cart"]
        if not cart or not cart["bundle"]:
            raise HTTPException(409, "корзина пуста")
        if not cart["ready"]:
            raise HTTPException(409, "состыковки не прошли проверку")
        if s["state"].get("order_id"):
            return STORE.get_order(s["state"]["order_id"])
        order = {"order_id": f"o_{uuid.uuid4().hex[:8]}", "session_id": s["id"], "status": "paid_mock",
                 "total_rub": cart["total_rub"], "bundle": cart["bundle"], "created_at": now(), "requests": [],
                 "contact_name": body.contact_name}
        STORE.save_order(order)
        s["state"]["stage"], s["state"]["order_id"] = "ordered", order["order_id"]
        STORE.save_session(s)
        return order


@app.get("/api/orders/{order_id}")
def get_order(order_id: str) -> dict:
    order = STORE.get_order(order_id)
    if order is None:
        raise HTTPException(404, "заказ не найден")
    return order


@app.post("/api/orders/{order_id}/requests", status_code=201)
def create_request(order_id: str, body: PostPurchaseRequestCreate) -> dict:
    order = get_order(order_id)
    request = {"id": f"pr_{uuid.uuid4().hex[:8]}", "kind": body.kind, "status": "pending",
               "comment": body.comment, "agent_note": POST_PURCHASE_NOTES[body.kind]}
    order["requests"].append(request)
    if body.kind == "change_dates":
        order["status"] = "change_requested"
    STORE.save_order(order)
    return request


app.mount("/", mcp_app)
