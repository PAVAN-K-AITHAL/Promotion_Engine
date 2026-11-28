"""Rule and cart parsing, validation, and the per-version rule index."""
from dataclasses import dataclass, field

RULE_TYPES = ("percent", "fixed", "bxgy", "bundle", "threshold")
ITEM_TYPES = ("percent", "fixed")      # one rule per unit
MULTI_TYPES = ("bxgy", "bundle")       # one application uses several units


@dataclass(frozen=True)
class Line:
    sku: str
    category: str
    price: int  # minor units, per unit
    qty: int


@dataclass
class Rule:
    id: str
    type: str
    data: dict                      # the original JSON, already validated
    priority: int = 0
    group: str | None = None
    conditions: dict = field(default_factory=dict)
    targets: list = field(default_factory=list)  # every target the rule mentions (for the index)


def rule_order(rule: Rule):
    """Global order used everywhere: higher priority first, then lower id."""
    return (-rule.priority, rule.id)


def matches(target: dict, line: Line) -> bool:
    if "sku" in target:
        return line.sku == target["sku"]
    return line.category == target["category"]


# ---------- validation ----------

def _int(d: dict, key: str, minimum: int) -> int:
    v = d.get(key)
    if not isinstance(v, int) or isinstance(v, bool) or v < minimum:
        raise ValueError(f"'{key}' must be an integer >= {minimum}")
    return v


def _target(t) -> dict:
    if (not isinstance(t, dict) or len(t) != 1
            or next(iter(t)) not in ("sku", "category")
            or not isinstance(next(iter(t.values())), str)):
        raise ValueError("target must be {\"sku\": \"...\"} or {\"category\": \"...\"}")
    return t


def parse_rule(d: dict) -> Rule:
    if not isinstance(d, dict):
        raise ValueError("rule must be an object")
    rid = d.get("id")
    if not isinstance(rid, str) or not rid:
        raise ValueError("rule 'id' must be a non-empty string")
    rtype = d.get("type")
    if rtype not in RULE_TYPES:
        raise ValueError(f"rule {rid}: 'type' must be one of {RULE_TYPES}")

    try:
        targets = []
        if rtype in ITEM_TYPES:
            targets.append(_target(d.get("target")))
            if rtype == "percent":
                _int(d, "percent", 1)
                if d["percent"] > 100:
                    raise ValueError("'percent' must be <= 100")
            else:
                _int(d, "amount", 1)
        elif rtype == "bxgy":
            for part in ("buy", "get"):
                p = d.get(part)
                if not isinstance(p, dict):
                    raise ValueError(f"'{part}' must be an object")
                targets.append(_target(p.get("target")))
                _int(p, "qty", 1)
        elif rtype == "bundle":
            items = d.get("items")
            if not isinstance(items, list) or not items:
                raise ValueError("'items' must be a non-empty list")
            for item in items:
                targets.append(_target(item.get("target") if isinstance(item, dict) else None))
                _int(item, "qty", 1)
            _int(d, "price", 0)
        else:  # threshold
            _int(d, "min_spend", 0)
            if ("amount" in d) == ("percent" in d):
                raise ValueError("threshold needs exactly one of 'amount' or 'percent'")
            if "amount" in d:
                _int(d, "amount", 1)
            else:
                _int(d, "percent", 1)
                if d["percent"] > 100:
                    raise ValueError("'percent' must be <= 100")

        priority = d.get("priority", 0)
        if not isinstance(priority, int) or isinstance(priority, bool):
            raise ValueError("'priority' must be an integer")
        group = d.get("group")
        if group is not None and (not isinstance(group, str) or not group):
            raise ValueError("'group' must be a non-empty string or null")
        conditions = d.get("conditions") or {}
        if not isinstance(conditions, dict) or set(conditions) - {"nth_visit", "once_per_30d"}:
            raise ValueError("'conditions' may only contain nth_visit and once_per_30d")
        if "nth_visit" in conditions:
            _int(conditions, "nth_visit", 1)
        if "once_per_30d" in conditions and not isinstance(conditions["once_per_30d"], bool):
            raise ValueError("'once_per_30d' must be true or false")
    except ValueError as e:
        raise ValueError(f"rule {rid}: {e}") from None

    return Rule(id=rid, type=rtype, data=d, priority=priority, group=group,
                conditions=conditions, targets=targets)


def parse_rules(items) -> list[Rule]:
    if not isinstance(items, list):
        raise ValueError("rules must be a list")
    rules = [parse_rule(d) for d in items]
    ids = [r.id for r in rules]
    if len(ids) != len(set(ids)):
        raise ValueError("rule ids must be unique")
    return rules


def parse_lines(items) -> list[Line]:
    if not isinstance(items, list) or not items:
        raise ValueError("cart 'lines' must be a non-empty list")
    lines = []
    for i, d in enumerate(items):
        if not isinstance(d, dict):
            raise ValueError(f"line {i}: must be an object")
        for key in ("sku", "category"):
            if not isinstance(d.get(key), str) or not d[key]:
                raise ValueError(f"line {i}: '{key}' must be a non-empty string")
        try:
            lines.append(Line(d["sku"], d["category"], _int(d, "price", 0), _int(d, "qty", 1)))
        except ValueError as e:
            raise ValueError(f"line {i}: {e}") from None
    return lines


# ---------- compiled rule set ----------

class RuleSet:
    """An immutable, indexed rule set for one version.

    Pricing only looks at rules whose targets match a sku or category in the
    cart (plus all order-level rules), so a 30-line cart against 500 rules only
    evaluates the handful that can matter.
    """

    def __init__(self, rules: list[Rule]):
        self.rules = sorted(rules, key=rule_order)
        self.by_sku: dict[str, list[Rule]] = {}
        self.by_category: dict[str, list[Rule]] = {}
        self.thresholds: list[Rule] = []
        for r in self.rules:
            if r.type == "threshold":
                self.thresholds.append(r)
                continue
            for t in r.targets:
                index = self.by_sku if "sku" in t else self.by_category
                index.setdefault(next(iter(t.values())), []).append(r)

    @classmethod
    def from_json(cls, items) -> "RuleSet":
        return cls(parse_rules(items))

    def relevant(self, lines: list[Line]) -> list[Rule]:
        found = {r.id: r for r in self.thresholds}
        for line in lines:
            for r in self.by_sku.get(line.sku, []) + self.by_category.get(line.category, []):
                found[r.id] = r
        return sorted(found.values(), key=rule_order)
