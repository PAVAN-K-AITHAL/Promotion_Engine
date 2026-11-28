# P3 – Promotion and Pricing Engine: Design

> Status: draft written before coding. Sections marked *(to finish)* get filled in as the code lands.

## 1. The hard core (named up front)

The problem looks like "apply discounts to a cart". The hard parts are:

1. **Best-price stacking is a search problem.** Each cart unit can be used by only one promotion, and rules in the same exclusivity group can't both apply. Greedy ("take the biggest saving first") gives wrong answers. In the worked example, greedy picks "buy 2 shirts get a cap free" ($40), but 40% off both shirts ($34) is better. I need an exact search that still fits a p95 under 50 ms.
2. **Exact money.** Everything is in integer minor units (paise/cents). An order-level discount has to be spread across lines so the parts add up *exactly* to the whole (1000 → 333 + 333 + 334), so that partial returns refund the right amount.
3. **Versioning and replay.** Marketing publishes new rule sets while quotes are being priced. A quote must never mix two versions, and replaying an old quote must give the same total and trace.
4. **Once-per-30-days limits across replicas.** Quoting is read-only, but redeeming changes state. Two branches (two replicas) can redeem the same customer's offer in the same second, and exactly one must win.

## 2. Assumptions

- Prices and discounts are integer minor units. Percent discounts round down per unit (the customer never gets a fraction of a paisa).
- Item-level promotions are non-stackable: one unit, one item promotion.
- At most one order-level (spend-threshold) promotion applies per cart. Eligibility is checked on the *gross* subtotal (so an item discount can't push the cart below the threshold), and the discount amount is computed on the subtotal *after* item discounts.
- Exclusivity group: at most one distinct rule from a group appears in the result.
- "Nth visit in a month" means this order is the customer's Nth order in the current calendar month.
- Tie-break: lowest total wins. If totals are equal, prefer higher-priority rules, then lower rule ID.

## 3. Components *(to finish)*

## 4. Data model *(to finish)*

## 5. Consistency model *(to finish)*

## 6. Failure modes *(to finish)*

## 7. Deliberately left out *(to finish)*
