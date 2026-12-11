"""Tests run against a real Redis 8 (the query engine is needed for vector search).

Set REDIS_URL to point at it; defaults to a throwaway DB on localhost:
    docker run -d -p 6379:6379 redis:8
"""

from __future__ import annotations

import os

import httpx
import pytest
import pytest_asyncio
from redis.asyncio import Redis

from app.config import Settings
from app.main import create_app
from app.state import build_state

REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/0")
ADMIN = "test-admin-key"


def make_settings(**over) -> Settings:
    base = dict(
        redis_url=REDIS_URL,
        admin_api_key=ADMIN,
        mock_latency_ms=0,
        default_rpm=1000,
        openai_api_key=None,
        anthropic_api_key=None,
        _env_file=None,
    )
    base.update(over)
    return Settings(**base)


@pytest_asyncio.fixture
async def redis():
    r = Redis.from_url(REDIS_URL, decode_responses=True)
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


@pytest_asyncio.fixture
async def make_client(redis):
    """Factory: build an app with overridden settings and return an httpx client for it."""
    created = []

    async def _make(**over):
        settings = make_settings(**over)
        app = create_app(settings)
        app.state.gw = await build_state(settings)
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        client.app = app
        created.append((client, app))
        return client

    yield _make
    for client, app in created:
        await client.aclose()
        await app.state.gw.close()


@pytest_asyncio.fixture
async def client(make_client):
    return await make_client()


@pytest.fixture
def admin_headers():
    return {"X-Admin-Key": ADMIN}


@pytest_asyncio.fixture
async def tenant(client, admin_headers):
    """Create a tenant and return (tenant_dict, auth_headers)."""
    r = await client.post("/admin/tenants", json={"name": "acme"}, headers=admin_headers)
    assert r.status_code == 201
    body = r.json()
    return body["tenant"], {"Authorization": f"Bearer {body['api_key']}"}


def chat(content: str, model: str = "mock-large", system: str | None = None, **extra) -> dict:
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": content}]
    return {"model": model, "messages": msgs, **extra}
