from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol

from ..schemas import ChatCompletionRequest


@dataclass
class Completion:
    content: str
    finish_reason: str
    prompt_tokens: int
    completion_tokens: int
    model: str


class ProviderError(Exception):
    def __init__(self, status: int, message: str, provider: str = ""):
        super().__init__(message)
        self.status = status
        self.message = message
        self.provider = provider


class Provider(Protocol):
    name: str

    async def complete(self, req: ChatCompletionRequest, model: str) -> Completion: ...

    def stream(self, req: ChatCompletionRequest, model: str) -> AsyncIterator[str | Completion]:
        """Yield text deltas, then exactly one final Completion (content = full text)."""
        ...


def approx_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4)
