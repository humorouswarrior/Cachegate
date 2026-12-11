"""Admin API for operating the gateway: tenants, keys, usage across tenants."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from ..deps import APIError, get_state, require_admin
from ..schemas import KeyCreate, TenantCreate, TenantUpdate
from ..state import AppState
from ..usage import ALL

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


def _not_found(what: str) -> APIError:
    return APIError(404, f"{what} not found", "invalid_request_error", "not_found")


@router.post("/tenants", status_code=201)
async def create_tenant(body: TenantCreate, state: AppState = Depends(get_state)):
    t = await state.tenants.create_tenant(body.name, body.rpm, body.daily_token_limit)
    raw, meta = await state.tenants.create_key(t.id, "default")
    return {"tenant": t.to_dict(), "api_key": raw, "key": meta}


@router.get("/tenants")
async def list_tenants(state: AppState = Depends(get_state)):
    out = []
    for t in await state.tenants.list_tenants():
        s = await state.usage.summary(t.id, 7)
        out.append({**t.to_dict(), "usage_7d": s["totals"]})
    return {"data": out}


@router.get("/tenants/{tid}")
async def get_tenant(tid: str, state: AppState = Depends(get_state)):
    t = await state.tenants.get_tenant(tid)
    if not t:
        raise _not_found("tenant")
    return {**t.to_dict(), "keys": await state.tenants.list_keys(tid)}


@router.patch("/tenants/{tid}")
async def update_tenant(tid: str, body: TenantUpdate, state: AppState = Depends(get_state)):
    t = await state.tenants.update_tenant(tid, **body.model_dump())
    if not t:
        raise _not_found("tenant")
    return t.to_dict()


@router.delete("/tenants/{tid}", status_code=204)
async def delete_tenant(tid: str, state: AppState = Depends(get_state)):
    if not await state.tenants.delete_tenant(tid):
        raise _not_found("tenant")
    await state.cache.purge_tenant(tid)


@router.post("/tenants/{tid}/keys", status_code=201)
async def create_key(tid: str, body: KeyCreate, state: AppState = Depends(get_state)):
    if not await state.tenants.get_tenant(tid):
        raise _not_found("tenant")
    raw, meta = await state.tenants.create_key(tid, body.label)
    return {"api_key": raw, "key": meta}


@router.delete("/keys/{kid}", status_code=204)
async def revoke_key(kid: str, state: AppState = Depends(get_state)):
    if not await state.tenants.revoke_key(kid):
        raise _not_found("key")


@router.delete("/tenants/{tid}/cache")
async def purge_cache(tid: str, state: AppState = Depends(get_state)):
    return {"deleted": await state.cache.purge_tenant(tid)}


@router.get("/usage")
async def global_usage(days: int = Query(7, ge=1, le=90), state: AppState = Depends(get_state)):
    s = await state.usage.summary(ALL, days)
    s["cache_entries"] = await state.cache.size()
    s["tenants"] = len(await state.tenants.list_tenants())
    return s


@router.get("/events")
async def global_events(limit: int = Query(50, ge=1, le=500), state: AppState = Depends(get_state)):
    return {"data": await state.usage.recent(ALL, limit)}
