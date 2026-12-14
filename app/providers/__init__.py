"""Provider registry and model routing.

Routing rules, in order:
  0. a model id a server offers, exactly as it offers it (so Groq's ``openai/gpt-oss-20b`` isn't split)
  1. ``provider/model`` (e.g. ``openai/gpt-4o-mini``, ``anthropic/claude-haiku-5-5``, ``local/llama3.2``)
  2. ``mock-*`` -> mock, ``gpt-*`` / ``o1`` / ``o3`` / ``o4`` -> openai, ``claude-*`` -> anthropic
  3. anything else -> DEFAULT_PROVIDER
"""

from __future__ import annotations

import time

from ..config import Settings
from .anthropic_provider import AnthropicProvider
from .base import Completion, Provider, ProviderError
from .mock import MockProvider
from .openai_compat import OpenAICompatProvider

__all__ = ["Completion", "Provider", "ProviderError", "ProviderRouter"]


class ProviderRouter:
    def __init__(self, settings: Settings):
        self.default = settings.default_provider
        self.providers: dict[str, Provider] = {
            "mock": MockProvider(settings.mock_latency_ms),
            "openai": OpenAICompatProvider(settings.openai_api_key, settings.openai_base_url, settings.upstream_timeout_seconds),
            "anthropic": AnthropicProvider(settings.anthropic_api_key, settings.upstream_timeout_seconds),
            "local": OpenAICompatProvider(
                settings.local_api_key,
                settings.local_base_url or "http://localhost:11434/v1",
                settings.upstream_timeout_seconds,
                name="local",
                require_key=False,
                # the switches llama.cpp and vLLM chat templates understand (gpt-oss can't stop thinking, only think less)
                default_template_kwargs={"enable_thinking": False, "reasoning_effort": "low"}
                if settings.local_thinking == "off"
                else None,
            ),
        }
        self.configured = {
            "mock": True,
            "openai": bool(settings.openai_api_key),
            "anthropic": bool(settings.anthropic_api_key),
            "local": bool(settings.local_base_url),
        }
        self.local_models: list[str] = [m.strip() for m in settings.local_models.split(",") if m.strip()]
        self.openai_models: list[str] = [m.strip() for m in settings.openai_models.split(",") if m.strip()]
        # a hosted OpenAI-compatible API other than OpenAI itself: its models are worth listing and routing by id
        self._discover_openai = "api.openai.com" not in settings.openai_base_url
        self._last_try = 0.0

    def _missing(self) -> bool:
        return (self.configured["local"] and not self.local_models) or (
            self.configured["openai"] and self._discover_openai and not self.openai_models
        )

    async def discover(self) -> None:
        """Read the servers' model lists (unless LOCAL_MODELS / OPENAI_MODELS name them)."""
        self._last_try = time.monotonic()
        if self.configured["local"] and not self.local_models:
            self.local_models = await self.providers["local"].list_models()
        if self.configured["openai"] and self._discover_openai and not self.openai_models:
            self.openai_models = await self.providers["openai"].list_models()

    async def refresh(self, every: float = 30.0) -> None:
        """Retry discovery if a server wasn't reachable yet (it may start after the gateway), at most every `every` s."""
        if self._missing() and time.monotonic() - self._last_try >= every:
            await self.discover()

    def resolve(self, model: str) -> tuple[Provider, str]:
        if self.configured["local"] and model in self.local_models:
            return self.providers["local"], model
        if self.configured["openai"] and model in self.openai_models:
            return self.providers["openai"], model
        if "/" in model:
            prefix, rest = model.split("/", 1)
            if prefix in self.providers:
                return self.providers[prefix], rest
        if model.startswith("mock"):
            return self.providers["mock"], model
        if model.startswith(("gpt-", "o1", "o3", "o4", "chatgpt-")):
            return self.providers["openai"], model
        if model.startswith("claude-"):
            return self.providers["anthropic"], model
        return self.providers[self.default], model

    def models(self, allowed: dict[str, None] | set[str] | None = None) -> list[dict]:
        out = self._all_models()
        if not allowed:
            return out
        order = list(allowed)  # keep the order the allowlist gives (the first is the default in the playground)
        return sorted((m for m in out if m["id"] in allowed), key=lambda m: order.index(m["id"]))

    def _all_models(self) -> list[dict]:
        from ..pricing import PRICES

        owner = {"mock": "mock", "gpt": "openai", "cla": "anthropic"}
        out = []
        for m in PRICES:
            p = owner.get(m[:3], "openai") if not m.startswith("mock") else "mock"
            if self.configured.get(p):
                out.append({"id": m, "object": "model", "owned_by": p})
        listed = {m["id"] for m in out}
        if self.configured["openai"]:
            out += [{"id": m, "object": "model", "owned_by": "openai"} for m in self.openai_models if m not in listed]
        if self.configured["local"]:
            out += [{"id": m, "object": "model", "owned_by": "local"} for m in self.local_models]
        return out
