"""OpenAI-compatible request/response models plus admin API payloads."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ContentPart(BaseModel):
    model_config = ConfigDict(extra="allow")
    type: str
    text: str | None = None


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="allow")
    role: Literal["system", "developer", "user", "assistant"]
    content: str | list[ContentPart]

    def text(self) -> str:
        if isinstance(self.content, str):
            return self.content
        return "\n".join(p.text or "" for p in self.content if p.type == "text")


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str
    messages: list[ChatMessage] = Field(min_length=1)
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, ge=0, le=1)
    max_tokens: int | None = Field(default=None, ge=1, le=128_000)
    max_completion_tokens: int | None = Field(default=None, ge=1, le=128_000)
    stop: str | list[str] | None = None
    stream: bool = False
    user: str | None = None
    tools: list[Any] | None = None
    # Reasoning controls, forwarded to OpenAI-compatible servers. reasoning_effort is OpenAI's own parameter;
    # chat_template_kwargs is how llama.cpp and vLLM switch thinking off, e.g. {"enable_thinking": false}.
    reasoning_effort: Literal["none", "minimal", "low", "medium", "high"] | None = None
    chat_template_kwargs: dict[str, Any] | None = None

    @field_validator("tools")
    @classmethod
    def _no_tools(cls, v: list[Any] | None) -> list[Any] | None:
        if v:
            raise ValueError("tool calling is not supported by this gateway yet")
        return v

    @property
    def output_limit(self) -> int | None:
        return self.max_completion_tokens or self.max_tokens


class Usage(BaseModel):
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


# ---------- admin ----------


class TenantCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    rpm: int | None = Field(default=None, ge=1, le=100_000)
    daily_token_limit: int | None = Field(default=None, ge=1)


class TenantUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    rpm: int | None = Field(default=None, ge=1, le=100_000)
    daily_token_limit: int | None = Field(default=None, ge=1)


class KeyCreate(BaseModel):
    label: str = Field(default="default", max_length=100)
