"""Random small carts: the engine must match an independent brute force."""
import random

from app.engine import price
from app.rules import RuleSet, parse_lines
from harness.reference import brute_force_total

SKUS = [("a", "x"), ("b", "x"), ("c", "y"), ("d", "y")]
GROUPS = [None, None, "g1", "g2"]


def random_target(rng):
    sku, cat = rng.choice(SKUS)
    return {"sku": sku} if rng.random() < 0.6 else {"category": cat}


def random_rule(rng, i):
    kind = rng.choice(["percent", "fixed", "bxgy", "bundle", "threshold"])
    r = {"id": f"R{i:02d}", "type": kind, "priority": rng.randint(0, 3), "group": rng.choice(GROUPS)}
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


def random_case(rng):
    rules = [random_rule(rng, i) for i in range(rng.randint(2, 6))]
    lines, units = [], 0
    for sku, cat in rng.sample(SKUS, rng.randint(1, 4)):
        qty = rng.randint(1, 3)
        if units + qty > 6:
            break
        units += qty
        lines.append({"sku": sku, "category": cat, "price": rng.choice([500, 800, 1000, 1500, 2000]), "qty": qty})
    if not lines:
        lines = [{"sku": "a", "category": "x", "price": 1000, "qty": 1}]
    return rules, lines


def test_engine_matches_brute_force_on_random_carts():
    rng = random.Random(2026)
    for case in range(400):
        rules, lines = random_case(rng)
        got = price(RuleSet.from_json(rules), parse_lines(lines))["total"]
        want = brute_force_total(rules, lines)
        assert got == want, f"case {case}: engine {got} != brute force {want}\nrules={rules}\nlines={lines}"
