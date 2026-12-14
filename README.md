# Cachegate

**An OpenAI-compatible LLM gateway that cuts AI API costs with semantic caching on Redis.**

**▶ [Try the live demo](https://cachegate.130-210-42-157.sslip.io/)**: click "Get a demo key", then ask a question twice, and reworded, in the playground. It runs on a free open-weight model (Qwen through Groq); the same code runs against open-source models on your own GPU.

**New here?** [What it does](docs/WHAT-IT-DOES.md) explains it in plain language, and [How to use it](docs/HOW-TO-USE.md) walks through running and calling it.

Point any OpenAI SDK at Cachegate instead of `api.openai.com`. Behind it can be OpenAI, Anthropic, any hosted OpenAI-compatible API, or **open-source models on your own hardware** (Ollama, llama.cpp, vLLM, LM Studio), with no API keys at all. Each customer (tenant) gets its own API key, rate limits and a token budget. Every request is metered in dollars. When a prompt is the same as, or close in meaning to, one the gateway has already answered, the cached answer comes back in a few milliseconds and the upstream call costs nothing.

![Tenant dashboard](docs/dashboard-dark.png)

```
              ┌──────────────────────── Cachegate (FastAPI) ────────────────────────┐
 OpenAI SDK   │  auth ─► rate limit ─► token quota ─► exact cache ─► semantic cache │   Open-source: Ollama,
 curl, apps ──┼─►  (API key)  (Lua sliding    (daily        (SHA-256)    (KNN over   ├──► llama.cpp, vLLM, LM Studio
              │               window)         budget)                    embeddings) │   Hosted: OpenAI, Groq,
              │                         ▲ miss: call provider, meter cost, store ▲  │   OpenRouter, Anthropic; mock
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
| **Providers** | **Open-source models on your own server** (Ollama, llama.cpp, vLLM, LM Studio: no key, models discovered automatically), **any hosted OpenAI-compatible API**, **Anthropic Claude** through the official SDK, and a built-in **mock** (offline, deterministic, with simulated latency). Routing is by model name or `provider/model`. |
| **Embeddings, your choice** | Offline lexical hashing (no model at all), an **open-source embedding model** on your own server (`nomic-embed-text`, `mxbai-embed-large`, `bge-m3`…), or OpenAI's. |
| **Dashboard** | A dependency-free web UI with KPIs, a chart of cache outcomes, spend vs. saved, a live request log, a playground and tenant admin. |
| **Ops-ready** | `/healthz`, `/readyz`, Prometheus `/metrics`, Docker healthchecks, a non-root container, and AOF persistence. |

## Quick start (about 1 minute, no API keys needed)

```bash
git clone https://github.com/humorouswarrior/Cachegate && cd Cachegate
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

**Documentation:**

| | |
|---|---|
| [What it does](docs/WHAT-IT-DOES.md) | the idea in plain language: the request pipeline, how the cache avoids wrong answers, tenants, limits, metering |
| [How to use it](docs/HOW-TO-USE.md) | try the demo, run it (five set-ups), create keys, call it from Python / JS / curl, read the cache outcome, administer it, errors, troubleshooting |
| [Use cases](docs/USE_CASES.md) | support bots, private AI, a shared GPU, SaaS billing, switching models, CI, traffic spikes, with the settings for each |

## Where to run it: three profiles

The same code runs everywhere; a profile is just which models sit behind the gateway.

| Profile | Models | Semantic cache | Start it |
|---|---|---|---|
| **Your machine, with llama.cpp** | the open-source models your `llama-server` already serves, on your GPU | `nomic-embed-text` in a small CPU container | `docker compose -f docker-compose.yml -f docker-compose.llamacpp.yml up -d --build --wait` |
| **Your machine, with Ollama** | `llama3.2:3b` or any Ollama model, pulled automatically | `nomic-embed-text` in Ollama | `docker compose -f docker-compose.yml -f docker-compose.ollama.yml up -d --build --wait` |
| **Hosted, on a server without a GPU** | open-weight models through a hosted OpenAI-compatible API (Groq's free tier, OpenRouter, Together…) | built-in offline embeddings | `cp .env.hosted.example .env`, fill it in, `docker compose up -d --build --wait` |

To make a profile the default on a machine, put it in that machine's `.env`, e.g. `COMPOSE_FILE=docker-compose.yml:docker-compose.llamacpp.yml`; a plain `docker compose up` then uses it. Measured memory: gateway about 110 MB, Redis about 12 MB, the embedding container about 30 MB, so the hosted profile fits a 1 GB VM.

## Open-source models (no API keys)

Cachegate works with open-source models running on your own machine or server. Nothing leaves your network, and every cache hit saves GPU time instead of money.

**One command, with Ollama** (gateway, Redis and Ollama; the models are pulled on first start):

```bash
cp .env.example .env          # set ADMIN_API_KEY
docker compose -f docker-compose.yml -f docker-compose.ollama.yml up -d --build --wait
```

It uses `llama3.2:3b` for chat and `nomic-embed-text` for the semantic cache. Choose others with `OLLAMA_CHAT_MODEL=qwen2.5:7b` or `OLLAMA_EMBED_MODEL=mxbai-embed-large`. Then call any model the server has, by its own name:

```python
client = OpenAI(api_key="cg_...", base_url="http://localhost:8000/v1")
client.chat.completions.create(model="llama3.2:3b", messages=[{"role": "user", "content": "What is Redis?"}])
```

That stack runs Ollama on the CPU. For a GPU, run Ollama on the host (or add a GPU reservation to the `ollama` service) and point the gateway at it.

**Any server you already run.** Set these in `.env`:

| Server | `LOCAL_BASE_URL` | Embeddings |
|---|---|---|
| Ollama | `http://localhost:11434/v1` | same server: `ollama pull nomic-embed-text` |
| llama.cpp (`llama-server`) | `http://localhost:8080/v1` | a second `llama-server -m nomic-embed-text-v1.5.Q8_0.gguf --embeddings --pooling mean --port 8091`, with `LOCAL_EMBEDDING_BASE_URL=http://localhost:8091/v1` |
| vLLM | `http://localhost:8000/v1` (plus `LOCAL_API_KEY` if you started it with `--api-key`) | a second vLLM serving an embedding model |
| LM Studio | `http://localhost:1234/v1` | load an embedding model in LM Studio |

```bash
DEFAULT_PROVIDER=local                 # unknown model names go to your server
LOCAL_BASE_URL=http://localhost:11434/v1
EMBEDDING_BACKEND=local                # semantic cache on an open-source embedding model
LOCAL_EMBEDDING_MODEL=nomic-embed-text
```

From inside Docker Compose, reach a server on the host as `http://host.docker.internal:<port>/v1`.

**How it behaves:**

- **Model discovery.** At start-up the gateway reads the server's model list, so `/v1/models` shows your local models and each one routes to the server by name. Name them explicitly with `LOCAL_MODELS=llama3.2,qwen2.5:7b`, or use the `local/<model>` prefix for any model.
- **Embedding size is detected.** Open-source embedding models have fixed sizes (768 for `nomic-embed-text`, 1024 for `mxbai-embed-large` and `bge-m3`). The gateway asks the model once at start-up and builds a vector index for that model, so switching models never mixes incomparable vectors.
- **A threshold that keeps answers correct.** The default for open-source embeddings is **0.88**. With `nomic-embed-text`, rewordings of the same question scored 0.91 to 0.98, and the closest *different* questions ("capital of France" vs. "of Germany", "cancel" vs. "upgrade my subscription") scored at most 0.77. Loose paraphrases ("refund policy" vs. "can I get my money back", about 0.6) miss the cache rather than risk a wrong answer. Tune it with `SEMANTIC_THRESHOLD`.
- **Savings are measured in time.** Local models cost $0 per token, so the dashboard's dollar savings stay at zero, while **tokens saved** and **latency saved** show what the cache spared your GPU. To put a price on GPU time, give your models one with `PRICING_JSON='{"llama3.2:3b": [0.05, 0.10]}'`.
- **Reasoning models.** gpt-oss, Qwen3, DeepSeek-R1 and Gemma think before answering, and the thinking counts against `max_tokens`: with a small budget the answer can come back empty. `LOCAL_THINKING=off` (the llama.cpp profile's default) asks them to skip or shorten the thinking, using the `chat_template_kwargs` switches llama.cpp and vLLM understand. A request can still choose for itself with `reasoning_effort` or `chat_template_kwargs` (in the OpenAI SDK, `extra_body={"chat_template_kwargs": {"enable_thinking": True}}`); both are part of the cache key. Empty or cut-off answers are never cached.
- **Servers that start later.** If a model server isn't up when the gateway starts, its models are looked up again on the next request (at most every 30 s), so there's no need to restart the gateway.

Verified against real models through the official `openai` SDK:

| Where | Models | First answer | Same question | Reworded |
|---|---|---|---|---|
| llama.cpp on an RX 7700 XT | Qwen3.6-35B-A3B (`coder`), Gemma (`chat`), gpt-oss-20b (`fast`); `nomic-embed-text-v1.5` embeddings | 0.7 to 10 s | under 10 ms | 20 ms (similarity 0.98 to 0.99) |
| Ollama, CPU only | `qwen2.5:0.5b`, `nomic-embed-text` | 0.7 s | under 10 ms | 20 ms (similarity 0.98) |
| Groq (hosted profile) | `openai/gpt-oss-20b`, offline embeddings | 0.4 s | 10 ms | 10 ms (similarity 0.89) |

In every run, a different question ("capital of Germany", "sort a list" instead of "reverse a list") went to the model instead of the cache.

## Using hosted models

Set provider keys in `.env` and restart:

| Model name | Goes to |
|---|---|
| `mock-small`, `mock-large` | the built-in mock provider |
| `gpt-4o-mini`, `gpt-4.1`, `o3`… | `OPENAI_BASE_URL` with `OPENAI_API_KEY` |
| `claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-opus-5-5`… | Anthropic with `ANTHROPIC_API_KEY` |
| `openai/<anything>` | any OpenAI-compatible server. Set `OPENAI_BASE_URL` to Groq, OpenRouter, Together, vLLM or Ollama. |
| `anthropic/<anything>` | Anthropic, with the model name passed through as-is |
| a model your local server offers, or `local/<anything>` | `LOCAL_BASE_URL` (see [Open-source models](#open-source-models-no-api-keys)) |

For neural instead of lexical cache matching, set `EMBEDDING_BACKEND=openai` (OpenAI's `text-embedding-3-small`, threshold 0.92) or `EMBEDDING_BACKEND=local` (an open-source model, threshold 0.88).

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

The default `hash` embedder is a 512-dimensional signed feature-hashing model over word unigrams, word bigrams and character trigrams, with stop-word removal and light stemming. It needs no model download, so the whole system runs offline and in CI. It catches rewordings, reordering, filler words and casing. It does not catch synonyms: "summarise" vs. "summarize" scores about 0.70. For that, switch to an open-source embedding model (`EMBEDDING_BACKEND=local`, still no API key) or to OpenAI's (`EMBEDDING_BACKEND=openai`).

## Testing

```bash
docker run -d -p 6379:6379 redis:8           # tests use a real Redis (vector search can't be faked)
pip install -r requirements-dev.txt
pytest -q                                    # 75 tests
./scripts/e2e.sh                             # 21 end-to-end checks against the real Docker Compose stack
```

* **Unit tests:** embedding quality (paraphrases above the threshold, different questions below it), cache-key normalisation, pricing and routing.
* **Integration tests (real Redis):** exact and semantic hits, tenant isolation, context isolation (system prompt, model, temperature), cache-control headers, streaming and cached replays, rate limiting (including **25 concurrent requests against a 10 rpm limit, exactly 10 allowed**), quotas, metering accuracy, key revocation, upstream errors.
* **Provider adapters:** OpenAI-compatible and Anthropic, tested against fake upstreams for request translation, SSE streaming and error mapping.
* **Open-source models:** the keyless local provider, model discovery (including a server that starts after the gateway) and routing, hosted model ids that contain a slash, reasoning controls and `LOCAL_THINKING`, the local embedder (dimension detection, per-token vectors, clear errors), empty reasoning-model answers kept out of the cache, and a local model served and cached through the whole gateway.
* **Hosting controls:** demo keys (per-visitor isolation, sign-up limits that a forged header can't dodge, expiry with the cache), the model allowlist and its order, and the global cap still serving cached answers.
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

**Hosting a public demo.** These settings make the gateway safe to put on the internet with a free model quota behind it (the live demo uses them):

| Setting | What it does |
|---|---|
| `DEMO_SIGNUP=true` | `POST /demo/key` (and a button on the dashboard) gives each visitor their own tenant and key, so their prompts, cache and usage are private. Limits: `DEMO_RPM` (10), `DEMO_DAILY_TOKEN_LIMIT` (20,000), `DEMO_KEYS_PER_IP_PER_DAY` (5). Demo tenants are deleted with their cache after `DEMO_KEY_TTL_HOURS` (24). |
| `ALLOWED_MODELS` | Only these models can be called or are listed, so nobody can spend the quota on others |
| `GLOBAL_DAILY_TOKEN_LIMIT` | Upstream tokens per day across everyone. Past it, cached answers are still served; new questions get a `429` until midnight UTC. |

`deploy/vm/` deploys it next to other demos on one small VM with Caddy: `CLOUD_KEY_FILE=~/.config/groq_key deploy/vm/deploy.sh ubuntu@<ip>`. The admin API and `/metrics` aren't exposed publicly there; use an SSH tunnel to `127.0.0.1:8090`.

To use a managed Redis, set `REDIS_URL`. It must be Redis 8+ or Redis Stack, which include the query engine used for vector search. Gateway replicas are stateless, so you can scale them horizontally. Rate limits and caches are shared through Redis.

## Configuration

All settings are environment variables. See [`.env.example`](.env.example).

| Variable | Default | |
|---|---|---|
| `ADMIN_API_KEY` | *required* | Protects `/admin` |
| `REDIS_URL` | `redis://redis:6379/0` | |
| `DEFAULT_PROVIDER` | `mock` | Used for unrecognised model names |
| `OPENAI_API_KEY`, `OPENAI_BASE_URL` | none, `https://api.openai.com/v1` | Any hosted OpenAI-compatible API |
| `OPENAI_MODELS` | read from the API (not for OpenAI itself) | Comma-separated model ids to list and route |
| `ANTHROPIC_API_KEY` | none | |
| `LOCAL_BASE_URL` | none | Your open-source model server (Ollama, llama.cpp, vLLM, LM Studio). Turns on the `local` provider. |
| `LOCAL_API_KEY` | none | Only if that server requires a key |
| `LOCAL_MODELS` | read from the server | Comma-separated model names to list and route |
| `LOCAL_THINKING` | `default` | `off` asks local reasoning models not to think (a request can override) |
| `CACHE_ENABLED`, `CACHE_TTL_SECONDS` | `true`, `86400` | |
| `EMBEDDING_BACKEND` | `hash` | `hash`, `local` or `openai` |
| `LOCAL_EMBEDDING_MODEL`, `LOCAL_EMBEDDING_BASE_URL` | `nomic-embed-text`, `LOCAL_BASE_URL` | The open-source embedding model, and its server if it's a separate one |
| `SEMANTIC_THRESHOLD` | `0.80` (hash) / `0.88` (local) / `0.92` (openai) | |
| `DEFAULT_RPM`, `DEFAULT_DAILY_TOKEN_LIMIT` | `60`, `500000` | For new tenants |
| `ALLOWED_MODELS` | all | Comma-separated model ids that may be called and are listed |
| `GLOBAL_DAILY_TOKEN_LIMIT` | `0` (off) | Upstream tokens per UTC day across all tenants; cache hits are still served |
| `DEMO_SIGNUP` and `DEMO_*` | off | Public demo keys (see [Deploying](#deploying)) |
| `MOCK_LATENCY_MS` | `800` | Simulated upstream latency |
| `PRICING_JSON` | none | Override or extend model prices, e.g. `{"my-model": [0.5, 1.5]}` (USD per 1M input/output tokens) |

## Project layout

```
app/
  main.py            app factory, error envelope, ops endpoints, static dashboard
  routes/chat.py     OpenAI-compatible endpoints: the request pipeline
  routes/admin.py    tenant / key / usage admin API
  routes/demo.py     public demo keys
  cache.py           exact and semantic cache (Redis vector search)
  embeddings.py      hash, local (open-source) and OpenAI embedders
  ratelimit.py       Lua sliding window and daily quota
  usage.py           metering counters and event stream
  tenants.py         tenants and hashed API keys
  providers/         mock, OpenAI-compatible (hosted and local), Anthropic, and the router
  static/            dashboard (vanilla JS + SVG, no build step)
tests/               pytest suite (real Redis)
docker-compose.llamacpp.yml   uses a llama.cpp server on this machine, plus an embedding model
docker-compose.ollama.yml     adds Ollama with open-source chat and embedding models
.env.hosted.example           settings for a server without a GPU
docs/WHAT-IT-DOES.md what it does, in plain language
docs/HOW-TO-USE.md   step-by-step usage, administration and troubleshooting
docs/USE_CASES.md    what it's for, with the configuration for each case
deploy/vm/           the public demo on a small VM behind Caddy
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
