import json

import pytest

from app.engine import Context, price
from app.rules import Line, RuleSet, parse_lines

SHIRT = Line("shirt", "tops", 2000, 2)
CAP = Line("cap", "hats", 1000, 1)

X = {"id": "X", "type": "bxgy", "buy": {"target": {"sku": "shirt"}, "qty": 2},
     "get": {"target": {"sku": "cap"}, "qty": 1}}
Y = {"id": "Y", "type": "percent", "target": {"sku": "shirt"}, "percent": 40}


def run(rules, lines, ctx=Context(), version=1):
    return price(RuleSet.from_json(rules), lines, ctx, version)


def test_greedy_is_wrong_example():
    # greedy takes X (save 1000) -> 4000; best is Y on both shirts -> 3400
    r = run([X, Y], [SHIRT, CAP], version=12)
    assert r["total"] == 3400
    assert r["trace"]["applied"] == [{"rule": "Y", "units": ["shirt#1", "shirt#2"], "saving": 1600}]
    assert r["trace"]["rejected"] == [{"rule": "X", "reason": "worse_total"}]
    assert r["trace"]["version"] == 12


def test_exclusivity_picks_lower_total_and_traces_other():
    p = {"id": "P", "type": "percent", "target": {"sku": "shirt"}, "percent": 10, "group": "g"}
    q = {"id": "Q", "type": "percent", "target": {"sku": "shirt"}, "percent": 15, "group": "g"}
    r = run([p, q], [SHIRT])
    assert r["total"] == 4000 - 600
    assert [a["rule"] for a in r["trace"]["applied"]] == ["Q"]
    assert r["trace"]["rejected"] == [{"rule": "P", "reason": "exclusive_with", "with": "Q"}]


def test_exclusivity_across_lines_blocks_second_rule():
    # same group, different targets: only one of them may appear at all
    a = {"id": "A", "type": "fixed", "target": {"sku": "shirt"}, "amount": 500, "group": "g"}
    b = {"id": "B", "type": "fixed", "target": {"sku": "cap"}, "amount": 300, "group": "g"}
    r = run([a, b], [SHIRT, CAP])
    assert r["total"] == 5000 - 1000          # A on both shirts beats B on the cap
    assert r["trace"]["rejected"] == [{"rule": "B", "reason": "exclusive_with", "with": "A"}]


def test_tie_break_is_stable_over_1000_runs():
    # two rules with exactly the same saving; higher priority must win, every time
    a = {"id": "A", "type": "fixed", "target": {"sku": "shirt"}, "amount": 300, "priority": 1}
    b = {"id": "B", "type": "fixed", "target": {"category": "tops"}, "amount": 300, "priority": 5}
    c = {"id": "C", "type": "fixed", "target": {"category": "tops"}, "amount": 300, "priority": 5}
    rs = RuleSet.from_json([a, c, b])
    first = price(rs, [SHIRT, CAP], Context(), 1)
    assert [x["rule"] for x in first["trace"]["applied"]] == ["B"]  # priority 5, then lower id
    blob = json.dumps(first, sort_keys=True)
    for _ in range(1000):
        assert json.dumps(price(rs, [SHIRT, CAP], Context(), 1), sort_keys=True) == blob


def test_order_discount_spread_exactly_333_333_334_and_partial_return():
    t = {"id": "T", "type": "threshold", "min_spend": 3000, "amount": 1000}
    lines = [Line("a", "x", 1000, 1), Line("b", "x", 1000, 1), Line("c", "x", 1000, 1)]
    r = run([t], lines)
    assert [l["order_discount"] for l in r["lines"]] == [333, 333, 334]
    assert sum(l["discount"] for l in r["lines"]) == r["discount"] == 1000
    # returning the line that carried 334 refunds 1000 - 334
    assert r["lines"][2]["net"] == 666


def test_threshold_eligibility_uses_gross_and_amount_uses_net():
    t = {"id": "T", "type": "threshold", "min_spend": 4000, "percent": 10}
    r = run([Y, t], [SHIRT])                  # gross 4000, net after Y = 2400
    assert r["total"] == 2400 - 240
    assert r["trace"]["applied"][-1] == {"rule": "T", "level": "order", "units": [], "saving": 240}


def test_below_min_spend_is_rejected():
    t = {"id": "T", "type": "threshold", "min_spend": 10000, "amount": 500}
    r = run([t], [SHIRT])
    assert r["total"] == 4000
    assert r["trace"]["rejected"] == [{"rule": "T", "reason": "below_min_spend"}]


def test_only_one_threshold_rule_applies():
    t1 = {"id": "T1", "type": "threshold", "min_spend": 1000, "amount": 500}
    t2 = {"id": "T2", "type": "threshold", "min_spend": 1000, "amount": 700}
    r = run([t1, t2], [SHIRT])
    assert r["total"] == 4000 - 700
    assert r["trace"]["rejected"] == [{"rule": "T1", "reason": "worse_total"}]


def test_bxgy_cheapest_is_free_within_category():
    # buy 2 tops get 1 top free: the cheapest of the three is free
    rule = {"id": "B3", "type": "bxgy", "buy": {"target": {"category": "tops"}, "qty": 2},
            "get": {"target": {"category": "tops"}, "qty": 1}}
    lines = [Line("shirt", "tops", 2000, 2), Line("vest", "tops", 800, 1)]
    r = run([rule], lines)
    assert r["total"] == 4000
    assert r["trace"]["applied"] == [{"rule": "B3", "units": ["shirt#1", "shirt#2", "vest#1"], "saving": 800}]
    assert r["lines"][1]["item_discount"] == 800


def test_bxgy_applies_repeatedly():
    rule = {"id": "B", "type": "bxgy", "buy": {"target": {"sku": "s"}, "qty": 1},
            "get": {"target": {"sku": "s"}, "qty": 1}}
    r = run([rule], [Line("s", "c", 500, 5)])
    assert r["total"] == 1500                 # two pairs free one each, fifth unit full price


def test_bundle_price_and_line_attribution():
    rule = {"id": "M", "type": "bundle", "price": 2500,
            "items": [{"target": {"sku": "burger"}, "qty": 1}, {"target": {"sku": "fries"}, "qty": 1}]}
    lines = [Line("burger", "food", 2000, 1), Line("fries", "food", 1000, 1)]
    r = run([rule], lines)
    assert r["total"] == 2500
    assert [l["item_discount"] for l in r["lines"]] == [333, 167]
    assert sum(l["discount"] for l in r["lines"]) == 500


def test_bundle_missing_item_is_rejected():
    rule = {"id": "M", "type": "bundle", "price": 2500,
            "items": [{"target": {"sku": "burger"}, "qty": 1}, {"target": {"sku": "fries"}, "qty": 1}]}
    r = run([rule], [Line("burger", "food", 2000, 1)])
    assert r["trace"]["rejected"] == [{"rule": "M", "reason": "requirements_not_met"}]


def test_unit_used_by_only_one_promotion():
    # bundle and percent both want the burger; they must not stack on it
    bundle = {"id": "M", "type": "bundle", "price": 2500,
              "items": [{"target": {"sku": "burger"}, "qty": 1}, {"target": {"sku": "fries"}, "qty": 1}]}
    pct = {"id": "P", "type": "percent", "target": {"sku": "burger"}, "percent": 50}
    lines = [Line("burger", "food", 2000, 1), Line("fries", "food", 1000, 1)]
    r = run([bundle, pct], lines)
    assert r["total"] == 2000                 # 50% burger (1000) + fries 1000 beats bundle 2500
    assert [a["rule"] for a in r["trace"]["applied"]] == ["P"]


def test_percent_rounds_down_per_unit():
    r = run([{"id": "P", "type": "percent", "target": {"sku": "a"}, "percent": 33}], [Line("a", "c", 999, 3)])
    assert r["discount"] == 329 * 3


def test_nth_visit():
    rule = {"id": "N", "type": "fixed", "target": {"sku": "shirt"}, "amount": 100, "conditions": {"nth_visit": 3}}
    hit = run([rule], [SHIRT], Context(visits_this_month=2))
    miss = run([rule], [SHIRT], Context(visits_this_month=0))
    assert hit["total"] == 3800
    assert miss["trace"]["rejected"] == [{"rule": "N", "reason": "nth_visit_not_met"}]


@pytest.mark.parametrize("ctx,reason", [
    (Context(claimed_rules=frozenset({"O"})), "once_per_30d_already_used"),
    (Context(excluded_rules=frozenset({"O"})), "once_per_30d_claim_lost"),
])
def test_once_per_30d_reasons(ctx, reason):
    rule = {"id": "O", "type": "fixed", "target": {"sku": "shirt"}, "amount": 100, "conditions": {"once_per_30d": True}}
    r = run([rule], [SHIRT], ctx)
    assert r["total"] == 4000
    assert r["trace"]["rejected"] == [{"rule": "O", "reason": reason}]


def test_irrelevant_rules_are_not_evaluated():
    other = {"id": "Z", "type": "percent", "target": {"sku": "socks"}, "percent": 50}
    r = run([other, Y], [SHIRT])
    assert [x["rule"] for x in r["trace"]["rejected"]] == []


def test_invalid_rules_and_lines_raise():
    with pytest.raises(ValueError):
        RuleSet.from_json([{"id": "A", "type": "percent", "target": {"sku": "a"}, "percent": 150}])
    with pytest.raises(ValueError):
        RuleSet.from_json([Y, Y])
    with pytest.raises(ValueError):
        parse_lines([{"sku": "a", "category": "c", "price": 10.5, "qty": 1}])
