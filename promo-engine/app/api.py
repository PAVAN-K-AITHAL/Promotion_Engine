"""HTTP API. Thin layer: validate input, read/write Postgres via store, price via the pure engine."""
import os
import socket
import time
from contextlib import asynccontextmanager

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import JSONResponse
from psycopg_pool import ConnectionPool
from pydantic import BaseModel

from app import store
from app.engine import Context, price
from app.rules import RuleSet, parse_lines, parse_rules

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://promo:promo@localhost:5432/promo")
REPLICA = os.environ.get("REPLICA", socket.gethostname())

pool = ConnectionPool(DATABASE_URL, min_size=2, max_size=int(os.environ.get("POOL_SIZE", "5")), open=False)


@asynccontextmanager
async def lifespan(_app):
    pool.open(wait=True, timeout=30)
    yield
    pool.close()


app = FastAPI(title="Promotion engine", lifespan=lifespan)


@app.middleware("http")
async def add_headers(request, call_next):
    start = time.perf_counter()
    response = await call_next(request)
    response.headers["X-Replica"] = REPLICA
    response.headers["X-Process-Ms"] = f"{(time.perf_counter() - start) * 1000:.2f}"
    return response


@app.exception_handler(ValueError)
async def bad_input(_request, exc: ValueError):
    return JSONResponse(status_code=422, content={"error": str(exc)})


class QuoteIn(BaseModel):
    customer_id: str | None = None
    branch: str | None = None
    lines: list[dict]


class PublishIn(BaseModel):
    rules: list[dict]
    note: str | None = None


class OrderIn(BaseModel):
    quote_id: str


class ReturnIn(BaseModel):
    line_index: int


class SimulateIn(BaseModel):
    rules: list[dict]
    days: int = 7
    limit: int = 1000


@app.get("/health")
def health():
    with pool.connection() as conn:
        conn.execute("SELECT 1")
    return {"ok": True, "replica": REPLICA}


# ---------- rule sets ----------

@app.post("/rulesets", status_code=201)
def publish(body: PublishIn):
    parse_rules(body.rules)                      # reject bad JSON before it can go live
    with pool.connection() as conn:
        version = store.publish(conn, body.rules, body.note)
    return {"version": version}


@app.get("/rulesets/active")
def active():
    with pool.connection() as conn:
        return store.ruleset_json(conn, store.active_version(conn))


@app.get("/rulesets/{version}")
def get_ruleset(version: int):
    with pool.connection() as conn:
        rs = store.ruleset_json(conn, version)
    if rs is None:
        raise HTTPException(404, "rule set not found")
    return rs


# ---------- quotes ----------

def _quote_response(quote_id, result, status_code=200):
    # plain JSONResponse: results are already JSON-safe, so skip FastAPI's slower generic encoder
    return JSONResponse({"quote_id": quote_id, **result}, status_code=status_code)


@app.post("/quotes", status_code=201)
def create_quote(body: QuoteIn):
    lines = parse_lines(body.lines)
    cart = body.model_dump()
    t0 = time.perf_counter()
    with pool.connection() as conn:
        t1 = time.perf_counter()
        version, ctx = store.quote_inputs(conn, body.customer_id)  # one read pins the version
        rs = store.ruleset(conn, version)        # in-process cache after the first quote
        t2 = time.perf_counter()
        result = price(rs, lines, ctx, version)  # pure, in memory
        t3 = time.perf_counter()
        quote_id = store.save_quote(conn, version, body.customer_id, body.branch, cart, ctx, result)
    response = _quote_response(quote_id, result, 201)
    # where the time went, so a slow quote can be explained (pool wait / reads / engine)
    response.headers["X-Timing-Ms"] = f"pool={(t1 - t0) * 1000:.1f} read={(t2 - t1) * 1000:.1f} engine={(t3 - t2) * 1000:.1f}"
    return response


@app.get("/quotes/{quote_id}")
def get_quote(quote_id: str):
    with pool.connection() as conn:
        q = store.get_quote(conn, quote_id)
    if q is None:
        raise HTTPException(404, "quote not found")
    return _quote_response(q["id"], q["result"])


@app.get("/quotes/{quote_id}/replay")
def replay(quote_id: str):
    """Reprice the stored cart under the stored version and context."""
    with pool.connection() as conn:
        q = store.get_quote(conn, quote_id)
        if q is None:
            raise HTTPException(404, "quote not found")
        rs = store.ruleset(conn, q["version"])
    result = price(rs, parse_lines(q["cart"]["lines"]), Context.from_json(q["context"]), q["version"])
    return {"quote_id": quote_id, "version": q["version"], "matches": result == q["result"],
            "original_total": q["result"]["total"], "replay_total": result["total"], "result": result}


# ---------- orders ----------

@app.post("/orders", status_code=201)
def redeem(body: OrderIn):
    """Turn a quote into an order and reserve its once-per-30d offers.

    If another branch claimed one of those offers in the meantime, the cart is
    repriced (same version) without it, and the order uses the new quote.
    """
    with pool.connection() as conn:
        with conn.transaction():
            q = store.get_quote(conn, body.quote_id)
            if q is None:
                raise HTTPException(404, "quote not found")
            rs = store.ruleset(conn, q["version"])
            lines = parse_lines(q["cart"]["lines"])
            customer = q["customer_id"]
            quote_id, result, lost, claims = q["id"], q["result"], [], []

            once = [r.id for r in rs.relevant(lines) if r.conditions.get("once_per_30d")]
            if customer and once:
                taken = store.lock_and_find_claimed(conn, customer, once)
                applied = {a["rule"] for a in result["trace"]["applied"]}
                lost = sorted(taken & applied)
                if lost:
                    old = Context.from_json(q["context"])
                    ctx = Context(old.visits_this_month, old.claimed_rules,
                                  old.excluded_rules | frozenset(lost), old.customer_known)
                    result = price(rs, lines, ctx, q["version"])
                    quote_id = store.save_quote(conn, q["version"], customer, q["branch"], q["cart"], ctx, result)
                    applied = {a["rule"] for a in result["trace"]["applied"]}
                claims = sorted(applied & set(once))

            order_id = store.create_order(conn, quote_id, customer, q["branch"], claims)
    return {"order_id": order_id, "quote_id": quote_id, "status": "RESERVED",
            "claims": claims, "lost": lost, "total": result["total"], "result": result}


@app.post("/orders/{order_id}/confirm")
def confirm(order_id: str):
    with pool.connection() as conn:
        outcome = store.confirm_order(conn, order_id)
    if outcome == "not_found":
        raise HTTPException(404, "order not found")
    if outcome == "expired":
        raise HTTPException(409, "offer reservation expired; create a new quote")
    return {"order_id": order_id, "status": "CONFIRMED", "outcome": outcome}


@app.get("/orders/{order_id}")
def get_order(order_id: str):
    with pool.connection() as conn:
        order = store.get_order(conn, order_id)
        if order is None:
            raise HTTPException(404, "order not found")
        order["claims"] = store.order_claims(conn, order_id)
    return order


@app.post("/orders/{order_id}/returns")
def return_line(order_id: str, body: ReturnIn):
    """Refund one line: its net after item and (spread) order discounts."""
    with pool.connection() as conn:
        with conn.transaction():
            order = store.get_order(conn, order_id)
            if order is None:
                raise HTTPException(404, "order not found")
            lines = store.get_quote(conn, order["quote_id"])["result"]["lines"]
            if not 0 <= body.line_index < len(lines):
                raise HTTPException(422, "line_index out of range")
            refund = lines[body.line_index]["net"]
            if not store.record_return(conn, order_id, body.line_index, refund):
                raise HTTPException(409, "line already returned")
    return {"order_id": order_id, "line_index": body.line_index, "refund": refund}


# ---------- L3: simulate a draft rule set against recent orders ----------

@app.post("/simulate")
def simulate(body: SimulateIn = Body(...)):
    draft = RuleSet.from_json(body.rules)
    with pool.connection() as conn:
        orders = store.recent_order_quotes(conn, body.days, body.limit)
    changes, old_sum, new_sum = [], 0, 0
    for o in orders:
        new = price(draft, parse_lines(o["cart"]["lines"]), Context.from_json(o["context"]), "draft")
        old_total = o["result"]["total"]
        old_sum += old_total
        new_sum += new["total"]
        if new["total"] != old_total:
            changes.append({"quote_id": o["id"], "old_total": old_total, "new_total": new["total"]})
    return {"orders": len(orders), "old_revenue": old_sum, "new_revenue": new_sum,
            "difference": new_sum - old_sum, "changed": len(changes), "examples": changes[:20]}
