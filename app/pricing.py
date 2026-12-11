"""Per-model list prices in USD per 1M tokens (input, output).

Used to meter spend and to compute how much the cache saved. Prices change, so treat this
table as a default: override or extend it with the PRICING_JSON env var, e.g.
PRICING_JSON='{"my-model": [0.5, 1.5]}'.
"""

from __future__ import annotations

import json
import os

PRICES: dict[str, tuple[float, float]] = {
    # mock models, priced like real ones so the dashboard shows meaningful savings
    "mock-small": (0.15, 0.60),
    "mock-large": (3.00, 15.00),
    # OpenAI
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1": (2.00, 8.00),
    # Anthropic
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}

if os.environ.get("PRICING_JSON"):
    PRICES.update({k: tuple(v) for k, v in json.loads(os.environ["PRICING_JSON"]).items()})


def price_for(model: str) -> tuple[float, float]:
    if model in PRICES:
        return PRICES[model]
    # longest known prefix, so dated variants like gpt-4o-2024-08-06 still price
    best = max((k for k in PRICES if model.startswith(k)), key=len, default=None)
    return PRICES[best] if best else (0.0, 0.0)


def cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    pin, pout = price_for(model)
    return (prompt_tokens * pin + completion_tokens * pout) / 1_000_000
