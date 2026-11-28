# P3 – Promotion and Pricing Engine: Design

> Sections 1–2 were written before any code. Sections 3–8 describe the code as built.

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
- Customer conditions (Nth visit, once per 30 days) need a `customer_id`. Anonymous carts get them rejected with `requires_customer`.
- The 30-day window starts when the offer is redeemed. An unconfirmed redemption holds the offer for 15 minutes.

## 3. Components

```mermaid
flowchart LR
    till[Till / App] --> nginx[nginx :8080<br/>round robin]
    nginx --> api1[api1 :8001]
    nginx --> api2[api2 :8002]
    subgraph replica [each API replica - same code]
        api[api.py<br/>HTTP routes] --> engine[engine.py<br/>pure best-price search]
        api --> cache[RuleSet cache<br/>by version, immutable]
        api --> store[store.py<br/>SQL]
        engine --> rules[rules.py<br/>validation + sku/category index]
        engine --> spread[spread.py<br/>exact split]
    end
    api1 -.- replica
    api2 -.- replica
    store --> pg[(Postgres 16)]
    harness[harness/<br/>golden carts, brute force,<br/>load, concurrency, checker] -.->|HTTP only| nginx
```

- **engine.py is pure.** No DB, clock or randomness. Input is (rule set, cart, customer context) and output is total, lines and trace. That's why it's easy to unit-test, compare with brute force, and replay.
- **The API does the I/O around it.** It does one read (active version + customer context), runs the engine in memory, and does one write (the quote). Pricing never waits on the DB for rules, because a version's compiled `RuleSet` is cached in-process and versions never change.
- **The harness is separate** and only talks HTTP, so it tests the system the way a till would.

### How the engine finds the best price

1. **Index:** only rules whose sku/category appears in the cart are evaluated (plus order-level rules). For a 30-line cart against 500 rules, that's about 100 rules.
2. **State = free units per line** (a tuple of counts). Units of one line are identical, so I don't track individual units.
3. **Multi-unit rules** (buy-X-get-Y, bundle) are searched exactly with memoised apply/skip recursion over `(rule i, counts, groups taken)`. A rule can apply several times.
4. **Single-unit rules** (percent, fixed) are solved directly at the leaf: each free unit takes its best rule. Exclusivity groups make this combinatorial, so I only consider grouped rules that beat the ungrouped best on some line, and split groups into independent clusters (groups that never compete for the same line).
5. **Order-level rule:** try "none" and each eligible one, and keep the lowest total.
6. **Tie-break:** rules are tried in `(-priority, id)` order with "apply" before "skip", and a result only replaces the best one if it is *strictly* better. So equal totals always resolve the same way.
7. **Safety valve:** if a cart ever exceeds 20,000 search nodes, the engine returns the best result found so far and the trace says `"truncated": true`. It has never happened on the test data.

```mermaid
sequenceDiagram
    participant T as Till (branch 4)
    participant A as API replica
    participant P as Postgres
    T->>A: POST /quotes {cart}
    A->>P: active version + customer visits/claims (1 query)
    A->>A: price(RuleSet[v], cart, ctx) in memory
    A->>P: INSERT quote (version, cart, ctx, result)
    A-->>T: quote_id, total, lines, trace
    T->>A: POST /orders {quote_id}
    A->>P: BEGIN, advisory lock (customer, rule) for each once-per-30d rule
    A->>P: active claim exists?
    alt already claimed by another branch
        A->>A: reprice same version without that rule (reason once_per_30d_claim_lost)
        A->>P: INSERT new quote
    end
    A->>P: INSERT order + RESERVED claims (expire in 15 min), COMMIT
    A-->>T: order_id, final total, claims, lost
    T->>A: POST /orders/{id}/confirm  (claims become CONFIRMED)
```

## 4. Data model

```mermaid
erDiagram
    rule_sets ||--o| active_ruleset : "pointer (1 row)"
    rule_sets ||--o{ quotes : "priced under"
    quotes ||--o{ orders : "redeemed as"
    orders ||--o{ claims : "reserves"
    orders ||--o{ returns : "refunds"
    rule_sets {
        int version PK
        jsonb rules
        text note
    }
    active_ruleset {
        int id PK
        int version FK
    }
    quotes {
        text id PK
        int version FK
        text customer_id
        json cart
        json context
        json result
    }
    orders {
        text id PK
        text quote_id FK
        text customer_id
        text status
    }
    claims {
        bigint id PK
        text customer_id
        text rule_id
        text order_id FK
        text status
        timestamptz expires_at
    }
    returns {
        text order_id PK
        int line_index PK
        int refund
    }
```

- A quote stores everything needed to replay it: the version, the cart, and the customer context used (visits this month, rules already claimed, rules lost at redeem).
- Quote `cart/context/result` are `JSON` (stored as text), not `JSONB`. They're only ever read back by ID, and skipping JSONB parsing saved Postgres CPU under load.
- Rule format: `percent | fixed` (target sku or category), `bxgy` (buy target×qty, get target×qty, cheapest qualifying units free), `bundle` (items, price), `threshold` (min_spend, amount or percent). Optional on any rule: `priority`, `group`, `conditions: {nth_visit, once_per_30d}`.

## 5. Consistency model

| Concern | How it's handled |
|---|---|
| **Atomic publish** | One transaction inserts the new `rule_sets` row and moves `active_ruleset.version`. Every replica reads the pointer per quote, so all replicas switch at the same commit. `GREATEST()` makes sure two racing publishes can't move the pointer backwards. Invalid JSON is rejected before anything is written. |
| **No mixed quotes** | A quote reads the pointer once and prices the whole cart under that one immutable version. The cache is keyed by version, so it can never serve stale rules. |
| **Replay** | `GET /quotes/{id}/replay` reprices the stored cart with the stored version and context. The engine is deterministic, so the result must be identical, and the response says `matches: true/false`. |
| **Once per 30 days** | Quoting only *reads* claims. The claim is made at **redeem** (`POST /orders`): inside one transaction I take `pg_advisory_xact_lock(hash(customer:rule))`, check for an active claim, then insert a RESERVED claim. The lock is held in Postgres, so it serialises both replicas, and the second transaction sees the first one's committed claim. The loser is repriced without the offer and the trace says `once_per_30d_claim_lost`. Locks are taken in sorted order, so two offers can't deadlock. |
| **Abandoned orders** | A RESERVED claim only counts until `expires_at` (15 min). If the order is never confirmed, the offer frees itself, with no cleanup job. Confirming after expiry returns 409 (re-quote). |
| **Exact money** | Integer minor units everywhere. Order discounts are spread by the largest-remainder method, so line parts always sum exactly (asserted in code, property-tested). A return refunds that line's stored `net`. |
| **Durability** | Orders and claims use normal synchronous commits. Quote inserts use `synchronous_commit = off` (saves ~4 ms per quote). This is safe because WAL is flushed in order: when an order commits durably, the quote it references is flushed with it. A crash can only lose quotes nobody redeemed, and the till just re-quotes. |

## 6. Failure modes

| Failure | What happens |
|---|---|
| One API replica dies | nginx keeps routing to the other one. Replicas hold no state except an immutable cache. |
| Postgres down | Quotes and orders fail with 5xx. The engine could price from cache, but I chose not to issue quotes that can't be recorded for audit or replay. |
| Two branches redeem the same offer in the same second | Advisory lock: exactly one gets it, and the other is repriced with the reason in the trace (tested with 200 concurrent requests across both replicas). |
| Customer walks away after redeem | The RESERVED claim expires after 15 min and the offer is available again. |
| Publish with a bad rule | 422, and the active version is unchanged. |
| Publish during heavy load | Quotes switch versions at the commit. In the load test, 0 quotes mixed versions and 0 quotes sent after the publish used the old version. |
| Pathological cart (huge search) | The node budget stops the search, the best price so far is returned, and the trace has `truncated: true`. |
| Same line returned twice | `returns` has PK (order, line), so the second return gets 409. |

### Performance: profile and fixes

The target is p95 < 50 ms for 30-line carts, 500 rules, 200 rps. My first version was correct but took **0.5–42 s** for some carts. Steps:

1. **Profile:** the leaf tried every combination of exclusivity groups at every search state. **Fix:** keep only grouped rules that beat the ungrouped best, split groups into independent clusters, and cache the group choice on just the lines it depends on. Engine p95 is now **~5 ms** and it's still exact (brute-force tests pass).
2. **Load test reached only 57 rps:** the bottleneck was Docker Desktop's Windows port forwarding, not the app. The load generator now runs inside the compose network.
3. **~4 ms per quote waiting on fsync:** `synchronous_commit = off` for quotes only (see above).
4. **Postgres CPU parsing 9 KB results:** `JSON` instead of `JSONB` for quote columns.

Result (`harness/check_invariants.py`, everything on one laptop): **200 rps, p50 9 ms, p95 29 ms, p99 65 ms**, with a version published mid-load and 200/200 old quotes replaying identically.

## 7. Testing

- `tests/test_engine.py`: every worked example (greedy-wrong $34, exclusivity trace, tie-break ×1000, 333/333/334, refund 666, threshold, bxgy, bundle, Nth visit, once-per-30d reasons).
- `tests/test_engine_vs_bruteforce.py`: 700 random carts compared with an independent brute force (`harness/reference.py`), plus the 40-cart golden pack.
- `tests/test_spread.py`: hypothesis property tests showing the spread always sums exactly and never exceeds a line.
- `tests/test_integration.py`: publish/quote/replay, version replay, partial return, 200 concurrent redemptions (runs when the stack is up).

## 8. Deliberately left out

- **Threshold cliff:** threshold eligibility uses the gross subtotal, so I don't search "drop an item discount to qualify for the threshold". It's simpler and predictable for staff, but it's a business decision to confirm.
- **One order-level rule per cart:** stacking several threshold rules isn't supported.
- **Nth visit is advisory:** two simultaneous orders from the same customer could both count as "visit 3". Making it strict would need the same lock as once-per-30d, and I judged it lower risk than double redemption.
- **Scheduled promotions** (start/end dates, happy hours), rule rollback (re-publish the old rules as a new version instead), auth on `/rulesets`.
- **Search limits** (64 options per multi-unit rule, 20,000 nodes, 256 group combinations per cluster) trade exactness on extreme carts for bounded latency. Hitting any of them shows up in the trace.
- **Rule simulation (L3)** is basic: `POST /simulate` reprices last N days' confirmed orders under a draft rule set and reports the revenue difference. No UI and no per-rule breakdown.
