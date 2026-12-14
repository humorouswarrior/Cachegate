# Use cases

Cachegate sits between your applications and the models they call. Every case below uses the same three things it does: **one OpenAI-compatible endpoint** for any model (hosted or open-source), **a cache** that answers repeated and reworded questions in milliseconds, and **per-tenant keys, limits and metering**.

Each case lists what it solves and the settings to use. Every setting is an environment variable (see [`.env.example`](../.env.example)).

---

## 1. A customer-support assistant that stops paying for the same answer

**The situation.** A support bot or help-centre search box gets the same questions all day: "how do I reset my password", "I forgot my password, how can I reset it?", "reset password". Each one is a full model call.

**What Cachegate does.** The first answer is cached. Exact repeats come back from Redis in about 2 ms. Rewordings that mean the same thing are matched by the semantic cache and served the same answer. Questions that only *look* similar ("change my email" vs. "reset my password") don't match, because the threshold is set above the similarity of different-meaning questions.

**Settings.**

```bash
EMBEDDING_BACKEND=local            # an open-source embedding model catches rewordings that share few words
LOCAL_BASE_URL=http://ollama:11434/v1
LOCAL_EMBEDDING_MODEL=nomic-embed-text
CACHE_TTL_SECONDS=604800           # a week: support answers change slowly
```

Keep the bot's system prompt fixed: the cache only reuses an answer produced under the same system prompt, model and conversation so far. When the help content changes, clear the cache with `DELETE /admin/tenants/{id}/cache`.

**What to watch.** The dashboard's cache hit rate and **latency saved**. With a hosted model, also **dollars saved**.

---

## 2. Private AI for a company that can't send data to an outside API

**The situation.** Legal, healthcare, finance or a company under a data-residency rule wants an internal assistant, but prompts may contain confidential data and can't go to a third-party API.

**What Cachegate does.** It runs entirely on your own infrastructure. The gateway, Redis, the chat model and the embedding model are all local, and no API key is needed. Teams still get the OpenAI API they already code against, plus per-team keys, rate limits and usage reports.

**Settings.** The Ollama stack:

```bash
docker compose -f docker-compose.yml -f docker-compose.ollama.yml up -d --build --wait
```

Or an existing GPU server running llama.cpp or vLLM:

```bash
DEFAULT_PROVIDER=local
LOCAL_BASE_URL=http://gpu-box:8000/v1
EMBEDDING_BACKEND=local
```

Each tenant's cache entries are tagged with the tenant and searched with a tenant filter, so one team's cached answers are never served to another team.

---

## 3. Sharing one GPU between several teams or apps

**The situation.** One GPU server runs a 7B to 70B open model, and several teams or services want to use it. Without control, one batch job can starve everyone else.

**What Cachegate does.** Each team gets its own API key with a **requests-per-minute limit** and a **daily token budget**. The limits are enforced atomically in Redis, so they hold across any number of gateway replicas. Every cache hit is a request the GPU never sees, and the dashboard shows each team's usage, hit rate and the GPU time the cache saved.

**Settings.**

```bash
curl -X POST localhost:8000/admin/tenants -H "X-Admin-Key: $ADMIN_API_KEY" \
     -H 'content-type: application/json' -d '{"name": "search-team", "rpm": 30, "daily_token_limit": 2000000}'
```

To charge teams for GPU time, give the local models an internal price, e.g. `PRICING_JSON='{"llama3.1:70b": [0.20, 0.60]}'`, and the dashboard reports spend per team in those units.

---

## 4. A SaaS product that resells AI features to its customers

**The situation.** Your product has an AI feature, and you need to know what each customer costs you, cap heavy users, and keep margins as usage grows.

**What Cachegate does.** Each customer is a tenant with its own key, rate limit and daily token quota. Every request is metered: tokens, dollars spent at the model's price, and dollars saved by the cache, per tenant and per day (`GET /admin/usage`). Users who exceed a limit get a standard `429` with `Retry-After`, which OpenAI SDKs already handle.

**Settings.** A hosted model for quality, plus the semantic cache:

```bash
OPENAI_API_KEY=sk-...
EMBEDDING_BACKEND=openai
DEFAULT_DAILY_TOKEN_LIMIT=200000     # the free-plan allowance
```

For a cheaper tier, route the same feature to an open-source model by name (`model="llama3.2:3b"`) behind the same gateway.

---

## 5. Switching between hosted and open-source models without changing code

**The situation.** You start on a hosted API and want to try an open-source model for cost or privacy. You may want to send different features to different models, or fall back when one is down.

**What Cachegate does.** The application always talks to one endpoint with one SDK. The model name decides where a request goes: `gpt-4o-mini` → OpenAI, `claude-haiku-5-5` → Anthropic, `llama3.2:3b` → your Ollama server, `local/<name>` → your local server explicitly. Moving a feature from a hosted model to an open-source one is a change to the model name, nothing else.

**Settings.** Configure every provider you want available at once:

```bash
OPENAI_API_KEY=sk-...
ANTHROPIC_API_KEY=sk-ant-...
LOCAL_BASE_URL=http://localhost:11434/v1
```

`GET /v1/models` lists everything that's available.

---

## 6. Faster, cheaper development, CI and evaluations

**The situation.** Developers and CI pipelines send the same prompts over and over: integration checks, prompt iteration, evaluation suites re-run after every change. That burns tokens and makes pipelines slow and flaky.

**What Cachegate does.**
- **Exact cache:** a re-run of an unchanged evaluation set is answered from the cache in milliseconds, at no cost. Use `X-Cache-Control: no-cache` on the runs that must hit the model.
- **Mock provider:** `mock-small` and `mock-large` answer deterministically with no network and no key. Point CI at them to check your application's wiring, then use a real model only where the answer matters.
- **Open-source models:** a small local model (`qwen2.5:0.5b` runs on a laptop CPU) gives realistic answers for development at no cost.

**Settings.** For CI:

```bash
DEFAULT_PROVIDER=mock
MOCK_LATENCY_MS=0
```

For a developer laptop: the Ollama stack with a small model, `OLLAMA_CHAT_MODEL=qwen2.5:0.5b`.

---

## 7. Absorbing traffic spikes on a slow model

**The situation.** A popular page or a product launch sends many people the same few questions at once. A large model on modest hardware answers in seconds, so a queue forms.

**What Cachegate does.** Once the first answer is in, every identical or equivalent question is served from Redis, and the model's queue only holds questions it hasn't seen. The rate limiter turns a flood into fast `429`s with `Retry-After` instead of a growing backlog.

**What to watch.** `/metrics` (Prometheus) for cache hit rate and latency, and the live request log on the dashboard.

---

## When not to use the cache

- **Answers that must be fresh** (stock prices, "what's on my calendar"): send `X-Cache-Control: no-cache`, or `bypass` to also skip storing the answer.
- **Creative output** where users expect variety: use a high `temperature` (it's part of the cache key, so creative and factual calls never share entries) or skip the cache for those calls.
- **Personalised answers** where the personal data is in an earlier turn or the system prompt: these are already safe, because everything except the last user message is part of the cache key. Use one tenant per customer if their data must never meet.
