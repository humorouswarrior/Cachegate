"""Public demo sign-up: POST /demo/key gives a visitor their own short-lived tenant and key.

Off unless DEMO_SIGNUP=true. Each visitor gets a separate tenant, so their prompts, cache and usage are
theirs alone; every demo tenant has tight limits, and it is deleted (with its cache) after
DEMO_KEY_TTL_HOURS. Sign-ups are limited per client address per day. Behind a reverse proxy the address
is the last X-Forwarded-For hop (the one the proxy adds; earlier hops can be forged by the client)."""

from __future__ import annotations

import hashlib
import logging
import secrets
import time

from fastapi import APIRouter, Depends, Request

from ..deps import APIError, get_state
from ..ratelimit import utc_day
from ..state import AppState

router = APIRouter(tags=["demo"])
log = logging.getLogger("cachegate.demo")
DEMO_SET = "demo_tenants"  # ZSET: tenant id -> created at


def client_address(request: Request) -> str:
    hops = [h.strip() for h in (request.headers.get("x-forwarded-for") or "").split(",") if h.strip()]
    return hops[-1] if hops else (request.client.host if request.client else "unknown")


async def expire_demo_tenants(state: AppState) -> int:
    """Delete demo tenants (keys, cache, records) older than DEMO_KEY_TTL_HOURS."""
    cutoff = time.time() - state.settings.demo_key_ttl_hours * 3600
    old = await state.redis.zrangebyscore(DEMO_SET, 0, cutoff)
    for tid in old:
        try:
            await state.cache.purge_tenant(tid)
        except Exception:
            log.exception("purging the cache of demo tenant %s failed", tid)
        await state.tenants.delete_tenant(tid)
        await state.redis.zrem(DEMO_SET, tid)
    return len(old)


@router.post("/demo/key", status_code=201)
async def demo_key(request: Request, state: AppState = Depends(get_state)):
    s = state.settings
    if not s.demo_signup:
        raise APIError(404, "Demo sign-up is not enabled on this gateway.", "invalid_request_error", "not_found")
    who = hashlib.sha256(client_address(request).encode()).hexdigest()[:16]  # addresses are not stored
    counter = f"demo:signups:{who}:{utc_day()}"
    n = await state.redis.incr(counter)
    if n == 1:
        await state.redis.expire(counter, 2 * 86400)
    if n > s.demo_keys_per_ip_per_day:
        raise APIError(
            429,
            f"You've created {s.demo_keys_per_ip_per_day} demo keys today; please reuse one of them.",
            "rate_limit_error",
            "demo_signup_limit",
        )
    await expire_demo_tenants(state)
    tenant = await state.tenants.create_tenant(
        "demo-" + secrets.token_hex(3), rpm=s.demo_rpm, daily_token_limit=s.demo_daily_token_limit
    )
    raw, _ = await state.tenants.create_key(tenant.id, "demo")
    await state.redis.zadd(DEMO_SET, {tenant.id: tenant.created_at})
    allowed = s.allowed_model_set
    return {
        "api_key": raw,
        "tenant_id": tenant.id,
        "expires_in_hours": s.demo_key_ttl_hours,
        "rpm": tenant.rpm,
        "daily_token_limit": tenant.daily_token_limit,
        "models": [m["id"] for m in state.router.models(allowed)],
    }
