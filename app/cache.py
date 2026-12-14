"""Two-tier response cache: exact match, then semantic match via Redis vector search.

Exact tier
    ``cache:exact:{tenant}:{sha256(canonical request)}`` -> JSON entry, with TTL.

Semantic tier
    Each entry is a HASH ``cache:sem:{backend}{dim}:{id}`` indexed by the Redis Query
    Engine (HNSW, cosine). The *last user message* is embedded. Everything else that
    shapes the answer (model, system prompt, earlier turns, sampling params) is folded into
    a ``ctx`` tag, and KNN search is filtered by tenant + ctx. So a semantic hit only ever
    replaces a response produced in the same conversational context for the same tenant.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any

import numpy as np
from redis.asyncio import Redis
from redis.commands.search.field import TagField, VectorField
from redis.commands.search.index_definition import IndexDefinition, IndexType
from redis.commands.search.query import Query
from redis.exceptions import ResponseError

from .embeddings import Embedder
from .schemas import ChatCompletionRequest

log = logging.getLogger(__name__)


def _tag(value: str) -> str:
    """Escape a value for use inside a TAG query ``{...}``."""
    return "".join(c if c.isalnum() or c == "_" else "\\" + c for c in value)


def _sha(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _params(req: ChatCompletionRequest) -> dict:
    return {
        "model": req.model,
        "temperature": req.temperature,
        "top_p": req.top_p,
        "max_tokens": req.output_limit,
        "stop": req.stop,
        "reasoning": [req.reasoning_effort, req.chat_template_kwargs],
    }


def exact_fingerprint(req: ChatCompletionRequest) -> str:
    msgs = [{"role": m.role, "content": m.text().strip()} for m in req.messages]
    return _sha({"p": _params(req), "m": msgs})


def split_for_semantic(req: ChatCompletionRequest) -> tuple[str, str] | None:
    """Return (context_hash, query_text), or None if the request doesn't end in a user turn."""
    last = req.messages[-1]
    if last.role != "user":
        return None
    prior = [{"role": m.role, "content": m.text().strip()} for m in req.messages[:-1]]
    return _sha({"p": _params(req), "m": prior})[:32], last.text()


@dataclass
class CacheHit:
    kind: str  # "exact" | "semantic"
    entry: dict
    similarity: float


class SemanticCache:
    def __init__(self, redis_bin: Redis, embedder: Embedder, ttl: int, threshold: float):
        self.r = redis_bin
        self.embedder = embedder
        self.ttl = ttl
        self.threshold = threshold
        self.ns = f"{embedder.name}{embedder.dim}"
        self.index = f"idx:semcache:{self.ns}"
        self.prefix = f"cache:sem:{self.ns}:"

    async def ensure_index(self) -> None:
        try:
            await self.r.ft(self.index).info()
            return
        except ResponseError:
            pass
        schema = (
            TagField("tenant"),
            TagField("ctx"),
            VectorField(
                "embedding",
                "HNSW",
                {"TYPE": "FLOAT32", "DIM": self.embedder.dim, "DISTANCE_METRIC": "COSINE"},
            ),
        )
        try:
            await self.r.ft(self.index).create_index(
                schema, definition=IndexDefinition(prefix=[self.prefix], index_type=IndexType.HASH)
            )
            log.info("created vector index %s", self.index)
        except ResponseError as e:  # another replica won the race
            if "already exists" not in str(e).lower():
                raise

    async def lookup(self, tenant_id: str, req: ChatCompletionRequest, semantic: bool = True) -> CacheHit | None:
        raw = await self.r.get(f"cache:exact:{tenant_id}:{exact_fingerprint(req)}")
        if raw:
            return CacheHit("exact", json.loads(raw), 1.0)
        if not semantic:
            return None
        split = split_for_semantic(req)
        if split is None:
            return None
        ctx, text = split
        vec = await self.embedder.embed(text)
        q = (
            Query(f"(@tenant:{{{_tag(tenant_id)}}} @ctx:{{{ctx}}})=>[KNN 1 @embedding $vec AS dist]")
            .return_fields("dist", "entry")
            .sort_by("dist")
            .dialect(2)
        )
        res = await self.r.ft(self.index).search(q, query_params={"vec": vec.astype(np.float32).tobytes()})
        if not res.docs:
            return None
        doc = res.docs[0]
        similarity = 1.0 - float(doc.dist)
        if similarity < self.threshold:
            return None
        entry = doc.entry
        if isinstance(entry, bytes):
            entry = entry.decode()
        return CacheHit("semantic", json.loads(entry), similarity)

    async def store(self, tenant_id: str, req: ChatCompletionRequest, entry: dict) -> None:
        payload = json.dumps(entry)
        await self.r.set(f"cache:exact:{tenant_id}:{exact_fingerprint(req)}", payload, ex=self.ttl)
        split = split_for_semantic(req)
        if split is None:
            return
        ctx, text = split
        vec = await self.embedder.embed(text)
        key = self.prefix + uuid.uuid4().hex
        async with self.r.pipeline(transaction=True) as p:
            p.hset(
                key,
                mapping={
                    "tenant": tenant_id,
                    "ctx": ctx,
                    "prompt": text[:2000],
                    "entry": payload,
                    "created_at": time.time(),
                    "embedding": vec.astype(np.float32).tobytes(),
                },
            )
            p.expire(key, self.ttl)
            await p.execute()

    async def purge_tenant(self, tenant_id: str) -> int:
        n = 0
        async for k in self.r.scan_iter(match=f"cache:exact:{tenant_id}:*", count=500):
            n += await self.r.delete(k)
        while True:
            res = await self.r.ft(self.index).search(
                Query(f"@tenant:{{{_tag(tenant_id)}}}").no_content().paging(0, 500).dialect(2)
            )
            if not res.docs:
                break
            n += await self.r.delete(*[d.id for d in res.docs])
        return n

    async def size(self) -> int:
        try:
            info = await self.r.ft(self.index).info()
        except ResponseError:
            return 0
        v = info.get("num_docs", info.get(b"num_docs", 0))
        return int(v.decode() if isinstance(v, bytes) else v)
