"""Строгий JSON на границе модели и Redis: конечные числа, уникальные ключи."""
import json
import math


def _constant(value):
    raise ValueError("нестандартная числовая константа JSON")


def _float(value):
    number = float(value)
    if not math.isfinite(number):
        # Обычный json.loads превращает допустимую запись 1e309 в float infinity.
        raise ValueError("число JSON выходит за конечный диапазон")
    return number


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("повторяющийся ключ JSON")
        result[key] = value
    return result


def loads(raw):
    return json.loads(raw, parse_constant=_constant, parse_float=_float, object_pairs_hook=_object)
