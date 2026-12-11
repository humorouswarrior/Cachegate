"""Tenants and API keys, stored in Redis.

Layout:
  tenants                      SET   of tenant ids
  tenant:{id}                  HASH  name, rpm, daily_token_limit, created_at
  tenant:{id}:keys             SET   of key ids
  apikey:{key_id}              HASH  tenant_id, label, prefix, hash, created_at, revoked
  apikey_by_hash:{sha256}      STRING key_id   (lookup on every request)

Raw keys are never stored, only their SHA-256 digest.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from dataclasses import dataclass

from redis.asyncio import Redis

from .config import Settings

KEY_PREFIX = "cg_"


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


@dataclass
class Tenant:
    id: str
    name: str
    rpm: int
    daily_token_limit: int
    created_at: float

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "rpm": self.rpm,
            "daily_token_limit": self.daily_token_limit,
            "created_at": self.created_at,
        }


@dataclass
class AuthContext:
    tenant: Tenant
    key_id: str


class TenantStore:
    def __init__(self, redis: Redis, settings: Settings):
        self.r = redis
        self.settings = settings

    async def create_tenant(self, name: str, rpm: int | None = None, daily_token_limit: int | None = None) -> Tenant:
        tid = "t_" + secrets.token_hex(6)
        t = Tenant(
            id=tid,
            name=name,
            rpm=rpm or self.settings.default_rpm,
            daily_token_limit=daily_token_limit or self.settings.default_daily_token_limit,
            created_at=time.time(),
        )
        async with self.r.pipeline(transaction=True) as p:
            p.hset(
                f"tenant:{tid}",
                mapping={
                    "name": t.name,
                    "rpm": t.rpm,
                    "daily_token_limit": t.daily_token_limit,
                    "created_at": t.created_at,
                },
            )
            p.sadd("tenants", tid)
            await p.execute()
        return t

    async def get_tenant(self, tid: str) -> Tenant | None:
        h = await self.r.hgetall(f"tenant:{tid}")
        if not h:
            return None
        return Tenant(
            id=tid,
            name=h["name"],
            rpm=int(h["rpm"]),
            daily_token_limit=int(h["daily_token_limit"]),
            created_at=float(h["created_at"]),
        )

    async def update_tenant(self, tid: str, **fields) -> Tenant | None:
        if not await self.r.exists(f"tenant:{tid}"):
            return None
        clean = {k: v for k, v in fields.items() if v is not None}
        if clean:
            await self.r.hset(f"tenant:{tid}", mapping=clean)
        return await self.get_tenant(tid)

    async def list_tenants(self) -> list[Tenant]:
        ids = sorted(await self.r.smembers("tenants"))
        out = []
        for tid in ids:
            t = await self.get_tenant(tid)
            if t:
                out.append(t)
        return out

    async def delete_tenant(self, tid: str) -> bool:
        if not await self.r.exists(f"tenant:{tid}"):
            return False
        for kid in await self.r.smembers(f"tenant:{tid}:keys"):
            await self.revoke_key(kid)
        async with self.r.pipeline(transaction=True) as p:
            p.delete(f"tenant:{tid}", f"tenant:{tid}:keys")
            p.srem("tenants", tid)
            await p.execute()
        return True

    async def create_key(self, tid: str, label: str = "default") -> tuple[str, dict]:
        raw = KEY_PREFIX + secrets.token_urlsafe(32)
        kid = "k_" + secrets.token_hex(6)
        digest = hash_key(raw)
        meta = {
            "id": kid,
            "tenant_id": tid,
            "label": label,
            "prefix": raw[:10],
            "created_at": time.time(),
            "revoked": 0,
        }
        async with self.r.pipeline(transaction=True) as p:
            p.hset(f"apikey:{kid}", mapping={**meta, "hash": digest})
            p.set(f"apikey_by_hash:{digest}", kid)
            p.sadd(f"tenant:{tid}:keys", kid)
            await p.execute()
        return raw, meta

    async def list_keys(self, tid: str) -> list[dict]:
        out = []
        for kid in sorted(await self.r.smembers(f"tenant:{tid}:keys")):
            h = await self.r.hgetall(f"apikey:{kid}")
            if h:
                h.pop("hash", None)
                h["revoked"] = h.get("revoked") == "1"
                h["created_at"] = float(h["created_at"])
                out.append(h)
        return out

    async def revoke_key(self, kid: str) -> bool:
        h = await self.r.hgetall(f"apikey:{kid}")
        if not h:
            return False
        async with self.r.pipeline(transaction=True) as p:
            p.hset(f"apikey:{kid}", "revoked", 1)
            p.delete(f"apikey_by_hash:{h['hash']}")
            await p.execute()
        return True

    async def authenticate(self, raw: str) -> AuthContext | None:
        if not raw.startswith(KEY_PREFIX):
            return None
        kid = await self.r.get(f"apikey_by_hash:{hash_key(raw)}")
        if not kid:
            return None
        tid = await self.r.hget(f"apikey:{kid}", "tenant_id")
        if not tid:
            return None
        tenant = await self.get_tenant(tid)
        if not tenant:
            return None
        return AuthContext(tenant=tenant, key_id=kid)
