"""Load test: 30-line carts against 500 rules at a fixed request rate.

Halfway through, a new rule-set version is published. Afterwards we check:
  * p95 latency, measured from each request's *scheduled* send time, so any
    queueing (client or server) counts against us
  * no quote mixes versions: result.version == trace.version, and every quote
    sent after the publish finished uses the new version
  * 200 quotes priced on the old version replay to the same total and trace

Run it inside the compose network (Docker Desktop's port forwarding on
Windows/macOS can't open connections fast enough to be a fair client):
    docker compose run --rm harness -m harness.load
"""
import argparse
import os
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from harness.gen_rules import gen_cart, gen_rules

_local = threading.local()


def client(api):
    if not hasattr(_local, "c"):
        _local.c = httpx.Client(base_url=api, timeout=30)
    return _local.c


def pct(values, p):
    values = sorted(values)
    return values[min(len(values) - 1, int(len(values) * p / 100))]


def run(api, rps, seconds, threads=64):
    rng = random.Random(42)
    c = client(api)
    v_old = c.post("/rulesets", json={"rules": gen_rules(seed=7), "note": "load v_old"}).json()["version"]
    new_rules = gen_rules(seed=8)
    carts = [gen_cart(rng) for _ in range(500)]
    for cart in carts[:20]:
        c.post("/quotes", json=cart)          # warm-up: rule-set cache and connections

    results, publish = [], {}

    def one(i, scheduled):
        r = client(api).post("/quotes", json=carts[i % len(carts)])
        done = time.perf_counter()
        body = r.json()
        results.append({"sent": scheduled, "ms": (done - scheduled) * 1000,
                        "server_ms": float(r.headers["X-Process-Ms"]), "status": r.status_code,
                        "timing": dict(kv.split("=") for kv in r.headers.get("X-Timing-Ms", "").split()),
                        "quote_id": body.get("quote_id"), "version": body.get("version"),
                        "trace_version": body.get("trace", {}).get("version")})

    def publish_midway():
        time.sleep(seconds / 2)
        t0 = time.perf_counter()
        publish["version"] = client(api).post("/rulesets", json={"rules": new_rules, "note": "load v_new"}).json()["version"]
        publish["done_at"] = time.perf_counter()
        publish["ms"] = (publish["done_at"] - t0) * 1000

    publisher = threading.Thread(target=publish_midway)
    publisher.start()
    t_start = time.perf_counter()
    with ThreadPoolExecutor(threads) as pool:
        for i in range(rps * seconds):
            scheduled = t_start + i / rps     # open loop: send on schedule even if the server is slow
            delay = scheduled - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            pool.submit(one, i, scheduled)
    wall = time.perf_counter() - t_start
    publisher.join()

    v_new = publish["version"]
    errors = [r for r in results if r["status"] != 201]
    mixed = [r for r in results if r["version"] != r["trace_version"] or r["version"] not in (v_old, v_new)]
    stale_after_publish = [r for r in results if r["sent"] > publish["done_at"] and r["version"] != v_new]
    old_quotes = [r for r in results if r["version"] == v_old]

    sample = random.Random(1).sample(old_quotes, min(200, len(old_quotes)))
    with ThreadPoolExecutor(16) as pool:
        replays = list(pool.map(lambda q: client(api).get(f"/quotes/{q['quote_id']}/replay").json(), sample))

    ms = [r["ms"] for r in results]
    server = [r["server_ms"] for r in results]
    summary = {
        "requests": len(results), "achieved_rps": round(len(results) / wall, 1), "errors": len(errors),
        "latency_ms": {"p50": round(pct(ms, 50), 1), "p95": round(pct(ms, 95), 1), "p99": round(pct(ms, 99), 1)},
        "server_ms": {"p50": round(pct(server, 50), 1), "p95": round(pct(server, 95), 1),
                      "p99": round(pct(server, 99), 1)},
        "server_breakdown_p95_ms": {k: round(pct([float(r["timing"][k]) for r in results if r["timing"]], 95), 1)
                                    for k in ("pool", "read", "engine")},
        "versions": {"old": v_old, "new": v_new,
                     "quotes_on_old": len(old_quotes), "quotes_on_new": len(results) - len(old_quotes)},
        "publish_ms": round(publish["ms"], 1),
        "mixed_version_quotes": len(mixed),
        "old_version_after_publish": len(stale_after_publish),
        "replayed": len(replays),
        "replay_mismatches": sum(not r["matches"] or r["version"] != v_old for r in replays),
    }
    summary["ok"] = (not errors and not mixed and not stale_after_publish and summary["replay_mismatches"] == 0
                     and len(replays) == 200 and summary["achieved_rps"] >= 0.95 * rps
                     and summary["latency_ms"]["p95"] < 50)
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default=os.environ.get("API_URL", "http://127.0.0.1:8080"))
    ap.add_argument("--rps", type=int, default=200)
    ap.add_argument("--seconds", type=int, default=30)
    args = ap.parse_args()
    s = run(args.api, args.rps, args.seconds)
    for k, v in s.items():
        print(f"{k:28} {v}")
    raise SystemExit(0 if s["ok"] else 1)
