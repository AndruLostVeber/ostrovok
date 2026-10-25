"""Сквозные ходы агента без сети: MCP подменён прямыми вызовами того же каталога, LLM выключен (правила)."""

import asyncio
import time

import pytest
from travel_mcp import catalog

from agent import graph, llm
from agent.main import turn
from agent.schemas import AgentTurnRequest

EMPTY = {"stage": "brief", "brief": {"adults": 2, "children_ages": [], "pets": False, "trip_type": "any",
                                     "assumptions": [], "missing": []},
         "destinations": [], "bundles": [], "pending_questions": []}
EGYPT = {"HRG", "SSH"}


class LocalTools:
    def __init__(self, trace):
        self.trace = trace

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def call(self, node, name, summary, **args):
        started = time.perf_counter()
        result = getattr(catalog, name)(**args)
        self.trace.append({"node": node, "tool": name, "summary": summary, "status": "ok",
                           "duration_ms": int((time.perf_counter() - started) * 1000)})
        return result


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(graph, "Tools", LocalTools)
    monkeypatch.setattr(llm, "mode", lambda: "none")


class Chat:
    def __init__(self):
        self.state = EMPTY

    def say(self, text=None, action=None) -> dict:
        event = {"kind": "message", "text": text} if text else {"kind": "action", "action": action}
        resp = asyncio.run(turn(AgentTurnRequest(session_id="t", event=event, state=self.state))).model_dump()
        self.state = resp["state"]
        return resp

    def cards(self, resp):
        return [i for m in resp["messages"] for b in m["blocks"] if b["type"] == "destination_cards" for i in b["items"]]

    def notices(self, resp):
        return [b["text"] for m in resp["messages"] for b in m["blocks"] if b["type"] == "notice"]


BASE = "к морю в ноябре из Москвы на неделю вдвоём"


def test_other_country_after_choosing():
    chat = Chat()
    first = chat.cards(chat.say(BASE))
    assert first[0]["destination_id"] in EGYPT  # Египет — самый дешёвый с тёплым морем в ноябре
    chat.say(action={"type": "select_destination", "destination_id": first[0]["destination_id"]})
    resp = chat.say("давай другую страну")
    shown = {c["destination_id"] for c in chat.cards(resp)}
    assert shown and not shown & EGYPT, "Египет целиком должен уйти"
    assert EGYPT <= set(chat.state["brief"]["excluded_destinations"])


def test_other_place_on_destinations_screen():
    chat = Chat()
    before = {c["destination_id"] for c in chat.cards(chat.say(BASE))}
    after = {c["destination_id"] for c in chat.cards(chat.say("что-нибудь другое"))}
    assert after and not before & after


def test_exclude_in_first_message():
    chat = Chat()
    shown = {c["destination_id"] for c in chat.cards(chat.say(BASE + ", только не Египет"))}
    assert shown and not shown & EGYPT


def test_named_destination_jumps_to_bundles():
    chat = Chat()
    first = chat.cards(chat.say(BASE))
    chat.say(action={"type": "select_destination", "destination_id": first[0]["destination_id"]})
    resp = chat.say("покажи лучше Дубай")
    assert chat.state["brief"]["destination_id"] == "DXB"
    assert chat.state["stage"] == "options" and len(chat.state["bundles"]) == 3
    assert all(b["bundle_id"].startswith("b_DXB") for b in chat.state["bundles"])
    assert any(b["type"] == "bundle_comparison" for m in resp["messages"] for b in m["blocks"])


def test_named_destination_that_does_not_fit():
    chat = Chat()
    resp = chat.say(BASE + ", давай Сочи")
    assert any("Сочи сейчас не подходит" in n for n in chat.notices(resp))
    assert chat.cards(resp), "вместо неподходящего — подходящие варианты"


def test_hidden_interests_rank_destinations():
    chat = Chat()
    resp = chat.say("медовый месяц, хотим понырять с маской, ноябрь, из Москвы, неделя")
    assert {"romantic", "diving"} <= set(chat.state["brief"]["interests"])
    top = chat.cards(resp)[0]
    assert top["destination_id"] in {"HRG", "SSH", "MLE", "MRU", "PQC", "MCT"}  # места с тегом diving
    assert any("дайвинг" in w for w in top["why"])


def test_nightlife_lifts_party_places():
    chat = Chat()
    top = chat.cards(chat.say("хочется тусовок и ночной жизни у моря в январе, из Москвы, неделя"))[0]
    assert top["destination_id"] in {"HKT", "GOI", "DPS"}  # пляжные места с тегом nightlife


def test_kids_add_assumed_travel_limit_and_weights():
    chat = Chat()
    chat.say("к морю в феврале с ребёнком 4 лет, из Москвы, неделя")
    brief = chat.state["brief"]
    assert brief["max_travel_hours"] == 8 and "max_travel_hours" in brief["assumptions"]
    assert "weights" in brief["assumptions"] and brief["weights"]["travel_time"] > 0.2


def test_diving_implies_sea(monkeypatch):
    # даже если разбор не вытащил «пляж» (так бывает у LLM), пожелание «дайвинг» делает отдых пляжным
    from agent import rules
    monkeypatch.setattr(rules, "parse_text", lambda text: {"month": 11, "origin_city": "MOW", "nights": 7})
    chat = Chat()
    resp = chat.say("медовый месяц, хотим понырять с маской")
    brief = chat.state["brief"]
    assert brief["trip_type"] == "beach" and "trip_type" in brief["assumptions"]
    assert all(c["climate"]["sea_c"] and c["climate"]["sea_c"] >= 24 for c in chat.cards(resp))


def test_date_without_month_sets_month(monkeypatch):
    from agent import understand as u
    from agent.understand import Result

    async def fake(text, brief, history):
        return Result(patch={"origin_city": "MOW", "date_from": "2026-11-01", "nights": 2, "trip_type": "city"},
                      destination="Казань", trace={"node": "parse", "tool": "llm", "summary": "", "status": "ok",
                                                   "duration_ms": 0})

    monkeypatch.setattr(graph, "understand", fake)
    chat = Chat()
    chat.say("Из Москвы в Казань на поезде на три дня в ноябре")
    assert chat.state["brief"]["month"] == 11
    assert chat.state["brief"]["destination_id"] == "KZN" and chat.state["stage"] == "options"


def test_assumed_travel_limit_is_soft():
    chat = Chat()
    resp = chat.say("в марте на море без визы с двумя детьми 4 и 6 лет из Москвы на неделю")
    assert chat.cards(resp), "лимит, принятый агентом, не должен оставлять пустую выдачу"
    assert any("дорогу до 8 ч" in n for n in chat.notices(resp))
    assert chat.state["brief"]["max_travel_hours"] is None


def test_explicit_travel_limit_is_kept():
    chat = Chat()
    resp = chat.say("в марте на море без визы с детьми 4 и 6 лет из Москвы на неделю, лететь не больше 6 часов")
    assert chat.state["brief"]["max_travel_hours"] == 6, "условие пользователя не трогаем"
    assert not chat.cards(resp)


def test_package_level_wish_keeps_destination():
    chat = Chat()
    first = chat.cards(chat.say(BASE))
    chat.say(action={"type": "select_destination", "destination_id": first[0]["destination_id"]})
    chat.say("и чтобы было всё включено")
    assert chat.state["brief"]["destination_id"] == first[0]["destination_id"]
    assert chat.state["stage"] == "options"
    assert chat.state["brief"]["weights"]["meal"] > 0.1
