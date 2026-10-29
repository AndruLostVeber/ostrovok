import type { BundleCard, ChatMessage, DestinationCard, TripState } from "../types";
import { splitMessage } from "./attachments";
import { day, MONTHS, ORIGINS, plural, rub } from "./format";

export const TRIP_TYPE_NAMES = { beach: "Пляжный отдых", city: "Город", mountains: "Горы", any: "Любой отдых" } as const;

export const originName = (code: string | null) => (code ? ORIGINS.find((o) => o.id === code)?.name ?? code : null);

export function chosenDestination(trip?: TripState): DestinationCard | undefined {
  const id = trip?.brief.destination_id;
  return id ? trip.destinations.find((d) => d.destination_id === id) : undefined;
}

/** Даты поездки: из выбранного пакета, иначе из условий, иначе месяц. */
export function whenLabel(trip: TripState, bundle?: BundleCard | null): string | null {
  const b = trip.brief;
  if (bundle) {
    const start = bundle.items.find((i) => i.kind === "outbound")?.start_at ?? bundle.items.find((i) => i.kind === "hotel")?.start_at;
    const end = bundle.items.find((i) => i.kind === "return")?.start_at ?? bundle.items.find((i) => i.kind === "hotel")?.end_at;
    if (start && end) return `${day(start)} — ${day(end)}`;
  }
  if (b.date_from) {
    const from = new Date(`${b.date_from}T00:00:00`);
    const short = (d: Date) => d.toLocaleDateString("ru-RU", { day: "numeric", month: "short" }).replace(".", "");
    if (!b.nights) return short(from);
    const to = new Date(from);
    to.setDate(to.getDate() + b.nights);
    return `${short(from)} — ${short(to)}`;
  }
  return b.month ? MONTHS[b.month] : null;
}

export function whoLabel(trip: TripState): string {
  const { adults, children_ages: kids, pets } = trip.brief;
  const parts = [`${adults} ${plural(adults, "взрослый", "взрослых", "взрослых")}`];
  if (kids.length === 1) parts.push(`ребёнок ${kids[0]} ${plural(kids[0], "год", "года", "лет")}`);
  else if (kids.length) parts.push(`${kids.length} ${plural(kids.length, "ребёнок", "ребёнка", "детей")} (${kids.join(", ")})`);
  if (pets) parts.push("питомец");
  return parts.join(", ");
}

export const budgetLabel = (trip: TripState) => (trip.brief.budget_rub ? `до ${rub(trip.brief.budget_rub)}` : null);

/** Текст первой реплики — название поездки в меню, как у чатов ChatGPT. */
export function titleFromText(raw: string): string {
  const { body, files } = splitMessage(raw);
  const text = (body || files[0]?.name || "").replace(/\s+/g, " ");
  return text.length > 60 ? `${text.slice(0, 59)}…` : text;
}

export function tripTitle(messages: ChatMessage[]): string {
  const first = messages.find((m) => m.role === "user");
  return first ? titleFromText(first.text) : "";
}

/** «Сочи · июль» — общая подпись для локальной поездки и строки из GET /api/sessions. */
export function subtitleFrom(city: string | null | undefined, month: number | null | undefined): string | undefined {
  const when = month ? MONTHS[month].toLowerCase() : null;
  const parts = [city ? city[0].toUpperCase() + city.slice(1) : null, when].filter(Boolean);
  return parts.length ? parts.join(" · ") : undefined;
}

export function tripSubtitle(trip?: TripState): string | undefined {
  if (!trip) return undefined;
  return subtitleFrom(chosenDestination(trip)?.city ?? trip.brief.wanted_destination ?? trip.brief.destination_scope, trip.brief.month);
}
