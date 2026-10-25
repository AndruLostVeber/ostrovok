import { AlertTriangle, ArrowDown, ArrowUp, Info, OctagonAlert } from "lucide-react";
import { parseRub, rub } from "../../lib/format";
import type { Chip } from "../../types";

export function BriefChips({ chips }: { chips: Chip[] }) {
  return (
    <div className="chips">
      {chips.map((c) => (
        <span key={c.slot} className={`chip${c.assumed ? " chip--assumed" : ""}`}
          title={c.assumed ? "Агент принял по умолчанию — поправьте в панели плана" : undefined}>
          {c.label}
        </span>
      ))}
    </div>
  );
}

export function PlanDiff({ changes }: { changes: { field: string; label: string; before: string; after: string }[] }) {
  return (
    <div className="diff">
      <h4>Что изменилось</h4>
      {!changes.length && <p>Цены остались прежними.</p>}
      {changes.map((c) => {
        const delta = parseRub(c.after) - parseRub(c.before);
        return (
          <div key={c.field} className="diff__row">
            <span>{c.label}</span>
            <s>{c.before}</s>
            <b>{c.after}</b>
            <span className={delta > 0 ? "up" : "down"}>
              {delta > 0 ? <ArrowUp size={13} /> : <ArrowDown size={13} />}
              {rub(Math.abs(delta))}
            </span>
          </div>
        );
      })}
    </div>
  );
}

export function Notice({ level, text }: { level: "info" | "warn" | "error"; text: string }) {
  const Icon = level === "error" ? OctagonAlert : level === "warn" ? AlertTriangle : Info;
  return <div className={`notice notice--${level}`}><Icon size={16} /><span>{text}</span></div>;
}
