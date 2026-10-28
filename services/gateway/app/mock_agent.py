"""Мок-агент: заготовленные ответы по контракту, чтобы интерфейс жил без сервиса agent.

Ответы — записанные ходы настоящего агента (services/agent/contracts/examples/turn_*.json), выбор по событию и стадии.
"""

import copy
import json
from pathlib import Path

EXAMPLES = Path(__file__).resolve().parent / "mocks"


def _load(name: str) -> dict:
    return json.loads((EXAMPLES / f"{name}.json").read_text(encoding="utf-8"))["response"]


def turn(request: dict) -> dict:
    event, stage = request["event"], request["state"]["stage"]
    action = (event.get("action") or {}).get("type")
    if event["kind"] == "start" or action == "reset":
        name = "turn_start"
    elif action == "select_bundle":
        name = "turn_select_bundle"
    elif action == "select_destination" or stage == "options":
        name = "turn_options"
    elif action == "answer_question" or stage == "destinations":
        name = "turn_destinations"
    else:
        name = "turn_clarify"
    reply = copy.deepcopy(_load(name))
    reply["llm_mode"] = "none"
    return reply
