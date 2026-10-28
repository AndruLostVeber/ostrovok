import asyncio
import json

import pytest

from agent import explain as ex
from agent import llm

TRIP = {"кто": "2 взрослых, дети: 5 лет", "направление": "Хургада", "ночей": 7, "бюджет_руб": 170000}
FACTS = {
    "cheapest": {"цена_всего_руб": 128522, "туда": {"отправление": "14.11 02:45", "прибытие": "05:34"},
                 "отель": {"звёзд": 2, "рейтинг": 7.1, "до_пляжа_м": 700}},
    "balanced": {"цена_всего_руб": 154625, "туда": {"отправление": "14.11 11:15", "прибытие": "15:55"},
                 "отель": {"звёзд": 3, "рейтинг": 8.5, "до_пляжа_м": 150}},
    "comfort": {"цена_всего_руб": 208307, "сверх_бюджета_руб": 38307, "отель": {"звёзд": 4, "рейтинг": 8.9}},
}
TEMPLATES = {k: {"why": [f"шаблон {k}"], "tradeoffs": [], "risks": [f"риск {k}"]} for k in ex.LABELS}


def answer(**overrides):
    base = {"summary": "Советую оптимальный: дневной рейс и отель в 150 м от пляжа.",
            "cheapest": {"why": ["Самый недорогой — 128 522 ₽ за всё"], "tradeoffs": ["Прилёт в 05:34"]},
            "balanced": {"why": ["Прилёт в 15:55 — сразу заселение", "Рейтинг 8,5"], "tradeoffs": []},
            "comfort": {"why": ["Отель 4 звезды"], "tradeoffs": ["Выше бюджета на 38 307 ₽"]}}
    base.update(overrides)
    return json.dumps(base, ensure_ascii=False)


@pytest.fixture
def fake_llm(monkeypatch):
    calls = []

    def install(*replies):
        queue = list(replies)

        async def complete(messages, **kwargs):
            calls.append(messages)
            reply = queue.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(llm, "mode", lambda: "gigachat")
        monkeypatch.setattr(llm, "complete", complete)
        return calls

    return install


def run():
    return asyncio.run(ex.explain(TRIP, FACTS, TEMPLATES))


def test_llm_text_used_risks_kept_from_code(fake_llm):
    calls = fake_llm(answer())
    res = run()
    assert len(calls) == 1, "один вызов на три пакета"
    assert res.explanations["balanced"]["why"] == ["Прилёт в 15:55 — сразу заселение", "Рейтинг 8,5"]
    assert res.explanations["comfort"]["risks"] == ["риск comfort"], "риски считает код, не модель"
    assert res.summary.startswith("Советую оптимальный")
    assert res.trace["tool"] == "llm" and "3 из 3" in res.trace["summary"]


def test_invented_number_falls_back_to_template(fake_llm):
    fake_llm(answer(balanced={"why": ["До пляжа 50 м"], "tradeoffs": []}))  # в фактах 150 м
    res = run()
    assert res.explanations["balanced"]["why"] == ["шаблон balanced"]
    assert res.explanations["cheapest"]["why"] != ["шаблон cheapest"]
    assert "2 из 3" in res.trace["summary"]


def test_number_from_another_bundle_is_not_allowed(fake_llm):
    fake_llm(answer(balanced={"why": ["Рейтинг 8,9"], "tradeoffs": []}))  # 8.9 — у комфортного, не у оптимального
    assert run().explanations["balanced"]["why"] == ["шаблон balanced"]


def test_invented_number_in_summary_drops_summary(fake_llm):
    fake_llm(answer(summary="Оптимальный дешевле комфортного на 53 682 ₽"))
    assert run().summary is None


def test_reask_then_fallback(fake_llm):
    calls = fake_llm("не JSON", "опять не JSON")
    res = run()
    assert len(calls) == 1
    assert all(res.explanations[k]["why"] == [f"шаблон {k}"] for k in ex.LABELS)
    assert res.trace["tool"] is None


def test_missing_label_keeps_template(fake_llm):
    data = json.loads(answer())
    del data["comfort"]
    fake_llm(json.dumps(data, ensure_ascii=False))
    res = run()
    assert res.explanations["comfort"]["why"] == ["шаблон comfort"]


def test_llm_down_gives_templates(fake_llm):
    fake_llm(RuntimeError("429 Too Many Requests"))
    res = run()
    assert res.explanations == {k: TEMPLATES[k] for k in ex.LABELS}
    assert "LLM недоступен" in res.trace["summary"]


def test_without_llm_no_call(monkeypatch):
    monkeypatch.setattr(llm, "mode", lambda: "none")
    res = run()
    assert res.explanations["cheapest"]["why"] == ["шаблон cheapest"] and res.summary is None


def test_lost_tradeoffs_key_is_repaired(fake_llm):
    # ровно так GigaChat ломает JSON в объяснениях (пойман в логах прогона метрик)
    broken = ('{"summary": "Советую оптимальный.", "cheapest": {"why": ["Самый недорогой"], ["Прилёт в 05:34"]}, '
              '"balanced": {"why": ["Прилёт в 15:55"], []}, "comfort": {"why": ["Отель 4 звезды"], ["Дороже"]}}')
    calls = fake_llm(broken)
    res = run()
    assert len(calls) == 1, "починили без переспроса"
    assert res.explanations["cheapest"]["tradeoffs"] == ["Прилёт в 05:34"]
    assert res.explanations["balanced"]["tradeoffs"] == []


def test_polish_matches_storefront_style():
    assert ex._polish("Цена 209794 руб, отель 4* .") == "Цена 209 794 ₽, отель 4★"


@pytest.mark.parametrize("text, bad", [
    ("за 128 522 ₽", set()),
    ("14 ноября в 11:15", set()),
    ("рейтинг 8,9", set()),
    ("2 взрослых и 1 ребёнок", set()),
    ("до пляжа 300 м", {"300"}),
    ("экономия 25 000 ₽", {"25000"}),
])
def test_number_guard(text, bad):
    allowed = ex._allowed(json.dumps({"t": TRIP, "f": FACTS}, ensure_ascii=False))
    assert ex.invented_numbers(text, allowed) == bad
