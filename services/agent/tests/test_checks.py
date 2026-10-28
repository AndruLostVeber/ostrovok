from agent import checks, rules


def item(kind, start, end, **details):
    return {"kind": kind, "start_at": start, "end_at": end, "details": details}


def bundle(arrive: str):
    return [
        item("outbound", "2026-11-14T19:00:00+03:00", arrive),
        item("transfer_in", arrive, arrive, duration_min=30),
        item("hotel", "2026-11-14T14:00:00+07:00", "2026-11-21T12:00:00+07:00", checkin_time="14:00", checkout_time="12:00"),
        item("transfer_out", "2026-11-21T18:00:00+07:00", "2026-11-21T18:00:00+07:00", duration_min=30),
        item("return", "2026-11-21T18:00:00+07:00", "2026-11-21T23:00:00+03:00"),
    ]


def test_arrival_next_day_is_a_fail():
    result = checks.check_bundle(bundle("2026-11-15T09:00:00+07:00"))
    arrival = next(c for c in result if c["code"] == "arrival_vs_checkin")
    assert arrival["status"] == "fail" and "первая ночь пропадёт" in arrival["message"]


def arrival_status(arrive: str) -> str:
    return next(c for c in checks.check_bundle(bundle(arrive)) if c["code"] == "arrival_vs_checkin")["status"]


def test_evening_arrival_is_ok():
    assert arrival_status("2026-11-14T22:00:00+07:00") == "ok"


def test_arrival_after_midnight_is_a_warning():
    assert arrival_status("2026-11-14T23:50:00+07:00") == "warn"  # с трансфером — уже 00:20
    assert arrival_status("2026-11-15T03:00:00+07:00") == "warn"


def test_rules_pick_and_question():
    assert rules.parse_pick("сразу бронируй самое дешёвое") == "cheapest"
    assert rules.parse_pick("давай оптимальный") == "balanced"
    assert rules.parse_pick("берём самый комфортный") == "comfort"
    assert rules.parse_pick("хотим, чтобы было комфортно с детьми") is None
    assert rules.parse_pick("недорого, к морю") is None
    assert rules.is_question("а там шумно?") and rules.is_question("нужна ли виза")
    assert not rules.is_question("к морю в ноябре")


def test_lift_is_not_the_sea():
    from agent import hints
    assert hints.from_text("отель у подъёмника") == ["near_lift"]
    # GigaChat из закрытого словаря взял «у самого моря» на «отель у подъёмника» — в горах это исправляется
    brief = {"trip_type": "mountains", "interests": ["beachfront"], "assumptions": []}
    hints.apply(brief, {"interests": ["beachfront"]})
    assert brief["interests"] == ["near_lift"] and brief["trip_type"] == "mountains"


def test_place_named_in_first_message():
    assert rules.parse_redirect("В Сочи в июле с ребёнком")["destination"] == "сочи"
    assert rules.parse_redirect("Кататься в Красной Поляне")["destination"] == "красной поляне"
    assert "destination" not in rules.parse_redirect("к морю в Ноябре, на неделю")


def test_origins_in_any_case():
    cases = {"из Самары на неделю": "KUF", "вылет из Нижнего Новгорода": "GOJ", "из Минеральных Вод": "MRV",
             "из Уфы в июле": "UFA", "из Читы": "HTA", "из Томска": "TOF", "из Омска": "OMS",
             "Санкт-Петербург": "LED", "Улан-Удэ": "UUD", "екб": "SVX", "из Нижневартовска": "NJC"}
    for text, code in cases.items():
        assert rules.parse_text(text).get("origin_city") == code, text
    assert "origin_city" not in rules.parse_text("к морю в Сочи в июле")
    assert rules.origin_code("Петропавловска-Камчатского") == "PKC" and rules.origin_code("Ковров") is None


def test_origins_match_everywhere():
    import json
    from pathlib import Path
    root = Path(__file__).resolve().parents[3]
    seed = {o["id"]: o["name"] for o in json.loads((root / "data/seed/origins.json").read_text(encoding="utf-8"))}
    assert seed == rules.ORIGIN_NAMES
    front = (root / "frontend/src/lib/format.ts").read_text(encoding="utf-8")
    assert all(f'["{code}", "{name}"]' in front for code, name in seed.items())


def test_rules_age_list_and_budget_down():
    assert rules.parse_text("двое детей 3 и 9 лет")["children_ages"] == [3, 9]
    assert rules.parse_text("дети 2, 5 и 11 лет")["children_ages"] == [2, 5, 11]
    assert rules.parse_shift("бюджет поменьше") == {"budget_k": 0.8}
