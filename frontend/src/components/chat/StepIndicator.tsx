import { Check, Loader2, Sparkles } from "lucide-react";
import { useEffect, useState } from "react";
import type { PendingKind } from "../../hooks/useTrip";

// Таймер — только запасной режим при недоступном SSE. Полученные шаги никогда не выдумываем.
const STEPS: Record<PendingKind, string[]> = {
  start: ["Готовлю новую поездку"],
  message: ["Разбираю запрос", "Проверяю, всего ли хватает", "Подбираю варианты"],
  answers: ["Записываю ответы", "Смотрю климат нужного месяца", "Отсеиваю неподходящие направления"],
  select_destination: ["Ищу рейсы и поезда", "Ищу отели", "Ищу трансферы", "Проверяю состыковки", "Сравниваю и объясняю"],
  select_bundle: ["Кладу в корзину", "Перепроверяю состыковки"],
  update_brief: ["Обновляю условия", "Пересобираю план"],
  pay: ["Оформляю заказ"],
};

export function StepIndicator({ kind, steps: actual, streamAvailable }: {
  kind: PendingKind; steps: { summary: string }[]; streamAvailable: boolean;
}) {
  const fallback = !streamAvailable && actual.length === 0;
  const steps = actual.length ? actual.map(x => x.summary) : fallback ? STEPS[kind] : ["Ожидаю шаги агента"];
  const [shown, setShown] = useState(1);
  useEffect(() => {
    setShown(1);
    if (!fallback) return;
    const timer = window.setInterval(() => setShown((n) => Math.min(n + 1, steps.length)), 900);
    return () => window.clearInterval(timer);
  }, [kind, steps.length, fallback]);
  const visible = fallback ? shown : steps.length;
  return (
    <div className="msg msg--agent" role="status">
      <div className="msg__head">
        <span className="avatar avatar--busy" aria-hidden><Sparkles size={16} /></span>
        <div><small>Что делал агент{fallback ? " · связь с шагами недоступна" : ""}</small><ol className="steps">
          {steps.slice(0, visible).map((s, i) => (
            <li key={`${i}:${s}`} className={i < visible - 1 ? "done" : "now"}>
              {i < visible - 1 ? <Check size={14} /> : <Loader2 size={14} className="spin" />} {s}
            </li>
          ))}
        </ol></div>
      </div>
    </div>
  );
}
