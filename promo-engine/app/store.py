"""Postgres access. Every function takes an open connection; the caller owns the transaction."""
import uuid

from psycopg.types.json import Json, Jsonb

from app.engine import Context
from app.rules import RuleSet

CLAIM_HOLD = "15 minutes"   # how long a RESERVED once-per-30d claim blocks other redemptions

# A claim counts if it is within 30 days and either confirmed or still reserved.
ACTIVE_CLAIM = """
    customer_id = %s AND created_at > now() - interval '30 days'
    AND (status = 'CONFIRMED' OR expires_at > now())
"""

_rulesets: dict[int, RuleSet] = {}   # versions never change, so this cache never goes stale


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


# ---------- rule sets ----------

def publish(conn, rules: list, note: str | None) -> int:
    """Insert a new version and point new quotes at it, in one transaction."""
    with conn.transaction():
        version = conn.execute(
            "INSERT INTO rule_sets (rules, note) VALUES (%s, %s) RETURNING version",
            (Jsonb(rules), note)).fetchone()[0]
        # GREATEST: if two publishes race, the newer version wins regardless of commit order
        conn.execute("UPDATE active_ruleset SET version = GREATEST(version, %s) WHERE id = 1", (version,))
    return version


def active_version(conn) -> int:
    return conn.execute("SELECT version FROM active_ruleset WHERE id = 1").fetchone()[0]


def ruleset(conn, version: int) -> RuleSet:
    rs = _rulesets.get(version)
    if rs is None:
        row = conn.execute("SELECT rules FROM rule_sets WHERE version = %s", (version,)).fetchone()
        if row is None:
            raise KeyError(f"rule set version {version} not found")
        rs = RuleSet.from_json(row[0])
        _rulesets[version] = rs
    return rs


def ruleset_json(conn, version: int):
    row = conn.execute("SELECT version, rules, note, created_at FROM rule_sets WHERE version = %s",
                       (version,)).fetchone()
    if row is None:
        return None
    return {"version": row[0], "rules": row[1], "note": row[2], "created_at": row[3].isoformat()}


# ---------- customer context ----------

def quote_inputs(conn, customer_id: str | None) -> tuple[int, Context]:
    """Active version + customer context in a single round trip (the quote hot path)."""
    version, visits, claimed = conn.execute(
        "SELECT (SELECT version FROM active_ruleset WHERE id = 1),"
        " (SELECT count(*) FROM orders WHERE customer_id = %s AND status = 'CONFIRMED'"
        "   AND created_at >= date_trunc('month', now())),"
        f" (SELECT array_agg(DISTINCT rule_id) FROM claims WHERE {ACTIVE_CLAIM})",
        (customer_id, customer_id)).fetchone()
    if not customer_id:
        return version, Context(customer_known=False)
    return version, Context(visits_this_month=visits, claimed_rules=frozenset(claimed or []))


# ---------- quotes ----------

def save_quote(conn, version, customer_id, branch, cart, ctx: Context, result) -> str:
    quote_id = new_id("Q")
    # No fsync wait for quotes: WAL is flushed in order, so any order that commits
    # durably later also makes the quote it references durable. A crash can only
    # lose quotes nobody redeemed, which the till simply re-quotes.
    conn.execute("SET LOCAL synchronous_commit = off")
    conn.execute(
        "INSERT INTO quotes (id, version, customer_id, branch, cart, context, result)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (quote_id, version, customer_id, branch, Json(cart), Json(ctx.to_json()), Json(result)))
    return quote_id


def get_quote(conn, quote_id: str):
    row = conn.execute(
        "SELECT id, version, customer_id, branch, cart, context, result, created_at"
        " FROM quotes WHERE id = %s", (quote_id,)).fetchone()
    if row is None:
        return None
    keys = ("id", "version", "customer_id", "branch", "cart", "context", "result", "created_at")
    return dict(zip(keys, row))


# ---------- once-per-30d claims ----------

def lock_and_find_claimed(conn, customer_id: str, rule_ids: list[str]) -> set[str]:
    """Must run inside a transaction. Locks (customer, rule) pairs in sorted order,
    then returns the rules this customer already has an active claim on.

    The advisory lock serialises redemptions of the same offer for the same
    customer across all replicas; it is released at commit/rollback.
    """
    for rule_id in sorted(rule_ids):
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{customer_id}:{rule_id}",))
    if not rule_ids:
        return set()
    rows = conn.execute(f"SELECT DISTINCT rule_id FROM claims WHERE {ACTIVE_CLAIM} AND rule_id = ANY(%s)",
                        (customer_id, list(rule_ids))).fetchall()
    return {r[0] for r in rows}


def create_order(conn, quote_id, customer_id, branch, claim_rules: list[str]) -> str:
    order_id = new_id("O")
    conn.execute("INSERT INTO orders (id, quote_id, customer_id, branch, status)"
                 " VALUES (%s, %s, %s, %s, 'RESERVED')", (order_id, quote_id, customer_id, branch))
    for rule_id in claim_rules:
        conn.execute(
            "INSERT INTO claims (customer_id, rule_id, order_id, status, expires_at)"
            f" VALUES (%s, %s, %s, 'RESERVED', now() + interval '{CLAIM_HOLD}')",
            (customer_id, rule_id, order_id))
    return order_id


def confirm_order(conn, order_id: str) -> str:
    """Returns 'confirmed', 'already_confirmed', 'expired' or 'not_found'."""
    with conn.transaction():
        row = conn.execute("SELECT status FROM orders WHERE id = %s FOR UPDATE", (order_id,)).fetchone()
        if row is None:
            return "not_found"
        if row[0] == "CONFIRMED":
            return "already_confirmed"
        expired = conn.execute("SELECT count(*) FROM claims WHERE order_id = %s AND expires_at <= now()",
                               (order_id,)).fetchone()[0]
        if expired:
            return "expired"
        conn.execute("UPDATE claims SET status = 'CONFIRMED' WHERE order_id = %s", (order_id,))
        conn.execute("UPDATE orders SET status = 'CONFIRMED' WHERE id = %s", (order_id,))
    return "confirmed"


def get_order(conn, order_id: str):
    row = conn.execute("SELECT id, quote_id, customer_id, branch, status FROM orders WHERE id = %s",
                       (order_id,)).fetchone()
    if row is None:
        return None
    return dict(zip(("id", "quote_id", "customer_id", "branch", "status"), row))


def order_claims(conn, order_id: str) -> list[str]:
    return [r[0] for r in conn.execute("SELECT rule_id FROM claims WHERE order_id = %s ORDER BY rule_id",
                                       (order_id,)).fetchall()]


def record_return(conn, order_id: str, line_index: int, refund: int) -> bool:
    """False if that line was already returned."""
    cur = conn.execute("INSERT INTO returns (order_id, line_index, refund) VALUES (%s, %s, %s)"
                       " ON CONFLICT DO NOTHING", (order_id, line_index, refund))
    return cur.rowcount == 1


def recent_order_quotes(conn, days: int, limit: int):
    rows = conn.execute(
        "SELECT q.id, q.cart, q.context, q.result FROM orders o JOIN quotes q ON q.id = o.quote_id"
        " WHERE o.status = 'CONFIRMED' AND o.created_at > now() - make_interval(days => %s)"
        " ORDER BY o.created_at LIMIT %s", (days, limit)).fetchall()
    return [dict(zip(("id", "cart", "context", "result"), r)) for r in rows]
