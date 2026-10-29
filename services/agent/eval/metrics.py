"""Стандартные метрики по результатам run_eval: slot P/R/F1, exact match, task success с Wilson CI,
перцентили задержки, MAPE ориентира цены. Читает results/<mode>.json, печатает JSON.

Запуск: python services/agent/eval/metrics.py --mode rules
"""
import argparse
import json
import math
import re
import statistics
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
MISS = re.compile(r"^(\w+): ждали .*, получили (.*)$")


def wilson(k, n, z=1.96):
    if not n:
        return None
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [round(max(0, centre - half), 4), round(min(1, centre + half), 4)]


def percentile(values, q):
    values = sorted(values)
    if not values:
        return None
    rank = (len(values) - 1) * q
    low, high = math.floor(rank), math.ceil(rank)
    return round(values[low] + (values[high] - values[low]) * (rank - low), 3)


def prf(tp, fp, fn):
    p = tp / (tp + fp) if tp + fp else 1.0
    r = tp / (tp + fn) if tp + fn else 1.0
    return round(p, 4), round(r, 4), round(2 * p * r / (p + r), 4) if p + r else 0.0


def slots(results, cases):
    """TP — слот верный; FN — не извлечён или неверный; FP — извлечено неверное значение.
    Precision считается по эталонным слотам: лишние поля вне эталона кейсы не размечают."""
    per = defaultdict(lambda: [0, 0, 0])
    exact = total = 0
    for r in results:
        expect = cases[r["id"]].get("expect") or {}
        wrong = {}
        for miss in r.get("parse_misses") or []:
            m = MISS.match(miss)
            if m:
                wrong[m.group(1)] = m.group(2) not in {"None", "[]"}
        for key in expect:
            if key not in wrong:
                per[key][0] += 1
            else:
                per[key][2] += 1
                per[key][1] += wrong[key]
        if expect:
            total += 1
            exact += not wrong
    tp, fp, fn = (sum(v[i] for v in per.values()) for i in range(3))
    by_slot = {k: dict(zip(("precision", "recall", "f1"), prf(*v)), support=v[0] + v[2]) for k, v in sorted(per.items())}
    macro = [statistics.mean(s[m] for s in by_slot.values()) for m in ("precision", "recall", "f1")]
    return {"micro": dict(zip(("precision", "recall", "f1"), prf(tp, fp, fn))),
            "macro": dict(zip(("precision", "recall", "f1"), (round(x, 4) for x in macro))),
            "exact_match": round(exact / total, 4), "exact_match_n": [exact, total], "per_slot": by_slot}


def compute(mode):
    data = json.loads((HERE / "results" / f"{mode}.json").read_text())
    cases = {c["id"]: c for c in json.loads((HERE / "cases.json").read_text())}
    results = data["cases"]
    n = len(results)
    done = sum(r["completed"] for r in results)
    first = [r["time_to_first_rec"] for r in results if "time_to_first_rec" in r]
    scenario = [r["agent_time"] for r in results]
    ape = [abs(r["price_est_ratio"] - 1) for r in results if "price_est_ratio" in r]
    flags = lambda key: [r[key] for r in results if r.get(key) is not None]
    budget = flags("balanced_in_budget")
    return {
        "mode": mode, "n": n,
        "task_success_rate": round(done / n, 4), "task_success_ci95": wilson(done, n),
        "slot_filling": slots(results, cases),
        "clarification_rate": round(sum(r["clarifications"] > 0 for r in results) / n, 4),
        "turns_to_first_rec": {"mean": round(statistics.mean(r["turns_to_first_rec"] for r in results if "turns_to_first_rec" in r), 2)},
        "constraint_violation_rate": round(sum(bool(r["filter_violations"]) for r in results) / n, 4),
        "connection_error_rate": round(sum(bool(r["connection_errors"]) for r in results) / n, 4),
        "budget_compliance": round(sum(budget) / len(budget), 4) if budget else None,
        "price_estimate": {"mape": round(statistics.mean(ape), 4), "median_ape": round(statistics.median(ape), 4),
                           "within_5pct": round(sum(a <= .05 for a in ape) / len(ape), 4), "n": len(ape)} if ape else None,
        "latency_first_rec_s": {q: percentile(first, v) for q, v in (("p50", .5), ("p90", .9), ("p95", .95), ("p99", .99))},
        "latency_scenario_s": {q: percentile(scenario, v) for q, v in (("p50", .5), ("p95", .95))},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["rules", "llm"], default="rules")
    print(json.dumps(compute(parser.parse_args().mode), ensure_ascii=False, indent=1))
