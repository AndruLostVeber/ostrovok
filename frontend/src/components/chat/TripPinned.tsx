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
  const sources = { ...b.sources, ...summary.sources };
  const transport = summary.transport ?? (b.transport === "none" ? "none" : b.transport_mode);
  const transportField = transport === "none" ? "transport" : "transport_mode";
  const chosen = trip.destinations.find(x => x.destination_id === b.destination_id);
  const place = summary.place ?? chosen?.city ?? b.destination_scope ?? b.wanted_destination ?? b.trip_type;
  // Источник берём у значения, из которого построена сводка: город, область поиска или тип отдыха.
  const placeField = chosen?.city === place ? "destination_id"
    : b.destination_scope === place ? "destination_scope"
    : b.wanted_destination === place ? "wanted_destination" : "trip_type";
  const dateFrom = summary.date_from ?? b.date_from;
  const dateTo = summary.date_to;
  const adults = summary.adults ?? b.adults;
  const adultsKnown = !!sources.adults && !b.missing?.includes("adults") && Number.isInteger(adults) && adults > 0;
  const children = summary.children_ages ?? b.children_ages;
  const unknownAges = b.kids_unknown ?? 0;
  const people = adultsKnown ? `${adults} взр.${unknownAges > 0
    ? `, детей: ${children.length + unknownAges} · возраст уточняем`
    : children.length ? `, детей: ${children.length}` : ""}` : undefined;
  const visas = summary.visas ?? b.visas;
  const values: Record<string, unknown> = {
    transport: ({ flight: "Самолёт", train: "Поезд", none: "Дорога своя", mixed: "Самолёт и поезд" } as Record<string, string>)[transport],
    place: placeField === "trip_type" && !sources.trip_type ? undefined
      : ({ beach: "К морю", city: "Город", mountains: "Горы", any: "Любое направление" } as Record<string, string>)[place] ?? place,
    dates: dateFrom ? `${dateFrom}${dateTo ? ` — ${dateTo}` : ""}${summary.nights ?? b.nights ? ` · ${summary.nights ?? b.nights} ночей` : ""}` : b.month ? MONTHS[b.month] : undefined,
    people,
    budget: (summary.budget_rub ?? b.budget_rub) != null ? rub(summary.budget_rub ?? b.budget_rub) : undefined,
    visa: visas?.length ? visas.join(", ") : b.visa_free_only ? "Без визы" : undefined,
  };
  const sourceFields: Record<string, string> = {
    transport: transportField, place: placeField, dates: dateFrom ? "date_from" : "month",
    people: "adults", budget: "budget_rub", visa: visas?.length ? "visas" : "visa_free_only",
  };
  return <aside className={`trip-pinned${expanded ? " is-expanded" : ""}`} aria-label="Состояние поездки">
    <button type="button" className="trip-pinned__toggle" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
      План поездки <span>{expanded ? "Свернуть" : "Подробнее"}</span>
    </button>
    <div className="trip-pinned__fields">
      {FIELDS.map(([key, label, field]) => {
        const text = display(values[key]);
        const provenance = sources[sourceFields[key]];
        return <button key={key} type="button" data-trip-field={field}
          className={`trip-pinned__field${text ? "" : " is-unknown"}${HINTS[provenance ?? ""] ? " is-assumed" : ""}`}
          title={HINTS[provenance ?? ""] ?? `Изменить: ${label}`} onClick={() => onField(
            key === "place" && placeField === "trip_type" ? "trip_type" : key === "transport" && transport === "none" ? "transport_owner" : field,
          )}>
          <small>{label}</small><span>{text ?? "—"}</span>
        </button>;
      })}
    </div>
  </aside>;
}
