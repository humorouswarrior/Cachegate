"""Hosting controls: public demo keys, the model allowlist and the gateway-wide daily cap."""

import time

import pytest

from app.routes.demo import DEMO_SET, expire_demo_tenants
from tests.conftest import chat

pytestmark = pytest.mark.asyncio


async def signup(client, ip="203.0.113.5"):
    return await client.post("/demo/key", headers={"X-Forwarded-For": ip})


async def test_demo_signup_is_off_by_default(client):
    assert (await signup(client)).status_code == 404
    assert (await client.get("/api/config")).json()["demo_signup"] is False


async def test_each_visitor_gets_their_own_limited_key(make_client):
    client = await make_client(demo_signup=True, demo_rpm=7, demo_daily_token_limit=1234)
    a, b = (await signup(client)).json(), (await signup(client, "198.51.100.7")).json()
    assert a["api_key"].startswith("cg_") and a["tenant_id"] != b["tenant_id"]
    assert (a["rpm"], a["daily_token_limit"]) == (7, 1234)
    h = {"Authorization": f"Bearer {a['api_key']}"}
    r = await client.post("/v1/chat/completions", json=chat("What is Redis?"), headers=h)
    assert r.status_code == 200 and r.headers["x-ratelimit-limit"] == "7"
    # the other visitor doesn't get the first one's cached answer, and can't see their usage
    hb = {"Authorization": f"Bearer {b['api_key']}"}
    assert (await client.post("/v1/chat/completions", json=chat("What is Redis?"), headers=hb)).headers["x-cache"] == "MISS"
    assert (await client.get("/v1/usage", headers=hb)).json()["totals"]["requests"] == 1
    assert (await client.get("/api/config")).json()["demo_signup"] is True


async def test_signups_are_limited_per_address(make_client):
    client = await make_client(demo_signup=True, demo_keys_per_ip_per_day=2)
    codes = [(await signup(client, "192.0.2.1")).status_code for _ in range(3)]
    assert codes == [201, 201, 429]
    # a forged first hop doesn't help: the proxy's hop (the last one) counts
    assert (await signup(client, "10.9.9.9, 192.0.2.1")).status_code == 429
    assert (await signup(client, "192.0.2.2")).status_code == 201


async def test_demo_tenants_expire_with_their_cache(make_client, redis):
    client = await make_client(demo_signup=True, demo_key_ttl_hours=1)
    k = (await signup(client)).json()
    h = {"Authorization": f"Bearer {k['api_key']}"}
    await client.post("/v1/chat/completions", json=chat("What is Redis?"), headers=h)
    state = client.app.state.gw
    assert await expire_demo_tenants(state) == 0  # still fresh
    await redis.zadd(DEMO_SET, {k["tenant_id"]: time.time() - 7200})
    assert await expire_demo_tenants(state) == 1
    assert (await client.get("/v1/usage", headers=h)).status_code == 401  # key gone
    assert await state.tenants.get_tenant(k["tenant_id"]) is None
    assert [x async for x in redis.scan_iter(match=f"cache:exact:{k['tenant_id']}:*")] == []


async def test_model_allowlist(make_client, admin_headers):
    client = await make_client(allowed_models="mock-small")
    t = (await client.post("/admin/tenants", json={"name": "x"}, headers=admin_headers)).json()
    h = {"Authorization": f"Bearer {t['api_key']}"}
    r = await client.post("/v1/chat/completions", json=chat("hi", model="mock-large"), headers=h)
    assert r.status_code == 404 and r.json()["error"]["code"] == "model_not_found"
    assert (await client.post("/v1/chat/completions", json=chat("hi", model="mock-small"), headers=h)).status_code == 200
    assert [m["id"] for m in (await client.get("/v1/models", headers=h)).json()["data"]] == ["mock-small"]
    assert (await client.get("/api/config")).json()["models"] == ["mock-small"]


async def test_global_daily_cap_still_serves_cached_answers(make_client, admin_headers):
    client = await make_client(global_daily_token_limit=1)
    t = (await client.post("/admin/tenants", json={"name": "x"}, headers=admin_headers)).json()
    h = {"Authorization": f"Bearer {t['api_key']}"}
    first = await client.post("/v1/chat/completions", json=chat("What is Redis?"), headers=h)
    assert first.status_code == 200  # under the cap when it started
    again = await client.post("/v1/chat/completions", json=chat("What is Redis?"), headers=h)
    assert again.status_code == 200 and again.headers["x-cache"] == "HIT-EXACT"  # the cache is free
    new = await client.post("/v1/chat/completions", json=chat("What is Postgres?"), headers=h)
    assert new.status_code == 429 and new.json()["error"]["code"] == "global_quota_exceeded"


async def test_allowlist_order_is_kept(make_client, admin_headers):
    client = await make_client(allowed_models="mock-small,mock-large")
    assert (await client.get("/api/config")).json()["models"] == ["mock-small", "mock-large"]
    client2 = await make_client(allowed_models="mock-large,mock-small")
    assert (await client2.get("/api/config")).json()["models"] == ["mock-large", "mock-small"]
