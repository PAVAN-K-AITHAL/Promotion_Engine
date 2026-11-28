"""Independent reference pricers, used only to check the engine.

brute_force_total: tries every disjoint set of rule applications over the
individual units (exponential, fine for <= 8 units). Written separately from
app/engine.py on purpose: it works on single units, not line counts.

greedy_total: "biggest saving first" baseline, to show where greedy is wrong.

Neither handles visit/claim conditions; the checks only use carts without them.
"""
import itertools


def _matches(target, unit):
    key, value = next(iter(target.items()))
    return unit[key] == value


def _units(lines):
    return [{"sku": l["sku"], "category": l["category"], "price": l["price"]}
            for l in lines for _ in range(l["qty"])]


def _multi_apps(rule, units, free):
    """Every way to apply a bxgy/bundle rule once, using only free units."""
    if rule["type"] == "bxgy":
        parts = [(rule["buy"]["target"], rule["buy"]["qty"]), (rule["get"]["target"], rule["get"]["qty"])]
    else:
        parts = [(it["target"], it["qty"]) for it in rule["items"]]

    results = {}

    def fill(k, left, chosen):
        if k == len(parts):
            key = frozenset(chosen)
            if rule["type"] == "bxgy":
                get_t, get_q = rule["get"]["target"], rule["get"]["qty"]
                prices = sorted(units[u]["price"] for u in chosen if _matches(get_t, units[u]))
                saving = sum(prices[:get_q])
            else:
                saving = sum(units[u]["price"] for u in chosen) - rule["price"]
            if saving > 0:
                results[key] = max(saving, results.get(key, 0))
            return
        target, qty = parts[k]
        for combo in itertools.combinations([u for u in sorted(left) if _matches(target, units[u])], qty):
            fill(k + 1, left - set(combo), chosen + list(combo))

    fill(0, set(free), [])
    return results


def _unit_saving(rule, unit):
    if not _matches(rule["target"], unit):
        return 0
    if rule["type"] == "percent":
        return unit["price"] * rule["percent"] // 100
    return min(rule["amount"], unit["price"])


def _groups_ok(rule_ids, by_id):
    owner = {}
    for rid in rule_ids:
        g = by_id[rid].get("group")
        if g is not None and owner.setdefault(g, rid) != rid:
            return False
    return True


def _order_saving(rule, net):
    if "percent" in rule:
        return net * rule["percent"] // 100
    return min(rule["amount"], net)


def brute_force_total(rules, lines):
    units = _units(lines)
    by_id = {r["id"]: r for r in rules}
    items = [r for r in rules if r["type"] in ("percent", "fixed")]
    multis = [r for r in rules if r["type"] in ("bxgy", "bundle")]
    gross = sum(u["price"] for u in units)
    orders = [r for r in rules if r["type"] == "threshold" and gross >= r["min_spend"]]

    best = {}  # frozenset(rule ids used) -> best item saving

    def search(free, used, saving):
        key = frozenset(used)
        if saving > best.get(key, -1):
            best[key] = saving
        if not free:
            return
        u = min(free)
        search(free - {u}, used, saving)                        # u stays at full price
        for r in items:
            s = _unit_saving(r, units[u])
            if s > 0:
                search(free - {u}, used | {r["id"]}, saving + s)
        for r in multis:
            for chosen, s in _multi_apps(r, units, free).items():
                if u in chosen:
                    search(free - chosen, used | {r["id"]}, saving + s)

    search(frozenset(range(len(units))), frozenset(), 0)

    totals = []
    for used, item_saving in best.items():
        for o in [None] + orders:
            ids = set(used) | ({o["id"]} if o else set())
            if _groups_ok(ids, by_id):
                net = gross - item_saving
                totals.append(net - (_order_saving(o, net) if o else 0))
    return min(totals)


def greedy_total(rules, lines):
    """Repeatedly take the single application with the biggest saving."""
    units = _units(lines)
    by_id = {r["id"]: r for r in rules}
    free = set(range(len(units)))
    used = set()
    saving = 0
    while True:
        best = None
        for r in rules:
            if r["type"] == "threshold" or not _groups_ok(used | {r["id"]}, by_id):
                continue
            if r["type"] in ("percent", "fixed"):
                cands = [(_unit_saving(r, units[u]), frozenset({u})) for u in sorted(free)]
            else:
                cands = [(s, c) for c, s in _multi_apps(r, units, free).items()]
            for s, c in cands:
                if s > 0 and (best is None or s > best[0]):
                    best = (s, c, r["id"])
        if best is None:
            break
        saving += best[0]
        free -= best[1]
        used.add(best[2])
    gross = sum(u["price"] for u in units)
    net = gross - saving
    order = 0
    for r in rules:
        if r["type"] == "threshold" and gross >= r["min_spend"] and _groups_ok(used | {r["id"]}, by_id):
            order = max(order, _order_saving(r, net))
    return net - order
