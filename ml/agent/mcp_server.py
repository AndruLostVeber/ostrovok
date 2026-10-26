"""Агент как MCP-сервер: чужая система или чужой агент вызывает планировщик одним инструментом.

Сервер без состояния, как и /agent/turn: состояние поездки возвращается в каждом ответе, вызывающий передаёт его
в следующий вызов. Оплаты здесь нет — агент доводит до выбранного варианта, заказ оформляет система-хозяин.
Доступен на /mcp агента; витрина проксирует его на localhost:8080/mcp.
"""

from typing import Any

from fastmcp import FastMCP
from mcp.types import ToolAnnotations

mcp = FastMCP("odin-zapros-agent", instructions=(
    "Планировщик поездки «О!дин запрос». plan_trip принимает сообщение путешественника своими словами и отвечает "
    "вопросами, направлениями или тремя проверенными вариантами (дорога + отель + трансферы, состыковки проверены). "
    "Передавайте state из ответа в следующий вызов. select выбирает направление или вариант. Отели — OpenStreetMap, "
    "цены демо; оплаты нет."))
STATELESS = ToolAnnotations(read_only_hint=True, open_world_hint=False)


def _compact(resp: Any) -> dict:
    """Ответ хода → то, что удобно читать другому агенту: текст, вопросы, карточки и пакеты без вёрстки."""
    blocks = [b for m in resp.messages for b in m.blocks]
    out: dict[str, Any] = {"reply": " ".join(m.text for m in resp.messages), "stage": resp.state.stage,
                           "notices": [b["text"] for b in blocks if b["type"] == "notice"]}
    if questions := [b for b in blocks if b["type"] == "question_card"]:
        out["questions"] = [{"question_id": q["question_id"], "question": q["question"],
                             "options": [o["label"] for o in q["options"]]} for q in questions]
    for b in blocks:
        if b["type"] == "destination_cards":
            out["destinations"] = [{"destination_id": d["destination_id"], "city": d["city"], "country": d["country"],
                                    "price_from_rub": d["price_from_rub"], "why": d["why"], "warnings": d["warnings"]}
                                   for d in b["items"]]
        if b["type"] == "bundle_comparison":
            out["bundles"] = []
            for x in b["items"]:
                hotel = next(i for i in x["items"] if i["kind"] == "hotel")
                out["bundles"].append({
                    "bundle_id": x["bundle_id"], "label": x["label"], "total_rub": x["total_rub"],
                    "hotel": hotel["title"], "district": hotel["details"].get("district"),
                    "to_beach_m": hotel["details"].get("to_beach_m"), "meal": hotel["details"].get("meal"),
                    "check_in": hotel["start_at"], "check_out": hotel["end_at"],
                    "with_transport": any(i["kind"] == "outbound" for i in x["items"]),
                    "why": x["explanation"]["why"], "tradeoffs": x["explanation"]["tradeoffs"],
                    "risks": x["explanation"]["risks"]})
    out["state"] = resp.state.model_dump()
    return out


async def _turn(event: dict, state: dict | None) -> dict:
    from agent.main import turn  # поздний импорт: main монтирует этот сервер
    from agent.schemas import AgentTurnRequest, TripState

    current = TripState.model_validate(state) if state else TripState()
    return _compact(await turn(AgentTurnRequest(session_id="mcp", event=event, state=current)))


@mcp.tool(annotations=STATELESS)
async def plan_trip(message: str, state: dict | None = None) -> dict:
    """Один ход планировщика. message — слова путешественника: «к тёплому морю в ноябре с ребёнком, до 150 тысяч»,
    «а если на два дня позже?», «только отель в Сочи». state — из прошлого ответа (без него — новая поездка).
    Ответ: reply, stage, questions | destinations | bundles, notices и новый state."""
    return await _turn({"kind": "message", "text": message}, state)


@mcp.tool(annotations=STATELESS)
async def select(state: dict, destination_id: str | None = None, bundle_id: str | None = None) -> dict:
    """Выбрать направление (destination_id из destinations) — агент соберёт три варианта; или вариант
    (bundle_id из bundles) — он попадёт в корзину, stage станет cart. Оплату делает вызывающая система."""
    if bundle_id:
        action = {"type": "select_bundle", "bundle_id": bundle_id}
    elif destination_id:
        action = {"type": "select_destination", "destination_id": destination_id}
    else:
        raise ValueError("нужен destination_id или bundle_id")
    return await _turn({"kind": "action", "action": action}, state)
