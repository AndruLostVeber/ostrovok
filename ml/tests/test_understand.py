import asyncio

import pytest

from agent import llm, understand as u

EMPTY = {"adults": 2, "children_ages": [], "pets": False, "trip_type": "any", "assumptions": [], "missing": []}


def run(text, brief=None, history=None):
    return asyncio.run(u.understand(text, brief or dict(EMPTY), history or []))


@pytest.fixture
def fake_llm(monkeypatch):
    """Подменяет GigaChat: отдаёт заготовленные ответы по очереди и запоминает вызовы."""
    calls = []

    def install(*replies):
        queue = list(replies)

        async def complete(messages):
            calls.append(messages)
            reply = queue.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(llm, "mode", lambda: "gigachat")
        monkeypatch.setattr(llm, "complete", complete)
        return calls

    return install


def test_llm_json_becomes_patch(fake_llm):
    fake_llm('{"trip_type": "beach", "month": 11, "children_ages": [5], "origin_city": "mow"}')
    res = run("к морю в ноябре с ребёнком 5 лет из Москвы")
    assert res.patch == {"trip_type": "beach", "month": 11, "children_ages": [5], "origin_city": "MOW"}
    assert res.trace["tool"] == "llm"


def test_markdown_and_chatter_around_json(fake_llm):
    fake_llm('Вот ответ:\n```json\n{"nights": 7, "pets": true}\n```')
    assert run("на неделю с собакой").patch == {"nights": 7, "pets": True}


@pytest.mark.parametrize("raw", [
    '{"month": 5, "pets": true,}',
    "{'month': 5, 'pets': True}",
    "{'month': 5, 'pets': true, 'note': null}",
])
def test_lenient_json(raw):
    assert {k: v for k, v in llm.extract_json(raw).items() if v is not None} == {"month": 5, "pets": True}


def test_broken_json_still_errors():
    with pytest.raises(ValueError):
        llm.extract_json('{"month": 5, "pets": ')


def test_month_safety_net(fake_llm):
    fake_llm('{"origin_city": "MOW", "nights": 2, "destination": "Казань"}')
    res = run("Из Москвы в Казань на поезде на три дня в ноябре")
    assert res.patch["month"] == 11 and res.patch["nights"] == 2, "месяц добавлен, остальное — как сказала модель"


def test_reask_once_after_garbage(fake_llm):
    calls = fake_llm("не понимаю", '{"month": 5}')
    assert run("в мае").patch == {"month": 5}
    assert len(calls) == 2


def test_schema_instead_of_values_is_rejected(fake_llm):
    calls = fake_llm('{"type": "object", "properties": {"month": {}}}', '{"month": 7}')
    assert run("в июле").patch == {"month": 7}
    assert len(calls) == 2


def test_falls_back_to_rules_when_llm_fails(fake_llm):
    fake_llm(RuntimeError("429 Too Many Requests"))
    res = run("Хочу к морю в ноябре из Москвы на неделю")
    assert res.patch["trip_type"] == "beach" and res.patch["month"] == 11 and res.patch["origin_city"] == "MOW"
    assert res.trace["tool"] is None and "LLM недоступен" in res.trace["summary"]


def test_invalid_values_are_dropped_or_rejected(fake_llm):
    fake_llm('{"month": 13}', '{"month": 12, "children_ages": [5, 40], "origin_city": "XXX"}')
    res = run("в декабре")
    assert res.patch == {"month": 12, "children_ages": [5]}


def test_budget_in_words_is_an_assumption(fake_llm):
    fake_llm('{"budget_level": "low", "children_ages": [5]}')
    res = run("недорого, с ребёнком")
    assert "budget_rub" not in res.patch
    assert res.assumed["budget_rub"] == 170000  # (65 000 × 2 + 35 000) за неделю, округлено до 10 тыс.


def test_explicit_budget_wins_over_level(fake_llm):
    fake_llm('{"budget_rub": 200000, "budget_level": "low"}')
    res = run("недорого, тысяч за 200")
    assert res.patch["budget_rub"] == 200000 and not res.assumed


def test_unknown_origin_gives_a_note(fake_llm):
    fake_llm('{"origin_other": "Самара"}')
    res = run("из Самары")
    assert res.patch == {} and "Самара" in res.notes[0]


def test_rules_shift_dates_without_llm(monkeypatch):
    monkeypatch.setattr(llm, "mode", lambda: "none")
    brief = dict(EMPTY, date_from="2026-11-14", budget_rub=100000)
    res = run("а если на два дня позже и бюджет меньше", brief)
    assert res.patch["date_from"] == "2026-11-16"
    assert res.patch["budget_rub"] == 80000


def test_prompt_has_context(fake_llm):
    calls = fake_llm("{}")
    run("на два дня позже", dict(EMPTY, date_from="2026-11-14"), [{"role": "user", "text": "к морю"}])
    system = calls[0][0][1]
    assert "2026-11-14" in system and "к морю" in system
