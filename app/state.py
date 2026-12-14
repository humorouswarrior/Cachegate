from __future__ import annotations

from dataclasses import dataclass

from redis.asyncio import Redis

from .cache import SemanticCache
from .config import Settings
from .embeddings import Embedder, HashEmbedder, LocalEmbedder, OpenAIEmbedder
from .providers import ProviderRouter
from .ratelimit import RateLimiter
from .tenants import TenantStore
from .usage import UsageMeter


@dataclass
class AppState:
    settings: Settings
    redis: Redis  # decode_responses=True
    redis_bin: Redis  # raw bytes, for vectors
    tenants: TenantStore
    limiter: RateLimiter
    cache: SemanticCache
    usage: UsageMeter
    router: ProviderRouter

    async def close(self) -> None:
        await self.redis.aclose()
        await self.redis_bin.aclose()


def build_embedder(s: Settings) -> Embedder:
    if s.embedding_backend == "openai":
        if not s.openai_api_key:
            raise RuntimeError("EMBEDDING_BACKEND=openai requires OPENAI_API_KEY")
        return OpenAIEmbedder(s.openai_api_key, s.openai_base_url, s.embedding_model)
    if s.embedding_backend == "local":
        url = s.local_embedding_base_url or s.local_base_url
        if not url:
            raise RuntimeError("EMBEDDING_BACKEND=local requires LOCAL_BASE_URL (your Ollama / llama.cpp / vLLM server)")
        return LocalEmbedder(url, s.local_embedding_model, s.local_api_key)
    return HashEmbedder()


async def build_state(s: Settings) -> AppState:
    redis = Redis.from_url(s.redis_url, decode_responses=True)
    redis_bin = Redis.from_url(s.redis_url, decode_responses=False)
    embedder = build_embedder(s)
    if isinstance(embedder, LocalEmbedder):
        await embedder.probe()  # the vector index needs the model's dimension
    cache = SemanticCache(redis_bin, embedder, s.cache_ttl_seconds, s.effective_semantic_threshold)
    await cache.ensure_index()
    router = ProviderRouter(s)
    await router.discover()
    return AppState(
        settings=s,
        redis=redis,
        redis_bin=redis_bin,
        tenants=TenantStore(redis, s),
        limiter=RateLimiter(redis),
        cache=cache,
        usage=UsageMeter(redis, s.usage_retention_days, s.events_max_len),
        router=router,
    )
