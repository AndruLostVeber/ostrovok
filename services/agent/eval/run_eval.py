"""Метрики агента на наборе тестовых запросов (services/agent/eval/cases.json).

Имитирует путешественника: отправляет запрос, отвечает на карточки по «персоне» кейса (или первым
вариантом обязательного вопроса; необязательное неизвестное поле пропускает), выбирает первое направление, при необходимости просит пересборку, берёт «Оптимальный».
Агент вызывается в процессе через turn(); инструменты и LLM — gRPC-сервисы поднятого compose.
Это метрики агента, без Gateway/guards и браузера; они не заменяют сквозной smoke.

Метрики из условий кейса: доля доведённых до корзины, число уточнений, время до первой рекомендации,
ошибки в состыковках. Плюс точность разбора, соблюдение жёстких фильтров и пересборка.

Запуск: make eval (без ключей), make eval EVAL_MODE=llm (нужен подключённый LLM).
"""

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("PARSING_ADDR", "parsing:50052")
os.environ.setdefault("LLM_ADDR", "llm:50053")

from agent import llm  # noqa: E402
from agent.main import turn as agent_turn  # noqa: E402
from agent.schemas import AgentTurnRequest  # noqa: E402

MAX_TURNS = 16  # шесть обязательных полей, два необязательных вопроса и выбор до корзины
VISA_FREE = {"none", "free", "on_arrival"}
EMPTY_STATE = {"stage": "brief",
               "brief": {"adults": 2, "children_ages": [], "pets": False, "trip_type": "any",
                         "assumptions": [], "missing": ["origin_city", "month", "nights"]},
               "destinations": [], "bundles": [], "selected_bundle_id": None, "pending_questions": [],
               "order_id": None}


def blocks_of(resp: dict, kind: str) -> list[dict]:
    return [b for m in resp["messages"] for b in m["blocks"] if b["type"] == kind]


def verify_bundle(bundle: dict, nights: int) -> list[str]:
    """Независимая от агента проверка состыковок: даты и порядок событий."""
    items = {i["kind"]: i for i in bundle["items"]}
    out, hotel, back = items.get("outbound"), items.get("hotel"), items.get("return")
    if hotel and not out and not back:  # «только отель»: стыковать нечего, проверяем ночи
        nights_ok = (datetime.fromisoformat(hotel["end_at"]).date()
                     - datetime.fromisoformat(hotel["start_at"]).date()).days == nights
        return [] if nights_ok else ["число ночей не совпадает с запросом"]
    if not (out and hotel and back):
        return ["нет дороги или отеля"]
    arrive, depart = datetime.fromisoformat(out["end_at"]), datetime.fromisoformat(back["start_at"])
    check_in, check_out = datetime.fromisoformat(hotel["start_at"]), datetime.fromisoformat(hotel["end_at"])
    errors = []
    late_days = (arrive.date() - check_in.date()).days
    if late_days > 1 or (late_days == 1 and arrive.hour >= 6):  # ночной прилёт до 6 утра — ещё та же ночь
        errors.append("приезд на день позже заезда — оплаченная ночь пропадает")
    if depart.date() != check_out.date():
        errors.append("обратный рейс не в день выезда")
    if (check_out.date() - check_in.date()).days != nights:
        errors.append("число ночей не совпадает с запросом")
    if depart <= arrive:
        errors.append("обратно раньше, чем туда")
    if any(c["status"] == "fail" for c in bundle["checks"]):
        errors.append("показан пакет с непройденной проверкой")
    return errors


def filter_violations(cards: list[dict], brief: dict) -> list[str]:
    out = []
    for c in cards:
        cl, name = c["climate"], c["city"]
        if brief.get("trip_type") == "beach":
            if cl["sea_c"] is None or cl["sea_c"] < (brief.get("min_sea_c") or 0):
                out.append(f"{name}: вода {cl['sea_c']} ниже порога")
            if cl["air_max_c"] < (brief.get("min_air_c") or -99):
                out.append(f"{name}: воздух {cl['air_max_c']} ниже порога")
        if brief.get("max_travel_hours") and c["travel"] and c["travel"]["hours"] > brief["max_travel_hours"]:
            out.append(f"{name}: дорога {c['travel']['hours']} ч дольше лимита")
        if brief.get("visa_free_only") and c["visa"]["regime"] not in VISA_FREE:
            out.append(f"{name}: нужна виза")
    return out


def parse_score(brief: dict, expect: dict) -> tuple[int, int, list[str]]:
    misses = []
    for key, want in expect.items():
        got = brief.get(key)
        if key == "children_ages":
            ok = sorted(got or []) == sorted(want)
        elif key == "interests":  # пожелания — подмножество: лишнее разумное не ошибка
            ok = set(want) <= set(got or [])
        elif isinstance(want, (int, float)) and not isinstance(want, bool):
            ok = got is not None and abs(float(got) - want) < 1e-6
        else:
            ok = got == want
        if not ok:
            misses.append(f"{key}: ждали {want}, получили {got}")
    return len(expect) - len(misses), len(expect), misses


def answer_for(card: dict, persona: dict) -> dict:
    wanted = persona.get(card["slot"])
    if wanted is None and not card.get("required", True):
        return {"type": "skip_question", "question_id": card["question_id"]}
    ids = [o["id"] for o in card["options"]]
    if wanted is not None and str(wanted) in ids:
        return {"type": "answer_question", "question_id": card["question_id"], "option_ids": [str(wanted)]}
    if wanted is not None:
        return {"type": "answer_question", "question_id": card["question_id"], "free_text": str(wanted)}
    return {"type": "answer_question", "question_id": card["question_id"], "option_ids": [ids[0]]}


class Session:
    def __init__(self):
        self.state, self.history, self.agent_time, self.turns, self.llm_calls, self.fallbacks = EMPTY_STATE, [], 0.0, 0, 0, 0
        self.fallback_notes: list[str] = []

    async def send(self, event: dict) -> dict:
        req = AgentTurnRequest(session_id="eval", event=event, state=self.state, history=self.history[-10:])
        started = time.perf_counter()
        resp = (await agent_turn(req)).model_dump()
        self.agent_time += time.perf_counter() - started
        self.turns += 1
        self.state = resp["state"]
        if event.get("text"):
            self.history.append({"role": "user", "text": event["text"]})
        self.history += [{"role": "agent", "text": m["text"]} for m in resp["messages"]]
        for step in resp["trace"]:
            self.llm_calls += step.get("tool") == "llm"
            if "недоступен" in step["summary"]:
                self.fallbacks += 1
                self.fallback_notes.append(f"{step['node']}: {step['summary']}")
        return resp


async def run_case(case: dict) -> dict:
    s = Session()
    r = {"id": case["id"], "completed": False, "clarifications": 0, "fail_reason": None, "connection_errors": [],
         "filter_violations": [], "replan": None, "redirect": None, "top_destination_ok": None, "answer": None,
         "skip": None}
    try:
        await s.send({"kind": "start"})
        resp = await s.send({"kind": "message", "text": case["query"]})
        r["parse_ok"], r["parse_total"], r["parse_misses"] = parse_score(s.state["brief"], case["expect"])
        replanned = False
        message_turns = 1
        while s.turns < MAX_TURNS:
            if s.state["stage"] == "cart":  # агент сам довёл до корзины («сразу бронируй…»)
                r["completed"] = True
                if "expect_pick" in case:
                    r["skip"] = check_skip(s.state, case, message_turns)
                break
            stage = "options" if blocks_of(resp, "bundle_comparison") else (
                "destinations" if blocks_of(resp, "destination_cards") else None)
            if case.get("ask") and r["answer"] is None and stage == case["ask_at"]:
                before = json.dumps(s.state, sort_keys=True, ensure_ascii=False)
                shown = resp
                resp = await s.send({"kind": "message", "text": case["ask"]})
                message_turns += 1
                r["answer"] = check_answer(resp, before, s.state, case)
                resp = shown  # вопрос ничего не меняет — продолжаем с тем же экраном
                continue
            if case.get("pick_text") and stage == "options" and r["skip"] is None:
                resp = await s.send({"kind": "message", "text": case["pick_text"]})
                message_turns += 1
                r["skip"] = {"ok": False, "problems": ["не дошёл до корзины"]}
                continue
            cards = blocks_of(resp, "question_card")
            if cards:
                r["clarifications"] += len(cards)
                for card in cards:
                    resp = await s.send({"kind": "action", "action": answer_for(card, case["persona"])})
                continue
            dests = blocks_of(resp, "destination_cards")
            if dests:
                r.setdefault("time_to_first_rec", round(s.agent_time, 2))
                r.setdefault("turns_to_first_rec", s.turns - 1)
                r["filter_violations"] += filter_violations(dests[0]["items"], s.state["brief"])
                top = dests[0]["items"][0]
                if r["top_destination_ok"] is None and "first_destination_in" in case:
                    r["top_destination_ok"] = top["destination_id"] in case["first_destination_in"]
                    r["top_destination"] = top["city"]
                if r["top_destination_ok"] is None and "first_destination_not_country" in case:
                    r["top_destination_ok"] = all(c["country"] != case["first_destination_not_country"]
                                                  for c in dests[0]["items"])
                    r["top_destination"] = ", ".join(c["city"] for c in dests[0]["items"])
                r.setdefault("price_est", (top["destination_id"], top["price_from_rub"]))
                resp = await s.send({"kind": "action", "action": {"type": "select_destination",
                                                                   "destination_id": top["destination_id"]}})
                continue
            bundles = blocks_of(resp, "bundle_comparison")
            if bundles:
                r.setdefault("time_to_first_rec", round(s.agent_time, 2))
                r.setdefault("turns_to_first_rec", s.turns - 1)
                for b in bundles[0]["items"]:
                    r["connection_errors"] += [f"{b['label']}: {e}" for e in verify_bundle(b, s.state["brief"]["nights"])]
                est = r.get("price_est")
                if est and "price_est_ratio" not in r and s.state["brief"].get("destination_id") == est[0]:
                    cheapest = min(b["total_rub"] for b in bundles[0]["items"])
                    r["price_est_ratio"] = round(cheapest / est[1], 3)  # 1.0 — «от» на карточке совпал с реальным минимумом
                balanced = next(b for b in bundles[0]["items"] if b["label"] == "balanced")
                r["balanced_warnings"] = sum(c["status"] == "warn" for c in balanced["checks"])
                if "expect_destination" in case and r.get("location") is None:
                    r["location"] = check_location(s.state, balanced, case)
                budget = s.state["brief"].get("budget_rub")
                r["balanced_in_budget"] = None if not budget else balanced["total_rub"] <= budget
                if case.get("redirect") and r["redirect"] is None:
                    resp = await s.send({"kind": "message", "text": case["redirect"]})
                    r["redirect"] = check_redirect(s.state, resp, case["expect_after_redirect"])
                    continue
                if case.get("replan") and not replanned:
                    replanned = True
                    before = json.loads(json.dumps(s.state["brief"]))
                    resp = await s.send({"kind": "message", "text": case["replan"]})
                    r["replan"] = check_replan(before, s.state["brief"], resp, case["expect_after_replan"],
                                               s.state["stage"], balanced["total_rub"])
                    if not blocks_of(resp, "bundle_comparison") and s.state["bundles"]:
                        # пересборка не удалась — пользователь берёт из прежних вариантов, как сделал бы человек
                        resp = {"messages": [{"blocks": [{"type": "bundle_comparison", "items": s.state["bundles"]}]}]}
                    continue
                resp = await s.send({"kind": "action", "action": {"type": "select_bundle",
                                                                   "bundle_id": balanced["bundle_id"]}})
                r["completed"] = s.state["stage"] == "cart"
                if not r["completed"]:
                    r["fail_reason"] = f"после выбора пакета стадия {s.state['stage']}"
                break
            r["fail_reason"] = resp["messages"][0]["text"][:120] if resp["messages"] else "агент ничего не ответил"
            break
        else:
            r["fail_reason"] = "превышено число ходов"
    except Exception as exc:
        r["fail_reason"] = f"{type(exc).__name__}: {exc}"[:200]
    r.update(agent_time=round(s.agent_time, 2), turns=s.turns, llm_calls=s.llm_calls, fallbacks=s.fallbacks,
             fallback_notes=s.fallback_notes)
    return r


def check_answer(resp: dict, state_before: str, state_after: dict, case: dict) -> dict:
    text = " ".join(m["text"] for m in resp["messages"]).lower()
    problems = []
    if not any(k in text for k in case["expect_answer_any"]):
        problems.append(f"в ответе нет {case['expect_answer_any']}: «{text[:80]}»")
    if json.dumps(state_after, sort_keys=True, ensure_ascii=False) != state_before:
        problems.append("вопрос изменил поездку")
    return {"ok": not problems, "problems": problems, "text": text[:200]}


def check_skip(state: dict, case: dict, message_turns: int) -> dict:
    label = next((b["label"] for b in state["bundles"] if b["bundle_id"] == state.get("selected_bundle_id")), None)
    problems = []
    if label != case["expect_pick"]:
        problems.append(f"в корзине {label}, ждали {case['expect_pick']}")
    if case.get("expect_turns_to_cart") and message_turns > case["expect_turns_to_cart"]:
        problems.append(f"сообщений до корзины {message_turns}, ждали {case['expect_turns_to_cart']}")
    return {"ok": not problems, "problems": problems}


def check_location(state: dict, balanced: dict, case: dict) -> dict:
    """Подробная локация: агент поехал туда, куда просили, и «оптимальный» — в подходящем районе,
    у моря или у подъёмника, как в запросе. Отель настоящий (OSM), цена помечена как демо."""
    hotel = next(i for i in balanced["items"] if i["kind"] == "hotel")["details"]
    problems = []
    if state["brief"].get("destination_id") != case["expect_destination"]:
        problems.append(f"направление {state['brief'].get('destination_id')}, ждали {case['expect_destination']}")
    if case.get("expect_district_in") and hotel.get("district") not in case["expect_district_in"]:
        problems.append(f"район «{hotel.get('district')}», ждали один из {case['expect_district_in']}")
    for field, limit in (("to_beach_m", case.get("expect_sea_within_m")), ("to_lift_m", case.get("expect_lift_within_m"))):
        if limit and (hotel.get(field) is None or hotel[field] > limit):
            problems.append(f"{field} = {hotel.get(field)}, ждали ≤ {limit}")
    if hotel.get("source") != "osm" or "price" not in (hotel.get("demo_fields") or []):
        problems.append("отель не из открытых данных или цена не помечена как демо")
    return {"ok": not problems, "problems": problems, "hotel": hotel.get("district")}


def check_redirect(state: dict, resp: dict, expect: dict) -> dict:
    """«Давай другую страну» / «покажи лучше Дубай» на экране пакетов."""
    problems = []
    if "destination_id" in expect:
        if state["brief"].get("destination_id") != expect["destination_id"]:
            problems.append(f"направление {state['brief'].get('destination_id')}, ждали {expect['destination_id']}")
        elif not blocks_of(resp, "bundle_comparison"):
            problems.append("нет пакетов для нового направления")
    if "not_country" in expect:
        cards = [c for b in blocks_of(resp, "destination_cards") for c in b["items"]]
        if not cards:
            problems.append("не показал новые направления")
        elif any(c["country"] == expect["not_country"] for c in cards):
            problems.append(f"снова предложил {expect['not_country']}")
    return {"ok": not problems, "problems": problems}


def check_replan(before: dict, after: dict, resp: dict, expect: dict, stage: str = "", shown: int = 0) -> dict:
    problems = []
    if expect.get("cheaper"):  # «а можно подешевле?» — потолок ниже показанного «Оптимального», а не бронь
        if stage == "cart":
            problems.append("положил вариант в корзину без просьбы")
        if not (after.get("budget_rub") or 10**9) < shown:
            problems.append(f"потолок {after.get('budget_rub')} не ниже показанного {shown}")
    if after.get("destination_id") != before.get("destination_id"):
        problems.append("направление сменилось")
    if not blocks_of(resp, "plan_diff") and not blocks_of(resp, "bundle_comparison"):
        problems.append("нет новых пакетов")
    if "date_shift_days" in expect:
        want = (date.fromisoformat(before["date_from"]) + timedelta(days=expect["date_shift_days"])).isoformat()
        if after.get("date_from") != want:
            problems.append(f"дата {after.get('date_from')}, ждали {want}")
    if expect.get("pets") and not after.get("pets"):
        problems.append("не учёл питомца")
    if "budget_rub_below" in expect and not (after.get("budget_rub") or 10**9) < expect["budget_rub_below"]:
        problems.append(f"бюджет не уменьшился: {after.get('budget_rub')}")
    return {"ok": not problems, "problems": problems}


def summarize(results: list[dict]) -> dict:
    n = len(results)
    times = sorted(r["time_to_first_rec"] for r in results if "time_to_first_rec" in r)
    replans = [r["replan"] for r in results if r["replan"] is not None]
    redirects = [r["redirect"] for r in results if r.get("redirect") is not None]
    tops = [r["top_destination_ok"] for r in results if r.get("top_destination_ok") is not None]
    ratios = [r["price_est_ratio"] for r in results if "price_est_ratio" in r]
    answers = [r["answer"] for r in results if r.get("answer") is not None]
    skips = [r["skip"] for r in results if r.get("skip") is not None]
    locations = [r["location"] for r in results if r.get("location") is not None]
    budgets = [r["balanced_in_budget"] for r in results if r.get("balanced_in_budget") is not None]
    warns = [r["balanced_warnings"] for r in results if "balanced_warnings" in r]
    return {
        "cases": n,
        "completed": sum(r["completed"] for r in results),
        "clarifications_avg": round(statistics.mean(r["clarifications"] for r in results), 2),
        "clarifications_max": max(r["clarifications"] for r in results),
        "first_rec_median_s": round(statistics.median(times), 2) if times else None,
        "first_rec_p90_s": round(times[int(0.9 * (len(times) - 1))], 2) if times else None,
        "first_rec_turns_avg": round(statistics.mean(r["turns_to_first_rec"] for r in results if "turns_to_first_rec" in r), 2) if times else None,
        "parse_accuracy": round(sum(r.get("parse_ok", 0) for r in results) / max(1, sum(r.get("parse_total", 0) for r in results)), 3),
        "connection_errors": sum(len(r["connection_errors"]) for r in results),
        "filter_violations": sum(len(r["filter_violations"]) for r in results),
        "balanced_without_warnings": f"{sum(w == 0 for w in warns)}/{len(warns)}",
        "balanced_in_budget": f"{sum(budgets)}/{len(budgets)}",
        "replans_ok": f"{sum(x['ok'] for x in replans)}/{len(replans)}",
        "redirects_ok": f"{sum(x['ok'] for x in redirects)}/{len(redirects)}",
        "wishes_top_ok": f"{sum(tops)}/{len(tops)}",
        "price_est_median_err_pct": round(100 * statistics.median(abs(x - 1) for x in ratios), 1) if ratios else None,
        "price_est_max_err_pct": round(100 * max(abs(x - 1) for x in ratios), 1) if ratios else None,
        "price_est_below_real": f"{sum(x >= 0.999 for x in ratios)}/{len(ratios)}",
        "answers_ok": f"{sum(x['ok'] for x in answers)}/{len(answers)}",
        "skips_ok": f"{sum(x['ok'] for x in skips)}/{len(skips)}",
        "locations_ok": f"{sum(x['ok'] for x in locations)}/{len(locations)}",
        "llm_calls_avg": round(statistics.mean(r["llm_calls"] for r in results), 2),
        "llm_fallbacks": sum(r["fallbacks"] for r in results),
        "agent_time_avg_s": round(statistics.mean(r["agent_time"] for r in results), 2),
    }


async def run_mode(mode: str, cases: list[dict]) -> tuple[list[dict], dict]:
    status = await llm.status()
    llm._mode.set(status["provider"] if mode == "llm" else "none")
    if mode == "llm" and llm.mode() == "none":
        raise SystemExit("для режима llm нужен подключённый LLM-сервис с ключом")
    model = status["model"] if mode == "llm" else None
    results = []
    for case in cases:
        r = await run_case(case)
        mark = "✓" if r["completed"] else "✗"
        print(f"[{mode}] {mark} {case['id']:20} разбор {r.get('parse_ok', 0)}/{r.get('parse_total', 0)}"
              f"  уточнений {r['clarifications']}  до рекомендации {r.get('time_to_first_rec', '—')} с"
              f"{'  ' + r['fail_reason'] if r['fail_reason'] else ''}", flush=True)
        results.append(r)
    return results, {**summarize(results), "model": model}


ROWS = [("Доведено до корзины", lambda s: f"{s['completed']}/{s['cases']} ({100 * s['completed'] // s['cases']} %)"),
        ("Уточняющих вопросов на сценарий (среднее / макс.)", lambda s: f"{s['clarifications_avg']} / {s['clarifications_max']}"),
        ("Время агента до первой рекомендации, медиана / p90", lambda s: f"{s['first_rec_median_s']} с / {s['first_rec_p90_s']} с"),
        ("Ходов до первой рекомендации (среднее)", lambda s: str(s["first_rec_turns_avg"])),
        ("Точность разбора запроса (поля)", lambda s: f"{round(100 * s['parse_accuracy'])} %"),
        ("Ошибки состыковок (независимая проверка)", lambda s: str(s["connection_errors"])),
        ("Нарушения жёстких фильтров в направлениях", lambda s: str(s["filter_violations"])),
        ("«Оптимальный» без предупреждений", lambda s: s["balanced_without_warnings"]),
        ("«Оптимальный» в рамках бюджета", lambda s: s["balanced_in_budget"]),
        ("Пересборка без поиска с нуля", lambda s: s["replans_ok"]),
        ("Смена направления по ходу («другую страну», «покажи Дубай»)", lambda s: s.get("redirects_ok", "—")),
        ("Пожелания и исключения учтены в первой выдаче", lambda s: s.get("wishes_top_ok", "—")),
        ("Ориентир «от» на карточке vs реальный минимум: медиана / макс. расхождение",
         lambda s: f"{s.get('price_est_median_err_pct', '—')} % / {s.get('price_est_max_err_pct', '—')} %"),
        ("«От» не выше реального минимума", lambda s: s.get("price_est_below_real", "—")),
        ("Ответы на вопросы по ходу (по фактам, без изменений поездки)", lambda s: s.get("answers_ok", "—")),
        ("Пропуск шагов («сразу бронируй самое дешёвое»)", lambda s: s.get("skips_ok", "—")),
        ("Большой Сочи: место, район и расположение отеля под запрос", lambda s: s.get("locations_ok", "—")),
        ("Вызовов LLM на сценарий / откатов на правила", lambda s: f"{s['llm_calls_avg']} / {s['llm_fallbacks']}"),
        ("Время агента на сценарий (среднее)", lambda s: f"{s['agent_time_avg_s']} с")]


def write_report(runs: dict[str, tuple[list[dict], dict]],report_date=None) -> Path:
    modes = list(runs)
    names = {"llm": f"LLM ({runs['llm'][1].get('model') or '?'})" if "llm" in runs else "LLM",
             "rules": "Правила, без LLM"}
    lines = [f"# Метрики агента — {report_date or date.today():%d.%m.%Y}", "",
             f"Набор: {len(next(iter(runs.values()))[0])} запросов из `services/agent/eval/cases.json`. Запуск: `make eval EVAL_MODE={'both' if len(modes)>1 else modes[0]}`.",
             "Время — работа агента и инструментов gRPC, без Gateway/guards и браузера. Это не сквозная метрика.", "",
             "| Метрика | " + " | ".join(names[m] for m in modes) + " |", "|---|" + "---|" * len(modes)]
    lines += [f"| {title} | " + " | ".join(fn(runs[m][1]) for m in modes) + " |" for title, fn in ROWS]
    for mode in modes:
        results = runs[mode][0]
        lines += ["", f"## {names[mode]}: по запросам", "",
                  "| Запрос | Корзина | Разбор | Уточнений | До рекомендации | Пересборка | Что не так |", "|---|---|---|---|---|---|---|"]
        for r in results:
            issues = r["parse_misses"] if "parse_misses" in r else []
            issues = issues + r["connection_errors"] + r["filter_violations"] + ((r["replan"] or {}).get("problems") or [])
            issues += (r.get("redirect") or {}).get("problems") or []
            issues += (r.get("answer") or {}).get("problems") or []
            issues += (r.get("skip") or {}).get("problems") or []
            issues += (r.get("location") or {}).get("problems") or []
            if r.get("top_destination_ok") is False:
                issues.append(f"первым предложил: {r.get('top_destination')}")
            if r["fail_reason"]:
                issues = [r["fail_reason"]] + issues
            if r["fallbacks"]:
                issues.append("откат на правила/шаблоны — " + "; ".join(r.get("fallback_notes") or [str(r["fallbacks"])]))
            replan = "—" if r["replan"] is None else ("✓" if r["replan"]["ok"] else "✗")
            lines.append(f"| {r['id']} | {'✓' if r['completed'] else '✗'} | {r.get('parse_ok', 0)}/{r.get('parse_total', 0)} | "
                         f"{r['clarifications']} | {r.get('time_to_first_rec', '—')} с | {replan} | {'; '.join(issues) or '—'} |")
    path = HERE / "REPORT.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["llm", "rules", "both"], default="both")
    parser.add_argument("--only", help="id кейсов через запятую")
    parser.add_argument("--report-only", action="store_true", help="пересобрать REPORT.md из results/*.json")
    parser.add_argument("--report-date",type=date.fromisoformat,help="дата протокола в часовом поясе участника, YYYY-MM-DD")
    args = parser.parse_args()
    if args.report_only:
        runs = {}
        for mode in ("llm", "rules"):
            path = HERE / "results" / f"{mode}.json"
            if path.exists():
                data = json.loads(path.read_text(encoding="utf-8"))
                runs[mode] = (data["cases"], data["summary"])
        print(f"отчёт: {write_report(runs,args.report_date)}")
        return
    cases = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))
    if args.only:
        cases = [c for c in cases if c["id"] in args.only.split(",")]
    runs = {}
    for mode in (["llm", "rules"] if args.mode == "both" else [args.mode]):
        runs[mode] = await run_mode(mode, cases)
        (HERE / "results").mkdir(exist_ok=True)
        (HERE / "results" / f"{mode}.json").write_text(json.dumps({"summary": runs[mode][1], "cases": runs[mode][0]},
                                                                  ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps(runs[mode][1], ensure_ascii=False, indent=1))
    print(f"отчёт: {write_report(runs,args.report_date)}")


if __name__ == "__main__":
    asyncio.run(main())
