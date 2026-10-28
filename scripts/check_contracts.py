"""Проверяет записанные примеры ходов агента по схемам из api/agent.yaml и api/openapi.yaml.

Запуск: pip install pyyaml jsonschema && python scripts/check_contracts.py
"""

import json
import sys
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.jsonschema import DRAFT202012

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "services" / "agent" / "contracts" / "examples"


def main() -> int:
    docs = {name: yaml.safe_load((ROOT / "api" / name).read_text(encoding="utf-8"))
            for name in ("openapi.yaml", "agent.yaml")}
    docs["schemas/trip_state.schema.json"] = json.loads((ROOT / "api/schemas/trip_state.schema.json").read_text())
    registry = Registry().with_resources((name, DRAFT202012.create_resource(doc)) for name, doc in docs.items())

    def validator(doc: str, schema: str) -> Draft202012Validator:
        return Draft202012Validator({"$ref": f"{doc}#/components/schemas/{schema}"}, registry=registry)

    turn_req, turn_resp = validator("agent.yaml", "AgentTurnRequest"), validator("agent.yaml", "AgentTurnResponse")
    val_req, val_resp = validator("agent.yaml", "ValidateRequest"), validator("agent.yaml", "ValidateResponse")

    files = sorted(EXAMPLES.glob("*.json"))
    if not files:
        print("нет примеров — запустите services/agent/scripts/record_examples.py")
        return 1
    failed = 0
    for path in files:
        pair = json.loads(path.read_text(encoding="utf-8"))
        req_v, resp_v = (val_req, val_resp) if path.stem == "validate" else (turn_req, turn_resp)
        errors = [*req_v.iter_errors(pair["request"]), *resp_v.iter_errors(pair["response"])]
        for err in errors[:5]:
            print(f"✗ {path.name}: {'/'.join(map(str, err.absolute_path))}: {err.message[:200]}")
        failed += bool(errors)
        if not errors:
            print(f"✓ {path.name}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
