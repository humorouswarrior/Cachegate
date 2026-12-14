# How to use Cachegate

New to Cachegate? [WHAT-IT-DOES.md](WHAT-IT-DOES.md) explains what it is in plain language. This guide is the practical part: trying it, running it, calling it from code, and operating it.

Contents:

1. [Try the live demo](#1-try-the-live-demo)
2. [Run it yourself](#2-run-it-yourself)
3. [Create tenants and keys](#3-create-tenants-and-keys)
4. [Call it from your code](#4-call-it-from-your-code)
5. [See what the cache did](#5-see-what-the-cache-did)
6. [Control the cache per request](#6-control-the-cache-per-request)
7. [Reasoning models](#7-reasoning-models)
8. [Usage and the dashboard](#8-usage-and-the-dashboard)
9. [Administration](#9-administration)
10. [Errors and what they mean](#10-errors-and-what-they-mean)
11. [Operating it](#11-operating-it)
12. [Troubleshooting](#12-troubleshooting)

---

## 1. Try the live demo

**In the browser.** Open <https://cachegate.130-210-42-157.sslip.io/dashboard/> and click **Get a demo key**. You're signed in with a key of your own (valid 24 hours: 10 requests a minute, 20,000 tokens a day). In the **Playground**:

1. Ask a question, for example *What is Redis used for? One sentence.* It goes to the model (`MISS`).
2. Send exactly the same question again. It comes from the cache in a few milliseconds (`HIT-EXACT`).
3. Reword it: *In one sentence, what is Redis used for?* It's recognised as the same question (`HIT-SEMANTIC`).
4. Ask something different. It goes to the model again.

The charts and the request log at the top update as you go.

**From code.** The key you got works with the API too:

```bash
curl -s -X POST https://cachegate.130-210-42-157.sslip.io/demo/key     # or use the key from the dashboard
```

```python
from openai import OpenAI

client = OpenAI(api_key="cg_...", base_url="https://cachegate.130-210-42-157.sslip.io/v1")
r = client.chat.completions.create(
    model="qwen/qwen3.8-27b",
    messages=[{"role": "user", "content": "What is Redis used for? One sentence."}],
)
print(r.choices[0].message.content)
```

The demo offers `qwen/qwen3.8-27b` (an open-weight model through Groq's free tier) and `mock-large` (a fake model that needs no network: useful to see the cache at work).

---

## 2. Run it yourself

You need **Docker** with Compose. Clone the repository and create your settings file:

```bash
git clone https://github.com/humorouswarrior/Cachegate && cd Cachegate
cp .env.example .env
```

Open `.env` and set `ADMIN_API_KEY` to a long random string (`openssl rand -hex 24` makes one). Then choose where the models come from.

### Option A: no models at all (try it in one minute)

```bash
docker compose up -d --build --wait
```

Only the built-in `mock-small` and `mock-large` models work. They answer after a simulated 800 ms delay (`MOCK_LATENCY_MS`), so the cache's speed-up is easy to see.

### Option B: open-source models on your own GPU with llama.cpp

Start `llama-server` (or a llama.cpp router with several models) on port 8080 as you normally would, then:

```bash
docker compose -f docker-compose.yml -f docker-compose.llamacpp.yml up -d --build --wait
```

This adds a small CPU container with an open-source embedding model for the semantic cache (downloaded on first start, about 140 MB). If your server is elsewhere, set `LLAMACPP_URL=http://host:port/v1` in `.env`. This profile uses the host's network, so it works on Linux.

### Option C: open-source models with Ollama

```bash
docker compose -f docker-compose.yml -f docker-compose.ollama.yml up -d --build --wait
```

This runs Ollama too, and pulls `llama3.2:3b` and `nomic-embed-text` on first start. Choose other models with `OLLAMA_CHAT_MODEL` and `OLLAMA_EMBED_MODEL` in `.env`. Ollama runs on the CPU in this setup; for a GPU, run Ollama on the host and use Option D.

### Option D: a model server you already run

Set these in `.env`, then `docker compose up -d --build --wait`:

```bash
DEFAULT_PROVIDER=local
LOCAL_BASE_URL=http://host.docker.internal:11434/v1    # Ollama; llama.cpp :8080, vLLM :8000, LM Studio :1234
EMBEDDING_BACKEND=local
LOCAL_EMBEDDING_MODEL=nomic-embed-text
```

### Option E: hosted models (a server without a GPU)

```bash
cp .env.hosted.example .env      # then fill in ADMIN_API_KEY and OPENAI_API_KEY
docker compose up -d --build --wait
```

The example uses Groq's free tier; OpenRouter, Together or OpenAI itself work the same way (change `OPENAI_BASE_URL`). For Anthropic, set `ANTHROPIC_API_KEY`. You can configure several providers at once.

**Make a profile the default** on a machine by adding it to `.env`, e.g. `COMPOSE_FILE=docker-compose.yml:docker-compose.llamacpp.yml`. A plain `docker compose up -d` then uses it.

**Check it's running:** <http://localhost:8000/readyz> answers `{"status":"ready"}`, and the dashboard is at <http://localhost:8000/dashboard/>.

---

## 3. Create tenants and keys

Everything an application does needs a **tenant key**. Create tenants with the admin key (the `ADMIN_API_KEY` from `.env`):

```bash
export ADMIN_API_KEY=...        # from .env
curl -s -X POST localhost:8000/admin/tenants \
  -H "X-Admin-Key: $ADMIN_API_KEY" -H 'content-type: application/json' \
  -d '{"name": "support-bot", "rpm": 60, "daily_token_limit": 500000}'
```

```json
{"tenant": {"id": "t_3f9c2a1b7d4e", "name": "support-bot", "rpm": 60, "daily_token_limit": 500000, ...},
 "api_key": "cg_kIzck5T-...", "key": {"id": "k_...", "label": "default", ...}}
```

**Save the `api_key` now**: it's shown only once (only a fingerprint of it is stored). `rpm` and `daily_token_limit` are optional; without them the defaults from `.env` apply (`DEFAULT_RPM`, `DEFAULT_DAILY_TOKEN_LIMIT`).

You can also create tenants in the dashboard: sign in with the admin key, type a name in the tenants panel and click **Create**.

---

## 4. Call it from your code

Use any OpenAI client library. Point it at Cachegate and use a tenant key.

**Python**

```python
from openai import OpenAI

client = OpenAI(api_key="cg_...", base_url="http://localhost:8000/v1")

reply = client.chat.completions.create(
    model="llama3.2:3b",               # whatever your setup offers: see client.models.list()
    messages=[
        {"role": "system", "content": "You are a helpful support assistant."},
        {"role": "user", "content": "How do I reset my password?"},
    ],
)
print(reply.choices[0].message.content)

# streaming: the answer arrives word by word
for chunk in client.chat.completions.create(model="llama3.2:3b", stream=True,
                                            messages=[{"role": "user", "content": "Explain Redis in one paragraph."}]):
    if chunk.choices:
        print(chunk.choices[0].delta.content or "", end="", flush=True)
```

**JavaScript / TypeScript**

```js
import OpenAI from "openai";

const client = new OpenAI({ apiKey: "cg_...", baseURL: "http://localhost:8000/v1" });
const reply = await client.chat.completions.create({
  model: "llama3.2:3b",
  messages: [{ role: "user", content: "How do I reset my password?" }],
});
console.log(reply.choices[0].message.content);
```

**curl**

```bash
curl -s localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer cg_..." -H 'content-type: application/json' \
  -d '{"model": "llama3.2:3b", "messages": [{"role": "user", "content": "How do I reset my password?"}]}'
```

**Which model names work?** Ask: `client.models.list()` or `GET /v1/models`. The name decides where a request goes (your own server, OpenAI-compatible APIs, Anthropic, or the mock); `local/<name>` always means your own server. See [WHAT-IT-DOES.md](WHAT-IT-DOES.md#which-models-it-can-use).

Supported request fields: `model`, `messages`, `temperature`, `top_p`, `max_tokens` / `max_completion_tokens`, `stop`, `stream`, `user`, `reasoning_effort` and `chat_template_kwargs`. Tool and function calling isn't supported yet.

---

## 5. See what the cache did

Every response tells you. In the **headers**:

| Header | Meaning |
|---|---|
| `X-Cache` | `MISS` (the model answered), `HIT-EXACT`, `HIT-SEMANTIC`, or `BYPASS` (you told it to skip the cache) |
| `X-Cache-Similarity` | how close the cached question was, from 0 to 1 (1 for an exact hit) |
| `X-Gateway-Latency-Ms` | time spent in the gateway, including the model call |
| `X-RateLimit-Limit`, `X-RateLimit-Remaining` | this tenant's requests per minute, and how many are left |

And in the body, an extra `cachegate` field next to the standard OpenAI fields. This is a real semantic hit from the live demo:

```json
"cachegate": {
  "cache": "semantic",
  "similarity": 0.9664,
  "cost_usd": 0.0,
  "saved_usd": 0.0,
  "cached_prompt": "What is Redis used for? One sentence."
}
```

`cached_prompt` is the earlier question whose answer was reused. `cost_usd` and `saved_usd` are in dollars at the model's price; they're 0 for models without a price (your own models, or any model not in the price list; see `PRICING_JSON` in the README). In the OpenAI Python SDK, read headers with `client.chat.completions.with_raw_response.create(...)`:

```python
raw = client.chat.completions.with_raw_response.create(model="mock-large",
          messages=[{"role": "user", "content": "What is the capital of France?"}])
print(raw.headers["x-cache"], raw.headers.get("x-cache-similarity"))
reply = raw.parse()
```

---

## 6. Control the cache per request

Send the `X-Cache-Control` header:

| Value | Effect | Use it for |
|---|---|---|
| `no-cache` | don't look in the cache, but store the new answer | forcing a fresh answer that others can reuse |
| `no-store` | use the cache, but don't store this answer | answers that must not be reused (personal data) |
| `bypass` | neither | live data: stock prices, today's calendar |

```python
client.chat.completions.create(model="llama3.2:3b", messages=[...],
                               extra_headers={"X-Cache-Control": "bypass"})
```

Remember what is part of the cache key: the model, the system prompt, the earlier turns and the settings (`temperature`, `top_p`, `max_tokens`, `stop`, reasoning settings) must all match; only the last user message is compared by meaning. Changing any of those is another way to get a fresh answer.

---

## 7. Reasoning models

Models like gpt-oss, Qwen3, DeepSeek-R1 and Gemma "think" before they answer, and the thinking uses up `max_tokens`. With a small budget the answer can come back **empty**. Empty answers are never cached, but they aren't useful either. Three fixes:

- give them room: `max_tokens` of several hundred or more;
- ask for less thinking with OpenAI's parameter: `reasoning_effort="low"`;
- with llama.cpp or vLLM, switch thinking off: `extra_body={"chat_template_kwargs": {"enable_thinking": False}}`.

Server-wide, `LOCAL_THINKING=off` does the last two for every request to your own server (the llama.cpp profile sets it). A request can still ask for thinking with `chat_template_kwargs`.

---

## 8. Usage and the dashboard

**From the API, with a tenant key:**

```bash
curl -s "localhost:8000/v1/usage?days=7" -H "Authorization: Bearer cg_..."          # totals + a row per day + quota
curl -s "localhost:8000/v1/usage/events?limit=20" -H "Authorization: Bearer cg_..."  # the latest requests
```

The totals include `requests`, `cache_hits_exact`, `cache_hits_semantic`, `cache_hit_rate`, `prompt_tokens`, `completion_tokens`, `tokens_saved`, `cost_usd`, `saved_usd`, `latency_saved_ms`, `avg_latency_ms`, `errors` and `rate_limited`. The `quota` part shows tokens used today against the daily limit.

**In the dashboard** (`/dashboard/`): sign in with a tenant key to see that tenant, or with the admin key to see everyone. You get:

- headline numbers: requests, cache hit rate, spend, savings, average latency;
- a chart of requests by cache outcome, and spend against savings;
- the daily figures as a table;
- the limits (tokens used today, requests per minute);
- the playground (tenant keys) or tenant management (admin key);
- a live log of recent requests.

It refreshes every 5 seconds. Choose Today, Last 7 days or Last 30 days at the top.

---

## 9. Administration

All of these need the admin key in the `X-Admin-Key` header.

| Task | Request |
|---|---|
| list tenants, with 7-day usage | `GET /admin/tenants` |
| one tenant and its keys | `GET /admin/tenants/{id}` |
| change name or limits | `PATCH /admin/tenants/{id}` with `{"rpm": 120, "daily_token_limit": 1000000}` |
| add a key (e.g. one per app) | `POST /admin/tenants/{id}/keys` with `{"label": "mobile-app"}` |
| revoke a key | `DELETE /admin/keys/{key_id}` |
| clear a tenant's cache (after content changes) | `DELETE /admin/tenants/{id}/cache` |
| delete a tenant, its keys and its cache | `DELETE /admin/tenants/{id}` |
| usage across all tenants | `GET /admin/usage?days=7` |
| recent requests across all tenants | `GET /admin/events?limit=50` |

Interactive documentation for every endpoint is at `/docs`.

**Controls for a shared or public deployment** (in `.env`):

| Setting | Effect |
|---|---|
| `ALLOWED_MODELS=modelA,modelB` | only these models can be called and are listed |
| `GLOBAL_DAILY_TOKEN_LIMIT=150000` | a cap on model tokens per day across all tenants; cached answers keep working past it |
| `DEMO_SIGNUP=true` | visitors can get their own short-lived key (`POST /demo/key`, or the dashboard button); see `DEMO_*` in the README |

---

## 10. Errors and what they mean

Errors use OpenAI's format, `{"error": {"message", "type", "code"}}`, so OpenAI SDKs raise their usual exceptions.

| Status | `code` | What happened | What to do |
|---|---|---|---|
| 401 | `missing_api_key` / `invalid_api_key` | no key, or a wrong or revoked one | send `Authorization: Bearer cg_...` with a valid key |
| 400 | `invalid_request` | the request isn't valid (e.g. empty `messages`, a `temperature` above 2, tools) | the message names the field |
| 404 | `model_not_found` | the model isn't allowed on this gateway (`ALLOWED_MODELS`) | check `GET /v1/models` |
| 404 | `provider_error` | the model server doesn't have that model | check the name against `GET /v1/models` |
| 429 | `rate_limit_exceeded` | too many requests this minute | wait for `Retry-After` seconds; SDKs retry by themselves |
| 429 | `quota_exceeded` | this tenant's daily tokens are used up | wait until midnight UTC, or raise the limit |
| 429 | `global_quota_exceeded` | the gateway's daily model budget is used up | cached questions still work; new ones after midnight UTC |
| 502 | `provider_error` | the model server failed or couldn't be reached | for local models: is the server running? (see below) |
| 503 | `provider_error` | that provider isn't configured (e.g. no `OPENAI_API_KEY`) | set it in `.env` |

---

## 11. Operating it

- **Health:** `GET /healthz` (the process is up) and `GET /readyz` (Redis answers). Docker uses `/readyz` as the health check.
- **Metrics:** `GET /metrics` in Prometheus format: today's requests, hits, tokens, spend, savings and the number of cache entries.
- **Data:** everything lives in Redis, saved to disk (append-only file) in the `redis-data` volume. Keys, limits, usage and the cache survive restarts. Back up that volume to keep them.
- **Scaling:** the gateway keeps no state of its own. Run more copies behind a load balancer; limits and the cache are shared through Redis.
- **Redis:** it must be Redis 8 (or Redis Stack), which includes the vector search the semantic cache needs, and the gateway must use database 0 (`/0` in `REDIS_URL`): vector indexes can only be created there.
- **Updating:** `git pull && docker compose up -d --build --wait`.
- **Public hosting:** put it behind HTTPS (the README shows a Caddy example), and keep `/admin` and `/metrics` private. `deploy/vm/` does all of this for a small VM.

---

## 12. Troubleshooting

**`upstream connection error … is your local model server running at …?`**
The gateway can't reach your model server. Check it answers from the gateway's point of view: inside Docker, `localhost` means the container itself, so use `host.docker.internal` (Options D and E) or the llama.cpp profile (which shares the host's network). If the server started after the gateway, just retry: the gateway looks again within 30 seconds.

**The gateway won't start: `EMBEDDING_BACKEND=local: could not get an embedding …`**
The embedding model isn't available. With Ollama: `ollama pull nomic-embed-text`. With llama.cpp, the embedding model needs its own `llama-server … --embeddings` (the llama.cpp profile starts one for you). Or use `EMBEDDING_BACKEND=hash`, which needs no model.

**Answers come back empty.** A reasoning model used its whole token budget thinking: see [section 7](#7-reasoning-models).

**Reworded questions never hit the cache.** With `EMBEDDING_BACKEND=hash`, only rewordings that share words are caught; switch to `local` for meaning-based matching. Also check that the model, system prompt and settings are the same between the two requests (section 6). You can lower `SEMANTIC_THRESHOLD` a little, but test with questions that look alike but mean different things, or the cache may start giving wrong answers.

**`Cannot create index on db != 0`.** Use database 0 in `REDIS_URL` (see section 11).

**`/v1/models` doesn't show my local models.** Check `LOCAL_BASE_URL` (it must end in `/v1`) and that the server is up; or list them yourself with `LOCAL_MODELS=llama3.2,qwen2.5:7b`.

**Every request is a `MISS` even when repeated.** Is `CACHE_ENABLED=true`? Are you sending `X-Cache-Control`? Is `temperature` changing between calls? Were the answers cut off (`finish_reason: "length"`), which are never cached?
