"""Сверка чисел с фактами: прежнее поведение объяснений и ответов."""
import re
from itertools import chain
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
_AMOUNT = r'(?:[+\-−][\s\u00a0\u202f]*)?\d(?:[\d.,_\s\u00a0\u202f]*\d)?(?:[eE][+\-]?\d+)?'
_MULTIPLIER = r'тыс\.?|тысяч[аиу]?|млн\.?|миллион(?:а|ов)?|[kкmм]'
_MONEY = re.compile(r'(?<![\w.,+\-−])(' + _AMOUNT + r')\s*(' + _MULTIPLIER + r')?\s*(?:₽|руб(?:\.|лей|ля|ль)?\b|RUB\b)', re.I)
_MONEY_PREFIX = re.compile(r'(?<!\w)(?:₽\s*|(?:руб\.?|RUB)\s+)(' + _AMOUNT + r')\s*(' + _MULTIPLIER + r')?(?!\w)', re.I)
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
    amounts, totals = set(), []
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
                    totals.append(number)
    visit(facts)
    amounts.update(abs(first-second) for index,first in enumerate(totals) for second in totals[index+1:])
    return amounts


def _money_decimal(token):
    """Разбирает весь денежный токен, включая знак и RU/EN группировку тысяч."""
    unsigned = re.sub(r'^[+\-−]\s*','',token)
    if re.search(r'\s',unsigned) and not re.fullmatch(r'\d{1,3}(?:\s+\d{3})+(?:[.,]\d{1,2})?',unsigned):
        return None
    value = re.sub(r'\s', '', token).replace('−','-')
    if re.fullmatch(r'[+\-]?\d+(?:[.,]\d{1,2})?',value):
        return _decimal(value)
    if re.fullmatch(r'[+\-]?\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?',value):
        return _decimal(value.replace(',',''))
    if re.fullmatch(r'[+\-]?\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?',value):
        return _decimal(value.replace('.',''))
    return None


def _unsupported_money(text, facts):
    """Сохраняет границы токена до разбиения текста на предложения."""
    allowed = money_values(facts)
    unsupported = []
    for match in chain(_MONEY.finditer(text),_MONEY_PREFIX.finditer(text)):
        token = match.group(1)
        amount = _money_decimal(token)
        if amount is not None and match.re is _MONEY_PREFIX and text[:match.start()].rstrip().endswith(('-', '−')):
            amount = -amount
        if amount is not None and match.group(2):
            multiplier = match.group(2).casefold()
            amount *= 1000 if multiplier.startswith(('тыс','k','к')) else 1000000
        if amount is None or not any(abs(amount-number) <= 1 for number in allowed):
            unsupported.append((match.start(),match.end(),token if amount is None else amount))
    return unsupported


def unsupported_money(text, facts):
    """Неподтверждённые суммы (допуск 1 ₽); неоднозначный токен всегда отклоняется."""
    return [amount for _,_,amount in _unsupported_money(text,facts)]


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
    # «тыс. ₽» или перенос внутри цены нельзя проверять отдельными обрывками.
    bad = [(start,end) for start,end,_ in _unsupported_money(text,facts)]
    allowed = booking_urls(facts)
    bad += [match.span() for match in _URL.finditer(text) if match.group().rstrip('.,;:!?') not in allowed]
    parts, cursor = [],0
    for boundary in re.finditer(r'(?<=[.!?;])\s+|\n+',text):
        parts.append((cursor,boundary.start(),text[cursor:boundary.start()]))
        cursor = boundary.end()
    parts.append((cursor,len(text),text[cursor:]))
    kept = [part for start,end,part in parts if not any(first<end and last>start for first,last in bad)]
    return text.strip() if len(kept) == len(parts) else '\n'.join(kept).strip()
