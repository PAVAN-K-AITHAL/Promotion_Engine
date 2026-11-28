"""N concurrent once-per-30d redemptions for one customer, split across two replicas.

Invariant: exactly one order gets the offer; every other order is repriced
without it and says why (once_per_30d_claim_lost).

    python -m harness.concurrency            # 200 redemptions on :8001 and :8002
"""
import argparse
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx

SHIRT = {"sku": "shirt", "category": "tops", "price": 2000, "qty": 2}


def run(replicas, n=200, gateway=None):
    gateway = gateway or replicas[0]
    tag = uuid.uuid4().hex[:8]
    rule_id, customer = f"ONCE-{tag}", f"cust-{tag}"
    rules = [{"id": rule_id, "type": "fixed", "target": {"sku": "shirt"}, "amount": 500,
              "conditions": {"once_per_30d": True}}]

    # one shared client: creating a client per request is slow (TLS setup) and skews timing
    with httpx.Client(timeout=60, limits=httpx.Limits(max_connections=100)) as c:
        version = c.post(f"{gateway}/rulesets", json={"rules": rules, "note": "concurrency"}).json()["version"]
        # every quote is made before any redemption, so every quote includes the offer
        quotes = [c.post(f"{replicas[i % len(replicas)]}/quotes",
                         json={"customer_id": customer, "branch": f"b{i % 50}", "lines": [SHIRT]}).json()
                  for i in range(n)]
        assert all(rule_id in [a["rule"] for a in q["trace"]["applied"]] for q in quotes)

        def redeem(i):
            r = c.post(f"{replicas[i % len(replicas)]}/orders", json={"quote_id": quotes[i]["quote_id"]})
            r.raise_for_status()
            return r.json()

        with ThreadPoolExecutor(max_workers=50) as pool:
            orders = list(pool.map(redeem, range(n)))

    winners = [o for o in orders if rule_id in o["claims"]]
    losers = [o for o in orders if rule_id in o["lost"]]
    explained = all({"rule": rule_id, "reason": "once_per_30d_claim_lost"} in o["result"]["trace"]["rejected"]
                    for o in losers)
    return {"version": version, "redemptions": n, "winners": len(winners), "losers": len(losers),
            "loser_totals": sorted({o["total"] for o in losers}),
            "winner_total": winners[0]["total"] if winners else None,
            "losers_explained": explained,
            "ok": len(winners) == 1 and len(losers) == n - 1 and explained}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--replicas", nargs="+", default=["http://127.0.0.1:8001", "http://127.0.0.1:8002"])
    ap.add_argument("-n", type=int, default=200)
    args = ap.parse_args()
    summary = run(args.replicas, args.n)
    print(summary)
    raise SystemExit(0 if summary["ok"] else 1)
