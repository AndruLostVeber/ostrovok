"""Клиент агента. Контракт — api/agent.yaml."""

import os

import httpx

AGENT_URL = os.getenv("AGENT_URL", "http://agent:8001")
_client = httpx.AsyncClient(base_url=AGENT_URL, timeout=httpx.Timeout(60, connect=3))


async def turn(request: dict) -> dict:
    resp = await _client.post("/agent/turn", json=request)
    resp.raise_for_status()
    return resp.json()


async def validate(bundle: dict, brief: dict) -> dict:
    resp = await _client.post("/agent/validate", json={"bundle": bundle, "brief": brief})
    resp.raise_for_status()
    return resp.json()
