import asyncio
import json

import pytest

from tests.conftest import chat

pytestmark = pytest.mark.asyncio


async def post(client, headers, body, extra_headers=None):
    return await client.post("/v1/chat/completions", json=body, headers={**headers, **(extra_headers or {})})


# ---------------- auth ----------------


async def test_requires_api_key(client):
    r = await client.post("/v1/chat/completions", json=chat("hi"))
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "missing_api_key"


async def test_rejects_bad_key(client):
    r = await post(client, {"Authorization": "Bearer cg_nope"}, chat("hi"))
    assert r.status_code == 401
    assert r.json()["error"]["type"] == "authentication_error"


async def test_admin_requires_admin_key(client):
    assert (await client.get("/admin/tenants")).status_code == 401
    assert (await client.get("/admin/tenants", headers={"X-Admin-Key": "wrong-key-123"})).status_code == 401


async def test_revoked_key_stops_working(client, admin_headers, tenant):
    t, h = tenant
    assert (await post(client, h, chat("hi"))).status_code == 200
    keys = (await client.get(f"/admin/tenants/{t['id']}", headers=admin_headers)).json()["keys"]
    assert len(keys) == 1 and "hash" not in keys[0]
    assert (await client.delete(f"/admin/keys/{keys[0]['id']}", headers=admin_headers)).status_code == 204
    assert (await post(client, h, chat("hi"))).status_code == 401


async def test_extra_keys_and_tenant_crud(client, admin_headers, tenant):
    t, _ = tenant
    r = await client.post(f"/admin/tenants/{t['id']}/keys", json={"label": "ci"}, headers=admin_headers)
    assert r.status_code == 201
    second = {"Authorization": f"Bearer {r.json()['api_key']}"}
    assert (await post(client, second, chat("hi"))).status_code == 200

    r = await client.patch(f"/admin/tenants/{t['id']}", json={"rpm": 7}, headers=admin_headers)
    assert r.json()["rpm"] == 7
    lst = (await client.get("/admin/tenants", headers=admin_headers)).json()["data"]
    assert [x["id"] for x in lst] == [t["id"]] and lst[0]["usage_7d"]["requests"] == 1

    assert (await client.delete(f"/admin/tenants/{t['id']}", headers=admin_headers)).status_code == 204
    assert (await post(client, second, chat("hi"))).status_code == 401
    assert (await client.get(f"/admin/tenants/{t['id']}", headers=admin_headers)).status_code == 404


# ---------------- validation ----------------


async def test_validation_errors_use_openai_envelope(client, tenant):
    _, h = tenant
    r = await post(client, h, {"model": "mock-large", "messages": []})
    assert r.status_code == 400
    assert r.json()["error"]["type"] == "invalid_request_error"
    r = await post(client, h, {**chat("hi"), "tools": [{"type": "function"}]})
    assert r.status_code == 400 and "tool" in r.json()["error"]["message"]


# ---------------- cache ----------------


async def test_exact_then_semantic_hit(client, tenant):
    _, h = tenant
    r1 = await post(client, h, chat("What is the capital of France?"))
    assert r1.status_code == 200 and r1.headers["x-cache"] == "MISS"
    body1 = r1.json()
    assert body1["object"] == "chat.completion"
    assert body1["usage"]["total_tokens"] > 0
    assert body1["cachegate"]["cost_usd"] > 0

    r2 = await post(client, h, chat("What is the capital of France?"))
    assert r2.headers["x-cache"] == "HIT-EXACT"
    assert r2.json()["choices"][0]["message"]["content"] == body1["choices"][0]["message"]["content"]
    assert r2.json()["cachegate"]["saved_usd"] == pytest.approx(body1["cachegate"]["cost_usd"])

    r3 = await post(client, h, chat("What's the capital city of France?"))
    assert r3.headers["x-cache"] == "HIT-SEMANTIC"
    assert float(r3.headers["x-cache-similarity"]) >= 0.8
    assert r3.json()["choices"][0]["message"]["content"] == body1["choices"][0]["message"]["content"]

    r4 = await post(client, h, chat("What is the capital of Germany?"))
    assert r4.headers["x-cache"] == "MISS"


async def test_cache_is_isolated_per_tenant(client, admin_headers, tenant):
    _, h1 = tenant
    other = (await client.post("/admin/tenants", json={"name": "other"}, headers=admin_headers)).json()
    h2 = {"Authorization": f"Bearer {other['api_key']}"}
    await post(client, h1, chat("Tell me about Redis streams"))
    r = await post(client, h2, chat("Tell me about Redis streams"))
    assert r.headers["x-cache"] == "MISS"


async def test_semantic_hit_requires_same_context(client, tenant):
    _, h = tenant
    await post(client, h, chat("Summarise the history of Rome", system="Answer in French"))
    # same question, different system prompt -> must not reuse
    assert (await post(client, h, chat("Summarize the history of Rome", system="Answer in English"))).headers["x-cache"] == "MISS"
    # different model -> must not reuse
    assert (await post(client, h, chat("Summarise the history of Rome", model="mock-small", system="Answer in French"))).headers[
        "x-cache"
    ] == "MISS"
    # different sampling params -> must not reuse
    assert (await post(client, h, chat("Summarise the history of Rome", system="Answer in French", temperature=1.5))).headers[
        "x-cache"
    ] == "MISS"
    # same context, reworded -> semantic hit
    assert (await post(client, h, chat("please summarise the history of rome", system="Answer in French"))).headers[
        "x-cache"
    ] == "HIT-SEMANTIC"


async def test_cache_control_header(client, tenant):
    _, h = tenant
    await post(client, h, chat("cache control test"), {"X-Cache-Control": "no-store"})
    assert (await post(client, h, chat("cache control test"))).headers["x-cache"] == "MISS"  # nothing was stored
    assert (await post(client, h, chat("cache control test"))).headers["x-cache"] == "HIT-EXACT"
    r = await post(client, h, chat("cache control test"), {"X-Cache-Control": "no-cache"})
    assert r.headers["x-cache"] == "BYPASS"


async def test_cache_can_be_disabled(make_client, admin_headers):
    c = await make_client(cache_enabled=False)
    key = (await c.post("/admin/tenants", json={"name": "x"}, headers=admin_headers)).json()["api_key"]
    h = {"Authorization": f"Bearer {key}"}
    await post(c, h, chat("q"))
    assert (await post(c, h, chat("q"))).headers["x-cache"] == "BYPASS"


async def test_truncated_responses_are_not_cached(client, tenant):
    _, h = tenant
    r = await post(client, h, chat("a long answer please", max_tokens=3))
    assert r.json()["choices"][0]["finish_reason"] == "length"
    assert (await post(client, h, chat("a long answer please", max_tokens=3))).headers["x-cache"] == "MISS"


async def test_purge_tenant_cache(client, admin_headers, tenant):
    t, h = tenant
    await post(client, h, chat("purge me"))
    r = await client.delete(f"/admin/tenants/{t['id']}/cache", headers=admin_headers)
    assert r.json()["deleted"] == 2  # exact entry + vector entry
    assert (await post(client, h, chat("purge me"))).headers["x-cache"] == "MISS"


# ---------------- streaming ----------------


def parse_sse(text: str) -> list:
    out = []
    for block in text.strip().split("\n\n"):
        data = block.removeprefix("data: ")
        out.append(data if data == "[DONE]" else json.loads(data))
    return out


async def test_streaming_miss_then_cached_replay(client, tenant):
    _, h = tenant
    r = await post(client, h, chat("stream this", stream=True))
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(r.text)
    assert events[-1] == "[DONE]"
    text = "".join(e["choices"][0]["delta"].get("content", "") for e in events if isinstance(e, dict) and e.get("choices"))
    assert text.startswith("[mock-large]")
    assert any(isinstance(e, dict) and e.get("usage") for e in events)
    assert events[-2]["cachegate"]["cache"] == "miss"

    r2 = await post(client, h, chat("stream this", stream=True))
    assert r2.headers["x-cache"] == "HIT-EXACT"
    events2 = parse_sse(r2.text)
    text2 = "".join(e["choices"][0]["delta"].get("content", "") for e in events2 if isinstance(e, dict) and e.get("choices"))
    assert text2 == text
    # a streamed response can also be served to a non-streaming request
    r3 = await post(client, h, chat("stream this"))
    assert r3.json()["choices"][0]["message"]["content"] == text


# ---------------- rate limiting & quotas ----------------


async def test_rate_limit(client, admin_headers):
    key = (await client.post("/admin/tenants", json={"name": "slow", "rpm": 3}, headers=admin_headers)).json()["api_key"]
    h = {"Authorization": f"Bearer {key}"}
    codes = [(await post(client, h, chat(f"q{i}"))).status_code for i in range(3)]
    assert codes == [200, 200, 200]
    r = await post(client, h, chat("q4"))
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "rate_limit_exceeded"
    assert 1 <= int(r.headers["retry-after"]) <= 60
    assert r.headers["x-ratelimit-remaining"] == "0"
    usage = (await client.get("/v1/usage", headers=h)).json()
    assert usage["totals"]["rate_limited"] == 1 and usage["totals"]["requests"] == 3


async def test_rate_limit_is_atomic_under_concurrency(client, admin_headers):
    key = (await client.post("/admin/tenants", json={"name": "burst", "rpm": 10}, headers=admin_headers)).json()["api_key"]
    h = {"Authorization": f"Bearer {key}"}
    results = await asyncio.gather(*[post(client, h, chat(f"burst {i}")) for i in range(25)])
    codes = sorted(r.status_code for r in results)
    assert codes.count(200) == 10 and codes.count(429) == 15


async def test_daily_token_quota(client, admin_headers):
    key = (await client.post("/admin/tenants", json={"name": "q", "daily_token_limit": 50}, headers=admin_headers)).json()[
        "api_key"
    ]
    h = {"Authorization": f"Bearer {key}"}
    assert (await post(client, h, chat("first question"))).status_code == 200  # uses > 50 tokens
    r = await post(client, h, chat("second question"))
    assert r.status_code == 429 and r.json()["error"]["code"] == "quota_exceeded"


async def test_cache_hits_do_not_consume_quota(client, tenant):
    _, h = tenant
    await post(client, h, chat("quota check"))
    used = (await client.get("/v1/usage", headers=h)).json()["quota"]["tokens_used_today"]
    await post(client, h, chat("quota check"))
    assert (await client.get("/v1/usage", headers=h)).json()["quota"]["tokens_used_today"] == used


# ---------------- metering ----------------


async def test_usage_metering_and_events(client, admin_headers, tenant):
    _, h = tenant
    miss = (await post(client, h, chat("metering one"))).json()
    await post(client, h, chat("metering one"))
    await post(client, h, chat("metering one!"))  # normalises to the same words -> semantic
    u = (await client.get("/v1/usage?days=7", headers=h)).json()
    tot = u["totals"]
    assert tot["requests"] == 3
    assert tot["cache_hits_exact"] == 1 and tot["cache_hits_semantic"] == 1
    assert tot["cache_hit_rate"] == pytest.approx(2 / 3, abs=1e-3)
    assert tot["cost_usd"] == pytest.approx(miss["cachegate"]["cost_usd"], rel=1e-3)
    assert tot["saved_usd"] == pytest.approx(2 * miss["cachegate"]["cost_usd"], rel=1e-3)
    assert tot["prompt_tokens"] == miss["usage"]["prompt_tokens"]
    assert len(u["daily"]) == 7 and u["daily"][-1]["models"] == {"mock-large": 3}

    ev = (await client.get("/v1/usage/events", headers=h)).json()["data"]
    assert [e["cache"] for e in ev] == ["semantic", "exact", "miss"]

    g = (await client.get("/admin/usage", headers=admin_headers)).json()
    assert g["totals"]["requests"] == 3 and g["cache_entries"] >= 1 and g["tenants"] == 1
    assert len((await client.get("/admin/events", headers=admin_headers)).json()["data"]) == 3


async def test_upstream_errors_are_reported_and_not_cached(client, tenant):
    _, h = tenant
    r = await post(client, h, chat("please fail [[mock:error]]"))
    assert r.status_code == 502 and r.json()["error"]["type"] == "upstream_error"
    r = await post(client, h, chat("please fail [[mock:error]]"))
    assert r.status_code == 502
    assert (await client.get("/v1/usage", headers=h)).json()["totals"]["errors"] == 2


async def test_unconfigured_provider_returns_503(client, tenant):
    _, h = tenant
    r = await post(client, h, chat("hi", model="gpt-4o-mini"))
    assert r.status_code == 503 and "OPENAI_API_KEY" in r.json()["error"]["message"]
    r = await post(client, h, chat("hi", model="claude-haiku-5-5"))
    assert r.status_code == 503 and "ANTHROPIC_API_KEY" in r.json()["error"]["message"]


# ---------------- ops ----------------


async def test_ops_endpoints(client, tenant):
    _, h = tenant
    assert (await client.get("/healthz")).json()["status"] == "ok"
    assert (await client.get("/readyz")).json()["status"] == "ready"
    await post(client, h, chat("metrics"))
    m = (await client.get("/metrics")).text
    assert "cachegate_requests_today 1" in m and "cachegate_cache_entries 1" in m
    models = (await client.get("/v1/models", headers=h)).json()["data"]
    assert {"mock-small", "mock-large"} <= {m["id"] for m in models}
    assert (await client.get("/dashboard/")).status_code == 200
    assert "semantic_threshold" in (await client.get("/api/config")).json()
