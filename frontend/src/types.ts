import type { TripState as GeneratedTripState, TripBrief as GeneratedTripBrief } from "./generated/trip-state";
// Типы по api/openapi.yaml. Меняются вместе с контрактом.

export type Stage = "brief" | "destinations" | "options" | "cart" | "ordered";
export type CheckStatus = "ok" | "warn" | "fail";
export type TripType = "beach" | "city" | "mountains" | "any";

export interface Chip { slot: string; label: string; assumed: boolean; source?: "user" | "inferred" | "default" | "profile" }
export interface Option { id: string; label: string; hint?: string }

export interface Climate { month: number; air_max_c: number; sea_c: number | null; rainy_days: number; source: string }
export interface Visa { regime: "none" | "free" | "on_arrival" | "evisa" | "visa" | "held"; max_days?: number | null; note?: string }
export interface DestinationCard {
  destination_id: string; city: string; country: string; why: string[]; warnings?: string[];
  climate: Climate; travel: { mode: string; hours: number; stops: number } | null; price_from_rub: number;
  visa: Visa; fit_score?: number; tags?: string[];
}
export interface Rejected { destination_id: string; city: string; reason: string }

export interface ConnectionCheck { code: string; status: CheckStatus; message: string }
export interface ItemDetails {
  mode?: string; stops?: number; baggage?: boolean; duration_min?: number; via?: string | null; layover_min?: number;
  stars?: number; rating?: number; meal?: string; room?: string; cancellation?: string; free_cancel_until?: string | null;
  to_beach_m?: number | null; kids_friendly?: boolean; checkin_time?: string; checkout_time?: string;
  // отели: ostrovok — живая выдача Островка, цена настоящая, booking_url ведёт на номер;
  // osm — настоящий отель из OpenStreetMap, цены и наличие у него — демо
  kind?: string; address?: string; website?: string; osm_url?: string; district?: string; district_note?: string;
  to_lift_m?: number | null; source?: "osm" | "synthetic" | "aviasales"; price_note?: string; demo_fields?: string[];
  // рейсы: ссылка на поиск Aviasales есть у всех; у настоящих ещё перевозчик и когда цену нашли.
  carrier?: string; booking_url?: string; found_at?: string;
}
export interface BundleItem {
  kind: "outbound" | "transfer_in" | "hotel" | "transfer_out" | "return"; ref_id: string; title: string;
  start_at?: string; end_at?: string; price_rub: number; details?: ItemDetails;
}
export type BundleLabel = "cheapest" | "balanced" | "comfort";
export interface BundleCard {
  bundle_id: string; label: BundleLabel; title: string; total_rub: number; score?: number;
  items: BundleItem[]; checks: ConnectionCheck[]; explanation: { why: string[]; tradeoffs: string[]; risks: string[] };
}

export interface QuestionCard {
  type: "question_card"; question_id: string; slot: string; title: string; question: string;
  mode: "single" | "multi"; required: boolean; allow_free_text: boolean; options: Option[];
}
export type Block =
  | { type: "brief_summary"; chips: Chip[] }
  | QuestionCard
  | { type: "destination_cards"; items: DestinationCard[]; rejected?: Rejected[] }
  | { type: "bundle_comparison"; items: BundleCard[] }
  | { type: "plan_diff"; changes: { field: string; label: string; before: string; after: string }[] }
  | { type: "notice"; level: "info" | "warn" | "error"; text: string };

export interface TraceStep { node: string; tool?: string | null; summary: string; status: "ok" | "error" | "skipped"; duration_ms: number }
export interface ChatMessage {
  id: string; role: "user" | "agent"; text: string; blocks: Block[]; created_at?: string; trace?: TraceStep[];
}

export interface Weights { price?: number; cancellation?: number; meal?: number; location?: number; travel_time?: number; weather?: number }
export type TripBrief = GeneratedTripBrief;
export interface TripState extends Omit<GeneratedTripState, "destinations" | "bundles"> {
  destinations: DestinationCard[]; bundles: BundleCard[];
}

export interface TurnResponse { version: number; session_id: string; messages: ChatMessage[]; state: TripState; trace: TraceStep[] }
export interface SessionView { version: number; session_id: string; messages: ChatMessage[]; state: TripState }

export interface Cart { session_id: string; bundle: BundleCard | null; total_rub: number; checks: ConnectionCheck[]; ready: boolean }
export type PostPurchaseKind = "early_checkin" | "change_dates" | "add_transfer";
export interface PostPurchaseRequest { id: string; kind: PostPurchaseKind; status: string; comment?: string; agent_note?: string }
export interface Order {
  order_id: string; session_id: string; status: string; total_rub: number; bundle: BundleCard; created_at: string;
  requests: PostPurchaseRequest[];
}
export interface Meta { agent_mode: "live" | "mock"; llm_mode: "gigachat" | "openai" | "none"; data_notice: string }

// Долгосрочный профиль из Memory: появляется после первой оформленной или закрытой поездки.
export interface Profile {
  origin_city?: string; adults?: number; children_ages?: number[]; pets?: boolean;
  budget_level?: "low" | "mid" | "high"; visas?: string[]; interests?: string[]; disliked_countries?: string[];
}
/** Поездка из GET /api/sessions: меню на любом устройстве аккаунта. */
export interface TripListItem { session_id: string; first_message: string; updated_at: string; city: string | null; month: number | null; stage: string }
export interface Me { registered: boolean; email: string | null; profile: Profile | null; merged_sessions?: number }

export type Action =
  | { type: "answer_question"; question_id: string; option_ids?: string[]; free_text?: string }
  | { type: "skip_question"; question_id: string }
  | { type: "select_destination"; destination_id: string }
  | { type: "select_bundle"; bundle_id: string }
  | { type: "update_brief"; patch: Partial<TripBrief> }
  | { type: "reset" };
