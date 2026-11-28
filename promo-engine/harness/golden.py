"""Golden cart pack: 8 hand-built carts where greedy is wrong + 32 random ones.

    python -m harness.golden build                 # writes harness/golden_carts.json
    python -m harness.golden check [--api URL]     # prices every cart through the API

Expected totals: hand-computed for the 8 hand-built carts (and re-checked with
brute force), brute force for the random ones.
"""
import argparse
import json
import os
import random
from pathlib import Path

from harness.reference import brute_force_total, greedy_total

GOLDEN_FILE = Path(__file__).with_name("golden_carts.json")

SKUS = [("a", "x"), ("b", "x"), ("c", "y"), ("d", "y")]


def L(sku, category, price, qty=1):
    return {"sku": sku, "category": category, "price": price, "qty": qty}


def pct(rid, target, percent, **kw):
    return {"id": rid, "type": "percent", "target": target, "percent": percent, **kw}


# (name, rules, lines, hand-computed best total)
HAND_BUILT = [
    ("worked_example_x_vs_y",
     [{"id": "X", "type": "bxgy", "buy": {"target": {"sku": "shirt"}, "qty": 2},
       "get": {"target": {"sku": "cap"}, "qty": 1}},
      pct("Y", {"sku": "shirt"}, 40)],
     [L("shirt", "tops", 2000, 2), L("cap", "hats", 1000)],
     3400),   # Y on both shirts: 5000 - 1600
    ("bundle_blocks_two_percents",
     [{"id": "COMBO", "type": "bundle", "price": 1500,
       "items": [{"target": {"sku": "burger"}, "qty": 1}, {"target": {"sku": "fries"}, "qty": 1}]},
      pct("BURGER50", {"sku": "burger"}, 50), pct("FRIES60", {"sku": "fries"}, 60)],
     [L("burger", "food", 2000), L("fries", "food", 1000)],
     1400),   # 1000 + 400, bundle would be 1500
    ("exclusive_group_big_unit_vs_many_units",
     [{"id": "CAP900", "type": "fixed", "target": {"sku": "cap"}, "amount": 900, "group": "g"},
      pct("SHIRT30", {"sku": "shirt"}, 30, group="g")],
     [L("shirt", "tops", 2000, 3), L("cap", "hats", 1000)],
     5200),   # 7000 - 3 * 600
    ("order_rule_vs_item_rule_same_group",
     [{"id": "JACKET", "type": "fixed", "target": {"sku": "jacket"}, "amount": 1500, "group": "g"},
      {"id": "SPEND", "type": "threshold", "min_spend": 5000, "percent": 40, "group": "g"}],
     [L("jacket", "outer", 5000)],
     3000),   # 40% of 5000, item rule would give 3500
    ("buy2get1_vs_two_percents",
     [{"id": "B2G1", "type": "bxgy", "buy": {"target": {"category": "tops"}, "qty": 2},
       "get": {"target": {"category": "tops"}, "qty": 1}},
      pct("SHIRT40", {"sku": "shirt"}, 40), pct("TEE30", {"sku": "tee"}, 30)],
     [L("shirt", "tops", 3000, 2), L("tee", "tops", 2000)],
     5000),   # 8000 - 2400 - 600, free tee would be 6000
    ("bxgy_vs_bundle_plus_percent",
     [{"id": "BURGER_FRIES", "type": "bxgy", "buy": {"target": {"sku": "burger"}, "qty": 1},
       "get": {"target": {"sku": "fries"}, "qty": 1}},
      {"id": "SIDES", "type": "bundle", "price": 900,
       "items": [{"target": {"sku": "fries"}, "qty": 1}, {"target": {"sku": "drink"}, "qty": 1}]},
      pct("BURGER30", {"sku": "burger"}, 30)],
     [L("burger", "food", 2000), L("fries", "food", 1000), L("drink", "food", 500)],
     2300),   # 600 + 600 off, free fries would be 2500
    ("pairs_vs_percent_on_expensive_units",
     [{"id": "B1G1", "type": "bxgy", "buy": {"target": {"category": "pizza"}, "qty": 1},
       "get": {"target": {"category": "pizza"}, "qty": 1}},
      pct("LARGE60", {"sku": "large"}, 60), pct("MEDIUM60", {"sku": "medium"}, 60)],
     [L("large", "pizza", 1500), L("medium", "pizza", 1400), L("small", "pizza", 600), L("mini", "pizza", 500)],
     1760),   # 900 + 840 + free mini (500): 4000 - 2240
    ("threshold_beats_item_in_same_group",
     [pct("SHOES25", {"sku": "shoes"}, 25, group="g"),
      {"id": "BIGSPEND", "type": "threshold", "min_spend": 4000, "amount": 1500, "group": "g"}],
     [L("shoes", "feet", 2500, 2)],
     3500),   # 1500 off the order, item rule would give 3750
]


def random_target(rng):
    sku, cat = rng.choice(SKUS)
    return {"sku": sku} if rng.random() < 0.6 else {"category": cat}


def random_rule(rng, i, groups=(None, None, "g1", "g2"), kinds=("percent", "fixed", "bxgy", "bundle", "threshold")):
    kind = rng.choice(kinds)
    r = {"id": f"R{i:02d}", "type": kind, "priority": rng.randint(0, 3), "group": rng.choice(groups)}
    if kind == "percent":
        r.update(target=random_target(rng), percent=rng.choice([10, 25, 40, 50]))
    elif kind == "fixed":
        r.update(target=random_target(rng), amount=rng.choice([100, 300, 700]))
    elif kind == "bxgy":
        r.update(buy={"target": random_target(rng), "qty": rng.randint(1, 2)},
                 get={"target": random_target(rng), "qty": 1})
    elif kind == "bundle":
        r.update(items=[{"target": random_target(rng), "qty": 1} for _ in range(rng.randint(2, 3))],
                 price=rng.choice([1000, 1500, 2000]))
    else:
        r.update(min_spend=rng.choice([1000, 3000, 5000]), **rng.choice([{"amount": 400}, {"percent": 10}]))
    return r


def random_case(rng, max_rules=6, max_units=6, **rule_kw):
    rules = [random_rule(rng, i, **rule_kw) for i in range(rng.randint(2, max_rules))]
    lines, units = [], 0
    for sku, cat in rng.sample(SKUS, rng.randint(1, 4)):
        qty = rng.randint(1, 3)
        if units + qty > max_units:
            break
        units += qty
        lines.append(L(sku, cat, rng.choice([500, 800, 1000, 1500, 2000]), qty))
    return rules, lines or [L("a", "x", 1000)]


def build():
    carts = []
    for name, rules, lines, expected in HAND_BUILT:
        assert brute_force_total(rules, lines) == expected, name
        greedy = greedy_total(rules, lines)
        assert greedy > expected, f"{name}: greedy should be worse"
        carts.append({"name": name, "rules": rules, "lines": lines, "expected_total": expected,
                      "greedy_total": greedy, "greedy_wrong": True})
    rng = random.Random(40)
    while len(carts) < 40:
        rules, lines = random_case(rng)
        expected = brute_force_total(rules, lines)
        if expected == sum(l["price"] * l["qty"] for l in lines):
            continue  # skip carts with no discount at all; they test nothing
        greedy = greedy_total(rules, lines)
        carts.append({"name": f"random_{len(carts):02d}", "rules": rules, "lines": lines,
                      "expected_total": expected, "greedy_total": greedy, "greedy_wrong": greedy != expected})
    GOLDEN_FILE.write_text(json.dumps(carts, indent=1))
    print(f"wrote {len(carts)} carts, greedy wrong on {sum(c['greedy_wrong'] for c in carts)}")


def check(api, verbose=True):
    """Price every golden cart through the API. Also checks line discounts sum exactly."""
    import httpx
    carts = json.loads(GOLDEN_FILE.read_text())
    failures = 0
    with httpx.Client(base_url=api, timeout=30) as c:
        for cart in carts:
            c.post("/rulesets", json={"rules": cart["rules"], "note": f"golden {cart['name']}"}).raise_for_status()
            q = c.post("/quotes", json={"lines": cart["lines"]}).json()
            ok = (q["total"] == cart["expected_total"]
                  and sum(l["discount"] for l in q["lines"]) == q["discount"])
            failures += not ok
            if verbose:
                flag = " (greedy would give %d)" % cart["greedy_total"] if cart["greedy_wrong"] else ""
                print(f"{'PASS' if ok else 'FAIL'} {cart['name']}: got {q['total']}, "
                      f"expected {cart['expected_total']}{flag}")
    if verbose:
        print(f"{len(carts) - failures}/{len(carts)} golden carts correct")
    return {"carts": len(carts), "correct": len(carts) - failures,
            "greedy_wrong_carts": sum(c["greedy_wrong"] for c in carts), "ok": failures == 0}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["build", "check"])
    ap.add_argument("--api", default=os.environ.get("API_URL", "http://127.0.0.1:8080"))
    args = ap.parse_args()
    if args.cmd == "build":
        build()
    else:
        raise SystemExit(0 if check(args.api)["ok"] else 1)
