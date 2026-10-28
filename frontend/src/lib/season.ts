import type { BundleCard, TripState } from "../types";
import { chosenDestination } from "./summary";

export type Season = "summer" | "winter" | "spring" | "autumn";

export const SEASON_NAMES: Record<Season, string> = { summer: "Лето", winter: "Зима", spring: "Весна", autumn: "Осень" };

const BY_MONTH: Season[] = ["winter", "winter", "spring", "spring", "spring", "summer", "summer", "summer", "autumn", "autumn", "autumn", "winter"];

/** Месяц поездки: из выбранного пакета, иначе из даты вылета, иначе из условий. */
function tripMonth(trip: TripState, bundle?: BundleCard | null): number | null {
  const start = bundle?.items.find((i) => i.kind === "outbound" || i.kind === "hotel")?.start_at ?? trip.brief.date_from;
  const month = start ? Number(start.slice(5, 7)) : trip.brief.month;
  return month && month >= 1 && month <= 12 ? month : null;
}

/** Сезон поездки для оформления панели. Погода места важнее календаря:
 * январь в Хургаде — это лето, а пока направление не выбрано, пляжная поездка — тоже лето. */
export function tripSeason(trip: TripState, bundle?: BundleCard | null): Season | null {
  const month = tripMonth(trip, bundle);
  if (!month) return null;
  const chosen = chosenDestination(trip);
  const places = chosen ? [chosen] : trip.destinations;
  if (places.length) {
    const air = places.reduce((s, d) => s + d.climate.air_max_c, 0) / places.length;
    if (air >= 24) return "summer";
    if (air <= 2) return "winter";
  } else if (trip.brief.trip_type === "beach") {
    return "summer";
  }
  return BY_MONTH[month - 1];
}
