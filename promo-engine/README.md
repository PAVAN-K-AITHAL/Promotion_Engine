# Promotion and Pricing Engine (Aptos P3)

Prices a restaurant cart against versioned promotion rules and returns the **lowest valid total**, with a trace that explains every rule applied or rejected. Quotes pin a rule-set version and can be replayed later. Once-per-30-days offers stay safe when two branches redeem at the same second.

See [DESIGN.md](DESIGN.md) for the hard core, diagrams, consistency model and trade-offs.

## Run it

Needs Docker.

```bash
docker compose up --build -d      # postgres + api1 (:8001) + api2 (:8002) + nginx (:8080)
curl localhost:8080/health
```

Try the "greedy is wrong" example:

```bash
curl -X POST localhost:8080/rulesets -H 'content-type: application/json' -d '{"rules":[
  {"id":"X","type":"bxgy","buy":{"target":{"sku":"shirt"},"qty":2},"get":{"target":{"sku":"cap"},"qty":1}},
  {"id":"Y","type":"percent","target":{"sku":"shirt"},"percent":40}]}'

curl -X POST localhost:8080/quotes -H 'content-type: application/json' -d '{"customer_id":"c1","lines":[
  {"sku":"shirt","category":"tops","price":2000,"qty":2},
  {"sku":"cap","category":"hats","price":1000,"qty":1}]}'
# -> "total": 3400, trace: applied Y on shirt#1, shirt#2 (saving 1600); rejected X (worse_total)
```

All money is integer minor units (2000 = $20.00).

## API

| Method | Path | What it does |
|---|---|---|
| POST | `/rulesets` | Validate and publish a new version atomically: `{"rules":[...], "note":"..."}` |
| GET | `/rulesets/active`, `/rulesets/{v}` | Read a version |
| POST | `/quotes` | Price a cart: `{"customer_id", "branch", "lines":[{sku, category, price, qty}]}` |
| GET | `/quotes/{id}` | Stored quote |
| GET | `/quotes/{id}/replay` | Reprice under the quote's own version and context, `matches: true/false` |
| POST | `/orders` | Redeem a quote `{"quote_id"}` and reserve once-per-30d offers (repriced if lost) |
| POST | `/orders/{id}/confirm` | Confirm, claims become permanent |
| POST | `/orders/{id}/returns` | Return a line `{"line_index"}`, refunds that line's net |
| POST | `/simulate` | Reprice last N days' confirmed orders under a draft rule set |
| GET | `/health` | Liveness, and which replica answered |

Rule examples:

```json
{"id":"Y","type":"percent","target":{"sku":"shirt"},"percent":40,"priority":10,"group":"g1"}
{"id":"F","type":"fixed","target":{"category":"tops"},"amount":200}
{"id":"X","type":"bxgy","buy":{"target":{"sku":"shirt"},"qty":2},"get":{"target":{"sku":"cap"},"qty":1}}
{"id":"B","type":"bundle","items":[{"target":{"sku":"burger"},"qty":1},{"target":{"sku":"fries"},"qty":1}],"price":2500}
{"id":"T","type":"threshold","min_spend":5000,"amount":500}
{"id":"N","type":"fixed","target":{"sku":"coffee"},"amount":100,"conditions":{"nth_visit":3,"once_per_30d":true}}
```

## Tests

```bash
pip install -r requirements.txt
pytest                      # unit + brute-force + golden; integration tests also run if the stack is up
```

## Harness (separate from the app, talks HTTP only)

Run inside the compose network. On Windows/macOS, Docker Desktop's port forwarding is too slow to be a fair load client.

```bash
docker compose run --rm harness -m harness.check_invariants   # everything below, with a PASS/FAIL summary
docker compose run --rm harness -m harness.golden check       # 40 golden carts
docker compose run --rm harness -m harness.concurrency        # 200 concurrent once-per-30d redemptions
docker compose run --rm harness -m harness.load               # 200 rps x 30 s, publish mid-load, replay 200
python -m harness.golden build                                # regenerate golden_carts.json (brute force)
```

| File | Purpose |
|---|---|
| `harness/reference.py` | Independent brute-force pricer, plus a greedy baseline |
| `harness/golden.py` | 40 golden carts: 8 hand-built where greedy is wrong, 32 random with brute-force totals |
| `harness/gen_rules.py` | Seeded 300-item menu, 500 rules, 30-line carts |
| `harness/load.py` | Open-loop load test, version publish mid-load, mixed-version check, replay check |
| `harness/concurrency.py` | 200 concurrent redemptions split across api1/api2 |
| `harness/check_invariants.py` | Runs all of the above |

Last full run (one laptop running everything):

```
PASS  golden_carts   40/40 correct (greedy wrong on 15)
PASS  determinism    1000 runs -> 1 distinct result
PASS  once_per_30d   200 redemptions -> 1 winner, 199 repriced with reason
PASS  load           199.8 rps, p50 14 ms, p95 41 ms, p99 83 ms, 0 mixed versions, 200/200 replays match
```

## Performance: what I found and fixed

The first correct version took between 0.5 s and 42 s for some 30-line carts. Profiling showed the search was trying every combination of exclusivity groups at every step. Fixes, in order:

1. Only consider grouped rules that beat the best non-grouped rule, solve groups that don't share lines separately, and cache that choice. Engine time dropped to about 5 ms p95, and it is still exact (brute-force tests pass).
2. The load test only reached 57 rps. The problem was Docker Desktop's port forwarding on Windows, not the app, so the load script now runs inside the compose network.
3. Each quote waited about 4 ms for fsync. Quotes now use `synchronous_commit = off` (safe, see DESIGN.md section 5).
4. Postgres was spending CPU parsing large results into JSONB. Quote columns are now plain JSON, since they're only read back by ID.

The `X-Timing-Ms` response header shows where a quote's time went (pool wait, DB read, engine).

## Known limits

- Latency was measured on a single laptop that also ran the load generator. Background CPU load (I saw OneDrive syncing the project folder) can push p95 above 50 ms. The engine itself is p95 ~5 ms.
- One order-level rule per cart. Threshold eligibility uses the gross subtotal.
- Nth-visit counting isn't locked (two simultaneous orders could both count as visit N).
- No auth, no scheduled (time-windowed) promotions, no rule rollback endpoint (re-publish the old rules instead).
- Search limits (options per rule, node budget) keep latency bounded on extreme carts. Hitting them is flagged with `truncated: true` in the trace.

## With another week

- Time windows (happy hour, weekday-only) and per-branch rules.
- Run the pricing engine in a process pool or rewrite the hot loop in Rust/Cython, so one replica can use more cores.
- Make Nth-visit strict with the same advisory-lock pattern as once-per-30d.
- Rule simulation with a per-rule impact breakdown and a diff UI for marketing.
- A background job that archives quotes older than the audit window.
- Chaos tests: kill a replica or Postgres mid-load and check that no claim is lost or duplicated.
