"""HTTP-обёртка агента. Контракт — api/agent.yaml."""

import logging

from fastapi import FastAPI

from agent import checks, llm
from agent.graph import GRAPH
from agent.mcp_server import mcp
from agent.schemas import (AgentTurnRequest, AgentTurnResponse, LlmStatus, TripState, ValidateRequest,
                           ValidateResponse)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("agent")
mcp_app = mcp.http_app(path="/mcp")  # агент сам — MCP-инструмент для чужих систем (agent/mcp_server.py)
app = FastAPI(title="agent", version="0.1.0", lifespan=mcp_app.lifespan)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/agent/turn", response_model=AgentTurnResponse)
async def turn(req: AgentTurnRequest) -> AgentTurnResponse:
    initial = {"state": req.state.model_dump(), "event": req.event.model_dump(), "messages": [], "trace": [],
               "next": "", "replan": False, "history": [h.model_dump() for h in req.history], "notes": [],
               "want": None, "guess": None, "exclude_names": [], "question": None}
    try:
        result = await GRAPH.ainvoke(initial)
        if result["notes"] and result["messages"]:
            result["messages"][0]["blocks"][:0] = [{"type": "notice", "level": "warn", "text": n}
                                                   for n in result["notes"]]
    except Exception as exc:  # ошибка инструмента не должна ронять ход
        log.exception("ход упал")
        return AgentTurnResponse(
            messages=[{"text": "Не получилось выполнить поиск, попробуйте ещё раз.",
                       "blocks": [{"type": "notice", "level": "error", "text": f"{type(exc).__name__}: {exc}"[:300]}]}],
            state=req.state, trace=initial["trace"], llm_mode=llm.mode())
    return AgentTurnResponse(messages=result["messages"], state=TripState.model_validate(result["state"]),
                             trace=result["trace"], llm_mode=llm.mode())


@app.post("/agent/validate", response_model=ValidateResponse)
def validate(req: ValidateRequest) -> ValidateResponse:
    result = checks.check_bundle(req.bundle.get("items", []), bool(req.brief.children_ages))
    return ValidateResponse(ok=not any(c["status"] == "fail" for c in result), checks=result)


@app.get("/agent/llm/status", response_model=LlmStatus)
async def llm_status() -> LlmStatus:
    return LlmStatus(**await llm.status())


app.mount("/", mcp_app)  # последним: маршруты выше важнее, /mcp — у MCP-сервера
