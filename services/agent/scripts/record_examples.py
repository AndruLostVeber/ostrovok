"""Прогоняет демо-сценарий через агента и сохраняет пары запрос/ответ как примеры контракта.

Примеры нужны трём сторонам: это формат входа/выхода агента (services/agent/contracts/examples), заготовки
мок-агента бэкенда (services/gateway/app/mocks) и регрессия — после правок агента их можно перезаписать и сравнить.

Запуск: make examples при поднятом compose; из dev-хоста --agent localhost:15051.
"""

import argparse
import json
import shutil
import asyncio
import grpc
from common.grpc import SCHEMA_VERSION
from common.generated import agent_pb2 as pb, agent_pb2_grpc as rpc
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "services" / "agent" / "contracts" / "examples"
MOCKS = ROOT / "services" / "gateway" / "app" / "mocks"
EMPTY_STATE = {"stage": "brief",
               "brief": {"adults": 2, "children_ages": [], "pets": False, "trip_type": "any",
                         "assumptions": [], "missing": ["origin_city", "month", "nights"]},
               "destinations": [], "bundles": [], "selected_bundle_id": None, "pending_questions": [],
               "order_id": None}


def post(target: str, body: dict) -> dict:
    with grpc.insecure_channel(target) as connection:
        client = rpc.AgentStub(connection)
        if "bundle" in body:
            result = client.Validate(pb.ValidateRequest(state_json=json.dumps({"brief": body["brief"],
                "bundles": [body["bundle"]]}), schema_version=SCHEMA_VERSION), timeout=25)
            return {"ok": result.ok, "checks": json.loads(result.checks_json)}
        events = client.TurnStream(pb.TurnRequest(session_id=body["session_id"],
            user_id="u_example", state_version=body["state"].get("version", 0),
            state_json=json.dumps(body["state"]), event_json=json.dumps(body["event"]),
            context_json=json.dumps({"history": body["history"]}), schema_version=SCHEMA_VERSION), timeout=25)
        for event in events:
            if event.HasField("final"):
                final = event.final
                return {"state": json.loads(final.state_json), "messages": json.loads(final.messages_json),
                        "trace": json.loads(final.trace_json), "llm_mode": final.llm_mode}
    raise RuntimeError("агент не вернул итог")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent", default="localhost:50051")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    MOCKS.mkdir(parents=True, exist_ok=True)

    state, history = EMPTY_STATE, []

    def step(name: str, event: dict) -> dict:
        nonlocal state
        request = {"session_id": "s_example", "event": event, "state": state, "history": history[-10:]}
        response = post(args.agent, request)
        (OUT / f"{name}.json").write_text(json.dumps({"request": request, "response": response},
                                                     ensure_ascii=False, indent=1), encoding="utf-8")
        if event.get("text"):
            history.append({"role": "user", "text": event["text"]})
        history.extend({"role": "agent", "text": m["text"]} for m in response["messages"])
        state = response["state"]
        print(f"{name}: stage={state['stage']}, сообщений={len(response['messages'])}, шагов={len(response['trace'])}")
        return response

    step("turn_start", {"kind": "start"})
    step("turn_clarify", {"kind": "message", "text": "Хочу к тёплому морю в ноябре, недорого, двое взрослых с ребёнком 5 лет"})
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
                                                   "response": post(args.agent, validate)},
                                                  ensure_ascii=False, indent=1), encoding="utf-8")
    for path in OUT.glob("turn_*.json"):
        shutil.copy(path, MOCKS / path.name)
    print(f"примеры: {OUT}\nзаготовки мок-агента: {MOCKS}")


if __name__ == "__main__":
    main()
