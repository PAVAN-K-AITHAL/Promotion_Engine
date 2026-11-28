"""The engine must match an independent brute force on random small carts, and the golden pack."""
import json
import random

from app.engine import price
from app.rules import RuleSet, parse_lines
from harness.golden import GOLDEN_FILE, random_case
from harness.reference import brute_force_total


def engine_total(rules, lines):
    return price(RuleSet.from_json(rules), parse_lines(lines))["total"]


def test_engine_matches_brute_force_on_random_carts():
    rng = random.Random(2026)
    for case in range(400):
        rules, lines = random_case(rng)
        want = brute_force_total(rules, lines)
        assert engine_total(rules, lines) == want, f"case {case}\nrules={rules}\nlines={lines}"


def test_engine_matches_brute_force_with_many_exclusivity_groups():
    # many single-unit rules spread over several groups stresses the group-cluster search
    rng = random.Random(7)
    for case in range(300):
        rules, lines = random_case(rng, max_rules=8, max_units=5, groups=(None, "g1", "g2", "g3", "g4"),
                                   kinds=("percent", "fixed", "percent", "fixed", "threshold"))
        want = brute_force_total(rules, lines)
        assert engine_total(rules, lines) == want, f"case {case}\nrules={rules}\nlines={lines}"


def test_golden_pack():
    carts = json.loads(GOLDEN_FILE.read_text())
    assert len(carts) == 40
    assert sum(c["greedy_wrong"] for c in carts) >= 8
    for cart in carts:
        assert engine_total(cart["rules"], cart["lines"]) == cart["expected_total"], cart["name"]
