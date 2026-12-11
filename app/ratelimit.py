"""Redis-backed rate limiting.

* Requests per minute: a sliding-window log in a sorted set, updated atomically by a Lua
  script that uses the Redis server clock (so many gateway replicas share one limit).
* Tokens per day: a counter per tenant per UTC day, checked before the call and
  incremented with the real token count after it.
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass

from redis.asyncio import Redis

SLIDING_WINDOW_LUA = """
local key    = KEYS[1]
local window = tonumber(ARGV[1])
local limit  = tonumber(ARGV[2])
local member = ARGV[3]
local t      = redis.call('TIME')
local now    = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)

redis.call('ZREMRANGEBYSCORE', key, 0, now - window)
local count = redis.call('ZCARD', key)
if count < limit then
  redis.call('ZADD', key, now, member)
  redis.call('PEXPIRE', key, window)
  return {1, limit - count - 1, 0}
end
local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
local retry = window - (now - tonumber(oldest[2]))
if retry < 0 then retry = 0 end
return {0, 0, retry}
"""


@dataclass
class RateDecision:
    allowed: bool
    limit: int
    remaining: int
    retry_after_ms: int


def utc_day(ts: float | None = None) -> str:
    return time.strftime("%Y%m%d", time.gmtime(ts or time.time()))


class RateLimiter:
    def __init__(self, redis: Redis):
        self.r = redis
        self._script = redis.register_script(SLIDING_WINDOW_LUA)

    async def hit(self, tenant_id: str, limit: int, window_ms: int = 60_000) -> RateDecision:
        member = f"{time.time_ns()}-{secrets.token_hex(4)}"
        allowed, remaining, retry = await self._script(keys=[f"rl:{tenant_id}:rpm"], args=[window_ms, limit, member])
        return RateDecision(bool(allowed), limit, int(remaining), int(retry))

    async def tokens_used_today(self, tenant_id: str) -> int:
        v = await self.r.get(f"quota:{tenant_id}:{utc_day()}")
        return int(v or 0)

    async def add_tokens(self, tenant_id: str, tokens: int) -> int:
        key = f"quota:{tenant_id}:{utc_day()}"
        async with self.r.pipeline(transaction=True) as p:
            p.incrby(key, tokens)
            p.expire(key, 2 * 86400)
            total, _ = await p.execute()
        return int(total)
