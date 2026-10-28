"""Разбор JSON модели с прежними локальными исправлениями."""
import ast
import json
import re

def _loads_lenient(chunk: str, second_key: str = "tradeoffs"):
    """Типичные огрехи модели: висячая запятая, одинарные кавычки и потерянный ключ второго списка —
    GigaChat пишет {"why": [...], [...]} вместо {"why": [...], "tradeoffs": [...]}. Остальное — честная ошибка."""
    try:
        return json.loads(chunk)
    except json.JSONDecodeError as exc:
        fixed = re.sub(r",\s*([}\]])", r"\1", chunk)
        fixed = re.sub(r"(\]\s*,\s*)(\[)", rf'\1"{second_key}": \2', fixed)
        try:
            return json.loads(fixed)
        except json.JSONDecodeError:
            pass
        try:
            py = re.sub(r"\btrue\b", "True", re.sub(r"\bfalse\b", "False", re.sub(r"\bnull\b", "None", fixed)))
            return ast.literal_eval(py)
        except (ValueError, SyntaxError):
            raise exc from None


def extract_json(text: str) -> dict:
    """JSON-объект из ответа модели: без markdown и болтовни вокруг. Схема вместо значений — ошибка."""
    text = re.sub(r"```(?:json)?", "", text).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("в ответе нет JSON-объекта")
    data = _loads_lenient(text[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("ожидался объект")
    if "properties" in data and "type" in data:  # GigaChat иногда возвращает схему вместо значения
        raise ValueError("вернул схему вместо значений")
    return data
