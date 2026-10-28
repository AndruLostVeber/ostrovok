"""Сверка чисел с фактами: прежнее поведение объяснений и ответов."""
import re
from decimal import Decimal, InvalidOperation
from dataclasses import dataclass
SMALL_NUMBERS = 12

def _numbers(text: str) -> set[str]:
    text = re.sub(r"(?<=\d)[\s  ](?=\d{3}\b)", "", text)  # «128 522» → «128522»
    return {n.replace(",", ".") for n in re.findall(r"\d+(?:[.,]\d+)?", text)}


def _allowed(facts_text: str) -> set[str]:
    numbers = _numbers(facts_text)
    return numbers | {part for n in numbers for part in n.split(".")}  # «14.11» в фактах → «14 ноября» в тексте


def invented_numbers(text: str, allowed: set[str]) -> set[str]:
    return {n for n in _numbers(text) if n not in allowed and not (n.isdigit() and int(n) <= SMALL_NUMBERS)}


# Публичные функции ниже сохраняют прежнюю числовую проверку агента и добавляют
# проверку именно денежных утверждений: даты, рейсы и температуры — не цены.
_AMOUNT = r'\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?'
_MONEY = re.compile(r'(?<![\w\d])(' + _AMOUNT + r')\s*(?:₽|руб(?:\.|лей|ля|ль)?\b|RUB\b)', re.I)
_URL = re.compile(r'https?://[^\s<>"\]\)]+', re.I)


def _decimal(value):
    if isinstance(value, bool):
        return None
    try:
        number = Decimal(re.sub(r'[ \u00a0\u202f]', '', str(value)).replace(',', '.'))
        return number if number.is_finite() else None
    except InvalidOperation:
        return None


def money_values(facts):
    """Цены/бюджет и попарные разницы итогов пакетов, без арифметики над ID."""
    if isinstance(facts, FactIndex):
        return facts.amounts
    amounts, totals = set(), set()
    def visit(value, key=''):
        if isinstance(value, dict):
            for name, child in value.items():
                visit(child, name)
        elif isinstance(value, list):
            for child in value:
                visit(child, key)
        elif key.endswith('_rub'):
            number = _decimal(value)
            if number is not None:
                amounts.add(number)
                if key == 'total_rub':
                    totals.add(number)
    visit(facts)
    amounts.update(abs(first-second) for first in totals for second in totals)
    return amounts


def unsupported_money(text, facts):
    """Неподтверждённые суммы в рублях с допуском один рубль."""
    allowed = money_values(facts)
    return [amount for match in _MONEY.finditer(text)
            if (amount := _decimal(match.group(1))) is not None
            and not any(abs(amount-number) <= 1 for number in allowed)]


def booking_urls(facts):
    """Ссылки берутся из структурированных предложений, а не из текста модели."""
    if isinstance(facts, FactIndex):
        return facts.urls
    urls = set()
    def visit(value, key=''):
        if isinstance(value, dict):
            for name, child in value.items():
                visit(child, name)
        elif isinstance(value, list):
            for child in value:
                visit(child, key)
        elif isinstance(value, str) and key.endswith(('url', 'link', 'website')):
            urls.add(value)
    visit(facts)
    return urls


@dataclass(frozen=True)
class FactIndex:
    amounts: frozenset
    urls: frozenset


def index_facts(facts):
    return facts if isinstance(facts, FactIndex) else FactIndex(frozenset(money_values(facts)), frozenset(booking_urls(facts)))


def unsupported_urls(text, facts):
    allowed = booking_urls(facts)
    return [match.group().rstrip('.,;:!?') for match in _URL.finditer(text)
            if match.group().rstrip('.,;:!?') not in allowed]


def grounded_text(text, facts):
    """Удаляет целые неподтверждённые фразы, не меняя цену на другую."""
    parts = re.split(r'(?<=[.!?;])\s+|\n+', text)
    kept = [part for part in parts if not unsupported_money(part, facts)
            and not unsupported_urls(part, facts)]
    return text.strip() if len(kept) == len(parts) else '\n'.join(kept).strip()
