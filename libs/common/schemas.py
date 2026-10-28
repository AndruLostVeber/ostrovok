"""Проверка единственной схемы состояния, без импорта сервиса агента."""
import json
from functools import lru_cache
from pathlib import Path
from jsonschema import Draft202012Validator


@lru_cache
def validator():
    path = Path(__file__).resolve().parents[2] / "api" / "schemas" / "trip_state.schema.json"
    return Draft202012Validator(json.loads(path.read_text()))


def validate_state(state):
    validator().validate(state)
