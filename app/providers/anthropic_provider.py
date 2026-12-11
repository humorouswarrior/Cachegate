"""Anthropic Claude via the official SDK, translated to and from the OpenAI chat format."""

from __future__ import annotations

from collections.abc import AsyncIterator

import anthropic

from ..schemas import ChatCompletionRequest
from .base import Completion, ProviderError

_FINISH = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length", "refusal": "content_filter"}
DEFAULT_MAX_TOKENS = 4096


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, api_key: str | None, timeout: float):
        self.client = anthropic.AsyncAnthropic(api_key=api_key, timeout=timeout) if api_key else None

    def _params(self, req: ChatCompletionRequest, model: str) -> dict:
        if self.client is None:
            raise ProviderError(503, "Anthropic provider is not configured (set ANTHROPIC_API_KEY)", self.name)
        system = "\n\n".join(m.text() for m in req.messages if m.role in ("system", "developer"))
        messages = [{"role": m.role, "content": m.text()} for m in req.messages if m.role in ("user", "assistant")]
        if not messages:
            raise ProviderError(400, "at least one user message is required", self.name)
        params: dict = {"model": model, "max_tokens": req.output_limit or DEFAULT_MAX_TOKENS, "messages": messages}
        if system:
            params["system"] = system
        if req.stop:
            params["stop_sequences"] = [req.stop] if isinstance(req.stop, str) else req.stop
        # temperature/top_p are intentionally not forwarded: current Claude models reject them.
        return params

    @staticmethod
    def _wrap(e: Exception) -> ProviderError:
        if isinstance(e, anthropic.APIStatusError):
            status = e.status_code if e.status_code in (400, 404, 413, 422, 429) else 502
            return ProviderError(status, f"upstream error {e.status_code}: {e.message}", "anthropic")
        return ProviderError(502, f"upstream connection error: {e}", "anthropic")

    @staticmethod
    def _to_completion(msg, model: str) -> Completion:
        text = "".join(b.text for b in msg.content if b.type == "text")
        return Completion(
            text,
            _FINISH.get(msg.stop_reason or "end_turn", "stop"),
            msg.usage.input_tokens,
            msg.usage.output_tokens,
            msg.model or model,
        )

    async def complete(self, req: ChatCompletionRequest, model: str) -> Completion:
        params = self._params(req, model)
        try:
            msg = await self.client.messages.create(**params)
        except anthropic.APIError as e:
            raise self._wrap(e) from e
        return self._to_completion(msg, model)

    async def stream(self, req: ChatCompletionRequest, model: str) -> AsyncIterator[str | Completion]:
        params = self._params(req, model)
        try:
            async with self.client.messages.stream(**params) as stream:
                async for text in stream.text_stream:
                    yield text
                msg = await stream.get_final_message()
        except anthropic.APIError as e:
            raise self._wrap(e) from e
        yield self._to_completion(msg, model)
