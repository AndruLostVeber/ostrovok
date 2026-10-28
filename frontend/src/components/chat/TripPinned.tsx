import { useState } from "react";
import type { TripState } from "../../types";
import { MONTHS, rub } from "../../lib/format";

type Props = { trip?: TripState; onField: (field: string) => void };
const FIELDS = [
  ["transport", "Транспорт", "transport"], ["place", "Место", "destination_scope"],
  ["dates", "Даты", "date_from"], ["people", "Люди", "adults"],
  ["budget", "Бюджет", "budget_rub"], ["visa", "Визы", "visas"],
] as const;
const HINTS: Record<string, string> = {
  inferred: "Нейросеть поняла это из ваших слов", profile: "Из прошлых поездок", default: "По умолчанию",
};
function display(value: unknown): string | undefined {
  if (typeof value === "string" || typeof value === "number") return String(value);
  if (Array.isArray(value)) return value.map(display).filter(Boolean).join(", ") || undefined;
  if (value && typeof value === "object") {
    const x = value as Record<string, unknown>;
    return display(x.label ?? x.value ?? x.text);
  }
  return undefined;
}
export function TripPinned({ trip, onField }: Props) {
  const [expanded, setExpanded] = useState(false);
  if (!trip) return null;
  const b = trip.brief;
  const summary = trip.summary ?? {};
  const transport = summary.transport ?? (b.transport === "none" ? "none" : b.transport_mode);
  const dateFrom = summary.date_from ?? b.date_from;
  const dateTo = summary.date_to;
  const values: Record<string, unknown> = {
    transport: ({ flight: "Самолёт", train: "Поезд", none: "Дорога своя", mixed: "Самолёт и поезд" } as Record<string, string>)[transport],
    place: ({ beach: "К морю", city: "Город", mountains: "Горы", any: "Любое направление" } as Record<string, string>)[summary.place] ?? summary.place ?? trip.destinations.find(x => x.destination_id === b.destination_id)?.city ?? b.wanted_destination ?? b.destination_scope,
    dates: dateFrom ? `${dateFrom}${dateTo ? ` — ${dateTo}` : ""}${summary.nights ?? b.nights ? ` · ${summary.nights ?? b.nights} ночей` : ""}` : b.month ? MONTHS[b.month] : undefined,
    people: `${summary.adults ?? b.adults} взр.${(summary.children_ages ?? b.children_ages).length ? `, детей: ${(summary.children_ages ?? b.children_ages).length}` : ""}`,
    budget: (summary.budget_rub ?? b.budget_rub) ? rub(summary.budget_rub ?? b.budget_rub) : undefined,
    visa: (summary.visas ?? b.visas)?.length ? (summary.visas ?? b.visas).join(", ") : b.visa_free_only ? "Без визы" : undefined,
  };
  const sources = summary.sources ?? b.sources ?? {};
  return <aside className={`trip-pinned${expanded ? " is-expanded" : ""}`} aria-label="Состояние поездки">
    <button type="button" className="trip-pinned__toggle" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
      План поездки <span>{expanded ? "Свернуть" : "Подробнее"}</span>
    </button>
    <div className="trip-pinned__fields">
      {FIELDS.map(([key, label, field]) => {
        const text = display(values[key]);
        const provenance = sources[key === "transport" ? "transport_mode" : key === "place" ? "destination_scope" : field];
        return <button key={key} type="button" data-trip-field={field}
          className={`trip-pinned__field${text ? "" : " is-unknown"}${HINTS[provenance ?? ""] ? " is-assumed" : ""}`}
          title={HINTS[provenance ?? ""] ?? `Изменить: ${label}`} onClick={() => onField(field)}>
          <small>{label}</small><span>{text ?? "—"}</span>
        </button>;
      })}
    </div>
  </aside>;
}
