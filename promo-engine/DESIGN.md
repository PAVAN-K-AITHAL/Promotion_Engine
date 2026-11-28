# P3 – Promotion and Pricing Engine: Design

## 1. The hard parts

I wrote these down before starting the code.

1. **Finding the best price is a search problem.** One cart unit can only be used by one promotion, and some promotions can't be combined. Greedy (take the biggest saving first) is wrong. In the shirts example greedy picks "buy 2 shirts get a cap free" and charges $40, but 40% off both shirts gives $34. So I need an exact search that is still fast enough for p95 under 50 ms.
2. **Money must add up exactly.** I use integer paise/cents everywhere. An order discount is split across lines so that the parts add up to exactly the discount (1000 becomes 333 + 333 + 334). This makes partial returns refund the right amount.
3. **Versions and replay.** Marketing can publish new rules while tills are pricing. A quote must use only one version, and replaying an old quote must give the same answer.
4. **Once per 30 days across two replicas.** If two branches redeem the same customer's offer in the same second, only one should get it.

## 2. Assumptions

- Percent discounts round down per unit. A fixed discount is capped at the item's price, so a price never goes below zero.
- One unit gets at most one item promotion.
- At most one order-level (spend threshold) promotion per cart. I check eligibility on the gross subtotal, and calculate the amount on the subtotal after item discounts.
- Only one rule from an exclusivity group can be used.
- "Nth visit" means this order is the customer's Nth confirmed order this calendar month.
- If two answers have the same total, I prefer the higher-priority rule, then the lower rule ID.
- Customer conditions need a customer ID. Anonymous carts don't get them.

## 3. Components

![Components](docs/components.png)

There are two identical API replicas behind nginx, and one Postgres.

The pricing engine (`engine.py`) is pure: it takes the rules, the cart and the customer context, and returns the total, line amounts and trace. It doesn't touch the database. This made it easy to test against a brute-force version and to replay old quotes.

Each replica keeps the compiled rules in memory, keyed by version number. A version never changes after it's published, so this cache can never be out of date. Pricing a cart doesn't wait on the database for rules (only the first quote on a new version loads them).

The rules are indexed by SKU and category, so for a cart I only look at rules that can actually match. For a 30-line cart and 500 rules, that is about 100 rules.

**How the search works.** Units on the same line are identical, so the state is just "how many units are still free on each line". Buy-X-get-Y and bundle rules are tried with a memoised apply/skip recursion. The simple percent/fixed rules are then solved directly: each free unit takes its best rule. Exclusivity groups make that last step combinatorial, so I only look at grouped rules that actually beat the best non-grouped rule on some line, and I solve groups separately when they don't touch the same lines. Finally I try "no threshold rule" and each threshold rule, and keep the lowest total.

The harness (`harness/`) is separate and only talks to the API over HTTP.

## 4. Data model

![Data model](docs/data-model.png)

- `rule_sets`: every published version. It is never updated.
- `active_ruleset`: one row that says which version new quotes use.
- `quotes`: the cart, the version, the customer context used, and the result. That is everything needed to replay it.
- `orders`, `claims`: redeemed quotes and the once-per-30-days claims.
- `returns`: one row per returned line, so a line can't be refunded twice.

## 5. Consistency model

![Quote and redeem flow](docs/flow.png)

**Publishing** is one transaction: insert the new version and move the active pointer. All replicas read the pointer on every quote, so they all switch at the same moment. Bad rules are rejected before anything is saved.

**A quote reads the pointer once** and prices the whole cart with that one version. So a quote can't mix versions. Replay loads the same version, cart and context and runs the same engine, so it gives the same result.

**Once per 30 days.** Quoting only reads claims. The claim is made when the order is placed. In one transaction I take a Postgres advisory lock on (customer, rule), check if there is already an active claim, and if not I insert a RESERVED claim. Because the lock lives in Postgres, it works across both replicas. The second branch waits, then sees the first claim, so its cart is repriced without the offer and the trace says `once_per_30d_claim_lost`.

**If the customer walks away**, the RESERVED claim expires after 15 minutes and the offer is free again. I don't need a cleanup job. Confirming the order makes the claim permanent.

**Durability.** Orders and claims are committed normally. Quotes are saved with `synchronous_commit = off` because the fsync was costing about 4 ms per quote. This is safe: Postgres writes its log in order, so when an order commits, the quote it points to is saved too. A crash can only lose quotes nobody used.

## 6. Failure modes

| What fails | What happens |
|---|---|
| One API replica goes down | nginx sends traffic to the other one. Replicas keep no state except the rule cache. |
| Postgres goes down | Quotes and orders fail. I chose not to price from cache, because a quote that isn't saved can't be audited or replayed. |
| Two branches redeem the same offer at once | Advisory lock: one wins, the other is repriced with the reason. Tested with 200 concurrent requests on both replicas. |
| Customer abandons the order | Claim expires after 15 minutes. |
| Bad rule JSON published | Rejected with 422, active version unchanged. |
| New version published during load | Quotes switch at the commit. In my load test, no quote mixed versions. |
| Very large search | A node limit stops the search, returns the best price found, and the trace shows `truncated: true`. |
| Same line returned twice | Second return is rejected (409). |

## 7. What I left out

- **Threshold cliff:** because threshold eligibility uses the gross subtotal, I don't search for "skip an item discount so the cart qualifies for the threshold". It is simpler for staff to understand.
- **Only one threshold rule per cart.**
- **Nth visit isn't locked:** two orders at the same moment could both count as the 3rd visit. I put the locking effort on once-per-30-days because double redemption costs real money.
- **No time windows** (happy hour, weekdays), no per-branch rules, no auth on publishing, no rollback endpoint (you re-publish the old rules as a new version).
- **Search limits** (64 options per multi-unit rule, 20,000 nodes) keep latency bounded on extreme carts. If they are hit, the trace says so.
- **Rule simulation** is basic: it reprices last week's orders with draft rules and reports the revenue difference.
