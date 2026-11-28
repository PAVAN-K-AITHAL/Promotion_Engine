"""Runs every definition-of-done check against the running stack and prints a summary.

    docker compose run --rm harness -m harness.check_invariants

Checks:
  1. golden pack: 40 carts priced correctly (incl. carts where greedy is wrong),
     line discounts sum exactly to the order discount
  2. determinism: the same cart x1000 (across both replicas) gives one total and one trace
  3. once-per-30d: 200 concurrent redemptions across 2 replicas -> exactly 1 success
  4. load: 200 rps of 30-line carts, version published mid-load, no mixed quotes,
     200 old quotes replay to matching totals, p95 < 50 ms
"""
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx

from harness import concurrency, golden, load
from harness.gen_rules import CATALOG

API = os.environ.get("API_URL", "http://127.0.0.1:8080")
REPLICAS = [os.environ.get("API1_URL", "http://127.0.0.1:8001"), os.environ.get("API2_URL", "http://127.0.0.1:8002")]


def determinism(api, runs=1000):
    rules = [
        {"id": "A", "type": "fixed", "target": {"category": CATALOG[0]["category"]}, "amount": 100, "priority": 5},
        {"id": "B", "type": "fixed", "target": {"sku": CATALOG[0]["sku"]}, "amount": 100, "priority": 5},
        {"id": "C", "type": "percent", "target": {"sku": CATALOG[20]["sku"]}, "percent": 10, "group": "g"},
        {"id": "D", "type": "percent", "target": {"sku": CATALOG[20]["sku"]}, "percent": 10, "group": "g"},
        {"id": "T", "type": "threshold", "min_spend": 1000, "amount": 1000},
    ]
    cart = {"lines": [dict(CATALOG[i], qty=1 + i % 3) for i in (0, 20, 40, 60, 80)]}
    local = threading.local()

    def one(_):
        if not hasattr(local, "c"):
            local.c = httpx.Client(base_url=api, timeout=30)
        q = local.c.post("/quotes", json=cart).json()
        return json.dumps({"total": q["total"], "lines": q["lines"], "trace": q["trace"]}, sort_keys=True)

    with httpx.Client(base_url=api) as c:
        c.post("/rulesets", json={"rules": rules, "note": "determinism"}).raise_for_status()
    with ThreadPoolExecutor(16) as pool:
        distinct = set(pool.map(one, range(runs)))
    return {"runs": runs, "distinct_results": len(distinct), "ok": len(distinct) == 1}


def main():
    checks = {}
    print("1/4 golden carts ...", flush=True)
    checks["golden_carts"] = golden.check(API, verbose=False)
    print("2/4 determinism x1000 ...", flush=True)
    checks["determinism"] = determinism(API)
    print("3/4 200 concurrent once-per-30d redemptions ...", flush=True)
    checks["once_per_30d"] = concurrency.run(REPLICAS, n=200, gateway=API)
    print("4/4 load test, 200 rps x 30 s ...", flush=True)
    checks["load"] = load.run(API, 200, 30)

    print()
    for name, result in checks.items():
        status = "PASS" if result["ok"] else "FAIL"
        detail = {k: v for k, v in result.items() if k != "ok"}
        print(f"{status}  {name:14} {detail}")
    all_ok = all(r["ok"] for r in checks.values())
    print("\nALL INVARIANTS HOLD" if all_ok else "\nSOME CHECKS FAILED")
    raise SystemExit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
