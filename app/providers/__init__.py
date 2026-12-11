"""Provider registry and model routing.

Routing rules, in order:
  1. ``provider/model`` (e.g. ``openai/gpt-4o-mini``, ``anthropic/claude-haiku-5-5``)
  2. ``mock-*`` -> mock, ``gpt-*`` / ``o1`` / ``o3`` / ``o4`` -> openai, ``claude-*`` -> anthropic
  3. anything else -> DEFAULT_PROVIDER
"""

from __future__ import annotations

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
        }
        self.configured = {
            "mock": True,
            "openai": bool(settings.openai_api_key),
            "anthropic": bool(settings.anthropic_api_key),
        }

    def resolve(self, model: str) -> tuple[Provider, str]:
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

    def models(self) -> list[dict]:
        from ..pricing import PRICES

        owner = {"mock": "mock", "gpt": "openai", "cla": "anthropic"}
        out = []
        for m in PRICES:
            p = owner.get(m[:3], "openai") if not m.startswith("mock") else "mock"
            if self.configured.get(p):
                out.append({"id": m, "object": "model", "owned_by": p})
        return out
