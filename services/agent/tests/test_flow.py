"""Сквозные ходы агента без сети: MCP подменён прямыми вызовами того же каталога, LLM выключен (правила)."""

import asyncio
import time

import pytest
from common.testing.stubs import catalog

from agent import graph, llm
from agent.main import turn
from agent.schemas import AgentTurnRequest

EMPTY = {"stage": "brief", "brief": {"adults": 2, "children_ages": [], "pets": False, "trip_type": "any",
                                     "assumptions": [], "missing": []},
         "destinations": [], "bundles": [], "pending_questions": []}
EGYPT = {"HRG", "SSH"}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("PARSING_ADDR", catalog.target)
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
    assert not chat.cards(resp), "назвали Сочи — чужие города вместо него не подсовываем"


def test_named_country_shows_only_its_cities():
    chat = Chat()
    resp = chat.say("В Россию в июле из Казани на неделю вдвоём")
    shown = {c["destination_id"] for c in chat.cards(resp)}
    assert shown and shown <= {"AER", "KRP", "LED", "SGS"}, shown  # Казань — город вылета, её не предлагаем
    assert len(shown) > 3, "в названной стране — все подходящие города"
    assert chat.state["brief"]["destination_scope"] == "Россия"


def test_named_country_with_one_fit_jumps_to_bundles():
    chat = Chat()
    chat.say("В Египет в ноябре из Москвы на неделю вдвоём, только не Шарм")
    assert chat.state["brief"]["destination_id"] == "HRG" and chat.state["stage"] == "options"


def test_scope_survives_changed_conditions():
    chat = Chat()
    chat.say("В Турцию в июле из Москвы на неделю вдвоём")
    resp = chat.say("а лучше в сентябре")
    shown = {c["destination_id"] for c in chat.cards(resp)} | {chat.state["brief"]["destination_id"]} - {None}
    assert shown and shown <= {"AYT", "IST"}, shown


def test_other_country_lifts_scope():
    chat = Chat()
    chat.say("В Турцию в июле из Москвы на неделю вдвоём")
    resp = chat.say("давай другую страну")
    shown = {c["destination_id"] for c in chat.cards(resp)}
    assert shown and not shown & {"AYT", "IST"}
    assert chat.state["brief"]["destination_scope"] is None


def test_scope_cleared_from_panel():
    chat = Chat()
    chat.say("В Турцию в июле из Москвы на неделю вдвоём")
    resp = chat.say(action={"type": "update_brief", "patch": {"destination_scope": None, "trip_type": "any"}})
    assert {c["destination_id"] for c in chat.cards(resp)} - {"AYT", "IST"}


def test_hidden_interests_rank_destinations():
    chat = Chat()
    resp = chat.say("медовый месяц, хотим понырять с маской, ноябрь, из Москвы, неделя")
    assert {"romantic", "diving"} <= set(chat.state["brief"]["interests"])
    top = chat.cards(resp)[0]
    assert top["destination_id"] in {"HRG", "SSH", "MLE", "MRU", "PQC", "MCT"}  # места с тегом diving
    assert any("дайвинг" in w for w in top["why"])


def test_nightlife_lifts_party_places():
    chat = Chat()
    top = chat.cards(chat.say("хочется тусовок и ночной жизни у моря в январе, из Москвы, неделя, вдвоём"))[0]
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
        return Result(patch={"origin_city": "MOW", "date_from": "2026-11-01", "nights": 2, "trip_type": "city", "adults": 2},
                      destination="Казань", trace={"node": "parse", "tool": "llm", "summary": "", "status": "ok",
                                                   "duration_ms": 0})

    monkeypatch.setattr(graph, "understand", fake)
    chat = Chat()
    chat.say("Из Москвы в Казань на поезде на три дня в ноябре")
    assert chat.state["brief"]["month"] == 11
    assert chat.state["brief"]["destination_id"] == "KZN" and chat.state["stage"] == "options"


def test_destination_given_as_code(monkeypatch):
    from agent.understand import Result

    async def fake(text, brief, history):  # так GigaChat ответил на «Из Самары в Сочи в июле вдвоём на неделю»
        return Result(patch={"origin_city": "KUF", "month": 7, "nights": 7, "adults": 2}, destination="AER",
                      trace={"node": "parse", "tool": "llm", "summary": "", "status": "ok", "duration_ms": 0})

    monkeypatch.setattr(graph, "understand", fake)
    chat = Chat()
    chat.say("Из Самары в Сочи в июле вдвоём на неделю")
    assert chat.state["brief"]["destination_id"] == "AER" and chat.state["stage"] == "options"


def test_origin_answered_with_free_text(monkeypatch):
    from agent.understand import Result
    chat = Chat()
    resp = chat.say("К морю в августе на неделю вдвоём")
    card = next(b for m in resp["messages"] for b in m["blocks"] if b.get("question_id") == "q_origin")

    async def fake(text, brief, history):  # «Владивосток» модель принимает за направление
        return Result(destination="Владивосток", trace={"node": "parse", "tool": "llm", "summary": "",
                                                        "status": "ok", "duration_ms": 0})

    monkeypatch.setattr(graph, "understand", fake)
    chat.say(action={"type": "answer_question", "question_id": card["question_id"], "free_text": "Владивосток"})
    assert chat.state["brief"]["origin_city"] == "VVO" and "origin_city" not in chat.state["brief"]["assumptions"]


def bundle_label(chat):
    return next(b["label"] for b in chat.state["bundles"] if b["bundle_id"] == chat.state["selected_bundle_id"])


def test_skip_to_cart_in_one_message():
    chat = Chat()
    resp = chat.say(BASE + ", сразу бронируй самое дешёвое")
    assert chat.state["stage"] == "cart" and bundle_label(chat) == "cheapest"
    assert chat.state["brief"].get("budget_rub") is None, "«самое дешёвое» — выбор, а не бюджет"
    assert "Оплатить" in resp["messages"][-1]["text"], "оплата — только по клику пользователя"


def test_skip_survives_clarification():
    chat = Chat()
    resp = chat.say("Хочу на море, сразу оформляй самый комфортный")
    cards = [b for m in resp["messages"] for b in m["blocks"] if b["type"] == "question_card"]
    assert cards and chat.state["auto_pick"] == "comfort"
    answers = {"q_origin": "MOW", "q_month": "11", "q_nights": "7"}
    answers["q_adults"] = "2"
    while chat.state["stage"] == "brief":
        for question_id in list(chat.state["pending_questions"]):
            chat.say(action={"type": "answer_question", "question_id": question_id,
                             "option_ids": [answers[question_id]]})
    assert chat.state["stage"] == "cart" and bundle_label(chat) == "comfort"


def test_pick_on_options_screen():
    chat = Chat()
    first = chat.cards(chat.say(BASE))
    chat.say(action={"type": "select_destination", "destination_id": first[0]["destination_id"]})
    chat.say("давай оптимальный, оформляй")
    assert chat.state["stage"] == "cart" and bundle_label(chat) == "balanced"


def test_question_answers_from_facts_without_changes():
    chat = Chat()
    chat.cards(chat.say("хочется тусовок у моря в январе, из Москвы, неделя, вдвоём"))
    before = {k: v for k, v in chat.state.items()}
    resp = chat.say("а там шумно?")
    text = resp["messages"][0]["text"]
    assert "шумно" in text and "Не нашёл" not in text
    assert chat.state == before, "вопрос ничего не меняет в поездке"
    assert resp["trace"][-1]["node"] == "answer"


def test_question_on_options_uses_bundle_facts():
    chat = Chat()
    first = chat.cards(chat.say(BASE))
    chat.say(action={"type": "select_destination", "destination_id": first[0]["destination_id"]})
    text = chat.say("а питание включено?")["messages"][0]["text"]
    assert all(title in text for title in ("Самый выгодный", "Оптимальный", "Комфортный"))


def test_unknown_question_is_honest():
    chat = Chat()
    chat.say(BASE)
    text = chat.say("а wi-fi в номере быстрый?")["messages"][0]["text"]
    assert "нет" in text.lower()


def test_replan_with_question_mark_is_still_replan():
    chat = Chat()
    first = chat.cards(chat.say(BASE))
    chat.say(action={"type": "select_destination", "destination_id": first[0]["destination_id"]})
    old = chat.state["brief"]["date_from"]
    resp = chat.say("а если на два дня позже?")
    assert chat.state["brief"]["date_from"] != old
    assert any(b["type"] == "plan_diff" for m in resp["messages"] for b in m["blocks"])


def test_assumed_travel_limit_is_soft():
    chat = Chat()
    resp = chat.say("в марте на море без визы с двумя детьми 4 и 6 лет, двое взрослых из Москвы на неделю")
    assert chat.cards(resp), "лимит, принятый агентом, не должен оставлять пустую выдачу"
    assert any("дорогу до 8 ч" in n for n in chat.notices(resp))
    assert chat.state["brief"]["max_travel_hours"] is None


def test_explicit_travel_limit_is_kept():
    chat = Chat()
    resp = chat.say("в марте на море без визы с детьми 4 и 6 лет из Москвы на неделю, лететь не больше 6 часов")
    assert chat.state["brief"]["max_travel_hours"] == 6, "условие пользователя не трогаем"
    assert not chat.cards(resp)


def test_destination_search_keeps_user_limit_despite_stale_assumption():
    chat = Chat()
    chat.say(BASE)
    brief = chat.state["brief"]
    brief["max_travel_hours"] = 1
    brief["sources"]["max_travel_hours"] = "user"
    brief["assumptions"].append("max_travel_hours")
    resp = chat.say(action={"type": "update_brief", "patch": {"min_sea_c": 30}})
    assert not chat.cards(resp)
    assert chat.state["brief"]["max_travel_hours"] == 1


@pytest.mark.parametrize("source,limit,expected_count,relaxed", [
    ("inferred", 8, 3, True), ("default", 8, 3, True),
    ("user", 8, 0, False), ("inferred", 30, 3, False),
])
def test_real_train_time_relaxes_only_empty_soft_limit(source, limit, expected_count, relaxed):
    chat = Chat()
    resp = chat.say("На море в июле из Москвы на поезде на десять ночей, двое взрослых с ребёнком 6 лет")
    assert any(c["destination_id"] == "AER" for c in chat.cards(resp))
    brief = chat.state["brief"]
    brief["max_travel_hours"] = limit
    brief["sources"]["max_travel_hours"] = source
    if "max_travel_hours" not in brief["assumptions"]:
        brief["assumptions"].append("max_travel_hours")
    resp = chat.say(action={"type": "select_destination", "destination_id": "AER"})
    assert len(chat.state["bundles"]) == expected_count
    assert chat.state["brief"]["max_travel_hours"] == (None if relaxed else limit)
    assert ("max_travel_hours" not in chat.state["brief"]["assumptions"]) is relaxed
    assert any("снял своё допущение" in n for n in chat.notices(resp)) is relaxed
    for bundle in chat.state["bundles"]:
        assert all(i["details"]["mode"] == "train" for i in bundle["items"]
                   if i["kind"] in {"outbound", "return"})


def test_package_level_wish_keeps_destination():
    chat = Chat()
    first = chat.cards(chat.say(BASE))
    chat.say(action={"type": "select_destination", "destination_id": first[0]["destination_id"]})
    chat.say("и чтобы было всё включено")
    assert chat.state["brief"]["destination_id"] == first[0]["destination_id"]
    assert chat.state["stage"] == "options"
    assert chat.state["brief"]["weights"]["meal"] > 0.1


def test_cheaper_lowers_budget_and_keeps_options(monkeypatch):
    chat = Chat()
    first = chat.cards(chat.say(BASE))
    chat.say(action={"type": "select_destination", "destination_id": first[0]["destination_id"]})
    balanced = next(b["total_rub"] for b in chat.state["bundles"] if b["label"] == "balanced")
    chat.say("а можно отель подешевле?")
    brief = chat.state["brief"]
    assert chat.state["stage"] == "options" and not chat.state.get("selected_bundle_id")
    assert brief["budget_rub"] == int(balanced * graph.CHEAPER_K) // 1000 * 1000 and "budget_rub" in brief["assumptions"]
    assert next(b["total_rub"] for b in chat.state["bundles"] if b["label"] == "balanced") <= balanced


def test_named_place_survives_clarification():
    chat = Chat()
    resp = chat.say("В Сочи с 10 по 17 августа, вдвоём")
    card = next(b for m in resp["messages"] for b in m["blocks"] if b.get("question_id") == "q_origin")
    assert chat.state["brief"]["wanted_destination"] and chat.state["brief"]["nights"] == 7
    chat.say(action={"type": "answer_question", "question_id": card["question_id"], "option_ids": ["MOW"]})
    assert chat.state["brief"]["destination_id"] == "AER" and chat.state["stage"] == "options"
    assert chat.state["brief"]["wanted_destination"] is None


def test_hotel_only_needs_no_origin_and_no_transport():
    chat = Chat()
    resp = chat.say("Только отель в Сочи на неделю в июле, вдвоём, доберёмся сами")
    assert chat.state["stage"] == "options" and chat.state["brief"]["origin_city"] is None
    assert not any(t["tool"] in ("search_transport", "search_transfers") for t in resp["trace"])
    for b in chat.state["bundles"]:
        assert [i["kind"] for i in b["items"]] == ["hotel"] and b["checks"][0]["code"] == "hotel_only"
    assert "дорогу вы берёте на себя" in resp["messages"][-1]["text"]


def test_comfort_does_not_come_back_by_train_for_a_day():
    chat = Chat()
    chat.say("В Сочи в июле, вдвоём, из Москвы на неделю")
    comfort = next(b for b in chat.state["bundles"] if b["label"] == "comfort")
    modes = {i["details"]["mode"] for i in comfort["items"] if i["kind"] in ("outbound", "return")}
    assert modes == {"flight"}


def test_unknown_place_is_named(monkeypatch):
    chat = Chat()
    resp = chat.say("Хочу в Париж в мае из Москвы на неделю вдвоём")
    assert any("Париж" in n and "нет в каталоге" in n for n in chat.notices(resp))


def test_latin_and_colloquial_names():
    sochi = {"destination_id": "AER", "city": "Сочи", "country": "Россия", "aliases": ["sochi", "адлер", "сириус"]}
    for name in ("Sochi", "Сириус", "Адлер", "Адлере", "AER", "Сочи"):
        assert graph._name_hit(name, sochi), name
    assert not graph._name_hit("Париж", sochi)


def _over_budget(chat, query):
    chat.say(query)
    cheapest = next(b["total_rub"] for b in chat.state["bundles"] if b["label"] == "cheapest")
    return chat.say(action={"type": "update_brief", "patch": {"budget_rub": int(cheapest * 0.99)}})


def test_budget_fit_moves_assumed_date():
    from agent import rules
    chat = Chat()
    resp = _over_budget(chat, "В Сочи в июле, вдвоём, из Москвы на неделю")
    brief = chat.state["brief"]
    balanced = next(b for b in chat.state["bundles"] if b["label"] == "balanced")
    assert any("Сдвинул вылет" in n for n in chat.notices(resp))
    assert balanced["total_rub"] <= brief["budget_rub"] and brief["date_from"] != rules.default_date_from(7)
    assert any(t["node"] == "budget_fit" and t["tool"] == "search_transport" for t in resp["trace"])


def test_budget_fit_only_suggests_when_dates_are_users():
    import re
    from datetime import date, timedelta

    chat = Chat()
    resp = _over_budget(chat, "В Сочи с 10 по 17 июля, вдвоём, из Москвы")
    before = date.fromisoformat(chat.state["brief"]["date_from"])
    budget = chat.state["brief"]["budget_rub"]
    assert (before.month, before.day) == (7, 10), "названные даты агент не двигает сам"
    suggestions = [match for notice in chat.notices(resp)
                   if (match := re.search(r"Напишите «(на ([1-3]) (?:день|дня) (позже|раньше))»", notice))]
    assert suggestions, "агент предлагает конкретный сдвиг, но ждёт согласия пользователя"
    suggestion = suggestions[0]
    shift = int(suggestion.group(2)) * (1 if suggestion.group(3) == "позже" else -1)
    chat.say(suggestion.group(1))
    assert date.fromisoformat(chat.state["brief"]["date_from"]) == before + timedelta(days=shift)
    assert chat.state["brief"]["budget_rub"] == budget
    balanced = next(bundle for bundle in chat.state["bundles"] if bundle["label"] == "balanced")
    assert balanced["total_rub"] <= budget




def test_why_not_this_hotel():
    from common.testing.stubs import catalog
    chat = Chat()
    chat.say("В Сочи в июле, вдвоём, из Москвы на неделю")
    brief = chat.state["brief"]
    shown = {i["details"]["hotel_id"] for b in chat.state["bundles"] for i in b["items"] if i["kind"] == "hotel"}
    other = next(h for h in catalog.search_hotels("AER", brief["date_from"], 7, 2) if h["hotel_id"] not in shown)
    before = dict(chat.state)
    resp = chat.say(f"а почему не {other['name']}?")
    text = resp["messages"][0]["text"]
    assert other["name"] in text and "проживание" in text and "Оптимальный" in text
    assert chat.state == before, "вопрос ничего не меняет"


def test_same_place_when_trip_type_just_clarified():
    # правила видят «у моря» и ставят пляж; Сочи у моря — место не сбрасываем, а пересобираем
    chat = Chat()
    chat.say("В Сочи в июле, вдвоём, из Москвы на неделю")
    assert chat.state["brief"]["destination_id"] == "AER"
    chat.say("а можно отель подешевле, но тоже у моря?")
    assert chat.state["brief"]["destination_id"] == "AER" and chat.state["stage"] == "options"


def test_region_names_and_cases():
    kzn = {"destination_id": "KZN", "city": "Казань", "country": "Россия", "regions": ["Татарстан", "Поволжье"],
           "aliases": ["kazan", "татария"]}
    krp = {"destination_id": "KRP", "city": "Красная Поляна", "country": "Россия",
           "regions": ["Краснодарский край", "Кубань"], "aliases": ["роза хутор"]}
    hrg = {"destination_id": "HRG", "city": "Хургада", "country": "Египет", "regions": ["Красное море"], "aliases": []}
    for name in ("Татарстан", "татарстане", "Татарию", "Поволжье", "Казани"):
        assert graph._name_hit(name, kzn), name
    for name in ("краснодарский край", "Краснодарский", "Кубань", "красную поляну", "Розу Хутор"):
        assert graph._name_hit(name, krp), name
    assert graph._name_hit("красное море", hrg)
    assert not graph._name_hit("красное море", krp)  # слова сравниваются по порядку
    assert not graph._name_hit("Краснодарский", hrg)
    assert graph._scope_label("Татарстане", kzn) == "Татарстан"
    assert graph._scope_label("Казани", kzn) == "Казань"


def test_region_scope_shows_its_city():
    chat = Chat()
    chat.say("Хочу в Татарстан в июле из Москвы на неделю вдвоём")
    assert chat.state["brief"]["destination_scope"] == "Татарстан"
    assert chat.state["brief"]["destination_id"] == "KZN"  # один город региона — сразу варианты


def test_region_scope_shows_several_cities():
    chat = Chat()
    chat.say("Хочу на Красное море в ноябре из Москвы на неделю вдвоём")
    assert chat.state["brief"]["destination_scope"] == "Красное море"
    assert {d["destination_id"] for d in chat.state["destinations"]} == {"HRG", "SSH"}


def test_lowercase_place_is_a_guess():
    chat = Chat()
    resp = chat.say("хочу в турцию в июле из москвы на неделю вдвоём")
    assert chat.state["brief"]["destination_scope"] == "Турция"
    assert {d["country"] for d in chat.state["destinations"]} == {"Турция"}
    chat = Chat()
    resp = chat.say("хочу в отпуск в июле из москвы на неделю вдвоём")
    assert not chat.state["brief"].get("destination_scope")
    assert not any("нет в каталоге" in n for n in chat.notices(resp))
