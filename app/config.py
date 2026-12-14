"""Runtime configuration, loaded from environment variables (and an optional .env file)."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- core ---
    redis_url: str = "redis://localhost:6379/0"
    admin_api_key: str = Field(default="dev-admin-key", min_length=8)
    log_level: str = "INFO"

    # --- providers ---
    default_provider: Literal["mock", "openai", "anthropic", "local"] = "mock"
    openai_api_key: str | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    # Comma-separated model names to list and route to OPENAI_BASE_URL. When empty and the base URL isn't
    # OpenAI's own (Groq, OpenRouter, Together...), they are read from that API at start-up.
    openai_models: str = ""
    anthropic_api_key: str | None = None
    # Open-source models on your own server: any OpenAI-compatible endpoint that needs no key, such as
    # Ollama (http://localhost:11434/v1), llama.cpp's llama-server (http://localhost:8080/v1), vLLM or LM Studio.
    local_base_url: str | None = None
    local_api_key: str | None = None  # only if your server requires one (vLLM --api-key, a proxy)
    # Comma-separated model names to list in /v1/models; when empty they are read from the server at start-up.
    local_models: str = ""
    # "off": ask local reasoning models (Qwen3, gpt-oss, DeepSeek-R1, Gemma) not to think, unless a request says
    # otherwise. Their thinking counts against max_tokens and can leave no room for the answer.
    local_thinking: Literal["default", "off"] = "default"
    upstream_timeout_seconds: float = 120.0
    mock_latency_ms: int = 800

    # --- semantic cache ---
    cache_enabled: bool = True
    cache_ttl_seconds: int = 60 * 60 * 24
    embedding_backend: Literal["hash", "openai", "local"] = "hash"
    embedding_model: str = "text-embedding-3-small"
    # EMBEDDING_BACKEND=local: an open-source embedding model on the local server (LOCAL_BASE_URL),
    # e.g. Ollama's nomic-embed-text, or a GGUF model served by llama-server --embeddings.
    local_embedding_model: str = "nomic-embed-text"
    # Where the embedding model runs, if not on LOCAL_BASE_URL (llama.cpp serves embeddings from a separate
    # `llama-server --embeddings` process; Ollama serves both from one URL).
    local_embedding_base_url: str | None = None
    # When unset, a sensible default for the chosen embedding backend is used.
    semantic_threshold: float | None = None

    # --- tenant defaults (applied when a tenant is created without explicit limits) ---
    default_rpm: int = 60
    default_daily_token_limit: int = 500_000

    # --- hosting controls ---
    # Comma-separated model ids that may be called (and are listed); empty = every configured model.
    allowed_models: str = ""
    # Upstream tokens per UTC day across all tenants (cache hits are free and still served); 0 = no cap.
    global_daily_token_limit: int = 0

    # --- public demo: visitors get their own short-lived key from POST /demo/key ---
    demo_signup: bool = False
    demo_rpm: int = 10
    demo_daily_token_limit: int = 20_000
    demo_key_ttl_hours: int = 24
    demo_keys_per_ip_per_day: int = 5

    @property
    def allowed_model_set(self) -> dict[str, None]:
        """The allowlist as an ordered set (a dict keeps insertion order)."""
        return dict.fromkeys(m.strip() for m in self.allowed_models.split(",") if m.strip())

    # --- metering ---
    usage_retention_days: int = 90
    events_max_len: int = 1000

    @field_validator(
        "semantic_threshold",
        "openai_api_key",
        "anthropic_api_key",
        "local_base_url",
        "local_api_key",
        "local_embedding_base_url",
        mode="before",
    )
    @classmethod
    def _blank_is_none(cls, v):
        return None if isinstance(v, str) and not v.strip() else v

    @property
    def effective_semantic_threshold(self) -> float:
        if self.semantic_threshold is not None:
            return self.semantic_threshold
        # Hash embeddings are lexical, so paraphrases score lower than with a neural model. Open-source embedding
        # models spread scores less than OpenAI's, so their default sits a little lower.
        return {"hash": 0.80, "openai": 0.92, "local": 0.88}[self.embedding_backend]


@lru_cache
def get_settings() -> Settings:
    return Settings()
