"""Drop-in compatibility: the official OpenAI Python SDK talks to Cachegate unchanged."""

import httpx
import openai
import pytest

pytestmark = pytest.mark.asyncio


async def test_openai_sdk_roundtrip(client, admin_headers):
    key = (await client.post("/admin/tenants", json={"name": "sdk"}, headers=admin_headers)).json()["api_key"]
    oai = openai.AsyncOpenAI(
        api_key=key,
        base_url="http://test/v1",
        http_client=httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app)),
    )

    first = await oai.chat.completions.with_raw_response.create(
        model="mock-small", messages=[{"role": "user", "content": "How do I reverse a list in Python?"}]
    )
    assert first.headers["x-cache"] == "MISS"
    c1 = first.parse()
    assert c1.choices[0].message.content and c1.usage.total_tokens > 0

    second = await oai.chat.completions.with_raw_response.create(
        model="mock-small", messages=[{"role": "user", "content": "how to reverse a list in python"}]
    )
    assert second.headers["x-cache"] == "HIT-SEMANTIC"
    assert second.parse().choices[0].message.content == c1.choices[0].message.content

    stream = await oai.chat.completions.create(
        model="mock-small", stream=True, messages=[{"role": "user", "content": "How do I reverse a list in Python?"}]
    )
    text = ""
    async for chunk in stream:
        if chunk.choices and chunk.choices[0].delta.content:
            text += chunk.choices[0].delta.content
    assert text == c1.choices[0].message.content

    models = await oai.models.list()
    assert "mock-small" in [m.id for m in models.data]

    with pytest.raises(openai.AuthenticationError):
        bad = openai.AsyncOpenAI(
            api_key="cg_bad",
            base_url="http://test/v1",
            http_client=httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app)),
        )
        await bad.chat.completions.create(model="mock-small", messages=[{"role": "user", "content": "x"}])
