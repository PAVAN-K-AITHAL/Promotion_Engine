"""End-to-end tests against the running stack (docker compose up). Skipped if it isn't up."""
import os

import httpx
import pytest

from harness.concurrency import run as run_concurrency

GATEWAY = os.environ.get("API_URL", "http://127.0.0.1:8080")
REPLICAS = [os.environ.get("API1_URL", "http://127.0.0.1:8001"), os.environ.get("API2_URL", "http://127.0.0.1:8002")]

try:
    httpx.get(f"{GATEWAY}/health", timeout=2).raise_for_status()
except Exception:
    pytest.skip("API not running; start it with docker compose up", allow_module_level=True)

X = {"id": "X", "type": "bxgy", "buy": {"target": {"sku": "shirt"}, "qty": 2},
     "get": {"target": {"sku": "cap"}, "qty": 1}}
Y = {"id": "Y", "type": "percent", "target": {"sku": "shirt"}, "percent": 40}
CART = {"customer_id": None, "lines": [{"sku": "shirt", "category": "tops", "price": 2000, "qty": 2},
                                       {"sku": "cap", "category": "hats", "price": 1000, "qty": 1}]}


@pytest.fixture
def client():
    with httpx.Client(base_url=GATEWAY, timeout=30) as c:
        yield c


def publish(client, rules):
    r = client.post("/rulesets", json={"rules": rules})
    assert r.status_code == 201, r.text
    return r.json()["version"]


def test_quote_and_replay(client):
    v = publish(client, [X, Y])
    q = client.post("/quotes", json=CART).json()
    assert q["total"] == 3400 and q["version"] == v
    replay = client.get(f"/quotes/{q['quote_id']}/replay").json()
    assert replay["matches"] and replay["replay_total"] == 3400


def test_old_quote_replays_under_its_own_version(client):
    v12 = publish(client, [X, Y])
    q = client.post("/quotes", json=CART).json()
    v13 = publish(client, [X, dict(Y, percent=10)])     # a later version changes the price
    assert v13 > v12
    assert client.post("/quotes", json=CART).json()["total"] == 4000
    replay = client.get(f"/quotes/{q['quote_id']}/replay").json()
    assert replay["version"] == v12 and replay["matches"] and replay["replay_total"] == 3400


def test_invalid_rules_are_not_published(client):
    before = client.get("/rulesets/active").json()["version"]
    r = client.post("/rulesets", json={"rules": [{"id": "bad", "type": "percent", "target": {"sku": "a"}}]})
    assert r.status_code == 422
    assert client.get("/rulesets/active").json()["version"] == before


def test_partial_return_refunds_line_net(client):
    publish(client, [{"id": "T", "type": "threshold", "min_spend": 3000, "amount": 1000}])
    lines = [{"sku": s, "category": "x", "price": 1000, "qty": 1} for s in ("a", "b", "c")]
    q = client.post("/quotes", json={"customer_id": "ret-1", "lines": lines}).json()
    order = client.post("/orders", json={"quote_id": q["quote_id"]}).json()
    client.post(f"/orders/{order['order_id']}/confirm").raise_for_status()
    refund = client.post(f"/orders/{order['order_id']}/returns", json={"line_index": 2}).json()
    assert refund["refund"] == 666
    again = client.post(f"/orders/{order['order_id']}/returns", json={"line_index": 2})
    assert again.status_code == 409


def test_200_concurrent_once_per_30d_redemptions_across_replicas():
    summary = run_concurrency(REPLICAS, n=200, gateway=GATEWAY)
    assert summary["winners"] == 1, summary
    assert summary["losers"] == 199 and summary["losers_explained"], summary


def test_simulate_draft_rules_against_recent_orders(client):
    publish(client, [Y])
    q = client.post("/quotes", json={"customer_id": "sim-1", "lines": CART["lines"]}).json()
    order = client.post("/orders", json={"quote_id": q["quote_id"]}).json()
    client.post(f"/orders/{order['order_id']}/confirm").raise_for_status()
    draft = [dict(Y, id="Y_DRAFT", percent=10)]                 # weaker promotion -> more revenue
    sim = client.post("/simulate", json={"rules": draft, "days": 1}).json()
    assert sim["orders"] >= 1 and sim["difference"] > 0
