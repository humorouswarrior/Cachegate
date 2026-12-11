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
    default_provider: Literal["mock", "openai", "anthropic"] = "mock"
    openai_api_key: str | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    anthropic_api_key: str | None = None
    upstream_timeout_seconds: float = 120.0
    mock_latency_ms: int = 800

    # --- semantic cache ---
    cache_enabled: bool = True
    cache_ttl_seconds: int = 60 * 60 * 24
    embedding_backend: Literal["hash", "openai"] = "hash"
    embedding_model: str = "text-embedding-3-small"
    # When unset, a sensible default for the chosen embedding backend is used.
    semantic_threshold: float | None = None

    # --- tenant defaults (applied when a tenant is created without explicit limits) ---
    default_rpm: int = 60
    default_daily_token_limit: int = 500_000

    # --- metering ---
    usage_retention_days: int = 90
    events_max_len: int = 1000

    @field_validator("semantic_threshold", "openai_api_key", "anthropic_api_key", mode="before")
    @classmethod
    def _blank_is_none(cls, v):
        return None if isinstance(v, str) and not v.strip() else v

    @property
    def effective_semantic_threshold(self) -> float:
        if self.semantic_threshold is not None:
            return self.semantic_threshold
        # Hash embeddings are lexical, so paraphrases score lower than with a neural model.
        return 0.80 if self.embedding_backend == "hash" else 0.92


@lru_cache
def get_settings() -> Settings:
    return Settings()
