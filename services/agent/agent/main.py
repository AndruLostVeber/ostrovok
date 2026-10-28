"""HTTP-обёртка агента. Контракт — api/agent.yaml."""

import logging

from fastapi import FastAPI

from agent import checks, llm
from agent.graph import GRAPH
from agent.schemas import (AgentTurnRequest, AgentTurnResponse, LlmStatus, TripState, ValidateRequest,
                           ValidateResponse)

log = logging.getLogger("agent")
app = FastAPI(title="agent-transition", version="0.2.0")


class TraceBuffer(list):
    """Каждый шаг доступен вызывающему до окончания графа."""
    def __init__(self, callback=None):
        super().__init__()
        self.callback = callback

    def append(self, value):
        super().append(value)
        if self.callback:
            self.callback(value)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


async def turn(req: AgentTurnRequest, on_step=None) -> AgentTurnResponse:
    llm.set_user_name(req.profile.get("name"))
    initial ={"state": req.state.model_dump(), "event": req.event.model_dump(), "messages": [], "trace": TraceBuffer(on_step),
               "next": "", "replan": False, "history": [h.model_dump() for h in req.history], "notes": [],
               "want": None, "guess": None, "exclude_names": [], "question": None}
    try:
        result = await GRAPH.ainvoke(initial)
        if result["notes"] and result["messages"]:
            result["messages"][0]["blocks"][:0] = [{"type": "notice", "level": "warn", "text": n}
                                                   for n in result["notes"]]
    except Exception:
        log.warning("ход завершился ошибкой")
        raise
    return AgentTurnResponse(messages=result["messages"], state=TripState.model_validate(result["state"]),
                             trace=result["trace"], llm_mode=llm.mode())


@app.post("/agent/validate", response_model=ValidateResponse)
def validate(req: ValidateRequest) -> ValidateResponse:
    result = checks.check_bundle(req.bundle.get("items", []), bool(req.brief.children_ages))
    return ValidateResponse(ok=not any(c["status"] == "fail" for c in result), checks=result)


@app.get("/agent/llm/status", response_model=LlmStatus)
async def llm_status() -> LlmStatus:
    return LlmStatus(**await llm.status())




@app.post("/agent/turn", response_model=AgentTurnResponse)
async def http_turn(req: AgentTurnRequest):
    await llm.status()
    return await turn(req)
