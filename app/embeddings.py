"""Text embeddings for the semantic cache.

Two backends:

* ``hash`` (default): a local, dependency-free embedder using signed feature hashing of
  word unigrams, word bigrams and character trigrams. It needs no model download or API
  key, so the gateway works fully offline. It captures lexical similarity (reworded or
  re-ordered prompts, typos, filler words) but not deep paraphrase.
* ``openai``: calls an OpenAI-compatible ``/embeddings`` endpoint for neural embeddings.
"""

from __future__ import annotations

import hashlib
import re
from typing import Protocol

import httpx
import numpy as np

_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    "a an the is are was were be been am do does did of to in on at for by with and or "
    "please can could would you me my i it this that what's whats tell give us".split()
)
_CONTRACTIONS = {"what's": "what is", "how's": "how is", "who's": "who is", "it's": "it is"}


class Embedder(Protocol):
    name: str
    dim: int

    async def embed(self, text: str) -> np.ndarray: ...


def _normalize_tokens(text: str) -> list[str]:
    text = text.lower()
    for k, v in _CONTRACTIONS.items():
        text = text.replace(k, v)
    tokens = []
    for w in _WORD.findall(text):
        if w in _STOP:
            continue
        # tiny stemmer: plural / -ing / -ed
        for suf in ("ing", "ed", "es", "s"):
            if len(w) > 4 and w.endswith(suf):
                w = w[: -len(suf)]
                break
        tokens.append(w)
    return tokens


def _bucket(feature: str, dim: int) -> tuple[int, float]:
    h = hashlib.blake2b(feature.encode(), digest_size=8).digest()
    n = int.from_bytes(h, "little")
    return n % dim, (1.0 if (n >> 63) & 1 else -1.0)


class HashEmbedder:
    name = "hash"

    def __init__(self, dim: int = 512):
        self.dim = dim

    def embed_sync(self, text: str) -> np.ndarray:
        vec = np.zeros(self.dim, dtype=np.float32)
        tokens = _normalize_tokens(text)
        feats: list[tuple[str, float]] = [("w:" + t, 1.0) for t in tokens]
        feats += [(f"b:{a}_{b}", 0.5) for a, b in zip(tokens, tokens[1:], strict=False)]
        for t in tokens:
            padded = f"#{t}#"
            feats += [("c:" + padded[i : i + 3], 0.25) for i in range(len(padded) - 2)]
        for f, w in feats:
            idx, sign = _bucket(f, self.dim)
            vec[idx] += sign * w
        norm = np.linalg.norm(vec)
        return vec / norm if norm > 0 else vec

    async def embed(self, text: str) -> np.ndarray:
        return self.embed_sync(text)


class OpenAIEmbedder:
    name = "openai"

    def __init__(self, api_key: str, base_url: str, model: str, dim: int = 1536):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.dim = dim
        self._client = httpx.AsyncClient(timeout=30)

    async def embed(self, text: str) -> np.ndarray:
        resp = await self._client.post(
            f"{self.base_url}/embeddings",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={"model": self.model, "input": text, "dimensions": self.dim},
        )
        resp.raise_for_status()
        vec = np.asarray(resp.json()["data"][0]["embedding"], dtype=np.float32)
        return vec / (np.linalg.norm(vec) or 1.0)


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b) / ((np.linalg.norm(a) * np.linalg.norm(b)) or 1.0))
