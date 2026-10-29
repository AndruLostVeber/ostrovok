"""Гибрид (agent/hybrid.py): проверки на выходе, схемы инструментов, разбор ответов на карточки, откат на граф."""

import asyncio
import json

import pytest
from common.testing.stubs import catalog

from agent import hybrid, llm
from agent.main import turn
from agent.schemas import AgentTurnRequest


def combo(meal="BB", cancellation="non_refundable", stars=4, to_beach_m=300, stops=0, total=120_000):
    seg = {"kind": "flight", "duration_min": 240, "stops": stops}
    return {"hotel": {"stars": stars, "to_beach_m": to_beach_m, "to_lift_m": None},
            "rate": {"meal": meal, "cancellation": cancellation},
            "out": seg, "back": dict(seg), "total_rub": total}


def problems(text, c=None, known=frozenset({120_000})):
    return hybrid.claim_problems(text, c or combo(), set(known))


@pytest.mark.parametrize("text", ["Гибкая отмена", "бесплатная отмена до заезда"])
def test_flexible_cancellation_on_nonrefundable_rate(text):
    assert problems(text) and "невозвратный" in problems(text)[0]
    assert not problems(text, combo(cancellation="free"))


def test_negated_cancellation_is_fine():
    assert not problems("Без бесплатной отмены — тариф невозвратный")


def test_all_inclusive_only_with_ai():
    assert "не всё включено" in problems("Всё включено")[0]
    assert not problems("Всё включено", combo(meal="AI"))
    assert not problems("Не «всё включено», только завтраки")


def test_breakfast_and_its_negation():
    assert problems("Завтраки включены", combo(meal="RO"))
    assert not problems("Без завтраков, зато дешевле", combo(meal="RO"))
    assert not problems("Завтраки включены", combo(meal="BB"))


def test_direct_flight_with_stops():
    assert problems("Прямой рейс", combo(stops=1))
    assert not problems("Прямой рейс", combo(stops=0))
    assert not problems("С пересадкой, но дешевле", combo(stops=1))


def test_stars_and_meters():
    assert problems("Отель 5*")
    assert not problems("Отель 4★")
    assert problems("До моря 1,5 км")
    assert not problems("До моря 300 м") and not problems("в 320 м от пляжа")


def test_sums_must_come_from_data():
    assert problems("Всего 180 тыс. ₽")
    assert not problems("Всего 120 000 ₽") and not problems("120 тыс. за всё")


def destination(**kw):
    d = {"destination_id": "HRG", "city": "Хургада", "country": "Египет", "region": "Красное море",
         "travel": {"hours": 5.0}, "visa": {"regime": "on_arrival"}, "climate": {"sea_c": 24, "air_max_c": 26}}
    return {**d, **kw}


def test_destination_problems():
    ok = {"trip_type": "beach", "min_sea_c": 24, "min_air_c": 25}
    assert hybrid.destination_problems(destination(), ok, True) == []
    assert hybrid.destination_problems(destination(), {**ok, "max_travel_hours": 4}, True)
    assert hybrid.destination_problems(destination(visa={"regime": "required"}), {"visa_free_only": True}, True)
    assert hybrid.destination_problems(destination(), {"excluded_destinations": ["Египет"]}, True)
    assert hybrid.destination_problems(destination(), {"destination_scope": "Сочи"}, True)
    assert hybrid.destination_problems(destination(climate={"sea_c": 21, "air_max_c": 24}), ok, True)
    assert "без города вылета" in hybrid.destination_problems(destination(), {}, False)[0]
    assert hybrid.destination_problems(destination(), {"transport": "none"}, False) == []


def walk(x):
    if isinstance(x, dict):
        yield x
        for v in x.values():
            yield from walk(v)
    elif isinstance(x, list):
        for v in x:
            yield from walk(v)


def test_tool_schemas_are_flat_and_keep_title_property():
    ht = hybrid.HybridTurn({"brief": {}, "destinations": [], "bundles": [], "stage": "brief"}, [], [], True, True)
    for name, (_, model, _) in ht.tools().items():
        schema = hybrid._schema(model)
        assert not any("$ref" in n or "anyOf" in n or "$defs" in n for n in walk(schema)), name
    picks = hybrid._schema(hybrid.ShowOptionsArgs)["properties"]["items"]["items"]
    assert "title" in picks["properties"] and "title" in picks["required"]
    assert hybrid._schema(hybrid.SearchDestinationsArgs)["properties"]["origin_id"]["type"] == "string"


def test_answers_to_hybrid_cards_become_text():
    st = {"pending_questions": ["hq1|Когда летим?|Ноябрь|Декабрь", "hq2|С кем?|Вдвоём|С детьми"], "destinations": []}
    answer = {"kind": "action", "action": {"type": "answer_question", "question_id": "hq1", "option_ids": ["o2"]}}
    assert hybrid._event_text(st, answer) == "Ответ на «Когда летим?»: Декабрь"
    free = {"kind": "action", "action": {"type": "answer_question", "question_id": "hq2", "free_text": "с собакой"}}
    assert hybrid._event_text(st, free) == "Ответ на «С кем?»: с собакой"
    skip = {"kind": "action", "action": {"type": "skip_question", "question_id": "hq2"}}
    assert "не отвечаю" in hybrid._event_text(st, skip)


def test_falls_back_to_graph_when_llm_fails(monkeypatch):
    async def broken(*args, **kwargs):
        raise ConnectionError("llm недоступен")

    monkeypatch.setenv("PARSING_ADDR", catalog.target)
    monkeypatch.setenv("AGENT_ENGINE", "hybrid")
    monkeypatch.setattr(llm, "mode", lambda: "none")
    monkeypatch.setattr(llm, "act", broken)
    state = {"stage": "brief", "brief": {"adults": 2, "children_ages": [], "pets": False, "trip_type": "any",
                                         "assumptions": [], "missing": []},
             "destinations": [], "bundles": [], "pending_questions": []}
    event = {"kind": "message", "text": "Хочу к тёплому морю в ноябре из Москвы, вдвоём, неделя"}
    resp = asyncio.run(turn(AgentTurnRequest(session_id="t", event=event, state=state))).model_dump()
    assert resp["messages"] and resp["messages"][0]["text"]
    steps = [t for t in resp["trace"] if t.get("node") == "hybrid"]
    assert any("модель" in t["summary"] for t in steps) and any("граф" in t["summary"] for t in steps)
    assert any(t.get("node") != "hybrid" for t in resp["trace"])  # ход действительно прошёл граф
    json.dumps(resp, ensure_ascii=False)
