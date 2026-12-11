#!/usr/bin/env python3
"""Generate realistic demo traffic so the dashboard has something to show.

Creates two tenants and sends a mix of repeated, reworded and fresh prompts.
Standard library only:  python3 scripts/demo_traffic.py --admin-key $ADMIN_API_KEY
"""

from __future__ import annotations

import argparse
import json
import random
import urllib.error
import urllib.request

QUESTIONS = [
    ["What is the capital of France?", "What's the capital city of France?", "Tell me the capital of France"],
    ["Explain Redis sorted sets", "Can you explain sorted sets in Redis?", "explain redis sorted sets please"],
    ["How do I reverse a list in Python?", "how to reverse a list in python", "How can I reverse a Python list?"],
    ["What is a vector database?", "what is a vector database", "Explain what a vector database is"],
    ["Summarise the plot of Hamlet", "please summarise the plot of hamlet", "Summarise Hamlet's plot"],
    ["Write a SQL query to count users by country", "SQL query that counts users per country"],
]
FRESH = [
    "Draft a polite reminder email about an unpaid invoice",
    "Give me three names for a coffee shop",
    "What is the difference between TCP and UDP?",
    "Translate 'good morning' into Spanish",
    "List five uses for baking soda",
    "Explain big-O notation to a beginner",
]


def call(base: str, path: str, body: dict | None, headers: dict) -> tuple[int, dict, dict]:
    req = urllib.request.Request(
        base + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"content-type": "application/json", **headers},
        method="POST" if body is not None else "GET",
    )
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, dict(r.headers), json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), json.loads(e.read() or b"{}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--admin-key", required=True)
    ap.add_argument("--requests", type=int, default=60)
    args = ap.parse_args()
    admin = {"X-Admin-Key": args.admin_key}

    keys = []
    for name, rpm in (("Acme Corp", 120), ("Globex", 30)):
        _, _, t = call(args.base, "/admin/tenants", {"name": name, "rpm": rpm}, admin)
        keys.append((name, t["api_key"]))
        print(f"tenant {name}: {t['tenant']['id']}  key {t['api_key']}")

    random.seed(7)
    counts: dict[str, int] = {}
    for i in range(args.requests):
        name, key = keys[0] if i % 3 else keys[1]
        if random.random() < 0.2:
            prompt = random.choice(FRESH) + f" (variant {i})"
        else:
            prompt = random.choice(random.choice(QUESTIONS))
        model = random.choice(["mock-large", "mock-large", "mock-small"])
        status, headers, _ = call(
            args.base,
            "/v1/chat/completions",
            {"model": model, "messages": [{"role": "user", "content": prompt}]},
            {"Authorization": f"Bearer {key}"},
        )
        outcome = headers.get("x-cache", str(status)) if status == 200 else str(status)
        counts[outcome] = counts.get(outcome, 0) + 1
    print("outcomes:", counts)
    print(f"open {args.base}/dashboard/ and sign in with the admin key or a tenant key above")


if __name__ == "__main__":
    main()
