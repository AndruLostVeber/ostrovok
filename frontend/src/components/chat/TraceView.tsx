import { Bot, ChevronDown, Wrench } from "lucide-react";
import { useState } from "react";
import { plural } from "../../lib/format";
import type { TraceStep } from "../../types";

const NODE_NAMES: Record<string, string> = {
  parse: "Разбор запроса", clarify: "Уточнение", destinations: "Подбор направлений", options: "Сборка пакетов",
  explain: "Объяснение", picked: "Выбор",
};

export function TraceView({ steps }: { steps: TraceStep[] }) {
  const [open, setOpen] = useState(false);
  const total = steps.reduce((s, x) => s + x.duration_ms, 0);
  const tools = steps.filter((s) => s.tool && s.tool !== "llm").length;
  return (
    <div className="trace">
      <button type="button" className="trace__toggle" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        <Bot size={14} />
        Что делал агент · {steps.length} {plural(steps.length, "шаг", "шага", "шагов")}
        {tools ? ` · ${tools} ${plural(tools, "вызов", "вызова", "вызовов")} инструмента` : ""} · {total < 1000 ? `${total} мс` : `${(total / 1000).toLocaleString("ru-RU", { maximumFractionDigits: 1 })} с`}
        <ChevronDown size={14} className={open ? "rot" : ""} />
      </button>
      {open && (
        <ol className="trace__list">
          {steps.map((s, i) => (
            <li key={i} className={`trace__step trace__step--${s.status}`}>
              <span className="trace__node">{NODE_NAMES[s.node] ?? s.node}</span>
              {s.tool && <code><Wrench size={11} /> {s.tool}</code>}
              <span className="trace__summary">{s.summary}</span>
              <span className="trace__ms">{s.duration_ms} мс</span>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
