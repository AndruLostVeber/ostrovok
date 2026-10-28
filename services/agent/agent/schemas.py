"""Вход и выход агента. Зеркало api/agent.yaml и общих схем из api/openapi.yaml."""

from typing import Any, Literal

from pydantic import BaseModel, Field


class Weights(BaseModel):
    price: float = 0.35
    cancellation: float = 0.1
    meal: float = 0.1
    location: float = 0.15
    travel_time: float = 0.2
    weather: float = 0.1


class TripBrief(BaseModel):
    origin_city: str | None = None
    month: int | None = Field(None, ge=1, le=12)
    date_from: str | None = None
    nights: int | None = Field(None, ge=1, le=30)
    adults: int = Field(2, ge=1)
    children_ages: list[int] = []
    pets: bool = False
    budget_rub: int | None = None
    trip_type: Literal["beach", "city", "mountains", "any"] = "any"
    min_sea_c: float | None = None
    min_air_c: float | None = None
    max_travel_hours: float | None = None
    visa_free_only: bool = False
    weights: Weights = Weights()
    interests: list[str] = []
    excluded_destinations: list[str] = []
    destination_id: str | None = None
    wanted_destination: str | None = None  # «в Сочи» — помним, пока идут уточнения
    destination_scope: str | None = None  # «в Сочи», «в Турцию» — ищем только там, пока не попросят другое
    transport: Literal["included", "none"] = "included"  # none — только отель, дорогу не ищем
    assumptions: list[str] = []
    missing: list[str] = []
    sources: dict[str, Literal["user", "inferred", "default", "profile"]] = {}
    asked: list[str] = []
    visas: list[Literal["schengen", "us", "uk"]] = []
    transport_mode: Literal["any", "flight", "train"] = "any"
    kids_unknown: int = Field(0, ge=0)
    place_guess: str | None = None


class TripState(BaseModel):
    version: int = Field(0, ge=0)
    stage: Literal["brief", "destinations", "options", "cart", "ordered"] = "brief"
    brief: TripBrief = TripBrief()
    destinations: list[dict[str, Any]] = []
    bundles: list[dict[str, Any]] = []
    selected_bundle_id: str | None = None
    pending_questions: list[str] = []
    order_id: str | None = None
    auto_pick: Literal["cheapest", "balanced", "comfort"] | None = None
    summary: dict[str, Any] = {}


class TurnEvent(BaseModel):
    kind: Literal["start", "message", "action"]
    text: str | None = None
    action: dict[str, Any] | None = None


class HistoryItem(BaseModel):
    role: Literal["user", "agent"]
    text: str


class AgentTurnRequest(BaseModel):
    session_id: str
    event: TurnEvent
    state: TripState = TripState()
    history: list[HistoryItem] = []
    profile: dict[str, Any] = {}
    context: dict[str, Any] = {}


class AgentMessage(BaseModel):
    text: str
    blocks: list[dict[str, Any]] = []
    fallback_text: str | None = None


class TraceStep(BaseModel):
    node: str
    tool: str | None = None
    summary: str
    status: Literal["ok", "error", "skipped"] = "ok"
    duration_ms: int = 0
    model: str | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    cached: bool = False
    attempts: int = 1
    sources_used: list[dict[str, Any]] = []


class AgentTurnResponse(BaseModel):
    messages: list[AgentMessage]
    state: TripState
    trace: list[TraceStep]
    llm_mode: Literal["gigachat", "openai", "none"]


class ValidateRequest(BaseModel):
    bundle: dict[str, Any]
    brief: TripBrief


class ValidateResponse(BaseModel):
    ok: bool
    checks: list[dict[str, Any]]


class LlmStatus(BaseModel):
    provider: Literal["gigachat", "openai", "none"]
    model: str | None = None
    ok: bool
    latency_ms: int | None = None
    error: str | None = None
