# What Cachegate does

Cachegate is a **gateway** that sits between your applications and the AI models they call. Applications send their requests to Cachegate instead of straight to a model provider. Cachegate answers from its cache when it can, sends everything else on to the right model, and keeps track of who used what.

```
your apps ──►  Cachegate  ──►  a model: on your own GPU (Ollama, llama.cpp, vLLM, LM Studio),
(any OpenAI SDK,   │             or hosted (OpenAI, Groq, OpenRouter, Anthropic…)
 curl, …)          │
                   └── Redis: the cache, keys, limits and usage records
```

It speaks the **OpenAI API**. Any program that already works with OpenAI works with Cachegate after changing one setting, the base URL.

## The problem it solves

Applications that use language models tend to ask the same things over and over:

- a support bot gets "how do I reset my password?" hundreds of times a day, in slightly different words;
- an internal assistant is asked the same policy questions by different people;
- tests and evaluation scripts send identical prompts on every run.

Each of those is a full model call. With a hosted model, each one costs money; with a model on your own GPU, each one takes GPU time and makes everyone else wait. And when several teams or customers share one model, someone has to stop one of them from using it all, and work out who used how much.

Cachegate handles all of that in one place, without changing the applications.

## What happens to a request

Every request goes through the same steps, in this order:

1. **Who is asking.** The request carries an API key (`Authorization: Bearer cg_…`). Each key belongs to a **tenant**: a customer, team or app. Unknown or revoked keys are refused.
2. **Rate limit.** Each tenant may send a set number of requests per minute. The count is kept in Redis, so the limit holds even if several copies of the gateway run side by side.
3. **Daily budget.** Each tenant has a number of tokens it may use per day. When it's used up, requests are refused until the next day.
4. **Exact cache.** If this tenant has sent exactly the same request before (same model, same messages, same settings), the stored answer comes back straight away, in a few milliseconds.
5. **Semantic cache.** If not, Cachegate checks whether the tenant has asked something that *means the same*: "What's the capital city of France?" after "What is the capital of France?". If the two are similar enough, the stored answer is returned.
6. **The model.** Only if neither cache has an answer does the request go to a model. Cachegate picks the model from the name in the request, sends it on, and passes the answer back, streamed word by word if asked.
7. **Records.** The request is counted: tokens, cost, time taken, and whether the cache answered. A complete answer is stored in the cache for next time.

Every response says what happened, in a header (`X-Cache: MISS`, `HIT-EXACT` or `HIT-SEMANTIC`) and in an extra `cachegate` field in the body.

## The cache, in more detail

### Two levels

- **Exact match** compares a fingerprint of the whole request. It's instant and can't be wrong: it only fires for identical requests.
- **Semantic match** turns the question into a list of numbers that captures its meaning (an *embedding*), and looks for the closest earlier question with Redis's vector search. If the closeness is above a threshold, the earlier answer is reused.

### Why it doesn't give wrong answers

A semantic cache is only useful if it never answers a *different* question with a stored answer. Cachegate guards against that in three ways:

- **Only the last question is compared.** Everything else that shapes an answer (the model, the system prompt, the earlier turns of the conversation, the temperature and other settings) must match exactly. A stored answer is never reused in a different conversation, with a different model, or for a different tenant.
- **The threshold is measured, not guessed.** With the open-source `nomic-embed-text` model, rewordings of the same question scored 0.91 to 0.98, while the closest *different* questions ("capital of France" vs. "of Germany", "cancel" vs. "upgrade my subscription") scored at most 0.77. The default threshold, 0.88, sits between the two. When in doubt, it misses the cache and asks the model.
- **Only complete answers are stored.** Answers that were cut off, empty or failed are never cached.

### How similarity is measured: three choices

| Choice | What it is | When to use it |
|---|---|---|
| `hash` (default) | A small built-in method that compares words and word fragments. No model, no download, works offline. | Small servers, CI, anywhere you want no extra moving parts. Catches reworded and reordered questions, not synonyms. |
| `local` | An open-source embedding model on your own server (e.g. `nomic-embed-text`) | The best match quality without sending text anywhere |
| `openai` | OpenAI's embedding API | If you already use OpenAI |

## Tenants, keys, limits and metering

- **Tenants** are the unit of separation. Each has its own keys, cache, limits and usage records. One tenant's cached answers are never served to another.
- **Keys** look like `cg_…`. Only a fingerprint of each key is stored, so a leaked database doesn't leak keys. A tenant can have several keys, and any key can be revoked.
- **Limits**: requests per minute and tokens per day, per tenant. Cache hits don't count against the token budget.
- **Metering**: per tenant and per day, Cachegate records requests, tokens, **money spent** (at each model's price), **money saved** by the cache, **tokens saved**, **time saved**, errors and rate-limited requests. With models on your own hardware the money columns stay at zero, and tokens and time saved show the benefit.

## Which models it can use

The model name in each request decides where it goes:

| Model name | Goes to |
|---|---|
| a model your local server offers (e.g. `llama3.2:3b`), or `local/<name>` | your own server: Ollama, llama.cpp, vLLM or LM Studio. No key needed. |
| `gpt-…`, `o3`, … | OpenAI, or any hosted API with the same interface (Groq, OpenRouter, Together…) |
| `claude-…` | Anthropic |
| `mock-small`, `mock-large` | a built-in fake model that needs no network or key: for demos and tests |

Cachegate reads the model list from your servers when it starts (and again later if a server wasn't up yet), so `GET /v1/models` shows what's really available.

## The dashboard

At `/dashboard/` there's a web page with no build step and no external scripts. Sign in with:

- **a tenant key**, to see that tenant's requests, cache hit rate, spend and savings, a chart of cache outcomes, its limits, a live log of recent requests, and a **playground** for sending test prompts;
- **the admin key**, to see every tenant together and create, change or delete tenants.

On the public demo, a **Get a demo key** button gives each visitor their own short-lived key.

## What it is not

- **Not a model.** It doesn't generate anything itself (apart from the mock models); it makes calls to models cheaper, faster and controlled.
- **Not a prompt store or chat history.** It caches answers to reuse them; it doesn't keep conversations for users.
- **Not a tool-calling proxy, yet.** Requests that use function or tool calling are refused for now (see the roadmap in the README).

## Where to go next

- [HOW-TO-USE.md](HOW-TO-USE.md): run it, create keys, call it from code, read the dashboard, operate it.
- [USE_CASES.md](USE_CASES.md): what teams use it for, with the settings for each case.
- [README](../README.md): the technical overview, configuration reference and tests.
