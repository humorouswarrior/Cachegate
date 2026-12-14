"""Usage metering.

Per tenant and per UTC day a HASH ``usage:{tenant}:{day}`` holds counters (requests,
cache hits, tokens, cost, savings, latency). ``usage:_all:{day}`` aggregates every tenant.
Each request is also appended to a capped Redis Stream (``events:{tenant}`` and
``events:_all``) that feeds the dashboard's live request log.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass

from redis.asyncio import Redis

from .ratelimit import utc_day

ALL = "_all"
INT_FIELDS = (
    "requests",
    "cache_hits_exact",
    "cache_hits_semantic",
    "prompt_tokens",
    "completion_tokens",
    "tokens_saved",
    "latency_ms_total",
    "latency_saved_ms",
    "errors",
    "rate_limited",
)
FLOAT_FIELDS = ("cost_usd", "saved_usd")


@dataclass
class UsageEvent:
    tenant_id: str
    key_id: str
    model: str
    provider: str
    cache: str  # miss | exact | semantic | bypass
    status: int
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    saved_usd: float = 0.0
    latency_ms: int = 0
    latency_saved_ms: int = 0
    similarity: float = 0.0
    stream: bool = False


class UsageMeter:
    def __init__(self, redis: Redis, retention_days: int, events_max_len: int):
        self.r = redis
        self.retention = retention_days * 86400
        self.max_len = events_max_len

    async def record(self, ev: UsageEvent) -> None:
        day = utc_day()
        hit = ev.cache in ("exact", "semantic")
        async with self.r.pipeline(transaction=False) as p:
            for scope in (ev.tenant_id, ALL):
                k = f"usage:{scope}:{day}"
                p.hincrby(k, "requests", 1)
                if ev.status >= 400:
                    p.hincrby(k, "errors", 1)
                if hit:
                    p.hincrby(k, f"cache_hits_{ev.cache}", 1)
                    p.hincrby(k, "tokens_saved", ev.prompt_tokens + ev.completion_tokens)
                    p.hincrbyfloat(k, "saved_usd", ev.saved_usd)
                    p.hincrby(k, "latency_saved_ms", ev.latency_saved_ms)
                else:
                    p.hincrby(k, "prompt_tokens", ev.prompt_tokens)
                    p.hincrby(k, "completion_tokens", ev.completion_tokens)
                    p.hincrbyfloat(k, "cost_usd", ev.cost_usd)
                p.hincrby(k, "latency_ms_total", ev.latency_ms)
                p.expire(k, self.retention)
                mk = f"usage:{scope}:{day}:models"
                p.hincrby(mk, ev.model, 1)
                p.expire(mk, self.retention)
                fields = {k2: str(v) for k2, v in asdict(ev).items()}
                fields["ts"] = str(time.time())
                p.xadd(f"events:{scope}", fields, maxlen=self.max_len, approximate=True)
            await p.execute()

    async def upstream_tokens_today(self) -> int:
        """Tokens sent to and received from models today, across every tenant (cache hits excluded)."""
        p, c = await self.r.hmget(f"usage:{ALL}:{utc_day()}", "prompt_tokens", "completion_tokens")
        return int(p or 0) + int(c or 0)

    async def record_rate_limited(self, tenant_id: str) -> None:
        day = utc_day()
        async with self.r.pipeline(transaction=False) as p:
            for scope in (tenant_id, ALL):
                p.hincrby(f"usage:{scope}:{day}", "rate_limited", 1)
                p.expire(f"usage:{scope}:{day}", self.retention)
            await p.execute()

    async def daily(self, scope: str, days: int = 7) -> list[dict]:
        now = time.time()
        out = []
        for i in reversed(range(days)):
            day = utc_day(now - i * 86400)
            h = await self.r.hgetall(f"usage:{scope}:{day}")
            row: dict = {"day": f"{day[:4]}-{day[4:6]}-{day[6:]}"}
            for f in INT_FIELDS:
                row[f] = int(h.get(f, 0))
            for f in FLOAT_FIELDS:
                row[f] = round(float(h.get(f, 0.0)), 6)
            row["models"] = {m: int(c) for m, c in (await self.r.hgetall(f"usage:{scope}:{day}:models")).items()}
            out.append(row)
        return out

    async def summary(self, scope: str, days: int = 7) -> dict:
        rows = await self.daily(scope, days)
        tot = {f: sum(r[f] for r in rows) for f in INT_FIELDS + FLOAT_FIELDS}
        hits = tot["cache_hits_exact"] + tot["cache_hits_semantic"]
        reqs = tot["requests"]
        tot["cost_usd"] = round(tot["cost_usd"], 6)
        tot["saved_usd"] = round(tot["saved_usd"], 6)
        tot["cache_hit_rate"] = round(hits / reqs, 4) if reqs else 0.0
        tot["avg_latency_ms"] = round(tot["latency_ms_total"] / reqs, 1) if reqs else 0.0
        return {"days": days, "totals": tot, "daily": rows}

    async def recent(self, scope: str, count: int = 50) -> list[dict]:
        entries = await self.r.xrevrange(f"events:{scope}", count=count)
        out = []
        for eid, f in entries:
            out.append(
                {
                    "id": eid,
                    "ts": float(f["ts"]),
                    "tenant_id": f["tenant_id"],
                    "model": f["model"],
                    "provider": f["provider"],
                    "cache": f["cache"],
                    "status": int(f["status"]),
                    "prompt_tokens": int(f["prompt_tokens"]),
                    "completion_tokens": int(f["completion_tokens"]),
                    "cost_usd": float(f["cost_usd"]),
                    "saved_usd": float(f["saved_usd"]),
                    "latency_ms": int(f["latency_ms"]),
                    "similarity": float(f["similarity"]),
                    "stream": f["stream"] == "True",
                }
            )
        return out
