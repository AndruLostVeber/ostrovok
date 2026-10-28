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


def validate_patch(patch):
    schema = validator().schema
    brief = schema['$defs']['TripBrief']
    if not isinstance(patch,dict) or set(patch)-set(brief['properties']):
        raise ValueError('неизвестное поле брифа')
    partial = {**brief,'required':[],'additionalProperties':False,'$defs':schema['$defs']}
    Draft202012Validator(partial).validate(patch)
    if 'weights' in patch and set(patch['weights'])-set(schema['$defs']['Weights']['properties']):
        raise ValueError('неизвестный вес')

    if 'sources' in patch and set(patch['sources'])-set(brief['properties']):
        raise ValueError('неизвестный источник поля')
