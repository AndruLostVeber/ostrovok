"""MCP-сервер travel-mcp: инструменты поиска для агента. Контракт — docs/MCP_TOOLS.md."""

import os

from fastmcp import FastMCP
from mcp.types import ToolAnnotations
from starlette.requests import Request
from starlette.responses import JSONResponse

from travel_mcp import catalog

mcp = FastMCP("travel-mcp", instructions="Поиск направлений, климата, транспорта, отелей и трансферов. "
                                         "Цены в рублях за всех, время ISO 8601 с TZ. Отели — OpenStreetMap, их цены "
                                         "и наличие — демо (поле demo_fields); билеты и трансферы синтетические.")
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)


@mcp.custom_route("/health", methods=["GET"])
async def health(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


@mcp.tool(annotations=READ_ONLY)
def list_origins() -> list[dict]:
    """Города вылета, которые знает каталог."""
    return [{"id": o["id"], "name": o["name"], "tz": o["tz"]} for o in catalog.origins().values()]


@mcp.tool(annotations=READ_ONLY)
def search_destinations(month: int, origin_id: str | None, trip_type: str = "any", min_sea_c: float | None = None,
                        min_air_c: float | None = None, max_travel_hours: float | None = None,
                        visa_free_only: bool = False, nights: int = 7, adults: int = 2, children: int = 0,
                        limit: int = 10, date_out: str | None = None, pets: bool = False, visas: list[str] | None = None) -> dict:
    """Направления под месяц и тип отдыха. Для trip_type=beach тёплыми должны быть и вода, и воздух.
    origin_id=null — только отель: без дороги, «от» — только проживание.
    Отсеянные направления возвращаются в rejected с причиной. est_total_rub — реальный минимум на date_out."""
    return catalog.search_destinations(month, origin_id, trip_type, min_sea_c, min_air_c, max_travel_hours,
                                       visa_free_only, nights, adults, children, limit, date_out, pets, visas)


@mcp.tool(annotations=READ_ONLY)
def get_climate(destination_id: str, month: int) -> dict:
    """Средние за 3 года: дневной максимум воздуха, температура воды, дни с осадками."""
    return catalog.get_climate(destination_id, month)


@mcp.tool(annotations=READ_ONLY)
def search_transport(origin_id: str, destination_id: str, date_out: str, nights: int,
                     adults: int, children: int = 0) -> dict:
    """Рейсы и поезда туда (date_out) и обратно (date_out + nights). Цена за всех."""
    return catalog.search_transport(origin_id, destination_id, date_out, nights, adults, children)


@mcp.tool(annotations=READ_ONLY)
def search_hotels(destination_id: str, check_in: str, nights: int, adults: int,
                  children_ages: list[int] | None = None, pets: bool = False) -> list[dict]:
    """Отели с тарифами на весь срок. Неподходящие по составу (adults_only, животные) не возвращаются."""
    return catalog.search_hotels(destination_id, check_in, nights, adults, children_ages, pets)


@mcp.tool(annotations=READ_ONLY)
def search_transfers(destination_id: str) -> list[dict]:
    """Трансферы от аэропорта или вокзала до отеля."""
    return catalog.search_transfers(destination_id)


@mcp.tool(annotations=READ_ONLY)
def get_visa_rule(country_code: str) -> dict:
    """Визовый режим для паспорта РФ (справочно)."""
    return catalog.get_visa_rule(country_code)


def main() -> None:
    from pathlib import Path
    from common.db import migrate
    migrate(Path(__file__).resolve().parents[1], 'parsing')
    mcp.run(transport="http", host="0.0.0.0", port=int(os.getenv("MCP_PORT", "8002")), show_banner=False)


if __name__ == "__main__":
    main()
