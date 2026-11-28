"""Pure pricing engine: no I/O, no clock, no randomness.

Same (rule set, cart, context) in -> same total and trace out.

Search outline (see DESIGN.md):
  * Units of one line are identical, so the state is "how many units of each
    line are still free" (a tuple of counts).
  * Multi-unit rules (bxgy, bundle) are searched exactly with memoised
    apply/skip recursion: solve(i, counts, groups).
  * When no multi-unit rule is left, single-unit rules (percent, fixed) are
    solved directly: each free unit takes the best saving among the rules its
    exclusivity choices allow (leaf).
  * At most one order-level (threshold) rule; we try "none" and each one.
"""
import itertools
from dataclasses import dataclass

from app.rules import ITEM_TYPES, MULTI_TYPES, Line, Rule, RuleSet, matches
from app.spread import spread

NODE_BUDGET = 20_000      # search nodes before we fall back to the leaf solution
MAX_OPTIONS = 64          # distinct unit choices kept per multi-unit rule
MAX_ENUM = 5_000          # raw unit combinations examined per multi-unit rule
MAX_GROUP_COMBOS = 256    # exclusivity-group choices tried per leaf


@dataclass(frozen=True)
class Context:
    """Customer facts the engine needs. Read from the DB by the caller."""
    visits_this_month: int = 0
    claimed_rules: frozenset = frozenset()    # once-per-30d rules already used
    excluded_rules: frozenset = frozenset()   # once-per-30d claims lost at redeem time
    customer_known: bool = True               # anonymous carts can't use customer conditions

    def to_json(self) -> dict:
        return {"visits_this_month": self.visits_this_month,
                "claimed_rules": sorted(self.claimed_rules),
                "excluded_rules": sorted(self.excluded_rules),
                "customer_known": self.customer_known}

    @classmethod
    def from_json(cls, d: dict) -> "Context":
        return cls(d.get("visits_this_month", 0),
                   frozenset(d.get("claimed_rules", [])),
                   frozenset(d.get("excluded_rules", [])),
                   d.get("customer_known", True))


@dataclass(frozen=True)
class Option:
    """One way to apply a multi-unit rule once."""
    usage: tuple        # units used per line
    saving: int
    line_saving: tuple  # how the saving is attributed per line
    used: tuple = ()    # same as usage, sparse: ((line, units), ...) for the search loop


# ---------- per-rule helpers ----------

def unit_saving(rule: Rule, line: Line) -> int:
    if not matches(rule.targets[0], line):
        return 0
    if rule.type == "percent":
        return line.price * rule.data["percent"] // 100   # round down per unit
    return min(rule.data["amount"], line.price)


def order_saving(rule: Rule, net: int) -> int:
    if "percent" in rule.data:
        return net * rule.data["percent"] // 100
    return min(rule.data["amount"], net)


def _slot_groups(rule: Rule):
    """(target, qty) pieces that one application must fill."""
    if rule.type == "bxgy":
        return [(rule.data["buy"]["target"], rule.data["buy"]["qty"]),
                (rule.data["get"]["target"], rule.data["get"]["qty"])]
    return [(item["target"], item["qty"]) for item in rule.data["items"]]


def multi_options(rule: Rule, lines: list[Line]) -> tuple[list[Option], bool]:
    """All distinct ways (by units used per line) to apply the rule once.
    Also returns True if a limit cut the list short (reported as truncated in the trace)."""
    per_group = []
    combos = 1
    for target, qty in _slot_groups(rule):
        eligible = [i for i, line in enumerate(lines) if matches(target, line)]
        per_group.append(list(itertools.combinations_with_replacement(eligible, qty)))
        combos *= len(per_group[-1])

    best: dict[tuple, Option] = {}
    for combo in itertools.islice(itertools.product(*per_group), MAX_ENUM):
        chosen = [i for part in combo for i in part]
        usage = [0] * len(lines)
        for i in chosen:
            usage[i] += 1
        if any(u > line.qty for u, line in zip(usage, lines)):
            continue
        line_saving = [0] * len(lines)
        if rule.type == "bxgy":
            # the cheapest chosen units that qualify as "get" are free
            get_target, get_qty = rule.data["get"]["target"], rule.data["get"]["qty"]
            free = sorted((i for i in chosen if matches(get_target, lines[i])),
                          key=lambda i: (lines[i].price, i))[:get_qty]
            for i in free:
                line_saving[i] += lines[i].price
        else:  # bundle
            prices = [lines[i].price for i in chosen]
            saving = sum(prices) - rule.data["price"]
            if saving <= 0:
                continue
            for i, part in zip(chosen, spread(saving, prices)):
                line_saving[i] += part
        opt = Option(tuple(usage), sum(line_saving), tuple(line_saving),
                     tuple((i, u) for i, u in enumerate(usage) if u))
        if opt.saving > 0 and (opt.usage not in best or opt.saving > best[opt.usage].saving):
            best[opt.usage] = opt

    options = sorted(best.values(), key=lambda o: (-o.saving, o.usage))
    return options[:MAX_OPTIONS], combos > MAX_ENUM or len(options) > MAX_OPTIONS


def condition_reason(rule: Rule, ctx: Context, gross: int) -> str | None:
    cond = rule.conditions
    if cond and not ctx.customer_known:
        return "requires_customer"
    if "nth_visit" in cond and ctx.visits_this_month + 1 != cond["nth_visit"]:
        return "nth_visit_not_met"
    if cond.get("once_per_30d"):
        if rule.id in ctx.excluded_rules:
            return "once_per_30d_claim_lost"
        if rule.id in ctx.claimed_rules:
            return "once_per_30d_already_used"
    if rule.type == "threshold" and gross < rule.data["min_spend"]:
        return "below_min_spend"
    return None


# ---------- search ----------

class _Search:
    def __init__(self, lines, multi, singles):
        self.lines = lines
        self.multi = multi          # [(rule, [Option])], in rule order
        self.singles = singles      # [rule], in rule order
        self.nodes = 0
        self.truncated = False
        self.memo = {}
        self.leaf_memo = {}
        # per line: {single rule index: per-unit saving}, only for rules that target the line
        by_target = {}
        for j, r in enumerate(singles):
            by_target.setdefault(next(iter(r.targets[0].items())), []).append(j)
        unit = []
        for line in lines:
            js = by_target.get(("sku", line.sku), []) + by_target.get(("category", line.category), [])
            unit.append({j: unit_saving(singles[j], line) for j in sorted(js)})   # sorted = rule order
        # best ungrouped rule per line: (rule index, per-unit saving); ties keep rule order
        self.base = []
        for row in unit:
            pick, best = None, 0
            for j, s in row.items():
                if singles[j].group is None and s > best:
                    pick, best = j, s
            self.base.append((pick, best))
        # a grouped rule only matters on lines where it beats the ungrouped best
        better = {}         # rule index -> {line: per-unit saving}
        for l, row in enumerate(unit):
            for j, s in row.items():
                if singles[j].group is not None and s > self.base[l][1]:
                    better.setdefault(j, {})[l] = s
        self.grouped = {}   # group -> [(rule index, {line: per-unit saving})], in rule order
        for j in sorted(better):
            self.grouped.setdefault(singles[j].group, []).append((j, better[j]))
        # the group choice only depends on free units at these lines, so it is cached on them
        self.group_lines = sorted({l for b in better.values() for l in b})
        self.base_saving = [s for _, s in self.base]
        self.group_memo = {}

    def solve(self, i, counts, groups):
        """Best item-level saving from multi rule i onward.

        Returns (saving, multi_apps, single_assignment).
        groups: sorted tuple of (group, owner_rule_id) already taken.
        """
        key = (i, counts, groups)
        if key in self.memo:
            return self.memo[key]
        self.nodes += 1

        if i == len(self.multi) or self.nodes > NODE_BUDGET:
            if i < len(self.multi):
                self.truncated = True
            result = self.leaf(counts, groups)
        else:
            rule, options = self.multi[i]
            result = None
            owner = dict(groups).get(rule.group)
            if rule.group is None or owner in (None, rule.id):
                new_groups = groups
                if rule.group is not None and owner is None:
                    new_groups = tuple(sorted(groups + ((rule.group, rule.id),)))
                for opt in options:
                    if all(counts[l] >= n for l, n in opt.used):
                        rest = list(counts)
                        for l, n in opt.used:
                            rest[l] -= n
                        s, apps, assign = self.solve(i, tuple(rest), new_groups)  # same rule may apply again
                        if result is None or s + opt.saving > result[0]:
                            result = (s + opt.saving, ((rule.id, opt),) + apps, assign)
            skip = self.solve(i + 1, counts, groups)
            if result is None or skip[0] > result[0]:  # strictly better only -> stable tie-break
                result = skip

        self.memo[key] = result
        return result

    def leaf(self, counts, groups):
        """Single-unit rules on the free units. Returns (saving, (), {line: (rule index, per-unit)})
        where the dict only lists lines that differ from self.base."""
        key = (counts, groups)
        if key in self.leaf_memo:
            return self.leaf_memo[key]
        taken = frozenset(g for g, _ in groups)
        gkey = (tuple(counts[l] for l in self.group_lines), taken)
        if gkey not in self.group_memo:
            self.group_memo[gkey] = self._choose_groups(counts, taken)
        gain, overrides = self.group_memo[gkey]
        best = (sum(c * s for c, s in zip(counts, self.base_saving)) + gain, (), overrides)
        self.leaf_memo[key] = best
        return best

    def _choose_groups(self, counts, taken):
        """Pick one rule per open exclusivity group to maximise extra saving over self.base."""
        # candidates: rules of still-open groups that beat the ungrouped best on a line with free units
        cands = {}
        for g, rules in self.grouped.items():
            if g in taken:
                continue
            live = [(j, {l: s for l, s in better.items() if counts[l]}) for j, better in rules]
            live = [(j, better) for j, better in live if better]
            if live:
                cands[g] = live

        total_gain, overrides = 0, {}
        # groups that never compete for the same line are independent: solve each cluster alone
        for cluster in _clusters(cands):
            choices = [cands[g] for g in cluster]
            size = 1
            for c in choices:
                size *= len(c)
            if size > MAX_GROUP_COMBOS:
                self.truncated = True
            best_gain, best_lines = -1, None
            for combo in itertools.islice(itertools.product(*choices), MAX_GROUP_COMBOS):
                per_line = {}
                for j, better in combo:
                    for l, s in better.items():
                        if l not in per_line or (s, -j) > (per_line[l][1], -per_line[l][0]):
                            per_line[l] = (j, s)
                gain = sum(counts[l] * (s - self.base[l][1]) for l, (j, s) in per_line.items())
                if gain > best_gain:
                    best_gain, best_lines = gain, per_line
            total_gain += best_gain
            overrides.update(best_lines)
        return total_gain, overrides


def _clusters(cands: dict) -> list[list[str]]:
    """Group names joined when their candidate rules touch a common line."""
    clusters = []   # [(groups, lines)]
    for g in sorted(cands):
        lines = set()
        for _, better in cands[g]:
            lines |= better.keys()
        joined = [c for c in clusters if c[1] & lines]
        clusters = [c for c in clusters if not (c[1] & lines)]
        groups = {g}
        for cg, cl in joined:
            groups |= cg
            lines |= cl
        clusters.append((groups, lines))
    return [sorted(groups) for groups, _ in clusters]


# ---------- public entry point ----------

def price(ruleset: RuleSet, lines: list[Line], ctx: Context = Context(), version=None) -> dict:
    gross_by_line = [line.price * line.qty for line in lines]
    gross = sum(gross_by_line)

    relevant = ruleset.relevant(lines)
    reasons = {}                      # rule id -> rejection reason decided before search
    multi, singles, orders = [], [], []
    options_capped = False
    for r in relevant:
        reason = condition_reason(r, ctx, gross)
        if reason:
            reasons[r.id] = reason
        elif r.type in MULTI_TYPES:
            options, capped = multi_options(r, lines)
            options_capped = options_capped or capped
            if options:
                multi.append((r, options))
            else:
                reasons[r.id] = "requirements_not_met"
        elif r.type in ITEM_TYPES:
            singles.append(r)
        else:
            orders.append(r)

    search = _Search(lines, multi, singles)
    start = tuple(line.qty for line in lines)
    best = None
    for order_rule in [None] + orders:
        seed = ()
        if order_rule is not None and order_rule.group is not None:
            seed = ((order_rule.group, order_rule.id),)
        item_saving, apps, assign = search.solve(0, start, seed)
        net = gross - item_saving
        o_saving = order_saving(order_rule, net) if order_rule else 0
        total = net - o_saving
        if best is None or total < best[0]:
            best = (total, order_rule, apps, assign, o_saving)
    total, order_rule, apps, assign, o_saving = best

    # --- attribute savings to named units, in line order ---
    names, seen = [], {}
    for line in lines:
        first = seen.get(line.sku, 0)
        names.append([f"{line.sku}#{first + k + 1}" for k in range(line.qty)])
        seen[line.sku] = first + line.qty
    used = [0] * len(lines)
    item_discount = [0] * len(lines)
    applied = {}

    def take(line_idx, n):
        out = names[line_idx][used[line_idx]:used[line_idx] + n]
        used[line_idx] += n
        return out

    for rule_id, opt in apps:
        entry = applied.setdefault(rule_id, {"rule": rule_id, "units": [], "saving": 0})
        for line_idx, n in enumerate(opt.usage):
            entry["units"] += take(line_idx, n)
            item_discount[line_idx] += opt.line_saving[line_idx]
        entry["saving"] += opt.saving
    for line_idx in range(len(lines)):
        n = lines[line_idx].qty - used[line_idx]       # units left after multi-unit rules
        j, per_unit = assign.get(line_idx, search.base[line_idx])
        if j is None or n == 0:
            continue
        rule_id = singles[j].id
        entry = applied.setdefault(rule_id, {"rule": rule_id, "units": [], "saving": 0})
        entry["units"] += take(line_idx, n)
        entry["saving"] += per_unit * n
        item_discount[line_idx] += per_unit * n

    applied_list = list(applied.values())
    if order_rule is not None:
        applied_list.append({"rule": order_rule.id, "level": "order", "units": [], "saving": o_saving})

    # --- spread the order discount over lines so returns refund exactly ---
    nets = [g - d for g, d in zip(gross_by_line, item_discount)]
    order_parts = spread(o_saving, nets)

    out_lines = []
    for line, g, d, o in zip(lines, gross_by_line, item_discount, order_parts):
        out_lines.append({"sku": line.sku, "qty": line.qty, "gross": g,
                          "item_discount": d, "order_discount": o,
                          "discount": d + o, "net": g - d - o})

    # --- rejected rules, with the reason ---
    by_id = {r.id: r for r in relevant}
    owners = {by_id[a["rule"]].group: a["rule"] for a in applied_list if by_id[a["rule"]].group}
    rejected = []
    for r in relevant:
        if r.id in applied:
            continue
        if order_rule is not None and r.id == order_rule.id:
            continue
        if r.id in reasons:
            rejected.append({"rule": r.id, "reason": reasons[r.id]})
        elif r.group in owners:
            rejected.append({"rule": r.id, "reason": "exclusive_with", "with": owners[r.group]})
        else:
            rejected.append({"rule": r.id, "reason": "worse_total"})

    discount = gross - total
    assert sum(l["discount"] for l in out_lines) == discount, "line discounts must sum exactly"
    return {
        "version": version,
        "gross": gross,
        "discount": discount,
        "total": total,
        "lines": out_lines,
        "trace": {
            "applied": applied_list,
            "rejected": rejected,
            "version": version,
            "search": {"nodes": search.nodes, "truncated": search.truncated or options_capped},
        },
    }
