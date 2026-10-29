"""Сводная таблица прогона compare_freedom.py: results.jsonl + judge.jsonl → таблицы в markdown.

    python ml/eval/freedom_report.py ml/eval/freedom
"""

import json
import statistics
import sys
from collections import Counter
from pathlib import Path

DIMS = ["understanding", "logic", "explanations", "creativity", "honesty"]


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def med(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.median(xs), 1) if xs else None


def p90(xs):
    xs = sorted(x for x in xs if x is not None)
    return round(xs[int(0.9 * (len(xs) - 1))], 1) if xs else None


def main(folder: Path) -> str:
    rows, judged = load(folder / "results.jsonl"), load(folder / "judge.jsonl")
    engines = list(dict.fromkeys(r["engine"] for r in rows))
    by = {e: [r for r in rows if r["engine"] == e] for e in engines}
    wins = Counter(j.get("best") for j in judged)
    lines = ["| Метрика | " + " | ".join(engines) + " |", "|---|" + "---|" * len(engines)]

    def row(name, fn):
        lines.append(f"| {name} | " + " | ".join(str(fn(by[e])) for e in engines) + " |")

    n = lambda rs: len(rs)  # noqa: E731
    row("Доведено до корзины", lambda rs: f"{sum(r['completed'] for r in rs)}/{n(rs)}")
    row("Корзина без просьбы", lambda rs: sum(r["auto_cart"] for r in rs))
    row("Падения хода / ошибки в трассе", lambda rs: f"{sum(bool(r['crashed']) for r in rs)} / {sum(r['trace_errors'] for r in rs)}")
    row("Итог совпал с запросом (поля)", lambda rs: f"{sum(r['outcome_ok'] for r in rs)}/{sum(r['outcome_total'] for r in rs)}")
    row("Кейсы с нарушением жёстких условий", lambda rs: sum(bool(r["hard_violations"]) for r in rs))
    row("Ошибки состыковок", lambda rs: sum(len(r["connection_errors"]) for r in rs))
    row("Кейсы с непроверяемыми числами в тексте", lambda rs: sum(bool(r["unverified_numbers"]) for r in rs))
    row("Вопросов карточками / словами (сумма)", lambda rs: f"{sum(r['clarifications'] for r in rs)} / {sum(r['text_questions'] for r in rs)}")
    row("Ходов на сценарий (среднее)", lambda rs: round(statistics.mean(r["turns"] for r in rs), 1))
    row("До первой рекомендации, с (медиана)", lambda rs: med(r.get("time_to_first_rec") for r in rs))
    row("Время агента на сценарий, с (медиана / p90)",
        lambda rs: f"{med(r['agent_time'] for r in rs)} / {p90(r['agent_time'] for r in rs)}")
    row("Вызовов LLM на сценарий (среднее)", lambda rs: round(statistics.mean(r["llm_calls"] for r in rs), 1))
    row("Вызовов инструментов на сценарий (среднее)", lambda rs: round(statistics.mean(r["tool_calls"] for r in rs), 1))
    row("Пересборка по follow-up: пересобрал / корзина без просьбы",
        lambda rs: f"{sum(bool(r['followup'] and r['followup']['rebuilt']) for r in rs)}/"
                   f"{sum(bool(r['followup']) for r in rs)} / {sum(bool(r['followup'] and r['followup']['cart_without_ask']) for r in rs)}")
    row("Разных направлений за весь набор", lambda rs: len({d for r in rs for d in r["destinations_shown"]}))
    row("Разных отелей за весь набор", lambda rs: len({h for r in rs for h in r["hotels_shown"]}))
    row("Вариантов на экране (среднее)", lambda rs: round(statistics.mean(r["options_shown"] for r in rs), 1))
    row("Слов в объяснениях на сценарий (среднее)", lambda rs: round(statistics.mean(r["explanation_words"] for r in rs)))
    for dim in DIMS:
        row(f"Судья: {dim} (среднее из 10)",
            lambda rs, d=dim: (lambda xs: round(statistics.mean(xs), 1) if xs else "—")(
                [j["scores"][rs[0]["engine"]][d] for j in judged
                 if rs[0]["engine"] in (j.get("scores") or {}) and isinstance(j["scores"][rs[0]["engine"]].get(d), (int, float))]))
    row("Судья: лучший диалог (раз)", lambda rs: wins.get(rs[0]["engine"], 0))

    cases = list(dict.fromkeys(r["case"] for r in rows))
    detail = ["| Кейс | " + " | ".join(engines) + " | Судья |", "|---|" + "---|" * (len(engines) + 1)]
    for c in cases:
        cells = []
        for e in engines:
            r = next((x for x in by[e] if x["case"] == c), None)
            if not r:
                cells.append("—")
                continue
            mark = "✓" if r["completed"] else "✗"
            bad = []
            if r["hard_violations"]:
                bad.append("усл.")
            if r["connection_errors"]:
                bad.append("стык.")
            if r["unverified_numbers"]:
                bad.append("числа")
            if r["auto_cart"]:
                bad.append("сам в корзину")
            if r["crashed"]:
                bad.append("упал")
            cells.append(f"{mark} {r['outcome_ok']}/{r['outcome_total']}, {r['agent_time']} с, LLM×{r['llm_calls']}"
                         + (f" ({', '.join(bad)})" if bad else ""))
        j = next((x for x in judged if x["case"] == c), {})
        detail.append(f"| {c} | " + " | ".join(cells) + f" | {j.get('best') or '—'} |")
    return "\n".join(lines) + "\n\n" + "\n".join(detail) + "\n"


if __name__ == "__main__":
    print(main(Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent / "freedom")))
