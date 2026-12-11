import numpy as np
import pytest

from app.cache import exact_fingerprint, split_for_semantic
from app.config import Settings
from app.embeddings import HashEmbedder, cosine
from app.pricing import cost_usd, price_for
from app.providers import ProviderRouter
from app.schemas import ChatCompletionRequest

THRESHOLD = Settings(_env_file=None).effective_semantic_threshold
emb = HashEmbedder()


def sim(a: str, b: str) -> float:
    return cosine(emb.embed_sync(a), emb.embed_sync(b))


def test_embedding_is_unit_norm_and_deterministic():
    v1, v2 = emb.embed_sync("hello world"), emb.embed_sync("hello world")
    assert np.allclose(v1, v2)
    assert abs(np.linalg.norm(v1) - 1) < 1e-5
    assert v1.dtype == np.float32 and v1.shape == (512,)


def test_empty_text_embeds_to_zero_vector():
    assert not emb.embed_sync("???").any()


@pytest.mark.parametrize(
    "a,b",
    [
        ("What is the capital of France?", "what is the capital of france"),
        ("What is the capital of France?", "What's the capital city of France?"),
        ("Explain Redis sorted sets", "Can you explain sorted sets in Redis?"),
        ("How do I reverse a list in Python?", "how to reverse a list in python"),
    ],
)
def test_paraphrases_clear_threshold(a, b):
    assert sim(a, b) >= THRESHOLD


@pytest.mark.parametrize(
    "a,b",
    [
        ("What is the capital of France?", "What is the capital of Germany?"),
        ("Explain Redis sorted sets", "Explain Python decorators"),
        ("Write a haiku about the ocean", "Write a haiku about the mountains"),
    ],
)
def test_different_questions_stay_below_threshold(a, b):
    assert sim(a, b) < THRESHOLD


def req(**kw) -> ChatCompletionRequest:
    base = {"model": "mock-large", "messages": [{"role": "user", "content": "hi"}]}
    base.update(kw)
    return ChatCompletionRequest(**base)


def test_exact_fingerprint_ignores_whitespace_but_not_params():
    a = req(messages=[{"role": "user", "content": " hi  "}])
    assert exact_fingerprint(a) == exact_fingerprint(req())
    assert exact_fingerprint(req(temperature=0.2)) != exact_fingerprint(req())
    assert exact_fingerprint(req(model="mock-small")) != exact_fingerprint(req())


def test_semantic_context_includes_system_prompt_and_history():
    plain = split_for_semantic(req())
    with_sys = split_for_semantic(req(messages=[{"role": "system", "content": "be terse"}, {"role": "user", "content": "hi"}]))
    assert plain[1] == with_sys[1] == "hi"
    assert plain[0] != with_sys[0]
    assert split_for_semantic(req(messages=[{"role": "assistant", "content": "x"}])) is None


def test_content_parts_are_flattened():
    r = req(messages=[{"role": "user", "content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}])
    assert r.messages[0].text() == "a\nb"


def test_pricing():
    assert price_for("gpt-4o-mini") == (0.15, 0.60)
    assert price_for("gpt-4o-2024-08-06") == price_for("gpt-4o")  # longest-prefix match
    assert price_for("unknown-model") == (0.0, 0.0)
    assert cost_usd("mock-large", 1_000_000, 1_000_000) == pytest.approx(18.0)


def test_routing():
    r = ProviderRouter(Settings(_env_file=None, default_provider="mock"))
    assert r.resolve("mock-small")[0].name == "mock"
    assert r.resolve("gpt-4o-mini") == (r.providers["openai"], "gpt-4o-mini")
    assert r.resolve("claude-haiku-5-5")[0].name == "anthropic"
    assert r.resolve("openai/llama-3.1-8b") == (r.providers["openai"], "llama-3.1-8b")
    assert r.resolve("anthropic/claude-x")[1] == "claude-x"
    assert r.resolve("some-local-model")[0].name == "mock"
    # only configured providers are listed
    assert {m["owned_by"] for m in r.models()} == {"mock"}
