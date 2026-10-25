"""Прогоняет демо-сценарий через агента и сохраняет пары запрос/ответ как примеры контракта.

Примеры нужны трём сторонам: это формат входа/выхода агента (ml/contracts/examples), заготовки
мок-агента бэкенда (backend/app/mocks) и регрессия — после правок агента их можно перезаписать и сравнить.

Запуск: make dev, затем python ml/scripts/record_examples.py [--agent http://localhost:18001]
"""

import argparse
import json
import shutil
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "ml" / "contracts" / "examples"
MOCKS = ROOT / "backend" / "app" / "mocks"
EMPTY_STATE = {"stage": "brief",
               "brief": {"adults": 2, "children_ages": [], "pets": False, "trip_type": "any",
                         "assumptions": [], "missing": ["origin_city", "month", "nights"]},
               "destinations": [], "bundles": [], "selected_bundle_id": None, "pending_questions": [],
               "order_id": None}


def post(url: str, body: dict) -> dict:
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.load(resp)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent", default="http://localhost:18001")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    MOCKS.mkdir(parents=True, exist_ok=True)

    state, history = EMPTY_STATE, []

    def step(name: str, event: dict) -> dict:
        nonlocal state
        request = {"session_id": "s_example", "event": event, "state": state, "history": history[-10:]}
        response = post(f"{args.agent}/agent/turn", request)
        (OUT / f"{name}.json").write_text(json.dumps({"request": request, "response": response},
                                                     ensure_ascii=False, indent=1), encoding="utf-8")
        if event.get("text"):
            history.append({"role": "user", "text": event["text"]})
        history.extend({"role": "agent", "text": m["text"]} for m in response["messages"])
        state = response["state"]
        print(f"{name}: stage={state['stage']}, сообщений={len(response['messages'])}, шагов={len(response['trace'])}")
        return response

    step("turn_start", {"kind": "start"})
    step("turn_clarify", {"kind": "message", "text": "Хочу к тёплому морю в ноябре, недорого, с ребёнком 5 лет"})
    step("turn_answer_origin", {"kind": "action", "action": {"type": "answer_question", "question_id": "q_origin",
                                                             "option_ids": ["MOW"]}})
    resp = step("turn_destinations", {"kind": "action", "action": {"type": "answer_question",
                                                                   "question_id": "q_nights", "option_ids": ["7"]}})
    first = state["destinations"][0]["destination_id"]
    step("turn_options", {"kind": "action", "action": {"type": "select_destination", "destination_id": first}})
    step("turn_replan", {"kind": "message", "text": "А если на два дня позже?"})
    balanced = next(b["bundle_id"] for b in state["bundles"] if b["label"] == "balanced")
    step("turn_select_bundle", {"kind": "action", "action": {"type": "select_bundle", "bundle_id": balanced}})

    bundle = next(b for b in state["bundles"] if b["bundle_id"] == balanced)
    validate = {"bundle": bundle, "brief": state["brief"]}
    (OUT / "validate.json").write_text(json.dumps({"request": validate,
                                                   "response": post(f"{args.agent}/agent/validate", validate)},
                                                  ensure_ascii=False, indent=1), encoding="utf-8")
    for path in OUT.glob("turn_*.json"):
        shutil.copy(path, MOCKS / path.name)
    print(f"примеры: {OUT}\nзаготовки мок-агента: {MOCKS}")


if __name__ == "__main__":
    main()
