"""Open-source models on your own server: the ``local`` provider and the ``local`` embedding backend.

Fake upstreams stand in for Ollama / llama.cpp / vLLM, so these need no model and no network (the gateway
tests at the end use Redis, like the rest of the suite)."""

import json

import httpx
import numpy as np
import pytest

from app.config import Settings
from app.embeddings import LocalEmbedder
from app.providers import ProviderError, ProviderRouter
from app.providers.openai_compat import OpenAICompatProvider
from app.schemas import ChatCompletionRequest
from app.state import build_embedder
from tests.conftest import chat

pytestmark = pytest.mark.asyncio

REQ = ChatCompletionRequest(model="llama3.2", messages=[{"role": "user", "content": "hello"}])


def settings(**over) -> Settings:
    return Settings(_env_file=None, admin_api_key="test-admin-key", **over)


def fake_server(seen: dict | None = None, models=("llama3.2", "qwen2.5:7b")):
    """An Ollama-like OpenAI-compatible server: /models and /chat/completions."""

    def handler(request: httpx.Request):
        if seen is not None:
            seen.setdefault("requests", []).append(request)
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"object": "list", "data": [{"id": m} for m in models]})
        body = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "choices": [
                    {"message": {"role": "assistant", "content": f"local answer from {body['model']}"}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 4},
            },
        )

    return httpx.MockTransport(handler)


def local_provider(transport, api_key=None) -> OpenAICompatProvider:
    p = OpenAICompatProvider(api_key, "http://ollama.test/v1", 10, name="local", require_key=False)
    p.client = httpx.AsyncClient(transport=transport)
    return p


# ---------- provider ----------


async def test_local_provider_needs_no_key():
    seen = {}
    c = await local_provider(fake_server(seen)).complete(REQ, "llama3.2")
    assert c.content == "local answer from llama3.2" and c.prompt_tokens == 5
    assert "authorization" not in seen["requests"][0].headers


async def test_local_provider_sends_a_key_when_given():
    seen = {}
    await local_provider(fake_server(seen), api_key="vllm-key").complete(REQ, "llama3.2")
    assert seen["requests"][0].headers["authorization"] == "Bearer vllm-key"


async def test_openai_provider_still_requires_its_key():
    p = OpenAICompatProvider(None, "https://api.openai.com/v1", 10)
    with pytest.raises(ProviderError) as e:
        await p.complete(REQ, "gpt-4o-mini")
    assert e.value.status == 503


async def test_unreachable_local_server_says_so():
    def down(request):
        raise httpx.ConnectError("connection refused")

    with pytest.raises(ProviderError) as e:
        await local_provider(httpx.MockTransport(down)).complete(REQ, "llama3.2")
    assert e.value.status == 502 and "is your local model server running" in e.value.message
    assert e.value.provider == "local"


async def test_list_models_and_unreachable_server():
    assert await local_provider(fake_server()).list_models() == ["llama3.2", "qwen2.5:7b"]

    def down(request):
        raise httpx.ConnectError("refused")

    assert await local_provider(httpx.MockTransport(down)).list_models() == []


# ---------- routing ----------


async def test_router_discovers_and_routes_local_models():
    r = ProviderRouter(settings(local_base_url="http://ollama.test/v1"))
    r.providers["local"].client = httpx.AsyncClient(transport=fake_server())
    await r.discover()
    assert r.local_models == ["llama3.2", "qwen2.5:7b"]
    assert r.resolve("qwen2.5:7b")[0].name == "local"  # a model the server offers
    assert r.resolve("local/anything") == (r.providers["local"], "anything")  # explicit prefix
    assert r.resolve("gpt-4o-mini")[0].name == "openai"  # known families keep their provider
    assert r.resolve("mock-large")[0].name == "mock"
    ids = {m["id"]: m["owned_by"] for m in r.models()}
    assert ids["llama3.2"] == "local" and ids["mock-large"] == "mock"


async def test_local_models_setting_skips_discovery():
    r = ProviderRouter(settings(local_base_url="http://ollama.test/v1", local_models="llama3.2, phi4"))
    r.providers["local"].client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: pytest.fail("no call expected")))
    await r.discover()
    assert r.local_models == ["llama3.2", "phi4"]


async def test_local_is_off_without_a_url():
    r = ProviderRouter(settings())
    assert r.configured["local"] is False
    assert r.resolve("llama3.2")[0].name == "mock"  # DEFAULT_PROVIDER
    assert all(m["owned_by"] != "local" for m in r.models())


async def test_default_provider_local():
    r = ProviderRouter(settings(local_base_url="http://ollama.test/v1", default_provider="local"))
    assert r.resolve("mistral-nemo")[0].name == "local"


# ---------- embeddings ----------


def embed_server(seen: dict, dim=768, per_token=False):
    def handler(request: httpx.Request):
        body = json.loads(request.content)
        seen["body"] = body
        seen["auth"] = request.headers.get("authorization")
        rng = np.random.default_rng(abs(hash(body["input"])) % 2**32)
        vec = rng.normal(size=(3, dim) if per_token else dim).tolist()
        return httpx.Response(200, json={"data": [{"embedding": vec}]})

    return httpx.MockTransport(handler)


async def test_local_embedder_reads_dimension_and_sends_no_dimensions_param():
    seen = {}
    e = LocalEmbedder("http://ollama.test/v1", "nomic-embed-text")
    e._client = httpx.AsyncClient(transport=embed_server(seen, dim=768))
    await e.probe()
    assert e.dim == 768
    assert seen["body"] == {"model": "nomic-embed-text", "input": "dimension probe"}
    assert seen["auth"] is None
    v = await e.embed("hello")
    assert v.shape == (768,) and abs(float(np.linalg.norm(v)) - 1.0) < 1e-5


async def test_local_embedder_averages_per_token_vectors():
    seen = {}
    e = LocalEmbedder("http://llamacpp.test/v1", "bge-m3")
    e._client = httpx.AsyncClient(transport=embed_server(seen, dim=1024, per_token=True))
    await e.probe()
    assert e.dim == 1024


async def test_local_embedder_names_its_index_after_the_model():
    assert LocalEmbedder("http://x/v1", "nomic-embed-text").name == "local-nomic-embed-text"
    assert LocalEmbedder("http://x/v1", "mxbai-embed-large:335m").name == "local-mxbai-embed-large-335m"


async def test_probe_failure_explains_what_to_do():
    e = LocalEmbedder("http://ollama.test/v1", "nomic-embed-text")
    not_found = httpx.MockTransport(lambda req: httpx.Response(404, json={"error": "model not found"}))
    e._client = httpx.AsyncClient(transport=not_found)
    with pytest.raises(RuntimeError, match="ollama pull nomic-embed-text"):
        await e.probe()


async def test_build_embedder_local():
    with pytest.raises(RuntimeError, match="LOCAL_BASE_URL"):
        build_embedder(settings(embedding_backend="local"))
    e = build_embedder(settings(embedding_backend="local", local_base_url="http://ollama:11434/v1"))
    assert isinstance(e, LocalEmbedder) and e.base_url == "http://ollama:11434/v1"
    e = build_embedder(
        settings(embedding_backend="local", local_base_url="http://chat:8080/v1", local_embedding_base_url="http://embed:8091/v1")
    )
    assert e.base_url == "http://embed:8091/v1"  # llama.cpp: embeddings from a separate server
    assert settings(embedding_backend="local").effective_semantic_threshold == 0.88


# ---------- through the gateway ----------


async def test_gateway_serves_and_caches_a_local_model(make_client, admin_headers):
    client = await make_client(local_base_url="http://ollama.test/v1", local_models="llama3.2")
    seen = {}
    client.app.state.gw.router.providers["local"].client = httpx.AsyncClient(transport=fake_server(seen))
    t = (await client.post("/admin/tenants", json={"name": "local-co"}, headers=admin_headers)).json()
    h = {"Authorization": f"Bearer {t['api_key']}"}

    models = (await client.get("/v1/models", headers=h)).json()["data"]
    assert {"id": "llama3.2", "object": "model", "owned_by": "local"} in models

    r1 = await client.post("/v1/chat/completions", json=chat("What is Redis?", model="llama3.2"), headers=h)
    assert r1.status_code == 200 and r1.headers["x-cache"] == "MISS"
    assert r1.json()["choices"][0]["message"]["content"] == "local answer from llama3.2"
    r2 = await client.post("/v1/chat/completions", json=chat("What is Redis?", model="llama3.2"), headers=h)
    assert r2.headers["x-cache"] == "HIT-EXACT"
    assert len([q for q in seen["requests"] if q.url.path.endswith("/chat/completions")]) == 1  # served from cache

    cfg = (await client.get("/api/config")).json()
    assert cfg["providers"]["local"] is True and "llama3.2" in cfg["models"]


async def test_empty_answers_are_not_cached(make_client, admin_headers):
    """Reasoning models (gpt-oss, Qwen3, Gemma) can use the whole token budget thinking and return no text."""
    client = await make_client(local_base_url="http://ollama.test/v1", local_models="gpt-oss:20b")
    empty = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            json={
                "model": "gpt-oss:20b",
                "choices": [{"message": {"role": "assistant", "content": ""}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 200},
            },
        )
    )
    client.app.state.gw.router.providers["local"].client = httpx.AsyncClient(transport=empty)
    t = (await client.post("/admin/tenants", json={"name": "r"}, headers=admin_headers)).json()
    h = {"Authorization": f"Bearer {t['api_key']}"}
    for _ in range(2):
        r = await client.post("/v1/chat/completions", json=chat("Say hi", model="gpt-oss:20b"), headers=h)
        assert r.headers["x-cache"] == "MISS"


# ---------- hosted OpenAI-compatible APIs (where there is no GPU) ----------


async def test_hosted_model_ids_with_a_slash_are_not_split():
    """Groq names models like ``openai/gpt-oss-20b``; the ``openai/`` must not be read as a provider prefix."""
    r = ProviderRouter(settings(openai_api_key="gsk-test", openai_base_url="https://api.groq.com/openai/v1"))
    r.providers["openai"].client = httpx.AsyncClient(
        transport=fake_server(models=("openai/gpt-oss-20b", "llama-3.3-70b-versatile"))
    )
    await r.discover()
    assert r.resolve("openai/gpt-oss-20b") == (r.providers["openai"], "openai/gpt-oss-20b")
    assert r.resolve("llama-3.3-70b-versatile")[0].name == "openai"
    assert r.resolve("openai/gpt-4o-mini") == (r.providers["openai"], "gpt-4o-mini")  # an unknown id still uses the prefix
    assert {"id": "openai/gpt-oss-20b", "object": "model", "owned_by": "openai"} in r.models()


async def test_openai_itself_is_not_discovered():
    r = ProviderRouter(settings(openai_api_key="sk-test"))
    r.providers["openai"].client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: pytest.fail("no call expected")))
    await r.discover()
    assert r.openai_models == []


async def test_local_wins_when_both_offer_a_model():
    r = ProviderRouter(
        settings(
            openai_api_key="gsk",
            openai_base_url="https://api.groq.com/openai/v1",
            openai_models="llama3.2",
            local_base_url="http://ollama.test/v1",
            local_models="llama3.2",
        )
    )
    assert r.resolve("llama3.2")[0].name == "local"


# ---------- reasoning models ----------


async def test_reasoning_controls_are_forwarded():
    seen = {}
    req = ChatCompletionRequest(
        model="qwen3",
        messages=[{"role": "user", "content": "hi"}],
        reasoning_effort="low",
        chat_template_kwargs={"enable_thinking": False},
    )
    await local_provider(fake_server(seen)).complete(req, "qwen3")
    body = json.loads(seen["requests"][0].content)
    assert body["reasoning_effort"] == "low" and body["chat_template_kwargs"] == {"enable_thinking": False}


async def test_local_thinking_off_is_a_default_a_request_can_override():
    r = ProviderRouter(settings(local_base_url="http://llamacpp.test/v1", local_thinking="off"))
    seen = {}
    r.providers["local"].client = httpx.AsyncClient(transport=fake_server(seen))
    await r.providers["local"].complete(REQ, "qwen3")
    assert json.loads(seen["requests"][0].content)["chat_template_kwargs"] == {
        "enable_thinking": False,
        "reasoning_effort": "low",
    }
    on = ChatCompletionRequest(
        model="qwen3", messages=[{"role": "user", "content": "hi"}], chat_template_kwargs={"enable_thinking": True}
    )
    await r.providers["local"].complete(on, "qwen3")
    assert json.loads(seen["requests"][1].content)["chat_template_kwargs"]["enable_thinking"] is True
    # hosted APIs never get llama.cpp's template switches
    assert ProviderRouter(settings(local_thinking="off")).providers["openai"].default_template_kwargs == {}


async def test_reasoning_settings_are_part_of_the_cache_key():
    from app.cache import exact_fingerprint

    a = ChatCompletionRequest(model="qwen3", messages=[{"role": "user", "content": "hi"}])
    b = ChatCompletionRequest(model="qwen3", messages=[{"role": "user", "content": "hi"}], reasoning_effort="high")
    assert exact_fingerprint(a) != exact_fingerprint(b)


async def test_discovery_retries_when_the_server_starts_after_the_gateway():
    up = {"yes": False}

    def handler(request):
        if not up["yes"]:
            raise httpx.ConnectError("refused")
        return fake_server().handle_request(request)

    r = ProviderRouter(settings(local_base_url="http://ollama.test/v1"))
    r.providers["local"].client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await r.discover()
    assert r.local_models == []
    up["yes"] = True
    await r.refresh(every=3600)  # too soon: no retry
    assert r.local_models == []
    await r.refresh(every=0)
    assert r.local_models == ["llama3.2", "qwen2.5:7b"]
    assert r.resolve("llama3.2")[0].name == "local"
