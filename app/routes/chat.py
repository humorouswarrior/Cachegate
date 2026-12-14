"""OpenAI-compatible endpoints: /v1/chat/completions, /v1/models, /v1/usage."""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import JSONResponse, StreamingResponse

from ..cache import CacheHit
from ..deps import APIError, get_state, require_tenant
from ..pricing import cost_usd
from ..providers import Completion, ProviderError
from ..schemas import ChatCompletionRequest
from ..state import AppState
from ..tenants import AuthContext
from ..usage import UsageEvent

router = APIRouter(prefix="/v1", tags=["openai-compatible"])
log = logging.getLogger("cachegate.chat")


def _completion_body(cid: str, model: str, content: str, finish: str, pt: int, ct: int, meta: dict) -> dict:
    return {
        "id": cid,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": finish}],
        "usage": {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct},
        "cachegate": meta,
    }


def _chunk(cid: str, model: str, delta: dict, finish: str | None = None, usage: dict | None = None) -> str:
    body: dict = {
        "id": cid,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}] if usage is None else [],
    }
    if usage is not None:
        body["usage"] = usage
    return f"data: {json.dumps(body)}\n\n"


def _cache_flags(header: str | None) -> tuple[bool, bool]:
    """X-Cache-Control: no-cache (skip lookup) / no-store (skip write) / bypass (both)."""
    h = (header or "").lower()
    lookup = not ("no-cache" in h or "bypass" in h)
    store = not ("no-store" in h or "bypass" in h)
    return lookup, store


@router.post("/chat/completions")
async def chat_completions(
    req: ChatCompletionRequest,
    auth: AuthContext = Depends(require_tenant),
    state: AppState = Depends(get_state),
    x_cache_control: str | None = Header(default=None),
):
    t0 = time.perf_counter()
    tenant = auth.tenant

    # 1. rate limit (sliding window, shared across replicas)
    decision = await state.limiter.hit(tenant.id, tenant.rpm)
    rl_headers = {"X-RateLimit-Limit": str(decision.limit), "X-RateLimit-Remaining": str(decision.remaining)}
    if not decision.allowed:
        await state.usage.record_rate_limited(tenant.id)
        retry_s = max(1, -(-decision.retry_after_ms // 1000))
        raise APIError(
            429,
            f"Rate limit of {tenant.rpm} requests/minute exceeded. Retry in {retry_s}s.",
            "rate_limit_error",
            "rate_limit_exceeded",
            headers={**rl_headers, "Retry-After": str(retry_s)},
        )

    # 2. daily token budget
    used = await state.limiter.tokens_used_today(tenant.id)
    if used >= tenant.daily_token_limit:
        await state.usage.record_rate_limited(tenant.id)
        raise APIError(
            429,
            f"Daily token quota of {tenant.daily_token_limit} exhausted.",
            "rate_limit_error",
            "quota_exceeded",
            headers=rl_headers,
        )

    allowed = state.settings.allowed_model_set
    if allowed and req.model not in allowed:
        raise APIError(
            404,
            f"The model `{req.model}` is not available here. Available: {', '.join(sorted(allowed))}.",
            "invalid_request_error",
            "model_not_found",
            headers=rl_headers,
        )
    await state.router.refresh()
    provider, upstream_model = state.router.resolve(req.model)
    do_lookup, do_store = _cache_flags(x_cache_control)
    cache_on = state.settings.cache_enabled
    cid = "chatcmpl-" + uuid.uuid4().hex[:24]

    # 3. cache lookup
    hit: CacheHit | None = None
    if cache_on and do_lookup:
        try:
            hit = await state.cache.lookup(tenant.id, req)
        except Exception:  # the cache must never take the gateway down
            log.exception("cache lookup failed")

    base_event = dict(tenant_id=tenant.id, key_id=auth.key_id, model=req.model, provider=provider.name)

    if hit:
        e = hit.entry
        elapsed = int((time.perf_counter() - t0) * 1000)
        ev = UsageEvent(
            **base_event,
            cache=hit.kind,
            status=200,
            prompt_tokens=e["prompt_tokens"],
            completion_tokens=e["completion_tokens"],
            saved_usd=e["cost_usd"],
            latency_ms=elapsed,
            latency_saved_ms=max(0, e["latency_ms"] - elapsed),
            similarity=round(hit.similarity, 4),
            stream=req.stream,
        )
        await state.usage.record(ev)
        meta = {
            "cache": hit.kind,
            "similarity": round(hit.similarity, 4),
            "cost_usd": 0.0,
            "saved_usd": e["cost_usd"],
            "cached_prompt": e.get("prompt"),
        }
        headers = {
            **rl_headers,
            "X-Cache": f"HIT-{hit.kind.upper()}",
            "X-Cache-Similarity": f"{hit.similarity:.4f}",
            "X-Gateway-Latency-Ms": str(elapsed),
        }
        if req.stream:
            return StreamingResponse(_replay_stream(cid, e, meta), media_type="text/event-stream", headers=headers)
        return JSONResponse(
            _completion_body(cid, e["model"], e["content"], e["finish_reason"], e["prompt_tokens"], e["completion_tokens"], meta),
            headers=headers,
        )

    cache_status = "miss" if (cache_on and do_lookup) else "bypass"

    async def finish(c: Completion, latency_ms: int) -> dict:
        cost = cost_usd(req.model.split("/")[-1], c.prompt_tokens, c.completion_tokens)
        await state.limiter.add_tokens(tenant.id, c.prompt_tokens + c.completion_tokens)
        await state.usage.record(
            UsageEvent(
                **base_event,
                cache=cache_status,
                status=200,
                prompt_tokens=c.prompt_tokens,
                completion_tokens=c.completion_tokens,
                cost_usd=cost,
                latency_ms=latency_ms,
                stream=req.stream,
            )
        )
        # only complete, non-empty answers: a reasoning model can spend its whole budget thinking and return nothing
        if cache_on and do_store and c.finish_reason == "stop" and c.content.strip():
            entry = {
                "content": c.content,
                "finish_reason": c.finish_reason,
                "prompt_tokens": c.prompt_tokens,
                "completion_tokens": c.completion_tokens,
                "model": c.model,
                "cost_usd": cost,
                "latency_ms": latency_ms,
                "prompt": req.messages[-1].text()[:500],
                "created_at": time.time(),
            }
            try:
                await state.cache.store(tenant.id, req, entry)
            except Exception:
                log.exception("cache store failed")
        return {"cache": cache_status, "similarity": None, "cost_usd": cost, "saved_usd": 0.0}

    async def record_error(err: ProviderError) -> None:
        await state.usage.record(
            UsageEvent(
                **base_event,
                cache=cache_status,
                status=err.status,
                latency_ms=int((time.perf_counter() - t0) * 1000),
                stream=req.stream,
            )
        )

    headers = {**rl_headers, "X-Cache": cache_status.upper()}

    # 4. a cache miss calls the model: check the gateway-wide daily cap (protects a shared or free upstream quota)
    cap = state.settings.global_daily_token_limit
    if cap and await state.usage.upstream_tokens_today() >= cap:
        await state.usage.record_rate_limited(tenant.id)
        raise APIError(
            429,
            "This gateway has used its model budget for today. Questions it has already answered are still served "
            "from the cache; new ones work again after midnight UTC.",
            "rate_limit_error",
            "global_quota_exceeded",
            headers=headers,
        )

    if req.stream:
        return StreamingResponse(
            _live_stream(cid, req, provider, upstream_model, t0, finish, record_error),
            media_type="text/event-stream",
            headers=headers,
        )

    try:
        c = await provider.complete(req, upstream_model)
    except ProviderError as err:
        await record_error(err)
        raise APIError(err.status, err.message, "upstream_error", "provider_error", headers=headers) from err
    latency = int((time.perf_counter() - t0) * 1000)
    meta = await finish(c, latency)
    headers["X-Gateway-Latency-Ms"] = str(latency)
    return JSONResponse(
        _completion_body(cid, c.model, c.content, c.finish_reason, c.prompt_tokens, c.completion_tokens, meta),
        headers=headers,
    )


async def _replay_stream(cid: str, e: dict, meta: dict) -> AsyncIterator[str]:
    model = e["model"]
    yield _chunk(cid, model, {"role": "assistant", "content": ""})
    words = e["content"].split(" ")
    for i in range(0, len(words), 8):
        piece = " ".join(words[i : i + 8])
        yield _chunk(cid, model, {"content": piece if i == 0 else " " + piece})
    yield _chunk(cid, model, {}, e["finish_reason"])
    pt, ct = e["prompt_tokens"], e["completion_tokens"]
    yield _chunk(cid, model, {}, usage={"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct})
    yield f"data: {json.dumps({'cachegate': meta})}\n\n"
    yield "data: [DONE]\n\n"


async def _live_stream(cid, req, provider, upstream_model, t0, finish, record_error) -> AsyncIterator[str]:
    model = req.model
    yield _chunk(cid, model, {"role": "assistant", "content": ""})
    try:
        async for item in provider.stream(req, upstream_model):
            if isinstance(item, Completion):
                latency = int((time.perf_counter() - t0) * 1000)
                meta = await finish(item, latency)
                yield _chunk(cid, item.model, {}, item.finish_reason)
                pt, ct = item.prompt_tokens, item.completion_tokens
                yield _chunk(cid, item.model, {}, usage={"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct})
                yield f"data: {json.dumps({'cachegate': meta})}\n\n"
            else:
                yield _chunk(cid, model, {"content": item})
    except ProviderError as err:
        await record_error(err)
        yield f"data: {json.dumps({'error': {'message': err.message, 'type': 'upstream_error', 'code': 'provider_error'}})}\n\n"
    yield "data: [DONE]\n\n"


@router.get("/models")
async def list_models(_: AuthContext = Depends(require_tenant), state: AppState = Depends(get_state)):
    await state.router.refresh()
    return {"object": "list", "data": state.router.models(state.settings.allowed_model_set)}


@router.get("/usage")
async def my_usage(
    days: int = Query(7, ge=1, le=90),
    auth: AuthContext = Depends(require_tenant),
    state: AppState = Depends(get_state),
):
    t = auth.tenant
    summary = await state.usage.summary(t.id, days)
    summary["tenant"] = t.to_dict()
    summary["quota"] = {
        "daily_token_limit": t.daily_token_limit,
        "tokens_used_today": await state.limiter.tokens_used_today(t.id),
        "rpm": t.rpm,
    }
    return summary


@router.get("/usage/events")
async def my_events(
    limit: int = Query(50, ge=1, le=500),
    auth: AuthContext = Depends(require_tenant),
    state: AppState = Depends(get_state),
):
    return {"data": await state.usage.recent(auth.tenant.id, limit)}
