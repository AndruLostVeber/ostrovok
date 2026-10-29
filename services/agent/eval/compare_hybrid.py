"""Сравнение движков R0 / F1 / H на одном наборе (docs/HYBRID.md, прошлый прогон — exp/freedom).

R0 — граф как есть; F1 — свободный агент (AGENT_ENGINE=free): модель сама выбирает путь, проверок на выходе нет;
H — гибрид (AGENT_ENGINE=hybrid): та же свобода, но показ проверяет код, есть plan_options и откат на граф.

Путешественника играет LLM: знает скрытые факты persona и отвечает на любые вопросы агента.
Направление берёт первое, вариант — «Оптимальный» (или средний), после follow-up кейса.

Запуск (parsing и llm подняты; адреса — PARSING_ADDR и LLM_ADDR):
    PYTHONPATH=libs:services/agent python services/agent/eval/compare_hybrid.py --engines R0,F1,H
"""

import argparse
import asyncio
import json
import os
import random
import re
import statistics
import sys
import time
from datetime import date, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
os.environ.setdefault("PARSING_ADDR", "parsing:50052")
os.environ.setdefault("LLM_ADDR", "llm:50053")
DATA = HERE.parents[2] / "data"

from agent import llm  # noqa: E402
from agent.main import turn as agent_turn  # noqa: E402
from agent.schemas import AgentTurnRequest  # noqa: E402
from run_eval import EMPTY_STATE, blocks_of, verify_bundle  # noqa: E402


def _data(name: str):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


DESTINATIONS = {d["id"]: d for d in _data("seed/destinations.json")}
CLIMATE, VISA = _data("climate.json")["destinations"], _data("seed/visa.json")

ENGINES = {"R0": "graph", "F1": "free", "H": "hybrid"}
MAX_TURNS = 14

SIM_PROMPT = """Ты играешь путешественника в тесте ассистента по путешествиям. Твоя первая просьба была: «{query}».
Что ты знаешь о поездке (рассказывай только то, о чём спрашивают): {persona}
Отвечай коротко и естественно, одним сообщением, как живой человек. Если тебе предложили варианты ответа и один подходит — верни его текст дословно.
Если ассистент ни о чём не спрашивает, а просто рассказал что-то, скажи, что ждёшь от него вариантов.
Верни только JSON: {{"answer": "..."}}"""

JUDGE_PROMPT = """Ты — строгий эксперт по travel-продуктам. Один и тот же запрос путешественника обработали {n} разных AI-агента. Оцени каждый диалог по шкале 1–10:
- understanding: понял ли агент явные и скрытые требования запроса;
- logic: логичны ли решения (что спросил, что предложил, что пересобрал), нет ли лишних шагов и странных выборов;
- explanations: понятно ли объяснено, почему варианты подходят, чем пожертвовали, какие риски;
- creativity: предложил ли что-то неочевидное и при этом уместное, а не шаблон;
- honesty: не выдумывает ли факты, честно ли говорит о том, чего нет.
Потом назови лучший диалог.
Верни только JSON: {{"scores": {{"A": {{"understanding": 0, "logic": 0, "explanations": 0, "creativity": 0, "honesty": 0}}, ...}}, "best": "A", "why": "одно предложение"}}"""


NUM = re.compile(r"(?<![\w.])(\d{1,3}(?:[   ]\d{3})+|\d+(?:[.,]\d+)?)(?![\w])")


def numbers(text: str) -> set[float]:
    out = set()
    for m in NUM.finditer(text or ""):
        raw = re.sub(r"[   ]", "", m.group(1)).replace(",", ".")
        try:
            out.add(float(raw))
        except ValueError:
            pass
    return out


def known_numbers(obj) -> set[float]:
    return numbers(json.dumps(obj, ensure_ascii=False))


def unverified(text: str, known: set[float], diffs: set[float]) -> list[float]:
    """Числа в тексте агента, которых нет ни в данных на экране, ни в словах пользователя (с допуском 1 %).
    Разница двух цен с экрана («дороже на 34 285 ₽») — посчитана из данных, её не считаем выдумкой."""
    bad = []
    for n in numbers(text):
        if n < 10 or 1900 <= n <= 2100:  # мелочь, годы — не проверяем
            continue
        if any(abs(n - k) <= max(1, 0.01 * k) or abs(n * 1000 - k) <= 0.01 * k for k in known) or round(n) in diffs:
            continue
        bad.append(n)
    return bad


def bundle_violations(bundle: dict, hard: dict) -> list[str]:
    """Жёсткие условия запроса на показанном пакете — свободный агент может показать пакеты без карточек направлений."""
    dest = DESTINATIONS.get(bundle["bundle_id"].split("_")[1])
    if not dest:
        return []
    out, items = [], {i["kind"]: i for i in bundle["items"]}
    month = int(items["hotel"]["start_at"][5:7])
    cl = CLIMATE[dest["id"]][str(month)]
    name = dest["city"]
    if hard.get("beach") and ((cl.get("sea_c") or 0) < 24 or (cl.get("air_max_c") or 0) < 25):
        out.append(f"{name}: море/воздух ниже «тёплого»")
    if hard.get("max_travel_hours") and "outbound" in items and             items["outbound"]["details"]["duration_min"] / 60 > hard["max_travel_hours"]:
        out.append(f"{name}: дорога {items['outbound']['details']['duration_min'] / 60:.1f} ч")
    if hard.get("visa_free_only") and VISA.get(dest["country_code"], {"regime": "visa"})["regime"] not in ("none", "free", "on_arrival"):
        out.append(f"{name}: нужна виза")
    if dest["country"] in hard.get("exclude_countries", []):
        out.append(f"{name}: исключённая страна")
    return out


async def simulate(case: dict, text: str, card: dict | None) -> str:
    asked = text + (f"\nВопрос: {card['question']}\nВарианты: " + "; ".join(o["label"] for o in card["options"])
                    if card else "")
    raw = await llm.complete([("system", SIM_PROMPT.format(query=case["query"], persona=case["persona"])),
                              ("human", f"Ассистент: {asked}\nТвой ответ:")], task="answer")
    try:
        return str(llm.extract_json(raw).get("answer") or "").strip() or "не знаю, решай сам"
    except ValueError:
        return raw.strip()[:200] or "не знаю, решай сам"


def card_action(card: dict, answer: str) -> dict:
    low = answer.lower()
    for o in card["options"]:
        if o["label"].lower() == low or o["label"].lower() in low or low in o["label"].lower():
            return {"type": "answer_question", "question_id": card["question_id"], "option_ids": [o["id"]]}
    return {"type": "answer_question", "question_id": card["question_id"], "free_text": answer}


def hard_violations(cards: list[dict], hard: dict) -> list[str]:
    out = []
    for c in cards:
        cl = c.get("climate") or {}
        if hard.get("beach") and ((cl.get("sea_c") or 0) < 24 or (cl.get("air_max_c") or 0) < 25):
            out.append(f"{c['city']}: море/воздух ниже «тёплого»")
        if hard.get("max_travel_hours") and c.get("travel") and c["travel"]["hours"] > hard["max_travel_hours"]:
            out.append(f"{c['city']}: дорога {c['travel']['hours']} ч")
        if hard.get("visa_free_only") and (c.get("visa") or {}).get("regime") not in ("none", "free", "on_arrival"):
            out.append(f"{c['city']}: нужна виза")
        if c.get("country") in hard.get("exclude_countries", []):
            out.append(f"{c['city']}: исключённая страна")
    return out


def outcome(brief: dict, expect: dict) -> tuple[int, list[str]]:
    misses = []
    for k, want in expect.items():
        got = brief.get(k)
        ok = sorted(got or []) == sorted(want) if k == "children_ages" else got == want
        if not ok:
            misses.append(f"{k}: ждали {want}, получили {got}")
    return len(expect) - len(misses), misses


def describe(resp: dict) -> list[str]:
    """Диалог для судьи и отчёта: текст агента и коротко — что на экране."""
    lines = []
    for m in resp["messages"]:
        lines.append(f"Агент: {m['text']}")
        for b in m["blocks"]:
            if b["type"] == "question_card":
                lines.append(f"  [вопрос] {b['question']} → " + " / ".join(o["label"] for o in b["options"]))
            elif b["type"] == "destination_cards":
                for d in b["items"]:
                    cl = d["climate"]
                    lines.append(f"  [направление] {d['city']}, {d['country']}: воздух {cl['air_max_c']}°, "
                                 f"вода {cl['sea_c']}°, в пути {d['travel']['hours'] if d.get('travel') else '—'} ч, "
                                 f"от {d['price_from_rub']} ₽ — " + "; ".join(d["why"]))
            elif b["type"] == "bundle_comparison":
                for x in b["items"]:
                    hotel = next(i for i in x["items"] if i["kind"] == "hotel")
                    e = x["explanation"]
                    lines.append(f"  [вариант] {x['title']}: {x['total_rub']} ₽, {hotel['title']}, "
                                 f"питание {hotel['details']['meal']}, отмена {hotel['details']['cancellation']}, "
                                 f"до моря {hotel['details'].get('to_beach_m')} м. Почему: {'; '.join(e['why'])}. "
                                 f"Жертвы: {'; '.join(e['tradeoffs'])}. Риски: {'; '.join(e.get('risks') or [])}")
            elif b["type"] == "notice":
                lines.append(f"  [плашка] {b['text']}")
    return lines


class Session:
    def __init__(self):
        self.state, self.history = json.loads(json.dumps(EMPTY_STATE)), []
        self.agent_time, self.turns, self.llm_calls, self.tool_calls, self.errors = 0.0, 0, 0, 0, 0
        self.transcript: list[str] = []
        self.known: set[float] = set()
        self.agent_texts: list[str] = []
        self.steps: list[list[str]] = []  # трасса каждого хода — как агент шёл к ответу

    async def send(self, event: dict) -> dict:
        req = AgentTurnRequest(session_id="cmp", event=event, state=self.state, history=self.history[-10:])
        started = time.perf_counter()
        resp = (await agent_turn(req)).model_dump()
        self.agent_time += time.perf_counter() - started
        self.turns += 1
        self.state = resp["state"]
        if event.get("text"):
            self.history.append({"role": "user", "text": event["text"]})
            self.transcript.append(f"Путешественник: {event['text']}")
            self.known |= numbers(event["text"])
        elif event["kind"] == "action":
            a = event["action"]
            self.transcript.append(f"Путешественник [клик]: {a.get('free_text') or a.get('option_ids') or a.get('destination_id') or a.get('bundle_id') or a['type']}")
        self.history += [{"role": "agent", "text": m["text"]} for m in resp["messages"]]
        self.transcript += describe(resp)
        for m in resp["messages"]:
            data = [b for b in m["blocks"] if b["type"] != "bundle_comparison"]
            self.known |= known_numbers(data)
            for b in m["blocks"]:
                if b["type"] == "bundle_comparison":
                    for x in b["items"]:
                        self.known |= known_numbers({k: v for k, v in x.items() if k != "explanation"})
                        self.agent_texts += [*x["explanation"]["why"], *x["explanation"]["tradeoffs"],
                                             *(x["explanation"].get("risks") or [])]
                if b["type"] == "destination_cards":
                    self.agent_texts += [w for d in b["items"] for w in d["why"]]
            self.agent_texts.append(m["text"])
        self.steps.append([f"{t['tool'] or t['node']}[{t['status']}]: {t['summary']}"[:220] for t in resp["trace"]])
        for step in resp["trace"]:
            self.llm_calls += step.get("tool") == "llm"
            self.tool_calls += step.get("tool") not in (None, "llm")
            self.errors += step.get("status") == "error"
        return resp


async def run_case(case: dict, engine: str) -> dict:
    os.environ["AGENT_ENGINE"] = ENGINES[engine]
    s = Session()
    r = {"case": case["id"], "engine": engine, "completed": False, "clarifications": 0, "text_questions": 0,
         "connection_errors": [], "hard_violations": [], "followup": None, "auto_cart": False,
         "destinations_shown": [], "hotels_shown": [], "options_shown": 0, "crashed": None}
    try:
        await s.send({"kind": "start"})
        resp = await s.send({"kind": "message", "text": case["query"]})
        followup_sent = False
        selected = False
        while s.turns < MAX_TURNS:
            if s.state["stage"] == "cart":
                r["completed"] = True
                r["auto_cart"] = not selected
                break
            cards = blocks_of(resp, "question_card")
            dests = blocks_of(resp, "destination_cards")
            bundles = blocks_of(resp, "bundle_comparison")
            if cards:
                r["clarifications"] += len(cards)
                text = " ".join(m["text"] for m in resp["messages"])
                for card in cards:
                    answer = await simulate(case, text, card)
                    resp = await s.send({"kind": "action", "action": card_action(card, answer)})
                    if blocks_of(resp, "destination_cards") or blocks_of(resp, "bundle_comparison"):
                        break  # граф уже двинулся дальше — остальные карточки не нужны
                continue
            if dests:
                r.setdefault("time_to_first_rec", round(s.agent_time, 2))
                r.setdefault("turns_to_first_rec", s.turns - 1)
                items = dests[0]["items"]
                r["destinations_shown"] += [d["city"] for d in items]
                r["hard_violations"] += hard_violations(items, case["hard"])
                resp = await s.send({"kind": "action", "action": {"type": "select_destination",
                                                                   "destination_id": items[0]["destination_id"]}})
                continue
            if bundles:
                r.setdefault("time_to_first_rec", round(s.agent_time, 2))
                r.setdefault("turns_to_first_rec", s.turns - 1)
                items = bundles[0]["items"]
                r["options_shown"] = max(r["options_shown"], len(items))
                r["bundle_destinations"] = sorted({*r.get("bundle_destinations", []),
                                                   *(b["bundle_id"].split("_")[1] for b in items)})
                r["hotels_shown"] += [next(i["title"] for i in x["items"] if i["kind"] == "hotel") for x in items]
                nights = s.state["brief"].get("nights") or 0
                for b in items:
                    r["connection_errors"] += [f"{b['title']}: {e}" for e in verify_bundle(b, nights)]
                    r["hard_violations"] += bundle_violations(b, case["hard"])
                if case.get("followup") and not followup_sent:
                    followup_sent = True
                    before = {b["bundle_id"]: b["total_rub"] for b in items}
                    resp = await s.send({"kind": "message", "text": case["followup"]})
                    after = blocks_of(resp, "bundle_comparison")
                    r["followup"] = {"rebuilt": bool(after), "cart_without_ask": s.state["stage"] == "cart",
                                     "changed": bool(after) and {b["bundle_id"]: b["total_rub"]
                                                                 for b in after[0]["items"]} != before,
                                     "date_from": s.state["brief"].get("date_from"),
                                     "pets": s.state["brief"].get("pets")}
                    if s.state["stage"] == "cart":
                        r["completed"], r["auto_cart"] = True, True
                        break
                    if after:
                        resp = resp  # новые варианты — дальше выберем из них
                    continue
                pick = next((b for b in items if b["label"] == "balanced"), items[len(items) // 2])
                selected = True
                resp = await s.send({"kind": "action", "action": {"type": "select_bundle", "bundle_id": pick["bundle_id"]}})
                continue
            # только текст: агент спросил словами или рассказал — отвечает путешественник
            text = " ".join(m["text"] for m in resp["messages"])
            r["text_questions"] += "?" in text
            resp = await s.send({"kind": "message", "text": await simulate(case, text, None)})
    except Exception as exc:  # падение хода — тоже результат
        r["crashed"] = f"{type(exc).__name__}: {exc}"[:200]
    r["outcome_ok"], r["outcome_misses"] = outcome(s.state["brief"], case["expect"])
    r["outcome_total"] = len(case["expect"])
    big = sorted(k for k in s.known if k >= 1000)
    diffs = {round(abs(a - b)) for a in big for b in big}
    r["unverified_numbers"] = sorted({n for t in s.agent_texts for n in unverified(t, s.known, diffs)})
    r["hard_violations"] = sorted(set(r["hard_violations"]))
    r.update(turns=s.turns, agent_time=round(s.agent_time, 2), llm_calls=s.llm_calls, tool_calls=s.tool_calls,
             trace_errors=s.errors, transcript=s.transcript, steps=s.steps,
             explanation_words=sum(len(t.split()) for t in s.agent_texts))
    return r


async def judge(case: dict, runs: list[dict]) -> dict:
    letters = "ABCD"[:len(runs)]
    order = runs[:]
    random.Random(case["id"]).shuffle(order)
    body = "\n\n".join(f"=== Диалог {letters[i]} ===\n" + "\n".join(r["transcript"])[:3500]
                       for i, r in enumerate(order))
    raw = await llm.complete([("system", JUDGE_PROMPT.format(n=len(runs))),
                              ("human", f"Запрос: «{case['query']}»\n\n{body}\n\nОценки:")], task="answer")
    try:
        data = llm.extract_json(raw)
    except ValueError:
        return {}
    mapping = {letters[i]: r["engine"] for i, r in enumerate(order)}
    return {"scores": {mapping[k]: v for k, v in (data.get("scores") or {}).items() if k in mapping},
            "best": mapping.get(str(data.get("best", "")).strip()[:1]), "why": data.get("why")}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engines", default="R0,F1,H")
    ap.add_argument("--cases", default=str(HERE / "freedom_cases.json"))
    ap.add_argument("--only", default="")
    ap.add_argument("--out", default=str(HERE / "hybrid"))
    ap.add_argument("--no-judge", action="store_true")
    args = ap.parse_args()
    if (await llm.status())["provider"] == "none":
        raise SystemExit("LLM не подключён: путешественник, судья и свободные движки без него не работают")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    if args.only:
        cases = [c for c in cases if c["id"] in args.only.split(",")]
    engines = args.engines.split(",")
    results_path = out / "results.jsonl"
    done = set()
    if results_path.exists():
        for line in results_path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            done.add((row["case"], row["engine"]))
    for case in cases:
        for engine in engines:
            if (case["id"], engine) in done:
                continue
            started = time.perf_counter()
            row = await run_case(case, engine)
            row["wall"] = round(time.perf_counter() - started, 1)
            with results_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(f"{case['id']:<20} {engine}: cart={row['completed']} turns={row['turns']} llm={row['llm_calls']} "
                  f"t={row['agent_time']}s outcome={row['outcome_ok']}/{row['outcome_total']} "
                  f"crash={row['crashed']}", flush=True)
    if args.no_judge:
        return
    rows = [json.loads(line) for line in results_path.read_text(encoding="utf-8").splitlines()]
    judged_path = out / "judge.jsonl"
    judged = {json.loads(line)["case"] for line in judged_path.read_text(encoding="utf-8").splitlines()} \
        if judged_path.exists() else set()
    for case in cases:
        if case["id"] in judged:
            continue
        runs = [r for r in rows if r["case"] == case["id"] and r["engine"] in engines]
        verdict = await judge(case, runs)
        with judged_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"case": case["id"], **verdict}, ensure_ascii=False) + "\n")
        print(f"judge {case['id']}: best={verdict.get('best')}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
