"""Сверка чисел с фактами: прежнее поведение объяснений и ответов."""
import re
SMALL_NUMBERS = 12

def _numbers(text: str) -> set[str]:
    text = re.sub(r"(?<=\d)[\s  ](?=\d{3}\b)", "", text)  # «128 522» → «128522»
    return {n.replace(",", ".") for n in re.findall(r"\d+(?:[.,]\d+)?", text)}


def _allowed(facts_text: str) -> set[str]:
    numbers = _numbers(facts_text)
    return numbers | {part for n in numbers for part in n.split(".")}  # «14.11» в фактах → «14 ноября» в тексте


def invented_numbers(text: str, allowed: set[str]) -> set[str]:
    return {n for n in _numbers(text) if n not in allowed and not (n.isdigit() and int(n) <= SMALL_NUMBERS)}
