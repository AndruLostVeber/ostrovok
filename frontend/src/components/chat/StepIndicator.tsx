import { Check, Loader2, Sparkles } from "lucide-react";
import { useEffect, useState } from "react";
import type { PendingKind } from "../../hooks/useTrip";

// Пока ход идёт, показываем ожидаемые шаги по типу события. Настоящие шаги — в «Что делал агент» после ответа.
const STEPS: Record<PendingKind, string[]> = {
  start: ["Готовлю новую поездку"],
  message: ["Разбираю запрос", "Проверяю, всего ли хватает", "Подбираю варианты"],
  answers: ["Записываю ответы", "Смотрю климат нужного месяца", "Отсеиваю неподходящие направления"],
  select_destination: ["Ищу рейсы и поезда", "Ищу отели", "Ищу трансферы", "Проверяю состыковки", "Сравниваю и объясняю"],
  select_bundle: ["Кладу в корзину", "Перепроверяю состыковки"],
  update_brief: ["Обновляю условия", "Пересобираю план"],
  pay: ["Оформляю заказ"],
};

export function StepIndicator({ kind }: { kind: PendingKind }) {
  const steps = STEPS[kind];
  const [shown, setShown] = useState(1);
  useEffect(() => {
    setShown(1);
    const timer = window.setInterval(() => setShown((n) => Math.min(n + 1, steps.length)), 900);
    return () => window.clearInterval(timer);
  }, [kind, steps.length]);
  return (
    <div className="msg msg--agent" role="status">
      <div className="msg__head">
        <span className="avatar avatar--busy" aria-hidden><Sparkles size={16} /></span>
        <ol className="steps">
          {steps.slice(0, shown).map((s, i) => (
            <li key={s} className={i < shown - 1 ? "done" : "now"}>
              {i < shown - 1 ? <Check size={14} /> : <Loader2 size={14} className="spin" />} {s}
            </li>
          ))}
        </ol>
      </div>
    </div>
  );
}
