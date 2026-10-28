"""Схема TripState генерируется только из модели агента."""
import json
from pathlib import Path
from agent.schemas import TripState

ROOT = Path(__file__).resolve().parents[1]
schema = TripState.model_json_schema()
schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
(ROOT / "api/schemas/trip_state.schema.json").write_text(json.dumps(schema, ensure_ascii=False, indent=2) + "\n")


def ts_type(node):
    if "$ref" in node:
        return node["$ref"].rsplit("/", 1)[-1]
    if "anyOf" in node:
        return " | ".join(ts_type(n) for n in node["anyOf"])
    if "enum" in node:
        return " | ".join(json.dumps(v) for v in node["enum"])
    kind = node.get("type")
    if kind == "array":
        return "(" + ts_type(node["items"]) + ")[]"
    if kind == "object":
        if "properties" in node:
            return "{ " + "; ".join(k + ": " + ts_type(v) for k, v in node["properties"].items()) + " }"
        return "Record<string, " + (ts_type(node["additionalProperties"]) if isinstance(node.get("additionalProperties"), dict) else "any") + ">"
    return {"string": "string", "integer": "number", "number": "number", "boolean": "boolean", "null": "null"}.get(kind, "any")

source = "// Создано make schemas из JSON Schema; тип сериализованного состояния.\n"
for name, definition in {**schema.get("$defs", {}), "TripState": schema}.items():
    source += "export type " + name + " = " + ts_type(definition) + ";\n"
(ROOT / "frontend/src/generated").mkdir(exist_ok=True)
(ROOT / "frontend/src/generated/trip-state.ts").write_text(source)
