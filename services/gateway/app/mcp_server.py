"""Внешний MCP Gateway: клиент передаёт события, состояние хранится на сервере."""
from typing import Any
from fastmcp import FastMCP
from mcp.types import ToolAnnotations

mcp = FastMCP("odin-zapros", instructions="Планировщик поездки. Передавайте session_id из ответа; состояние хранит Gateway. Цены OSM — демо, оплата имитируется.")
STATEFUL = ToolAnnotations(read_only_hint=False, open_world_hint=False)

def _compact(resp: dict) -> dict:
    """Ответ хода → то, что удобно читать другому агенту: текст, вопросы, карточки и пакеты без вёрстки."""
    blocks = [b for m in resp["messages"] for b in m["blocks"]]
    out: dict[str, Any] = {"reply": " ".join(m["text"] for m in resp["messages"]), "stage": resp["state"]["stage"],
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
    out["state"] = resp["state"]
    return out


async def _turn(event,session_id=None,idempotency_key=None):
    import uuid
    from app.turns import run_turn
    from app.store import STORE
    from app.identity import require_user
    uid = require_user()
    if session_id is None:
        if not idempotency_key:
            raise ValueError('нужен idempotency_key')
        session_id = 's_'+uuid.uuid5(uuid.NAMESPACE_URL,'odin-mcp:'+uid+':'+idempotency_key).hex
        async with STORE.user_lock(uid):
            if not STORE.user_exists(uid):
                raise ValueError('пользователь не найден')
            STORE.new_session(session_id,user_id=uid)
    response = await run_turn(session_id,event,idempotency_key)
    if response['status']>=400:
        raise ValueError(response['body'].get('detail','ошибка хода'))
    return {'session_id':session_id,'version':response['body']['version'],**_compact(response['body'])}


@mcp.tool(annotations=STATEFUL)
async def plan_trip(message:str,idempotency_key:str,session_id:str | None=None)->dict:
    """Сообщение путешественника. Для повтора используйте тот же idempotency_key."""
    return await _turn({'kind':'message','text':message},session_id,idempotency_key)


@mcp.tool(annotations=STATEFUL)
async def select(session_id:str,idempotency_key:str,destination_id:str | None=None,bundle_id:str | None=None,version:int | None=None)->dict:
    """Явно выбрать направление или положить пакет в корзину."""
    if bundle_id:
        action = {'type':'select_bundle','bundle_id':bundle_id}
    elif destination_id:
        action = {'type':'select_destination','destination_id':destination_id}
    else:
        raise ValueError('нужен destination_id или bundle_id')
    return await _turn({'kind':'action','action':action,'version':version},session_id,idempotency_key)
