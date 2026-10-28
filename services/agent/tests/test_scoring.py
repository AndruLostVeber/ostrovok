"""Выбор трёх пакетов на синтетическом каталоге: для семьи — без ночных прилётов, детские отели, бюджет."""

import pytest
from common.testing.stubs import catalog

from agent.graph import _assemble, pick_bundles

DATES = [f"2026-11-{d:02d}" for d in range(1, 21)]


def brief(**kw):
    base = {"origin_city": "MOW", "destination_id": "HRG", "nights": 7, "adults": 2, "children_ages": [],
            "pets": False, "trip_type": "beach", "budget_rub": None}
    return {**base, **kw}


def combos_for(b, day):
    transport = catalog.search_transport(b["origin_city"], b["destination_id"], day, b["nights"], b["adults"],
                                         len(b["children_ages"]))
    hotels = catalog.search_hotels(b["destination_id"], day, b["nights"], b["adults"], b["children_ages"], b["pets"])
    return _assemble(dict(b, date_from=day), transport, hotels, catalog.search_transfers(b["destination_id"]))


def night(c):
    return any(ch["code"] == "night_arrival" for ch in c["checks"])


@pytest.mark.parametrize("day", DATES)
def test_family_balanced_and_comfort(day):
    b = brief(children_ages=[5], budget_rub=170000)
    combos = combos_for(b, day)
    picks = pick_bundles(combos, b)

    assert picks["cheapest"]["total_rub"] == min(c["total_rub"] for c in combos)
    for label in ("balanced", "comfort"):
        pick = picks[label]
        if any(c["hotel"]["kids_friendly"] for c in combos):
            assert pick["hotel"]["kids_friendly"], f"{label}: отель не для детей"
        if any(c["hotel"]["kids_friendly"] and not night(c) for c in combos):
            assert not night(pick), f"{label}: ночной прилёт с ребёнком"

    family_ok = [c for c in combos if c["hotel"]["kids_friendly"] and not night(c)]
    if any(c["total_rub"] <= b["budget_rub"] for c in family_ok):
        assert picks["balanced"]["total_rub"] <= b["budget_rub"], "оптимальный вышел за бюджет, хотя мог уложиться"


@pytest.mark.parametrize("day", DATES)
def test_comfort_has_no_warnings_when_possible(day):
    b = brief(children_ages=[5], budget_rub=170000)
    combos = combos_for(b, day)
    clean = [c for c in combos if c["hotel"]["kids_friendly"] and all(ch["status"] == "ok" for ch in c["checks"])]
    if clean:
        assert all(ch["status"] == "ok" for ch in pick_bundles(combos, b)["comfort"]["checks"])


@pytest.mark.parametrize("budget", [None, 130000, 150000, 170000, 250000])
@pytest.mark.parametrize("day", DATES[::4])
def test_comfort_is_more_comfortable_than_balanced(day, budget):
    b = brief(children_ages=[5], budget_rub=budget)
    combos = combos_for(b, day)
    picks = pick_bundles(combos, b)
    if any(c["comfort"] > picks["balanced"]["comfort"] for c in combos if c is not picks["cheapest"]):
        assert picks["comfort"]["comfort"] > picks["balanced"]["comfort"]


@pytest.mark.parametrize("day", DATES)
def test_three_different_bundles(day):
    picks = pick_bundles(combos_for(brief(), day), brief())
    ids = {id(p) for p in picks.values()}
    assert len(ids) == 3


def test_budget_pulls_balanced_down():
    day = "2026-11-14"
    free = pick_bundles(combos_for(brief(), day), brief())
    tight = pick_bundles(combos_for(brief(budget_rub=130000), day), brief(budget_rub=130000))
    assert tight["balanced"]["total_rub"] <= free["balanced"]["total_rub"]
