"""Вызов инструментов travel-mcp. Каждый вызов попадает в трассу хода."""

import json
import os
import time

from fastmcp import Client

MCP_URL = os.getenv("MCP_URL", "http://travel-mcp:8002/mcp")


class Tools:
    """Одна MCP-сессия на ход агента: `async with Tools(trace) as tools`."""

    def __init__(self, trace: list[dict]):
        self.trace = trace
        self.client = Client(MCP_URL, timeout=20)

    async def __aenter__(self):
        await self.client.__aenter__()
        return self

    async def __aexit__(self, *exc):
        await self.client.__aexit__(*exc)

    async def call(self, node: str, name: str, summary: str, **args):
        started = time.perf_counter()
        try:
            result = await self.client.call_tool(name, args)
            data = result.data if result.data is not None else json.loads(result.content[0].text)
            status = "ok"
            return data
        except Exception as exc:
            status, summary = "error", f"{summary}: {exc}"
            raise
        finally:
            self.trace.append({"node": node, "tool": name, "summary": summary, "status": status,
                               "duration_ms": int((time.perf_counter() - started) * 1000)})
