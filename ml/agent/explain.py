"""Объяснения пакетов через LLM: один вызов на три пакета.

Модель пишет только «почему» и «чем пожертвовали» и сводку. Риски считает код (состыковки, бюджет) —
их нельзя смягчать или выдумывать. Защита от галлюцинаций: каждое число в тексте модели должно быть
в фактах; пакет, где это не так, получает шаблонное объяснение.
"""

import json
import logging
import re
import time
from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from agent import llm

log = logging.getLogger("agent.explain")
LABELS = ("cheapest", "balanced", "comfort")
MAX_LINE = 140
SMALL_NUMBERS = 12  # «двое детей», «3 звезды», «2 пункта» — такие числа можно не искать в фактах

PROMPT = """Ты — консультант по путешествиям. По фактам о трёх вариантах поездки объясни путешественникам, почему каждый вариант им подходит и чем в нём пришлось пожертвовать.

Правила:
- Опирайся ТОЛЬКО на факты. Не придумывай удобства, расстояния, цены, время и названия.
- Не пиши чисел, которых нет в фактах. Разницу между вариантами не высчитывай.
- why — 2–3 коротких пункта (до 90 знаков): чем вариант хорош именно для этих путешественников — с учётом детей, бюджета и того, что им важнее.
- tradeoffs — 0–3 коротких пункта: чего не хватает этому варианту (неудобное время, тариф, отель, питание, цена). Нет жертв — пустой список.
- Цифры в пунктах варианта бери только из фактов этого же варианта.
- summary — одно-два предложения: какой вариант советуешь именно им и почему.
- Пиши по-русски, просто и спокойно, без рекламы и восклицательных знаков.
- Верни ТОЛЬКО JSON-объект без markdown.

Форма ответа:
{"summary": "...", "cheapest": {"why": ["...", "..."], "tradeoffs": ["..."]}, "balanced": {"why": [...], "tradeoffs": [...]}, "comfort": {"why": [...], "tradeoffs": []}}"""


class Expl(BaseModel):
    model_config = ConfigDict(extra="ignore")
    why: list[str]
    tradeoffs: list[str] = []

    @field_validator("why", "tradeoffs")
    @classmethod
    def clean(cls, lines: list[str]) -> list[str]:
        return [_polish(ln)[:MAX_LINE] for ln in lines if isinstance(ln, str) and ln.strip()][:4]


def _polish(line: str) -> str:
    """Оформление как на витрине: «127684 руб» → «127 684 ₽», «2*» → «2★»."""
    line = re.sub(r"(\d{4,})\s*(?:руб(?:лей|\.)?|₽)",
                  lambda m: f"{int(m.group(1)):,} ₽".replace(",", " "), line.strip())
    return re.sub(r"(\d)\s?\*", r"\1★", line).rstrip(" .")


class Answer(BaseModel):
    model_config = ConfigDict(extra="ignore")
    summary: str | None = None
    cheapest: Expl | None = None
    balanced: Expl | None = None
    comfort: Expl | None = None


@dataclass
class Result:
    explanations: dict[str, dict] = field(default_factory=dict)
    summary: str | None = None
    trace: dict = field(default_factory=dict)


def _numbers(text: str) -> set[str]:
    text = re.sub(r"(?<=\d)[\s  ](?=\d{3}\b)", "", text)  # «128 522» → «128522»
    return {n.replace(",", ".") for n in re.findall(r"\d+(?:[.,]\d+)?", text)}


def _allowed(facts_text: str) -> set[str]:
    numbers = _numbers(facts_text)
    return numbers | {part for n in numbers for part in n.split(".")}  # «14.11» в фактах → «14 ноября» в тексте


def invented_numbers(text: str, allowed: set[str]) -> set[str]:
    return {n for n in _numbers(text) if n not in allowed and not (n.isdigit() and int(n) <= SMALL_NUMBERS)}


async def explain(trip: dict, facts: dict[str, dict], templates: dict[str, dict]) -> Result:
    """facts и templates — по меткам cheapest/balanced/comfort. Возвращает объяснения с рисками из шаблонов."""
    started = time.perf_counter()
    res = Result(explanations={k: dict(v) for k, v in templates.items()})
    used, note = [], ""
    if llm.mode() == "none":
        note = "шаблоны (LLM не подключён)"
    else:
        facts_text = json.dumps({"путешественники": trip, "варианты": facts}, ensure_ascii=False)
        trip_numbers = _allowed(json.dumps(trip, ensure_ascii=False))
        allowed = _allowed(facts_text)  # для сводки — числа любого варианта
        own = {k: trip_numbers | _allowed(json.dumps(v, ensure_ascii=False)) for k, v in facts.items()}
        messages = [("system", PROMPT), ("human", facts_text)]
        try:
            raw = await llm.complete(messages)
            try:
                answer = Answer.model_validate(llm.extract_json(raw))
            except (ValueError, ValidationError) as exc:
                log.info("переспрашиваю LLM: %s | ответ: %s", exc, raw[:600])
                messages += [("ai", raw), ("human", f"Ответ не подошёл: {str(exc)[:200]}. Верни только JSON-объект.")]
                raw = await llm.complete(messages)
                try:
                    answer = Answer.model_validate(llm.extract_json(raw))
                except (ValueError, ValidationError):
                    log.warning("LLM дважды вернул негодный JSON: %s", raw[:600])
                    raise
            for label in LABELS:
                expl: Expl | None = getattr(answer, label)
                if expl is None or not expl.why or label not in res.explanations:
                    continue
                # число должно быть из фактов именно этого варианта: «50 м до пляжа» у соседа — не наше
                bad = invented_numbers(" ".join(expl.why + expl.tradeoffs), own.get(label, set()))
                if bad:
                    log.info("%s: числа не из фактов %s — оставляю шаблон", label, bad)
                    continue
                res.explanations[label].update(why=expl.why, tradeoffs=expl.tradeoffs)
                used.append(label)
            if answer.summary and not invented_numbers(answer.summary, allowed):
                res.summary = answer.summary.strip()
            rest = [label for label in LABELS if label not in used]
            note = f"LLM объяснил {len(used)} из 3" + (f", шаблон: {', '.join(rest)}" if rest else "")
        except Exception as exc:  # сеть, лимит, мусор — объяснения всё равно будут
            note = f"шаблоны (LLM недоступен: {type(exc).__name__}: {str(exc)[:80]})"
            log.warning("LLM-объяснения не удались: %s", exc)
    res.trace = {"node": "explain", "tool": "llm" if used else None, "summary": note, "status": "ok",
                 "duration_ms": int((time.perf_counter() - started) * 1000)}
    return res
