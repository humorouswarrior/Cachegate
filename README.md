# Cachegate

**An OpenAI-compatible LLM gateway that cuts AI API costs with semantic caching on Redis.**

Point any OpenAI SDK at Cachegate instead of `api.openai.com`. Each customer (tenant) gets its own API key, rate limits and a token budget. Every request is metered in dollars. When a prompt is the same as, or close in meaning to, one the gateway has already answered, the cached answer comes back in a few milliseconds and the upstream call costs nothing.

![Tenant dashboard](docs/dashboard-dark.png)

```
              ┌──────────────────────── Cachegate (FastAPI) ────────────────────────┐
 OpenAI SDK   │  auth ─► rate limit ─► token quota ─► exact cache ─► semantic cache │   OpenAI / Groq /
 curl, apps ──┼─►  (API key)  (Lua sliding    (daily        (SHA-256)    (KNN over   ├──► OpenRouter / vLLM
              │               window)         budget)                    embeddings) │   Anthropic Claude
              │                         ▲ miss: call provider, meter cost, store ▲  │   or the mock provider
              └──────────────────────────────────┬──────────────────────────────────┘
                                                 │
                      Redis 8: hashes · sorted sets · Lua · streams · vector index (HNSW)
```

## Highlights

| | |
|---|---|
| **Drop-in OpenAI API** | `POST /v1/chat/completions` (streaming and non-streaming) and `GET /v1/models`. Tested against the official `openai` Python SDK. |
| **Two-tier cache** | An exact-match tier (SHA-256 of the normalised request) followed by a **semantic tier** that runs a KNN search on a Redis HNSW vector index, filtered by tenant and conversation context. |
| **Safe semantic matching** | Only the last user message is embedded. The model, system prompt, earlier turns and sampling parameters are hashed into a `ctx` tag, so a cached answer is never served into a different conversation, model or tenant. |
| **Multi-tenant** | Tenants and API keys live in Redis. Only SHA-256 digests of keys are stored, keys can be revoked, and each tenant can have several. |
| **Distributed rate limiting** | A sliding-window log in a sorted set, updated by an atomic **Lua script** that uses the Redis server clock. The limit holds across any number of gateway replicas. There is also a per-tenant daily token quota. |
| **Usage metering** | Per-tenant, per-day counters for requests, tokens, **USD spend**, **USD saved**, latency and cache hits, plus a capped **Redis Stream** of request events. |
| **Providers** | A built-in **mock** provider (offline, deterministic, with simulated latency), **any OpenAI-compatible API**, and **Anthropic Claude** through the official SDK. Routing is by model name or `provider/model`. |
| **Dashboard** | A dependency-free web UI with KPIs, a chart of cache outcomes, spend vs. saved, a live request log, a playground and tenant admin. |
| **Ops-ready** | `/healthz`, `/readyz`, Prometheus `/metrics`, Docker healthchecks, a non-root container, and AOF persistence. |

## Quick start (about 1 minute, no API keys needed)

```bash
git clone https://github.com/<you>/cachegate && cd cachegate
cp .env.example .env          # then set ADMIN_API_KEY to a long random string
docker compose up -d --build --wait
```

Create a tenant. The response contains its API key:

```bash
curl -s -X POST localhost:8000/admin/tenants \
  -H "X-Admin-Key: $ADMIN_API_KEY" -H 'content-type: application/json' \
  -d '{"name": "acme", "rpm": 60}'
# {"tenant": {"id": "t_...", ...}, "api_key": "cg_..."}
```

Use it with the OpenAI SDK:

```python
from openai import OpenAI

client = OpenAI(api_key="cg_...", base_url="http://localhost:8000/v1")

for prompt in ["What is the capital of France?",       # MISS: goes to the provider (~800 ms with the mock)
               "What is the capital of France?",       # HIT-EXACT: ~2 ms
               "What's the capital city of France?"]:  # HIT-SEMANTIC: ~3 ms, similarity 0.83
    r = client.chat.completions.with_raw_response.create(
        model="mock-large", messages=[{"role": "user", "content": prompt}])
    print(r.headers["x-cache"], r.parse().choices[0].message.content[:60])
```

Then open **http://localhost:8000/dashboard/** and sign in with the tenant key (your own usage) or the admin key (every tenant). Run `python3 scripts/demo_traffic.py --admin-key $ADMIN_API_KEY` to fill the dashboard with realistic traffic. Interactive API docs are at **/docs**.

## Using real models

Set provider keys in `.env` and restart:

| Model name | Goes to |
|---|---|
| `mock-small`, `mock-large` | the built-in mock provider |
| `gpt-4o-mini`, `gpt-4.1`, `o3`… | `OPENAI_BASE_URL` with `OPENAI_API_KEY` |
| `claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-opus-5-5`… | Anthropic with `ANTHROPIC_API_KEY` |
| `openai/<anything>` | any OpenAI-compatible server. Set `OPENAI_BASE_URL` to Groq, OpenRouter, Together, vLLM or Ollama. |
| `anthropic/<anything>` | Anthropic, with the model name passed through as-is |

For neural instead of lexical cache matching, set `EMBEDDING_BACKEND=openai`. It uses `text-embedding-3-small` and a default threshold of 0.92.

## API

| Endpoint | Auth | Purpose |
|---|---|---|
| `POST /v1/chat/completions` | tenant key | Chat, with `stream: true` supported. The response has a `cachegate` field with the cache outcome, similarity, cost and savings. |
| `GET /v1/models` | tenant key | Models from the configured providers |
| `GET /v1/usage?days=7` | tenant key | Totals and a daily breakdown, plus quota status |
| `GET /v1/usage/events` | tenant key | Recent requests (from a Redis Stream) |
| `POST /admin/tenants` | admin key | Create a tenant and its first key |
| `GET/PATCH/DELETE /admin/tenants/{id}` | admin key | Manage a tenant (name, rpm, daily_token_limit) |
| `POST /admin/tenants/{id}/keys`, `DELETE /admin/keys/{id}` | admin key | Issue and revoke keys |
| `DELETE /admin/tenants/{id}/cache` | admin key | Purge a tenant's cache |
| `GET /admin/usage`, `GET /admin/events` | admin key | Usage and events across all tenants |
| `GET /healthz`, `/readyz`, `/metrics` | none | Liveness, readiness (Redis ping), Prometheus |

**Response headers:** `X-Cache` (`MISS`, `HIT-EXACT`, `HIT-SEMANTIC` or `BYPASS`), `X-Cache-Similarity`, `X-Gateway-Latency-Ms`, `X-RateLimit-Limit`, `X-RateLimit-Remaining` and `Retry-After` on a 429.

**Request header:** `X-Cache-Control: no-cache` skips the cache lookup, `no-store` skips storing the response, and `bypass` does both.

Errors use the OpenAI error envelope (`{"error": {"message", "type", "code"}}`), so SDKs raise their usual typed exceptions.

## How it works

### Redis data model

| Key | Type | Purpose |
|---|---|---|
| `tenant:{id}`, `tenants` | HASH, SET | Tenant config and the tenant index |
| `apikey:{id}`, `apikey_by_hash:{sha256}` | HASH, STRING | Key metadata and the O(1) auth lookup. Raw keys are never stored. |
| `rl:{tenant}:rpm` | ZSET | Sliding-window request log, maintained by a Lua script |
| `quota:{tenant}:{day}` | STRING | Tokens used today (`INCRBY`, expires after 2 days) |
| `cache:exact:{tenant}:{sha256}` | STRING | Exact-match cache entry (with a TTL) |
| `cache:sem:{ns}:{uuid}` | HASH | Semantic entry: `tenant` and `ctx` tags, a FLOAT32 `embedding`, and the response (with a TTL) |
| `idx:semcache:{ns}` | FT index | HNSW, cosine distance, over `cache:sem:{ns}:*` |
| `usage:{tenant}:{day}` | HASH | Counters (`HINCRBY` / `HINCRBYFLOAT`), kept 90 days |
| `events:{tenant}` | STREAM | Request log, `MAXLEN ~ 1000` |

### Semantic lookup

```
FT.SEARCH idx:semcache:hash512
  "(@tenant:{t_abc} @ctx:{<hash of model+system+history+params>})=>[KNN 1 @embedding $vec AS dist]"
  PARAMS 2 vec <float32 bytes> DIALECT 2
```

A hit is accepted when `1 - dist >= SEMANTIC_THRESHOLD`. Only complete responses (`finish_reason == "stop"`) are cached. Truncated responses and errors never are.

### Embeddings without an API key

The default `hash` embedder is a 512-dimensional signed feature-hashing model over word unigrams, word bigrams and character trigrams, with stop-word removal and light stemming. It needs no model download, so the whole system runs offline and in CI. It catches rewordings, reordering, filler words and casing. It does not catch synonyms: "summarise" vs. "summarize" scores about 0.70. For that, switch to `EMBEDDING_BACKEND=openai`. The embedder sits behind a two-method interface, so adding another backend is a small change.

## Testing

```bash
docker run -d -p 6379:6379 redis:8           # tests use a real Redis (vector search can't be faked)
pip install -r requirements-dev.txt
pytest -q                                    # 45 tests
./scripts/e2e.sh                             # 21 end-to-end checks against the real Docker Compose stack
```

* **Unit tests:** embedding quality (paraphrases above the threshold, different questions below it), cache-key normalisation, pricing and routing.
* **Integration tests (real Redis):** exact and semantic hits, tenant isolation, context isolation (system prompt, model, temperature), cache-control headers, streaming and cached replays, rate limiting (including **25 concurrent requests against a 10 rpm limit, exactly 10 allowed**), quotas, metering accuracy, key revocation, upstream errors.
* **Provider adapters:** OpenAI-compatible and Anthropic, tested against fake upstreams for request translation, SSE streaming and error mapping.
* **SDK compatibility:** the official `openai` client runs against the gateway, streaming included.
* **End to end:** `scripts/e2e.sh` builds and starts the Compose stack, runs real HTTP traffic through it, restarts Redis and the gateway, and checks that keys and the vector index survive the restart (AOF).

CI (GitHub Actions) runs lint, the test suite against a `redis:8` service container, and the end-to-end script.

## Deploying

The stack is two containers, so it runs on any VM with Docker (a $5 VPS is plenty for a demo):

```bash
cp .env.example .env && $EDITOR .env      # set ADMIN_API_KEY and provider keys
docker compose up -d --build --wait
```

Put it behind HTTPS with any reverse proxy. With Caddy, for example:

```
gateway.example.com {
    reverse_proxy localhost:8000
}
```

To use a managed Redis, set `REDIS_URL`. It must be Redis 8+ or Redis Stack, which include the query engine used for vector search. Gateway replicas are stateless, so you can scale them horizontally. Rate limits and caches are shared through Redis.

## Configuration

All settings are environment variables. See [`.env.example`](.env.example).

| Variable | Default | |
|---|---|---|
| `ADMIN_API_KEY` | *required* | Protects `/admin` |
| `REDIS_URL` | `redis://redis:6379/0` | |
| `DEFAULT_PROVIDER` | `mock` | Used for unrecognised model names |
| `OPENAI_API_KEY`, `OPENAI_BASE_URL` | none, `https://api.openai.com/v1` | |
| `ANTHROPIC_API_KEY` | none | |
| `CACHE_ENABLED`, `CACHE_TTL_SECONDS` | `true`, `86400` | |
| `EMBEDDING_BACKEND` | `hash` | `hash` or `openai` |
| `SEMANTIC_THRESHOLD` | `0.80` (hash) / `0.92` (openai) | |
| `DEFAULT_RPM`, `DEFAULT_DAILY_TOKEN_LIMIT` | `60`, `500000` | For new tenants |
| `MOCK_LATENCY_MS` | `800` | Simulated upstream latency |
| `PRICING_JSON` | none | Override or extend model prices, e.g. `{"my-model": [0.5, 1.5]}` (USD per 1M input/output tokens) |

## Project layout

```
app/
  main.py            app factory, error envelope, ops endpoints, static dashboard
  routes/chat.py     OpenAI-compatible endpoints: the request pipeline
  routes/admin.py    tenant / key / usage admin API
  cache.py           exact and semantic cache (Redis vector search)
  embeddings.py      hash and OpenAI embedders
  ratelimit.py       Lua sliding window and daily quota
  usage.py           metering counters and event stream
  tenants.py         tenants and hashed API keys
  providers/         mock, OpenAI-compatible, Anthropic, and the router
  static/            dashboard (vanilla JS + SVG, no build step)
tests/               pytest suite (real Redis)
scripts/e2e.sh       end-to-end test against Docker Compose
scripts/demo_traffic.py
```

## Roadmap

- Tool and function calling pass-through
- Per-tenant cache threshold and TTL
- Spend alerts and budgets in USD
- OpenTelemetry tracing

## License

MIT
