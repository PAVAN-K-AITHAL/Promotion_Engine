# Promotion and Pricing Engine (Aptos P3)

Prices a cart against versioned promotion rules and returns the lowest valid total, with a trace explaining every rule that was applied or rejected.

Work in progress. See `DESIGN.md` for the design.

## Layout

```
app/       application code (engine, API, storage)
tests/     automated tests
harness/   data generator, golden carts, load script, invariant checker
```
