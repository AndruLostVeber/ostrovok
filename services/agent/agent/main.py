"""Вычисление хода агента без хранения; вызывается gRPC-сервером и eval."""

import logging
import os

from agent import hints, hybrid, llm, prompts
from common.grpc import session_id
from agent.summary import trip_summary
from agent.graph import _merge
from agent.schemas import TripBrief
from agent.graph import GRAPH
from agent.schemas import AgentTurnRequest, AgentTurnResponse, TripState

log = logging.getLogger("agent")


class TraceBuffer(list):
    """Каждый шаг доступен вызывающему до окончания графа."""
    def __init__(self, callback=None):
        super().__init__()
        self.callback = callback

    def append(self, value):
        super().append(value)
        if self.callback:
            self.callback(value)


async def turn(req: AgentTurnRequest, on_step=None) -> AgentTurnResponse:
    session_id.set(req.session_id)
    llm.set_user_name(req.profile.get("name"))
    initial = {"state": req.state.model_dump(), "event": req.event.model_dump(), "messages": [], "trace": TraceBuffer(on_step),
               "next": "", "replan": False, "history": [h.model_dump() for h in req.history], "notes": [],
               "want": None, "guess": None, "exclude_names": [], "question": None}
    brief = initial["state"]["brief"]
    if initial["state"]["stage"] != "brief" and not brief.get("sources"):
        brief["sources"] = {"adults": "user", "trip_type": "user"}
    profile = req.profile.get("preferences", req.profile.get("brief", req.profile))
    if isinstance(profile, dict):
        for key in ("origin_city", "adults", "children_ages", "pets", "budget_rub", "trip_type", "interests", "transport_mode", "visas"):
            if key not in profile or key in brief.get("sources", {}):
                continue
            default = TripBrief().model_dump().get(key)
            if brief.get(key) not in (None, default, []):
                continue
            try:
                value = TripBrief.model_validate({key: profile[key]}).model_dump()[key]
            except ValueError:
                continue
            if key == "interests":
                value = hints.clean(value)
            _merge(brief, {key: value}, source="profile")
    engine = os.getenv("AGENT_ENGINE", "graph")  # hybrid / free — docs/HYBRID.md
    if engine in ("hybrid", "free"):
        async def fallback(state):
            result = await GRAPH.ainvoke({**initial, "state": state})
            if result["notes"] and result["messages"]:
                result["messages"][0]["blocks"][:0] = [{"type": "notice", "level": "warn", "text": n}
                                                       for n in result["notes"]]
            return result["messages"], result["state"]

        with prompts.turn_context({**req.context, "history": initial["history"]}):
            messages, state = await hybrid.turn(initial["state"], initial["event"], initial["history"], initial["trace"],
                                                guards=engine == "hybrid", macro=engine == "hybrid", fallback=fallback)
        state["summary"] = trip_summary(state)
        return AgentTurnResponse(messages=messages, state=TripState.model_validate(state), trace=initial["trace"],
                                 llm_mode=llm.mode())
    try:
        with prompts.turn_context({**req.context, "history": initial["history"]}):
            result = await GRAPH.ainvoke(initial)
        if result["notes"] and result["messages"]:
            result["messages"][0]["blocks"][:0] = [{"type": "notice", "level": "warn", "text": n}
                                                   for n in result["notes"]]
    except Exception as exc:
        category = type(exc).__name__
        log.warning("ход завершился ошибкой: %s", category)
        initial["trace"].append({"node": "turn", "summary": f"Не удалось выполнить ход: {category}",
                                 "status": "error", "duration_ms": 0})
        raise
    result["state"]["summary"] = trip_summary(result["state"])
    return AgentTurnResponse(messages=result["messages"], state=TripState.model_validate(result["state"]),
                             trace=result["trace"], llm_mode=llm.mode())
