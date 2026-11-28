"""Synthetic menu, 500-rule rule set and 30-line carts for the load test.

Seeded, so every run produces the same data.
"""
import random

CATEGORIES = [f"cat{i:02d}" for i in range(20)]
CATALOG = [{"sku": f"sku{i:03d}", "category": CATEGORIES[i % 20], "price": 100 * (5 + (i * 37) % 60)}
           for i in range(300)]


def _target(rng):
    if rng.random() < 0.85:
        return {"sku": rng.choice(CATALOG)["sku"]}
    return {"category": rng.choice(CATEGORIES)}


def gen_rules(n=500, seed=7):
    rng = random.Random(seed)
    rules = []
    for i in range(n):
        rid = f"L{i:03d}"
        roll = rng.random()
        r = {"id": rid, "priority": rng.randint(0, 5)}
        if roll < 0.55:
            r.update(type="percent", target=_target(rng), percent=rng.choice([5, 10, 15, 20, 25, 30]))
        elif roll < 0.80:
            r.update(type="fixed", target=_target(rng), amount=rng.choice([50, 100, 200, 300]))
        elif roll < 0.90:
            r.update(type="bxgy", buy={"target": {"sku": rng.choice(CATALOG)["sku"]}, "qty": rng.randint(1, 2)},
                     get={"target": _target(rng), "qty": 1})
        elif roll < 0.97:
            items = [{"target": {"sku": rng.choice(CATALOG)["sku"]}, "qty": 1} for _ in range(rng.randint(2, 3))]
            r.update(type="bundle", items=items, price=rng.choice([500, 1000, 1500]))
        else:
            r.update(type="threshold", min_spend=rng.choice([5000, 10000, 20000]),
                     **rng.choice([{"amount": 500}, {"percent": 5}]))
        if rng.random() < 0.3:
            r["group"] = f"grp{rng.randint(0, 9)}"
        if rng.random() < 0.05:
            r["conditions"] = rng.choice([{"nth_visit": 3}, {"once_per_30d": True}])
        rules.append(r)
    return rules


def gen_cart(rng, lines=30):
    items = rng.sample(CATALOG, lines)
    return {"customer_id": f"load-{rng.randint(1, 5000)}", "branch": f"b{rng.randint(1, 50)}",
            "lines": [dict(item, qty=rng.randint(1, 3)) for item in items]}
