"""A deterministic offline provider, so the gateway can be developed, tested and demoed
without any LLM API key. It simulates upstream latency so cache savings are visible."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator

from ..schemas import ChatCompletionRequest
from .base import Completion, ProviderError, approx_tokens

_SENTENCES = [
    "Caching responses at the gateway avoids paying twice for the same answer.",
    "Redis keeps the hot path fast because every lookup stays in memory.",
    "A semantic cache matches prompts by meaning rather than by exact text.",
    "Rate limits protect both your budget and the upstream provider.",
    "Usage metering turns raw token counts into numbers a finance team understands.",
    "Streaming lets clients render tokens as soon as they are generated.",
    "Vector search finds the nearest earlier prompt in a few milliseconds.",
    "Multi-tenant isolation means one customer never sees another customer's cache.",
]


class MockProvider:
    name = "mock"

    def __init__(self, latency_ms: int = 800):
        self.latency = latency_ms / 1000

    def _answer(self, req: ChatCompletionRequest, model: str) -> tuple[str, str]:
        prompt = req.messages[-1].text()
        if "[[mock:error]]" in prompt:
            raise ProviderError(502, "mock upstream failure (requested by prompt)", "mock")
        seed = int.from_bytes(hashlib.sha256(prompt.encode()).digest()[:4], "big")
        n = 2 + seed % 4
        body = " ".join(_SENTENCES[(seed + i) % len(_SENTENCES)] for i in range(n))
        text = f'[{model}] You asked: "{prompt.strip()[:200]}". {body}'
        finish = "stop"
        limit = req.output_limit
        if limit and approx_tokens(text) > limit:
            text = text[: limit * 4]
            finish = "length"
        return text, finish

    def _prompt_tokens(self, req: ChatCompletionRequest) -> int:
        return sum(approx_tokens(m.text()) + 4 for m in req.messages)

    async def complete(self, req: ChatCompletionRequest, model: str) -> Completion:
        text, finish = self._answer(req, model)
        await asyncio.sleep(self.latency)
        return Completion(text, finish, self._prompt_tokens(req), approx_tokens(text), model)

    async def stream(self, req: ChatCompletionRequest, model: str) -> AsyncIterator[str | Completion]:
        text, finish = self._answer(req, model)
        words = text.split(" ")
        delay = self.latency / max(len(words), 1)
        for i, w in enumerate(words):
            await asyncio.sleep(delay)
            yield w if i == 0 else " " + w
        yield Completion(text, finish, self._prompt_tokens(req), approx_tokens(text), model)
