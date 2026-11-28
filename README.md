# Promotion and Pricing Engine (Aptos P3)

The project is in [`promo-engine/`](promo-engine/).

- [README](promo-engine/README.md): how to run it, tests, harness, known limits, next steps
- [DESIGN.md](promo-engine/DESIGN.md): hard parts, components, data model, consistency model, failure modes

Quick start:

```bash
cd promo-engine
docker compose up --build -d
docker compose run --rm harness -m harness.check_invariants
```
