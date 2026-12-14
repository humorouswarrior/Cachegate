"""Any OpenAI-compatible Chat Completions API: OpenAI itself, or Groq, OpenRouter, Together and others
via OPENAI_BASE_URL. The same adapter, named "local" and with no key required, talks to open-source models
on your own server: Ollama, llama.cpp's llama-server, vLLM, LM Studio (LOCAL_BASE_URL)."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator

import httpx

from ..schemas import ChatCompletionRequest
from .base import Completion, ProviderError, approx_tokens

log = logging.getLogger(__name__)


class OpenAICompatProvider:
    def __init__(
        self,
        api_key: str | None,
        base_url: str,
        timeout: float,
        name: str = "openai",
        require_key: bool = True,
        default_template_kwargs: dict | None = None,
    ):
        self.name = name
        self.default_template_kwargs = default_template_kwargs or {}
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.require_key = require_key
        self.client = httpx.AsyncClient(timeout=timeout)

    def _body(self, req: ChatCompletionRequest, model: str, stream: bool) -> dict:
        body: dict = {
            "model": model,
            "messages": [{"role": m.role, "content": m.text()} for m in req.messages],
            "stream": stream,
        }
        for f in ("temperature", "top_p", "stop", "user", "max_tokens", "max_completion_tokens", "reasoning_effort"):
            v = getattr(req, f)
            if v is not None:
                body[f] = v
        kwargs = {**self.default_template_kwargs, **(req.chat_template_kwargs or {})}
        if kwargs:
            body["chat_template_kwargs"] = kwargs
        if stream:
            body["stream_options"] = {"include_usage": True}
        return body

    def _headers(self) -> dict:
        if self.api_key:
            return {"Authorization": f"Bearer {self.api_key}"}
        if self.require_key:
            raise ProviderError(503, "OpenAI provider is not configured (set OPENAI_API_KEY)", self.name)
        return {}  # a local server needs no key

    async def list_models(self) -> list[str]:
        """Model ids the server offers (GET /models), for /v1/models. Empty if it can't be reached."""
        try:
            resp = await self.client.get(f"{self.base_url}/models", headers=self._headers(), timeout=5)
            resp.raise_for_status()
            return [m["id"] for m in resp.json().get("data", []) if m.get("id")]
        except (httpx.HTTPError, ValueError, KeyError, ProviderError) as e:
            log.warning("%s: could not read the model list from %s (%s); will retry", self.name, self.base_url, e)
            return []

    def _err(self, resp: httpx.Response) -> ProviderError:
        try:
            msg = resp.json().get("error", {}).get("message") or resp.text
        except ValueError:
            msg = resp.text
        status = resp.status_code if resp.status_code in (400, 404, 413, 422, 429) else 502
        return ProviderError(status, f"upstream error {resp.status_code}: {msg[:500]}", self.name)

    def _conn_msg(self, e: Exception) -> str:
        hint = f" (is your local model server running at {self.base_url}?)" if self.name == "local" else ""
        return f"upstream connection error: {e}{hint}"

    async def complete(self, req: ChatCompletionRequest, model: str) -> Completion:
        try:
            resp = await self.client.post(
                f"{self.base_url}/chat/completions", headers=self._headers(), json=self._body(req, model, False)
            )
        except httpx.HTTPError as e:
            raise ProviderError(502, self._conn_msg(e), self.name) from e
        if resp.status_code >= 400:
            raise self._err(resp)
        data = resp.json()
        choice = data["choices"][0]
        usage = data.get("usage") or {}
        content = choice["message"].get("content") or ""
        return Completion(
            content,
            choice.get("finish_reason") or "stop",
            usage.get("prompt_tokens", 0),
            usage.get("completion_tokens", approx_tokens(content)),
            data.get("model", model),
        )

    async def stream(self, req: ChatCompletionRequest, model: str) -> AsyncIterator[str | Completion]:
        parts: list[str] = []
        finish, usage, used_model = "stop", {}, model
        try:
            async with self.client.stream(
                "POST", f"{self.base_url}/chat/completions", headers=self._headers(), json=self._body(req, model, True)
            ) as resp:
                if resp.status_code >= 400:
                    await resp.aread()
                    raise self._err(resp)
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    chunk = json.loads(data)
                    used_model = chunk.get("model", used_model)
                    if chunk.get("usage"):
                        usage = chunk["usage"]
                    for ch in chunk.get("choices", []):
                        delta = (ch.get("delta") or {}).get("content")
                        if delta:
                            parts.append(delta)
                            yield delta
                        if ch.get("finish_reason"):
                            finish = ch["finish_reason"]
        except httpx.HTTPError as e:
            raise ProviderError(502, self._conn_msg(e), self.name) from e
        text = "".join(parts)
        prompt_tokens = usage.get("prompt_tokens") or sum(approx_tokens(m.text()) for m in req.messages)
        yield Completion(text, finish, prompt_tokens, usage.get("completion_tokens") or approx_tokens(text), used_model)
