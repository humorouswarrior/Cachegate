"""Provider adapters, tested against fake upstreams (no network, no API keys)."""

import json

import anthropic
import httpx
import httpx2  # the Anthropic SDK's HTTP client
import pytest

from app.providers import Completion, ProviderError
from app.providers.anthropic_provider import AnthropicProvider
from app.providers.openai_compat import OpenAICompatProvider
from app.schemas import ChatCompletionRequest

pytestmark = pytest.mark.asyncio

REQ = ChatCompletionRequest(
    model="x",
    messages=[{"role": "system", "content": "be brief"}, {"role": "user", "content": "hello"}],
    temperature=0.3,
    max_tokens=50,
)


async def collect(gen):
    return [x async for x in gen]


# ---------- OpenAI-compatible ----------


def openai_provider(handler) -> OpenAICompatProvider:
    p = OpenAICompatProvider("sk-test", "https://upstream.test/v1", 10)
    p.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return p


async def test_openai_complete_forwards_params():
    seen = {}

    def handler(request: httpx.Request):
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "model": "gpt-4o-mini-2024",
                "choices": [{"message": {"role": "assistant", "content": "hi!"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 9, "completion_tokens": 2},
            },
        )

    c = await openai_provider(handler).complete(REQ, "gpt-4o-mini")
    assert c == Completion("hi!", "stop", 9, 2, "gpt-4o-mini-2024")
    assert seen["auth"] == "Bearer sk-test"
    assert seen["body"]["temperature"] == 0.3 and seen["body"]["max_tokens"] == 50
    assert seen["body"]["messages"][0] == {"role": "system", "content": "be brief"}


async def test_openai_stream():
    chunks = [
        {"model": "m", "choices": [{"delta": {"role": "assistant"}}]},
        {"model": "m", "choices": [{"delta": {"content": "Hel"}}]},
        {"model": "m", "choices": [{"delta": {"content": "lo"}, "finish_reason": "stop"}]},
        {"model": "m", "choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 2}},
    ]
    sse = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"

    def handler(request):
        assert json.loads(request.content)["stream_options"] == {"include_usage": True}
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    out = await collect(openai_provider(handler).stream(REQ, "m"))
    assert out[:2] == ["Hel", "lo"]
    assert out[-1] == Completion("Hello", "stop", 5, 2, "m")


async def test_openai_error_mapping():
    p = openai_provider(lambda r: httpx.Response(429, json={"error": {"message": "slow down"}}))
    with pytest.raises(ProviderError) as e:
        await p.complete(REQ, "m")
    assert e.value.status == 429 and "slow down" in e.value.message

    p = openai_provider(lambda r: httpx.Response(500, text="boom"))
    with pytest.raises(ProviderError) as e:
        await p.complete(REQ, "m")
    assert e.value.status == 502


async def test_openai_connection_error():
    def handler(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(ProviderError) as e:
        await openai_provider(handler).complete(REQ, "m")
    assert e.value.status == 502


# ---------- Anthropic ----------


def anthropic_provider(handler) -> AnthropicProvider:
    p = AnthropicProvider("sk-ant-test", 10)
    p.client = anthropic.AsyncAnthropic(
        api_key="sk-ant-test", http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)), max_retries=0
    )
    return p


MESSAGE = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "model": "claude-haiku-5-5",
    "content": [{"type": "text", "text": "Bonjour"}],
    "stop_reason": "end_turn",
    "stop_sequence": None,
    "usage": {"input_tokens": 12, "output_tokens": 3},
}


async def test_anthropic_complete_translates_request():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        seen["auth"] = request.headers.get("x-api-key") or request.headers["authorization"]
        return httpx2.Response(200, json=MESSAGE)

    c = await anthropic_provider(handler).complete(REQ, "claude-haiku-5-5")
    assert c == Completion("Bonjour", "stop", 12, 3, "claude-haiku-5-5")
    body = seen["body"]
    assert seen["auth"].endswith("sk-ant-test")
    assert body["system"] == "be brief"
    assert body["messages"] == [{"role": "user", "content": "hello"}]
    assert body["max_tokens"] == 50
    assert "temperature" not in body


async def test_anthropic_stream():
    events = [
        (
            "message_start",
            {
                "type": "message_start",
                "message": {**MESSAGE, "content": [], "stop_reason": None, "usage": {"input_tokens": 12, "output_tokens": 0}},
            },
        ),
        ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Bon"}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "jour"}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": "max_tokens", "stop_sequence": None},
                "usage": {"output_tokens": 3},
            },
        ),
        ("message_stop", {"type": "message_stop"}),
    ]
    sse = "".join(f"event: {n}\ndata: {json.dumps(d)}\n\n" for n, d in events)
    p = anthropic_provider(lambda r: httpx2.Response(200, text=sse, headers={"content-type": "text/event-stream"}))
    out = await collect(p.stream(REQ, "claude-haiku-5-5"))
    assert out[:2] == ["Bon", "jour"]
    assert out[-1] == Completion("Bonjour", "length", 12, 3, "claude-haiku-5-5")


async def test_anthropic_error_mapping():
    p = anthropic_provider(
        lambda r: httpx2.Response(400, json={"type": "error", "error": {"type": "invalid_request_error", "message": "bad model"}})
    )
    with pytest.raises(ProviderError) as e:
        await p.complete(REQ, "nope")
    assert e.value.status == 400 and "bad model" in e.value.message


async def test_anthropic_unconfigured():
    with pytest.raises(ProviderError) as e:
        await AnthropicProvider(None, 10).complete(REQ, "claude-haiku-5-5")
    assert e.value.status == 503
