// Типы по api/openapi.yaml. Меняются вместе с контрактом.

export type Stage = "brief" | "destinations" | "options" | "cart" | "ordered";
export type CheckStatus = "ok" | "warn" | "fail";

export interface Chip { slot: string; label: string; assumed: boolean }
export interface Option { id: string; label: string; hint?: string }

export interface Climate { month: number; air_max_c: number; sea_c: number | null; rainy_days: number; source: string }
export interface DestinationCard {
  destination_id: string; city: string; country: string; why: string[]; warnings?: string[];
  climate: Climate; travel: { mode: string; hours: number; stops: number }; price_from_rub: number;
  visa: { regime: string; max_days?: number | null; note?: string };
}

export interface ConnectionCheck { code: string; status: CheckStatus; message: string }
export interface BundleItem {
  kind: string; ref_id: string; title: string; start_at?: string; end_at?: string; price_rub: number;
  details?: Record<string, unknown>;
}
export interface BundleCard {
  bundle_id: string; label: "cheapest" | "balanced" | "comfort"; title: string; total_rub: number; score?: number;
  items: BundleItem[]; checks: ConnectionCheck[]; explanation: { why: string[]; tradeoffs: string[]; risks: string[] };
}

export type Block =
  | { type: "brief_summary"; chips: Chip[] }
  | {
      type: "question_card"; question_id: string; slot: string; title: string; question: string;
      mode: "single" | "multi"; required: boolean; allow_free_text: boolean; options: Option[];
    }
  | { type: "destination_cards"; items: DestinationCard[] }
  | { type: "bundle_comparison"; items: BundleCard[] }
  | { type: "plan_diff"; changes: { field: string; label: string; before: string; after: string }[] }
  | { type: "notice"; level: "info" | "warn" | "error"; text: string };

export interface ChatMessage { id: string; role: "user" | "agent"; text: string; blocks: Block[]; created_at?: string }

export interface TripState {
  stage: Stage; brief: Record<string, unknown>; destinations: DestinationCard[]; bundles: BundleCard[];
  selected_bundle_id?: string | null; pending_questions: string[]; order_id?: string | null;
}

export interface TraceStep { node: string; tool?: string | null; summary: string; status: string; duration_ms: number }
export interface TurnResponse { session_id: string; messages: ChatMessage[]; state: TripState; trace: TraceStep[] }

export interface Cart { session_id: string; bundle: BundleCard | null; total_rub: number; checks: ConnectionCheck[]; ready: boolean }
export interface Order { order_id: string; status: string; total_rub: number; bundle: BundleCard; created_at: string }
export interface Meta { agent_mode: "live" | "mock"; llm_mode: string; data_notice: string }

export type Action =
  | { type: "answer_question"; question_id: string; option_ids?: string[]; free_text?: string }
  | { type: "skip_question"; question_id: string }
  | { type: "select_destination"; destination_id: string }
  | { type: "select_bundle"; bundle_id: string }
  | { type: "update_brief"; patch: Record<string, unknown> }
  | { type: "reset" };
